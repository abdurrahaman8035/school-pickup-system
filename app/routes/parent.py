"""Parent portal routes for child status monitoring, selection, history, and QR pass generation."""

from datetime import datetime, timezone
from typing import Optional, List, Any
from urllib.parse import quote_plus
from fastapi import APIRouter, Depends, Form, File, UploadFile, HTTPException, Request, Response, status
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from sqlalchemy.orm import Session, joinedload, selectinload

from app.config import get_settings
from app.database import get_db
from app.dependencies import require_role
from app.models.user import User, UserRole, ParentProfile
from app.models.student import Student, StudentGuardian, GuardianRelationshipType
from app.models.guardian_request import GuardianRequest
from app.models.qr_pass import QRPassPurpose
from app.schemas.qr import QRPassGenerateRequest, QRPassResponse
from app.services.parent_service import ParentService
from app.services.guardian_service import GuardianService
from app.services.qr_service import QRService, ensure_utc
from app.templating import templates
from app.timezone import format_lagos

settings = get_settings()
router = APIRouter(prefix="/parent", tags=["Parent Portal"])


@router.get("/dashboard")
def parent_dashboard(
    request: Request,
    error: Optional[str] = None,
    message: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.PARENT))
):
    """
    Mobile-first Parent Dashboard:
    Displays all explicitly linked children with real-time on-campus status and pass generation actions.
    """
    parent_profile = ParentService.get_parent_profile(db, current_user.id)
    children = ParentService.get_parent_children(db, parent_profile.id)
    recent_feed = ParentService.get_parent_transaction_feed(db, parent_profile.id, limit=5)
    guardian_requests = GuardianService.list_guardian_requests_for_parent(db, current_user.id)

    is_json = request.headers.get("accept", "").startswith("application/json")
    if is_json:
        return {
            "parent_id": parent_profile.id,
            "parent_name": current_user.full_name,
            "children": children,
            "recent_feed": recent_feed,
            "guardian_requests": [
                {
                    "id": r.id,
                    "student_id": r.student_id,
                    "student_name": r.student.full_name if r.student else "",
                    "first_name": r.first_name,
                    "last_name": r.last_name,
                    "full_name": r.full_name,
                    "email": r.email,
                    "phone_number": r.phone_number,
                    "relationship_type": r.relationship_type,
                    "status": r.status,
                    "photo_url": r.photo_url,
                    "created_at": r.created_at.isoformat() if r.created_at else None,
                    "rejection_reason": r.rejection_reason
                }
                for r in guardian_requests
            ]
        }

    return templates.TemplateResponse(
        request=request,
        name="parent/dashboard.html",
        context={
            "current_user": current_user,
            "parent_profile": parent_profile,
            "children": children,
            "recent_feed": recent_feed,
            "guardian_requests": guardian_requests,
            "error": error,
            "message": message
        }
    )


@router.get("/children")
def get_my_children(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.PARENT))
):
    """API endpoint returning only explicitly linked children for the authenticated parent."""
    parent_profile = ParentService.get_parent_profile(db, current_user.id)
    return ParentService.get_parent_children(db, parent_profile.id)


@router.get("/children/{student_id}")
def get_child_detail(
    student_id: int,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.PARENT))
):
    """View full attendance record and authorization status for a specific linked child."""
    parent_profile = ParentService.get_parent_profile(db, current_user.id)
    child_info = ParentService.get_child_detail(db, parent_profile.id, student_id)

    is_json = request.headers.get("accept", "").startswith("application/json")
    if is_json:
        return child_info

    return templates.TemplateResponse(
        request=request,
        name="parent/child_detail.html",
        context={
            "current_user": current_user,
            "parent_profile": parent_profile,
            "child": child_info
        }
    )


# ==========================================
# QR Pass Generation & Display Endpoints
# ==========================================

@router.get("/qr/generate")
def generate_qr_pass_page(
    request: Request,
    purpose: QRPassPurpose,
    student_id: Optional[int] = None,
    student_ids: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.PARENT))
):
    """
    Generate a purpose-specific QR pass (or batch passes for multi-selected children)
    and render the parent display with instant sibling selection.
    """
    client_ip = request.client.host if request.client else "127.0.0.1"
    parent_profile = ParentService.get_parent_profile(db, current_user.id)

    target_ids: List[int] = []
    if student_ids:
        for sid in student_ids.split(","):
            s = sid.strip()
            if s.isdigit():
                target_ids.append(int(s))
    if student_id is not None and student_id not in target_ids:
        target_ids.append(student_id)

    if not target_ids:
        raise HTTPException(status_code=400, detail="Please select at least one child.")

    # All children linked to this parent
    all_children = ParentService.get_parent_children(db, parent_profile.id)
    all_children_by_id = {c["student_id"]: c for c in all_children}

    valid_students: List[Student] = []
    for sid in target_ids:
        st = db.query(Student).filter(Student.id == sid).first()
        if not st:
            raise HTTPException(status_code=404, detail=f"Student ID {sid} not found.")
        if sid not in all_children_by_id:
            raise HTTPException(status_code=403, detail="Active, approved guardian link is required to generate passes for this student.")
        if st.school and not st.school.is_operational:
            msg = "Drop-off and pickup passes are currently unavailable. Please contact your school administrator for assistance."
            is_json = request.headers.get("accept", "").startswith("application/json")
            if is_json:
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=msg)
            return RedirectResponse(
                url=f"/parent/dashboard?error={quote_plus(msg)}",
                status_code=status.HTTP_303_SEE_OTHER
            )
        valid_students.append(st)

    # Multi-Child Pass filtering: exclude any child if dropped or picked already
    # to avoid duplicate arrival or duplicate pickup errors
    if len(valid_students) > 1:
        eligible_students: List[Student] = []
        for st in valid_students:
            att = ParentService.evaluate_student_attendance(db, st.school_id, st.id)
            att_status = att.get("status")
            if purpose == QRPassPurpose.DROP_OFF and att_status in ("ON_CAMPUS", "PICKED_UP"):
                continue
            if purpose == QRPassPurpose.PICKUP and att_status == "PICKED_UP":
                continue
            eligible_students.append(st)

        if eligible_students:
            valid_students = eligible_students

    # Generate ONE purpose-specific QR pass for all selected children
    now_utc = datetime.now(timezone.utc)
    primary_id = valid_students[0].id
    additional_ids = [s.id for s in valid_students[1:]]

    qr_pass, raw_token, qr_data_uri = QRService.generate_qr_pass(
        db=db,
        school_id=valid_students[0].school_id,
        parent_profile_id=parent_profile.id,
        student_id=primary_id,
        purpose=purpose,
        client_ip=client_ip,
        additional_student_ids=additional_ids
    )

    pass_expires_at = ensure_utc(qr_pass.expires_at)
    sec_remaining = max(0, int((pass_expires_at - now_utc).total_seconds()))

    # Other children linked to this parent who are not in this pass
    target_set = set(target_ids)
    other_children = [c for c in all_children if c["student_id"] not in target_set]

    # Combined names/admissions if multi-child pass
    if len(valid_students) > 1:
        combined_names = " & ".join(s.full_name for s in valid_students)
        combined_admissions = ", ".join(s.admission_number for s in valid_students)
        combined_classes = ", ".join(s.class_group.name if s.class_group else "General" for s in valid_students)
    else:
        combined_names = valid_students[0].full_name
        combined_admissions = valid_students[0].admission_number
        combined_classes = valid_students[0].class_group.name if valid_students[0].class_group else "Unassigned"

    is_json = request.headers.get("accept", "").startswith("application/json")
    if is_json:
        return QRPassResponse(
            id=qr_pass.id,
            school_id=qr_pass.school_id,
            student_id=valid_students[0].id,
            student_name=combined_names,
            student_admission=combined_admissions,
            class_name=combined_classes,
            purpose=qr_pass.purpose.value if hasattr(qr_pass.purpose, "value") else str(qr_pass.purpose),
            status=qr_pass.status.value if hasattr(qr_pass.status, "value") else str(qr_pass.status),
            expires_at=qr_pass.expires_at,
            seconds_remaining=sec_remaining,
            qr_data_uri=qr_data_uri,
            raw_token=raw_token,
            students=[
                {
                    "id": s.id,
                    "student_id": s.id,
                    "name": s.full_name,
                    "student_name": s.full_name,
                    "admission": s.admission_number,
                    "student_admission": s.admission_number,
                    "class_name": s.class_group.name if s.class_group else "General"
                }
                for s in valid_students
            ]
        ).model_dump()

    return templates.TemplateResponse(
        request=request,
        name="parent/qr_display.html",
        context={
            "current_user": current_user,
            "student": valid_students[0],
            "students": valid_students,
            "purpose": purpose.value if hasattr(purpose, "value") else str(purpose),
            "qr_pass": qr_pass,
            "qr_data_uri": qr_data_uri,
            "raw_token": raw_token,
            "seconds_remaining": sec_remaining,
            "other_children": other_children,
            "all_children": all_children
        }
    )


@router.post("/qr/generate", response_model=QRPassResponse)
def generate_qr_pass_api(
    req: QRPassGenerateRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.PARENT))
):
    """JSON API endpoint to generate a short-lived QR pass."""
    client_ip = request.client.host if request.client else "127.0.0.1"
    parent_profile = ParentService.get_parent_profile(db, current_user.id)

    student = db.query(Student).filter(Student.id == req.student_id).first()
    if not student:
        raise HTTPException(status_code=404, detail="Student not found.")

    if student.school and not student.school.is_operational:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Drop-off and pickup passes are currently unavailable. Please contact your school administrator for assistance."
        )

    qr_pass, raw_token, qr_data_uri = QRService.generate_qr_pass(
        db=db,
        school_id=student.school_id,
        parent_profile_id=parent_profile.id,
        student_id=student.id,
        purpose=req.purpose,
        client_ip=client_ip
    )

    now_utc = datetime.now(timezone.utc)
    pass_expires_at = ensure_utc(qr_pass.expires_at)
    seconds_remaining = max(0, int((pass_expires_at - now_utc).total_seconds()))

    return QRPassResponse(
        id=qr_pass.id,
        school_id=qr_pass.school_id,
        student_id=student.id,
        student_name=student.full_name,
        student_admission=student.admission_number,
        class_name=student.class_group.name if student.class_group else "Unassigned",
        purpose=qr_pass.purpose.value if hasattr(qr_pass.purpose, "value") else str(qr_pass.purpose),
        status=qr_pass.status.value if hasattr(qr_pass.status, "value") else str(qr_pass.status),
        expires_at=qr_pass.expires_at,
        seconds_remaining=seconds_remaining,
        qr_data_uri=qr_data_uri,
        raw_token=raw_token
    )


@router.get("/qr/{pass_id}/status")
def check_qr_pass_status(
    pass_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.PARENT))
):
    """
    Check the real-time consumption and validity state of a specific QR pass.
    Allows the parent's phone display to automatically transition to a confirmed
    success state when scanned and processed by gate staff.
    """
    from app.models.qr_pass import QRPass, QRPassStatus

    parent_profile_id = db.query(ParentProfile.id).filter(ParentProfile.user_id == current_user.id).scalar()
    if not parent_profile_id:
        raise HTTPException(status_code=404, detail="QR Pass not found.")
    qr_pass = db.query(QRPass).filter(
        QRPass.id == pass_id,
        QRPass.parent_id == parent_profile_id
    ).first()

    if not qr_pass:
        raise HTTPException(status_code=404, detail="QR Pass not found.")

    now_utc = datetime.now(timezone.utc)
    pass_expires_at = ensure_utc(qr_pass.expires_at)
    seconds_remaining = max(0, int((pass_expires_at - now_utc).total_seconds()))

    pass_status_str = qr_pass.status.value if hasattr(qr_pass.status, "value") else str(qr_pass.status)
    if pass_status_str == QRPassStatus.ACTIVE.value and seconds_remaining <= 0:
        pass_status_str = QRPassStatus.EXPIRED.value

    # Build enriched student info, confirmation message and redirect destination
    students_list = []
    student_ids = qr_pass.all_student_ids
    students = (
        db.query(Student)
        .options(joinedload(Student.class_group))
        .filter(Student.id.in_(student_ids))
        .all()
        if student_ids
        else []
    )
    if not students and qr_pass.student:
        students = [qr_pass.student]

    for st in students:
        students_list.append({
            "id": st.id,
            "name": st.full_name,
            "admission": st.admission_number,
            "class": st.class_group.name if st.class_group else "General",
            "photo_url": st.photo_url
        })

    is_dropoff = (qr_pass.purpose == QRPassPurpose.DROP_OFF or str(qr_pass.purpose) in ("DROP_OFF", "QRPassPurpose.DROP_OFF"))
    purpose_str = "DROP_OFF" if is_dropoff else "PICKUP"
    msg = "Student arrival safely recorded at the gate!" if is_dropoff else "Student release successfully confirmed at the gate!"

    used_time = qr_pass.used_at or datetime.now(timezone.utc)
    used_time_formatted = format_lagos(used_time, "%I:%M %p")

    return {
        "pass_id": qr_pass.id,
        "status": pass_status_str,
        "seconds_remaining": seconds_remaining,
        "purpose": purpose_str,
        "used_at": qr_pass.used_at.isoformat() if qr_pass.used_at else None,
        "used_at_formatted": used_time_formatted,
        "students": students_list,
        "message": msg,
        "redirect_url": f"/parent/dashboard?message={quote_plus(msg)}"
    }


@router.get("/qr/{pass_id}/success")
def qr_pass_success_page(
    pass_id: int,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.PARENT))
):
    """
    Dedicated celebratory success screen displayed after arrival or pickup is confirmed.
    Shows student details, gate verification timestamp, and automatically redirects to parent dashboard.
    """
    from app.models.qr_pass import QRPass, QRPassPurpose
    from app.models.student import Student

    parent_profile = ParentService.get_parent_profile(db, current_user.id)
    qr_pass = db.query(QRPass).filter(
        QRPass.id == pass_id,
        QRPass.parent_id == parent_profile.id
    ).first()

    if not qr_pass:
        raise HTTPException(status_code=404, detail="QR Pass not found.")

    student_ids = qr_pass.all_student_ids
    students = db.query(Student).filter(Student.id.in_(student_ids)).all()
    if not students and qr_pass.student:
        students = [qr_pass.student]

    is_dropoff = (qr_pass.purpose == QRPassPurpose.DROP_OFF or str(qr_pass.purpose) in ("DROP_OFF", "QRPassPurpose.DROP_OFF"))
    purpose_label = "Drop-Off" if is_dropoff else "Pick-Up"
    action_title = "Safe Arrival Confirmed!" if is_dropoff else "Safe Release Confirmed!"
    action_subtitle = "Student safely checked in at the school gate." if is_dropoff else "Handover authorized and verified by security."
    default_msg = "Student arrival safely recorded at the gate!" if is_dropoff else "Student release successfully confirmed at the gate!"

    used_time = qr_pass.used_at or qr_pass.updated_at or datetime.now(timezone.utc)
    used_time_formatted = format_lagos(used_time, "%I:%M %p")

    is_json = request.headers.get("accept", "").startswith("application/json")
    if is_json:
        return {
            "pass_id": qr_pass.id,
            "status": qr_pass.status.value if hasattr(qr_pass.status, "value") else str(qr_pass.status),
            "purpose": purpose_label,
            "action_title": action_title,
            "used_at_formatted": used_time_formatted,
            "students": [
                {
                    "id": s.id,
                    "name": s.full_name,
                    "admission": s.admission_number,
                    "class": s.class_group.name if s.class_group else "General",
                    "photo_url": s.photo_url
                }
                for s in students
            ],
            "message": default_msg,
            "redirect_url": f"/parent/dashboard?message={quote_plus(default_msg)}"
        }

    return templates.TemplateResponse(
        request=request,
        name="parent/success.html",
        context={
            "current_user": current_user,
            "qr_pass": qr_pass,
            "students": students,
            "student": students[0] if students else None,
            "is_dropoff": is_dropoff,
            "purpose_label": purpose_label,
            "action_title": action_title,
            "action_subtitle": action_subtitle,
            "used_time_formatted": used_time_formatted,
            "default_msg": default_msg,
            "redirect_url": f"/parent/dashboard?message={quote_plus(default_msg)}",
            "redirect_seconds": 3
        }
    )



# ==========================================
# History & Profile Settings Endpoints
# ==========================================

@router.get("/history")
def get_history(
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.PARENT))
):
    """View chronological attendance and pick-up transaction history."""
    parent_profile = ParentService.get_parent_profile(db, current_user.id)
    feed = ParentService.get_parent_transaction_feed(db, parent_profile.id, limit=25)

    is_json = request.headers.get("accept", "").startswith("application/json")
    if is_json:
        return feed

    return templates.TemplateResponse(
        request=request,
        name="parent/history.html",
        context={
            "current_user": current_user,
            "parent_profile": parent_profile,
            "feed": feed
        }
    )


@router.get("/settings", response_class=HTMLResponse)
def settings_page(
    request: Request,
    success: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.PARENT))
):
    """Render parent account settings form."""
    parent_profile = ParentService.get_parent_profile(db, current_user.id)
    from app.models.biometric import BiometricCredential
    biometric_credentials = (
        db.query(BiometricCredential)
        .filter(BiometricCredential.user_id == current_user.id)
        .order_by(BiometricCredential.id.desc())
        .all()
    )
    return templates.TemplateResponse(
        request=request,
        name="parent/settings.html",
        context={
            "current_user": current_user,
            "parent_profile": parent_profile,
            "biometric_credentials": biometric_credentials,
            "success": success
        }
    )


@router.post("/settings")
def update_settings(
    request: Request,
    phone_number: str = Form(""),
    emergency_contact_phone: str = Form(""),
    address: str = Form(""),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.PARENT))
):
    """Save parent contact updates."""
    parent_profile = ParentService.get_parent_profile(db, current_user.id)

    current_user.phone_number = phone_number.strip() if phone_number else None
    parent_profile.emergency_contact_phone = emergency_contact_phone.strip() if emergency_contact_phone else None
    parent_profile.address = address.strip() if address else None

    db.commit()
    return RedirectResponse(url="/parent/settings?success=Settings+updated+successfully", status_code=303)


# ==========================================
# Guardian Requests
# ==========================================

@router.get("/guardians")
def parent_guardians_page(
    request: Request,
    message: Optional[str] = None,
    error: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.PARENT))
):
    """View current authorized guardians for children and list/submit new guardian requests."""
    parent_profile = ParentService.get_parent_profile(db, current_user.id)
    children = ParentService.get_parent_children(db, parent_profile.id)
    guardian_requests = GuardianService.list_guardian_requests_for_parent(db, current_user.id)

    # Collect existing authorized guardians associated with this parent's family
    child_ids = [c["student_id"] for c in children]
    existing_guardians_map = {}

    if child_ids:
        # Guardians linked to any of this parent's active children (excluding the parent themselves)
        sibling_links = (
            db.query(StudentGuardian)
            .options(joinedload(StudentGuardian.parent).joinedload(ParentProfile.user))
            .filter(
                StudentGuardian.student_id.in_(child_ids),
                StudentGuardian.parent_id != parent_profile.id,
                StudentGuardian.is_active == True,
            )
            .all()
        )
        for link in sibling_links:
            pp = link.parent
            if pp and pp.user and pp.id not in existing_guardians_map:
                existing_guardians_map[pp.id] = pp

    # Include any parent profiles from approved requests submitted by this parent (batched to avoid N+1)
    approved_requests = db.query(GuardianRequest).filter(
        GuardianRequest.parent_user_id == current_user.id,
        GuardianRequest.status == "APPROVED"
    ).all()
    if approved_requests:
        missing_pp_ids = {
            req.created_parent_profile_id
            for req in approved_requests
            if req.created_parent_profile_id
            and req.created_parent_profile_id not in existing_guardians_map
            and req.created_parent_profile_id != parent_profile.id
        }
        if missing_pp_ids:
            req_profiles = (
                db.query(ParentProfile)
                .options(joinedload(ParentProfile.user))
                .filter(ParentProfile.id.in_(missing_pp_ids))
                .all()
            )
            for pp in req_profiles:
                if pp.user and pp.id not in existing_guardians_map:
                    existing_guardians_map[pp.id] = pp

        fallback_emails = {
            req.email.lower()
            for req in approved_requests
            if not req.created_parent_profile_id and req.email
        }
        if fallback_emails:
            email_users = (
                db.query(User)
                .options(joinedload(User.parent_profile))
                .filter(User.email.in_(fallback_emails))
                .all()
            )
            for u in email_users:
                if (
                    u.parent_profile
                    and u.parent_profile.id not in existing_guardians_map
                    and u.parent_profile.id != parent_profile.id
                ):
                    existing_guardians_map[u.parent_profile.id] = u.parent_profile

    existing_guardians = []
    for pp in existing_guardians_map.values():
        u = pp.user
        linked_sids = [l.student_id for l in pp.student_links if l.is_active and l.student_id in child_ids]
        # Primary relationship for display
        rel = "GUARDIAN"
        for l in pp.student_links:
            if l.student_id in child_ids and l.is_active:
                rel = l.relationship_type.value if hasattr(l.relationship_type, "value") else str(l.relationship_type)
                break
        existing_guardians.append({
            "id": pp.id,
            "parent_profile_id": pp.id,
            "user_id": u.id,
            "full_name": u.full_name,
            "first_name": u.first_name,
            "last_name": u.last_name,
            "email": u.email,
            "phone_number": u.phone_number or "",
            "photo_url": pp.photo_url or "",
            "primary_relationship": rel,
            "linked_student_ids": linked_sids
        })

    existing_guardians.sort(key=lambda x: x["full_name"].lower())

    is_json = request.headers.get("accept", "").startswith("application/json")
    if is_json:
        req_list = [
            {
                "id": r.id,
                "student_id": r.student_id,
                "student_name": r.student.full_name if r.student else "",
                "first_name": r.first_name,
                "last_name": r.last_name,
                "full_name": r.full_name,
                "email": r.email,
                "phone_number": r.phone_number,
                "relationship_type": r.relationship_type,
                "photo_url": r.photo_url,
                "can_pickup": r.can_pickup,
                "can_dropoff": r.can_dropoff,
                "status": r.status,
                "created_at": r.created_at.isoformat() if r.created_at else None,
                "rejection_reason": r.rejection_reason
            }
            for r in guardian_requests
        ]
        return {
            "children": children,
            "requests": req_list,
            "guardian_requests": req_list,
            "existing_guardians": existing_guardians
        }

    all_schools_operational = all(c.get("is_school_operational", True) for c in children) if children else True

    return templates.TemplateResponse(
        request=request,
        name="parent/guardians.html",
        context={
            "current_user": current_user,
            "parent_profile": parent_profile,
            "children": children,
            "guardian_requests": guardian_requests,
            "existing_guardians": existing_guardians,
            "is_operational": all_schools_operational,
            "message": message,
            "error": error
        }
    )


@router.post("/guardians/request")
async def submit_guardian_request(
    request: Request,
    student_id: Optional[str] = Form(None),
    student_ids: Optional[List[str]] = Form(None),
    existing_guardian_id: Optional[str] = Form(None),
    guardian_id: Optional[str] = Form(None),
    parent_profile_id: Optional[str] = Form(None),
    first_name: Optional[str] = Form(None),
    last_name: Optional[str] = Form(None),
    email: Optional[str] = Form(None),
    password: Optional[str] = Form(None),
    username: Optional[str] = Form(None),
    phone_number: Optional[str] = Form(None),
    relationship_type: Optional[str] = Form("OTHER"),
    can_pickup: Optional[str] = Form(None),
    can_dropoff: Optional[str] = Form(None),
    notes: Optional[str] = Form(None),
    photo: Optional[UploadFile] = File(None),
    photo_url: Optional[str] = Form(None),
    direct_link: Optional[str] = Form(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.PARENT))
):
    """Parent submits a request to add a new guardian or an existing guardian for their children."""
    content_type = request.headers.get("content-type", "")
    is_json = request.headers.get("accept", "").startswith("application/json") or content_type.startswith("application/json")

    def clean_val(v: Any) -> Optional[str]:
        if v is None:
            return None
        if not isinstance(v, (str, int, float, bool)):
            return None
        s = str(v).strip()
        return s if s else None

    target_student_ids_raw: List[Any] = []
    if isinstance(student_ids, list):
        target_student_ids_raw.extend(student_ids)
    elif clean_val(student_ids):
        target_student_ids_raw.append(student_ids)

    clean_single_sid = clean_val(student_id)
    if clean_single_sid:
        target_student_ids_raw.append(clean_single_sid)

    raw_existing_gid = clean_val(existing_guardian_id) or clean_val(guardian_id) or clean_val(parent_profile_id)
    clean_first_name = clean_val(first_name)
    clean_last_name = clean_val(last_name)
    clean_email = clean_val(email)
    clean_password = clean_val(password)
    clean_username = clean_val(username)
    clean_phone = clean_val(phone_number)
    clean_rel = clean_val(relationship_type) or "OTHER"
    clean_notes = clean_val(notes)
    clean_photo_url = clean_val(photo_url)
    clean_direct = clean_val(direct_link)

    if content_type.startswith("application/json"):
        try:
            body = await request.json()
            if "student_ids" in body:
                b_sids = body.get("student_ids")
                if isinstance(b_sids, list):
                    target_student_ids_raw.extend(b_sids)
                elif b_sids:
                    target_student_ids_raw.append(b_sids)
            if "student_id" in body and body.get("student_id"):
                target_student_ids_raw.append(body.get("student_id"))

            raw_existing_gid = raw_existing_gid or clean_val(body.get("existing_guardian_id")) or clean_val(body.get("guardian_id")) or clean_val(body.get("parent_profile_id"))
            clean_first_name = clean_val(body.get("first_name")) or clean_first_name
            clean_last_name = clean_val(body.get("last_name")) or clean_last_name
            clean_email = clean_val(body.get("email")) or clean_email
            clean_password = clean_val(body.get("password")) or clean_password
            clean_username = clean_val(body.get("username")) or clean_username
            clean_phone = clean_val(body.get("phone_number")) or clean_phone
            clean_rel = clean_val(body.get("relationship_type")) or clean_rel or "OTHER"
            if "can_pickup" in body:
                can_pickup = body.get("can_pickup")
            if "can_dropoff" in body:
                can_dropoff = body.get("can_dropoff")
            clean_notes = clean_val(body.get("notes")) or clean_notes
            clean_photo_url = clean_val(body.get("photo_url")) or clean_photo_url
            if "direct_link" in body:
                clean_direct = clean_val(body.get("direct_link"))
        except Exception:
            raise HTTPException(status_code=400, detail="Invalid JSON body")
    else:
        try:
            form_data = await request.form()
            form_sids = form_data.getlist("student_ids")
            if form_sids:
                target_student_ids_raw.extend(form_sids)
            if not raw_existing_gid:
                raw_existing_gid = clean_val(form_data.get("existing_guardian_id")) or clean_val(form_data.get("guardian_id")) or clean_val(form_data.get("parent_profile_id"))
            if not clean_direct:
                clean_direct = clean_val(form_data.get("direct_link"))
        except Exception:
            pass

    target_student_ids: List[int] = []
    for item in target_student_ids_raw:
        if isinstance(item, int):
            target_student_ids.append(item)
        elif isinstance(item, str):
            for part in item.split(","):
                part_clean = part.strip()
                if part_clean.isdigit():
                    target_student_ids.append(int(part_clean))

    # Deduplicate preserving order
    target_student_ids = list(dict.fromkeys(target_student_ids))

    if not target_student_ids:
        err = "Please select a valid child to authorize this guardian for."
        if is_json:
            raise HTTPException(status_code=400, detail=err)
        return RedirectResponse(url=f"/parent/guardians?error={quote_plus(err)}", status_code=303)

    parent_profile = ParentService.get_parent_profile(db, current_user.id)
    parent_children = ParentService.get_parent_children(db, parent_profile.id)
    valid_child_ids = {c["student_id"] for c in parent_children}

    for sid in target_student_ids:
        if sid not in valid_child_ids:
            err = f"You are not authorized to manage guardians for student ID {sid}."
            if is_json:
                raise HTTPException(status_code=403, detail=err)
            return RedirectResponse(url=f"/parent/guardians?error={quote_plus(err)}", status_code=303)

    target_students = db.query(Student).filter(Student.id.in_(target_student_ids)).all()
    for st in target_students:
        if st.school and not st.school.is_operational:
            err = f"School account or subscription for {st.school.name} is currently inactive or suspended. Guardian requests are disabled."
            if is_json:
                raise HTTPException(status_code=403, detail=err)
            return RedirectResponse(url=f"/parent/guardians?error={quote_plus(err)}", status_code=303)

    # Resolve existing guardian profile if specified
    existing_profile: Optional[ParentProfile] = None
    if raw_existing_gid:
        gid_str = str(raw_existing_gid).strip()
        if gid_str.isdigit():
            existing_profile = db.query(ParentProfile).filter(ParentProfile.id == int(gid_str)).first()
        elif "@" in gid_str:
            existing_u = db.query(User).filter(User.email == gid_str.lower()).first()
            if existing_u and existing_u.parent_profile:
                existing_profile = existing_u.parent_profile

    if existing_profile:
        # Verify access: guardian must belong to this family or the target school (tenant isolation)
        target_school_ids = {st.school_id for st in db.query(Student).filter(Student.id.in_(target_student_ids)).all()}
        has_family_link = any(l.student_id in valid_child_ids for l in existing_profile.student_links)
        has_school_match = existing_profile.user.school_id in target_school_ids or any(l.school_id in target_school_ids for l in existing_profile.student_links)
        if not has_family_link and not has_school_match:
            existing_profile = None

    if raw_existing_gid and not existing_profile:
        err = f"Existing guardian '{raw_existing_gid}' could not be found."
        if is_json:
            raise HTTPException(status_code=400, detail=err)
        return RedirectResponse(url=f"/parent/guardians?error={quote_plus(err)}", status_code=303)

    if existing_profile:
        clean_first_name = existing_profile.user.first_name
        clean_last_name = existing_profile.user.last_name
        clean_email = existing_profile.user.email
        clean_phone = existing_profile.user.phone_number or ""
        clean_username = existing_profile.user.username or existing_profile.user.email
        clean_password = existing_profile.display_password or "Password123!"
        effective_photo_url = existing_profile.photo_url or clean_photo_url
    else:
        clean_first_name = clean_first_name or ""
        clean_last_name = clean_last_name or ""
        clean_email = (clean_email or "").lower()
        clean_password = clean_password or ""
        clean_phone = clean_phone or None
        clean_username = clean_username or clean_email
        effective_photo_url = clean_photo_url

        if not clean_first_name or not clean_last_name or not clean_email or not clean_password:
            err = "All required fields (child, first name, last name, email, password) must be provided."
            if is_json:
                raise HTTPException(status_code=400, detail=err)
            return RedirectResponse(url=f"/parent/guardians?error={quote_plus(err)}", status_code=303)

        if len(clean_password) < 6:
            err = "Password must be at least 6 characters long."
            if is_json:
                raise HTTPException(status_code=400, detail=err)
            return RedirectResponse(url=f"/parent/guardians?error={quote_plus(err)}", status_code=303)

        # Upload photo if provided
        if photo and getattr(photo, "filename", None):
            saved_photo_url, upload_err = await GuardianService.save_uploaded_guardian_photo(
                photo, prefix=f"st_{target_student_ids[0]}"
            )
            if upload_err:
                if is_json:
                    raise HTTPException(status_code=400, detail=upload_err)
                return RedirectResponse(url=f"/parent/guardians?error={quote_plus(upload_err)}", status_code=303)
            effective_photo_url = saved_photo_url

    def parse_flag(val: Any) -> bool:
        if val is None:
            return True
        if isinstance(val, bool):
            return val
        return str(val).strip().lower() in ("true", "1", "on", "yes")

    effective_pickup = parse_flag(can_pickup)
    effective_dropoff = parse_flag(can_dropoff)
    is_direct = str(clean_direct).strip().lower() in ("true", "1", "yes") if clean_direct is not None else False

    # Check for already-linked children
    eligible_student_ids: List[int] = []
    already_linked_names: List[str] = []
    for sid in target_student_ids:
        st = db.query(Student).filter(Student.id == sid).first()
        if existing_profile:
            link_exists = db.query(StudentGuardian).filter(
                StudentGuardian.student_id == sid,
                StudentGuardian.parent_id == existing_profile.id,
                StudentGuardian.is_active == True
            ).first()
            if link_exists:
                already_linked_names.append(st.full_name if st else f"ID {sid}")
                continue
        eligible_student_ids.append(sid)

    if existing_profile and not eligible_student_ids:
        err = f"{clean_first_name} {clean_last_name} is already authorized for {', '.join(already_linked_names)}."
        if is_json:
            raise HTTPException(status_code=400, detail=err)
        return RedirectResponse(url=f"/parent/guardians?error={quote_plus(err)}", status_code=303)

    if not eligible_student_ids:
        eligible_student_ids = target_student_ids

    school_id = current_user.school_id
    if not school_id:
        st_first = db.query(Student).filter(Student.id == eligible_student_ids[0]).first()
        school_id = st_first.school_id if st_first else 1

    try:
        rel_enum = GuardianRelationshipType(str(clean_rel).strip().upper())
    except Exception:
        rel_enum = GuardianRelationshipType.OTHER

    created_requests: List[GuardianRequest] = []
    for sid in eligible_student_ids:
        req_obj, req_err = GuardianService.request_new_guardian(
            db=db,
            school_id=school_id,
            parent_user_id=current_user.id,
            student_id=sid,
            first_name=clean_first_name,
            last_name=clean_last_name,
            email=clean_email,
            password=clean_password,
            username=clean_username,
            phone_number=clean_phone,
            relationship_type=clean_rel or "OTHER",
            photo_url=effective_photo_url,
            can_pickup=effective_pickup,
            can_dropoff=effective_dropoff,
            notes=clean_notes
        )
        if req_err:
            if is_json:
                raise HTTPException(status_code=400, detail=req_err)
            return RedirectResponse(url=f"/parent/guardians?error={quote_plus(req_err)}", status_code=303)

        if existing_profile:
            req_obj.created_parent_profile_id = existing_profile.id
            db.commit()

        if is_direct and existing_profile:
            GuardianService.link_child_to_guardian(
                db=db,
                school_id=school_id,
                parent_id=existing_profile.id,
                student_id=sid,
                relationship_type=rel_enum,
                can_pickup=effective_pickup,
                can_dropoff=effective_dropoff,
                restrictions_note=clean_notes,
                actor_user_id=current_user.id
            )

        created_requests.append(req_obj)

    if len(created_requests) == 1:
        st_name = created_requests[0].student.full_name if created_requests[0].student else "child"
        if existing_profile:
            success_msg = f"Request to add existing guardian {clean_first_name} {clean_last_name} for {st_name} submitted successfully. Awaiting school admin approval."
        else:
            success_msg = f"Guardian request for {clean_first_name} {clean_last_name} submitted successfully. Awaiting school admin approval."
    else:
        count_str = f"{len(created_requests)} children"
        if existing_profile:
            success_msg = f"Request to add existing guardian {clean_first_name} {clean_last_name} for {count_str} submitted successfully. Awaiting school admin approval."
        else:
            success_msg = f"Guardian request for {clean_first_name} {clean_last_name} submitted successfully for {count_str}. Awaiting school admin approval."

    if is_json:
        return {
            "success": True,
            "message": success_msg,
            "request_id": created_requests[0].id if created_requests else None,
            "request_ids": [r.id for r in created_requests],
            "status": created_requests[0].status if created_requests else "PENDING"
        }
    return RedirectResponse(url=f"/parent/guardians?message={quote_plus(success_msg)}", status_code=303)


@router.post("/guardians/add-existing")
@router.post("/guardians/link-existing")
async def add_existing_guardian_to_child(
    request: Request,
    guardian_id: Optional[str] = Form(None),
    parent_profile_id: Optional[str] = Form(None),
    existing_guardian_id: Optional[str] = Form(None),
    student_id: Optional[str] = Form(None),
    student_ids: Optional[List[str]] = Form(None),
    relationship_type: Optional[str] = Form("OTHER"),
    can_pickup: Optional[str] = Form(None),
    can_dropoff: Optional[str] = Form(None),
    notes: Optional[str] = Form(None),
    direct_link: Optional[str] = Form(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.PARENT))
):
    """Add or link an existing guardian to one or more children of this parent."""
    return await submit_guardian_request(
        request=request,
        student_id=student_id,
        student_ids=student_ids,
        existing_guardian_id=existing_guardian_id or guardian_id or parent_profile_id,
        first_name=None,
        last_name=None,
        email=None,
        password=None,
        username=None,
        phone_number=None,
        relationship_type=relationship_type,
        can_pickup=can_pickup,
        can_dropoff=can_dropoff,
        notes=notes,
        photo=None,
        photo_url=None,
        direct_link=direct_link,
        db=db,
        current_user=current_user
    )
