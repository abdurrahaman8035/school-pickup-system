"""Staff portal route controllers for gate arrival scanning, student release verification, and manual entries."""

from datetime import date
from typing import Optional, List
from urllib.parse import quote_plus
from fastapi import APIRouter, Depends, Form, HTTPException, Request, Response, status
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies import require_role
from app.models.user import User, UserRole
from app.models.student import Student
from app.models.attendance import ArrivalRecord, ArrivalStatus, PickupRecord, PickupVerificationOutcome
from app.schemas.attendance import (
    ArrivalCreateRequest,
    ArrivalResponse,
    PickupConfirmRequest,
    PickupEmergencyOverrideRequest,
    PickupResponse
)
from app.services.arrival_service import ArrivalService
from app.services.pickup_service import PickupService

router = APIRouter(prefix="/staff", tags=["Staff Portal"])
templates = Jinja2Templates(directory="app/templates")


def get_staff_restriction_message(current_user: User) -> str:
    """Return role-tailored restriction message when a school is inactive, suspended, or expired."""
    role_val = current_user.role.value if hasattr(current_user.role, "value") else str(current_user.role)
    if role_val == "SCHOOL_ADMIN":
        return "Your subscription plan has expired and you need to subscribe again."
    return "Your school account or subscription is currently inactive or suspended. Please contact your school administrator for assistance."


# ==========================================
# 1. Staff Operations Dashboard
# ==========================================

@router.get("/dashboard")
async def staff_dashboard(
    request: Request,
    error: Optional[str] = None,
    message: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.STAFF, UserRole.SCHOOL_ADMIN))
):
    """
    Staff Operations Hub:
    Displays real-time gate attendance counts, quick-access scanner launchers,
    and the daily transaction feed.
    """
    school_id = current_user.school_id
    metrics = ArrivalService.get_attendance_metrics(db, school_id)
    recent_arrivals = ArrivalService.get_today_arrivals(db, school_id, limit=5)
    recent_pickups = PickupService.get_today_pickups(db, school_id, limit=5)
    is_operational = current_user.school.is_operational if current_user.school else True

    is_json = request.headers.get("accept", "").startswith("application/json")
    if is_json:
        return {
            "school_id": school_id,
            "metrics": metrics,
            "recent_arrivals_count": len(recent_arrivals),
            "recent_pickups_count": len(recent_pickups),
            "is_operational": is_operational
        }

    return templates.TemplateResponse(
        request=request,
        name="staff/dashboard.html",
        context={
            "current_user": current_user,
            "school": current_user.school,
            "is_operational": is_operational,
            "metrics": metrics,
            "recent_arrivals": recent_arrivals,
            "recent_pickups": recent_pickups,
            "today_date": date.today(),
            "error": error,
            "message": message
        }
    )


# ==========================================
# 2. Camera-Based QR Scanners
# ==========================================

@router.get("/scanner/dropoff")
async def scanner_dropoff_page(
    request: Request,
    current_user: User = Depends(require_role(UserRole.STAFF, UserRole.SCHOOL_ADMIN))
):
    """Camera scanner interface configured for student drop-off arrival check-ins."""
    if current_user.school and not current_user.school.is_operational:
        msg = get_staff_restriction_message(current_user)
        is_json = request.headers.get("accept", "").startswith("application/json")
        if is_json:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=msg)
        return RedirectResponse(
            url=f"/staff/dashboard?error={quote_plus(msg)}",
            status_code=status.HTTP_303_SEE_OTHER
        )

    return templates.TemplateResponse(
        request=request,
        name="staff/scanner.html",
        context={
            "current_user": current_user,
            "mode": "dropoff",
            "mode_title": "Gate Arrival Scanner (Drop-Off)",
            "expected_purpose": "DROP_OFF",
            "accent_color": "success",
            "badge_icon": "bi-box-arrow-in-right"
        }
    )


@router.get("/scanner/pickup")
async def scanner_pickup_page(
    request: Request,
    current_user: User = Depends(require_role(UserRole.STAFF, UserRole.SCHOOL_ADMIN))
):
    """Camera scanner interface configured for student departure verification and release."""
    if current_user.school and not current_user.school.is_operational:
        msg = get_staff_restriction_message(current_user)
        is_json = request.headers.get("accept", "").startswith("application/json")
        if is_json:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=msg)
        return RedirectResponse(
            url=f"/staff/dashboard?error={quote_plus(msg)}",
            status_code=status.HTTP_303_SEE_OTHER
        )

    return templates.TemplateResponse(
        request=request,
        name="staff/scanner.html",
        context={
            "current_user": current_user,
            "mode": "pickup",
            "mode_title": "Student Release Scanner (Pick-Up)",
            "expected_purpose": "PICKUP",
            "accent_color": "primary",
            "badge_icon": "bi-shield-check"
        }
    )


# ==========================================
# 3. Arrival Recording Endpoints
# ==========================================

@router.post("/arrivals/confirm", response_model=ArrivalResponse)
async def confirm_arrival_endpoint(
    req: ArrivalCreateRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.STAFF, UserRole.SCHOOL_ADMIN))
):
    """
    Confirm student arrival at the school gate.
    Consumes active QR pass if provided and prevents duplicate daily arrivals.
    """
    client_ip = request.client.host if request.client else "127.0.0.1"
    if current_user.school and not current_user.school.is_operational:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=get_staff_restriction_message(current_user)
        )
    target_student_id = req.student_id if req.student_id is not None else req.admission_number
    if not target_student_id:
        raise HTTPException(status_code=400, detail="Student identifier or admission number is required.")

    arrival = ArrivalService.record_arrival(
        db=db,
        school_id=current_user.school_id,
        student_id=target_student_id,
        staff_user_id=current_user.id,
        qr_pass_id=req.qr_pass_id,
        notes=req.notes,
        client_ip=client_ip
    )

    return ArrivalResponse(
        id=arrival.id,
        school_id=arrival.school_id,
        student_id=arrival.student_id,
        student_name=arrival.student.full_name,
        admission_number=arrival.student.admission_number,
        arrival_date=arrival.arrival_date,
        arrival_time=arrival.arrival_time,
        staff_name=current_user.full_name,
        status=arrival.status.value if hasattr(arrival.status, "value") else str(arrival.status),
        notes=arrival.notes
    )


@router.get("/arrivals")
async def list_today_arrivals(
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.STAFF, UserRole.SCHOOL_ADMIN))
):
    """View all arrivals recorded today for this school."""
    arrivals = ArrivalService.get_today_arrivals(db, current_user.school_id, limit=100)

    is_json = request.headers.get("accept", "").startswith("application/json")
    if is_json:
        return [
            {
                "id": a.id,
                "student_id": a.student_id,
                "student_name": a.student.full_name,
                "admission_number": a.student.admission_number,
                "class_name": a.student.class_group.name if a.student.class_group else "General",
                "arrival_time": a.arrival_time.isoformat(),
                "staff_name": a.staff.full_name if a.staff else "Unknown",
                "status": a.status.value if hasattr(a.status, "value") else str(a.status)
            }
            for a in arrivals
        ]

    return templates.TemplateResponse(
        request=request,
        name="staff/arrivals_list.html",
        context={
            "current_user": current_user,
            "arrivals": arrivals,
            "today_date": date.today()
        }
    )


# ==========================================
# 4. Pickup & Release Endpoints
# ==========================================

@router.post("/pickups/confirm", response_model=PickupResponse)
async def confirm_pickup_endpoint(
    req: PickupConfirmRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.STAFF, UserRole.SCHOOL_ADMIN))
):
    """
    Execute verified child release.
    Validates physical guardian authorization, completes arrival session, and consumes pass.
    """
    client_ip = request.client.host if request.client else "127.0.0.1"
    if current_user.school and not current_user.school.is_operational:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=get_staff_restriction_message(current_user)
        )
    target_student_id = req.student_id if req.student_id is not None else req.admission_number
    if not target_student_id:
        raise HTTPException(status_code=400, detail="Student identifier or admission number is required.")

    pickup = PickupService.confirm_qr_pickup(
        db=db,
        school_id=current_user.school_id,
        student_id=target_student_id,
        parent_profile_id=req.parent_profile_id,
        staff_user_id=current_user.id,
        qr_pass_id=req.qr_pass_id,
        notes=req.notes,
        client_ip=client_ip
    )

    collector_name = pickup.collector.user.full_name if pickup.collector and pickup.collector.user else "Authorized Guardian"

    return PickupResponse(
        id=pickup.id,
        school_id=pickup.school_id,
        student_id=pickup.student_id,
        student_name=pickup.student.full_name,
        admission_number=pickup.student.admission_number,
        pickup_time=pickup.pickup_time,
        staff_name=current_user.full_name,
        collector_name=collector_name,
        verification_outcome=pickup.verification_outcome.value if hasattr(pickup.verification_outcome, "value") else str(pickup.verification_outcome),
        notes=pickup.notes
    )


@router.post("/pickups/emergency-override", response_model=PickupResponse)
async def emergency_override_pickup_endpoint(
    req: PickupEmergencyOverrideRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.STAFF, UserRole.SCHOOL_ADMIN))
):
    """
    Execute emergency override pickup with mandatory school admin authorization.
    """
    client_ip = request.client.host if request.client else "127.0.0.1"
    if current_user.school and not current_user.school.is_operational:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=get_staff_restriction_message(current_user)
        )
    target_student_id = req.student_id if req.student_id is not None else req.admission_number
    if not target_student_id:
        raise HTTPException(status_code=400, detail="Student identifier or admission number is required.")

    pickup = PickupService.emergency_override_pickup(
        db=db,
        school_id=current_user.school_id,
        student_id=target_student_id,
        staff_user_id=current_user.id,
        approver_admin_user_id=req.approver_admin_user_id,
        collector_name=req.collector_name,
        collector_phone=req.collector_phone,
        reason=req.reason,
        client_ip=client_ip
    )

    return PickupResponse(
        id=pickup.id,
        school_id=pickup.school_id,
        student_id=pickup.student_id,
        student_name=pickup.student.full_name,
        admission_number=pickup.student.admission_number,
        pickup_time=pickup.pickup_time,
        staff_name=current_user.full_name,
        collector_name=req.collector_name,
        verification_outcome=pickup.verification_outcome.value if hasattr(pickup.verification_outcome, "value") else str(pickup.verification_outcome),
        notes=pickup.notes
    )


@router.get("/pickups")
async def list_today_pickups(
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.STAFF, UserRole.SCHOOL_ADMIN))
):
    """View all pickups completed today in this school."""
    pickups = PickupService.get_today_pickups(db, current_user.school_id, limit=100)

    is_json = request.headers.get("accept", "").startswith("application/json")
    if is_json:
        return [
            {
                "id": p.id,
                "student_id": p.student_id,
                "student_name": p.student.full_name,
                "admission_number": p.student.admission_number,
                "collector_name": p.collector.user.full_name if p.collector and p.collector.user else "Emergency / Non-Guardian",
                "pickup_time": p.pickup_time.isoformat(),
                "outcome": p.verification_outcome.value if hasattr(p.verification_outcome, "value") else str(p.verification_outcome),
                "staff_name": p.staff.full_name if p.staff else "Unknown"
            }
            for p in pickups
        ]

    return templates.TemplateResponse(
        request=request,
        name="staff/pickups_list.html",
        context={
            "current_user": current_user,
            "pickups": pickups,
            "today_date": date.today()
        }
    )


# ==========================================
# 5. Manual Lookup, Check-In & Release
# ==========================================

@router.get("/manual-entry")
async def manual_entry_page(
    request: Request,
    db: Session = Depends(get_db),
    success: Optional[str] = None,
    error: Optional[str] = None,
    current_user: User = Depends(require_role(UserRole.STAFF, UserRole.SCHOOL_ADMIN))
):
    """Manual student lookup and check-in/release interface for phone-less or exception situations."""
    if current_user.school and not current_user.school.is_operational:
        msg = get_staff_restriction_message(current_user)
        is_json = request.headers.get("accept", "").startswith("application/json")
        if is_json:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=msg)
        return RedirectResponse(
            url=f"/staff/dashboard?error={quote_plus(msg)}",
            status_code=status.HTTP_303_SEE_OTHER
        )

    students = (
        db.query(Student)
        .filter(Student.school_id == current_user.school_id, Student.is_active == True)
        .order_by(Student.last_name, Student.first_name)
        .all()
    )

    # Query today's arrival records
    today_arrivals = {
        a.student_id: a
        for a in db.query(ArrivalRecord).filter(
            ArrivalRecord.school_id == current_user.school_id,
            ArrivalRecord.arrival_date == date.today()
        ).all()
    }

    # Query school administrators for emergency approval dropdown
    admins = (
        db.query(User)
        .filter(
            User.school_id == current_user.school_id,
            User.role == UserRole.SCHOOL_ADMIN,
            User.is_active == True
        )
        .all()
    )

    # Enrich students with real-time arrival/pickup status & authorized guardians
    student_items = []
    for s in students:
        arr = today_arrivals.get(s.id)
        status_code = "NOT_ARRIVED"
        arrival_time_str = None
        if arr:
            status_code = arr.status.value if hasattr(arr.status, "value") else str(arr.status)
            arrival_time_str = arr.arrival_time.strftime("%H:%M") if arr.arrival_time else None

        guardians = []
        for g in s.guardian_links:
            if g.is_active and g.can_pickup and g.parent and g.parent.user:
                rel = g.relationship_type.value if hasattr(g.relationship_type, "value") else str(g.relationship_type)
                guardians.append({
                    "parent_profile_id": g.parent_id,
                    "name": g.parent.user.full_name,
                    "relationship": rel.replace("_", " ").title(),
                    "phone": g.parent.user.phone_number or ""
                })

        student_items.append({
            "id": s.id,
            "full_name": s.full_name,
            "first_name": s.first_name,
            "last_name": s.last_name,
            "admission_number": s.admission_number,
            "class_name": s.class_group.name if s.class_group else "General",
            "gender": s.gender,
            "status": status_code,
            "arrival_time": arrival_time_str,
            "guardians": guardians
        })

    return templates.TemplateResponse(
        request=request,
        name="staff/manual_entry.html",
        context={
            "current_user": current_user,
            "students": students,
            "student_items": student_items,
            "admins": admins,
            "today_date": date.today(),
            "success": success,
            "error": error
        }
    )


@router.post("/arrivals/manual", response_model=ArrivalResponse)
async def manual_arrival_alias(
    req: ArrivalCreateRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.STAFF, UserRole.SCHOOL_ADMIN))
):
    """Direct alias for manual arrival check-in."""
    return await confirm_arrival_endpoint(req=req, request=request, db=db, current_user=current_user)


@router.post("/pickups/manual", response_model=PickupResponse)
async def manual_pickup_alias(
    req: PickupConfirmRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.STAFF, UserRole.SCHOOL_ADMIN))
):
    """Direct alias for manual verified pickup release."""
    return await confirm_pickup_endpoint(req=req, request=request, db=db, current_user=current_user)
