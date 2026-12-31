"""Staff portal route controllers for gate arrival scanning, student release verification, and manual entries."""

import asyncio
from datetime import date, datetime, timezone
import json
from typing import Any, Dict, Optional, List, Tuple
from urllib.parse import quote_plus
from fastapi import APIRouter, Depends, Form, HTTPException, Request, Response, status
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.database import SessionLocal, get_db
from app.dependencies import require_role
from app.models.user import User, UserRole
from app.models.student import Student, ClassGroup
from app.models.attendance import ArrivalRecord, ArrivalStatus, PickupRecord, PickupVerificationOutcome
from app.models.gate_alert import GateAlert
from app.schemas.attendance import (
    ArrivalCreateRequest,
    ArrivalResponse,
    PickupConfirmRequest,
    PickupEmergencyOverrideRequest,
    PickupResponse
)
from app.services.alert_stream import alert_stream_broker
from app.services.arrival_service import ArrivalService
from app.services.pickup_service import PickupService
from app.services.guardian_service import GuardianService
from app.services.staff_service import StaffService
from app.templating import templates
from app.timezone import format_lagos, to_lagos, today_lagos

router = APIRouter(prefix="/staff", tags=["Staff Portal"])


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
def staff_dashboard(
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
    
    staff_prof = current_user.staff_profile
    assigned_class_ids = staff_prof.assigned_class_ids if staff_prof else []
    staff_assigned_class = staff_prof.assigned_class if (staff_prof and staff_prof.assigned_class) else None
    staff_assigned_classes = staff_prof.assigned_classes_list if staff_prof else []

    if len(assigned_class_ids) == 1:
        active_alerts = GuardianService.list_gate_alerts(
            db, school_id, class_group_id=assigned_class_ids[0], status_filter="PENDING"
        )
    elif len(assigned_class_ids) > 1:
        active_alerts = GuardianService.list_gate_alerts(
            db, school_id, class_group_ids=assigned_class_ids, status_filter="PENDING"
        )
    else:
        active_alerts = GuardianService.list_gate_alerts(
            db, school_id, status_filter="PENDING"
        )
    is_operational = current_user.school.is_operational if current_user.school else True

    is_json = request.headers.get("accept", "").startswith("application/json")
    if is_json:
        return {
            "school_id": school_id,
            "metrics": metrics,
            "recent_arrivals_count": len(recent_arrivals),
            "recent_pickups_count": len(recent_pickups),
            "pending_alerts_count": len(active_alerts),
            "assigned_class_id": staff_prof.assigned_class_id if staff_prof else None,
            "assigned_class_ids": assigned_class_ids,
            "assigned_class_name": staff_assigned_class.name if staff_assigned_class else None,
            "assigned_class_names": staff_prof.assigned_classes_names if staff_prof else [],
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
            "active_alerts": active_alerts,
            "pending_alerts_count": len(active_alerts),
            "staff_assigned_class": staff_assigned_class,
            "staff_assigned_classes": staff_assigned_classes,
            "today_date": today_lagos(),
            "error": error,
            "message": message
        }
    )


# ==========================================
# 2. Camera-Based QR Scanners
# ==========================================

@router.get("/scanner/dropoff")
def scanner_dropoff_page(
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
def scanner_pickup_page(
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
def confirm_arrival_endpoint(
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
def list_today_arrivals(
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
            "today_date": today_lagos()
        }
    )


# ==========================================
# 4. Pickup & Release Endpoints
# ==========================================

@router.post("/pickups/confirm", response_model=PickupResponse)
def confirm_pickup_endpoint(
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
def emergency_override_pickup_endpoint(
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
def list_today_pickups(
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
            "today_date": today_lagos()
        }
    )


# ==========================================
# 5. Manual Lookup, Check-In & Release
# ==========================================

@router.get("/manual-entry")
def manual_entry_page(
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
            ArrivalRecord.arrival_date == today_lagos()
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
            arrival_time_str = format_lagos(arr.arrival_time, "%H:%M", None)

        guardians = []
        for g in s.guardian_links:
            if g.is_active and g.can_pickup and g.parent and g.parent.user:
                rel = g.relationship_type.value if hasattr(g.relationship_type, "value") else str(g.relationship_type)
                guardians.append({
                    "parent_profile_id": g.parent_id,
                    "name": g.parent.user.full_name,
                    "relationship": rel.replace("_", " ").title(),
                    "phone": g.parent.user.phone_number or "",
                    "photo_url": g.parent.photo_url or ""
                })

        student_items.append({
            "id": s.id,
            "full_name": s.full_name,
            "first_name": s.first_name,
            "last_name": s.last_name,
            "photo_url": s.photo_url,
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
            "today_date": today_lagos(),
            "success": success,
            "error": error
        }
    )


@router.post("/arrivals/manual", response_model=ArrivalResponse)
def manual_arrival_alias(
    req: ArrivalCreateRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.STAFF, UserRole.SCHOOL_ADMIN))
):
    """Direct alias for manual arrival check-in."""
    return confirm_arrival_endpoint(req=req, request=request, db=db, current_user=current_user)


@router.post("/pickups/manual", response_model=PickupResponse)
def manual_pickup_alias(
    req: PickupConfirmRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.STAFF, UserRole.SCHOOL_ADMIN))
):
    """Direct alias for manual verified pickup release."""
    return confirm_pickup_endpoint(req=req, request=request, db=db, current_user=current_user)


# ==========================================
# 6. Classroom Dispatch & Gate Arrival Alerts
# ==========================================

@router.get("/classroom-alerts")
def classroom_alerts_page(
    request: Request,
    class_id: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.STAFF, UserRole.SCHOOL_ADMIN))
):
    """
    Classroom Dispatch Terminal:
    Alerts class teachers immediately when a parent/guardian arrives and scans at the gate,
    so the child can be sent to the gate without wasting parents' time.
    """
    school_id = current_user.school_id
    staff_prof = current_user.staff_profile
    assigned_class_ids = staff_prof.assigned_class_ids if staff_prof else []
    staff_assigned_class = staff_prof.assigned_class if (staff_prof and staff_prof.assigned_class) else None
    staff_assigned_classes = staff_prof.assigned_classes_list if staff_prof else []

    parsed_class_id, filter_class_ids = _resolve_alert_class_filter(assigned_class_ids, class_id)

    if parsed_class_id is not None:
        alerts = GuardianService.list_gate_alerts(db, school_id, class_group_id=parsed_class_id)
    elif filter_class_ids is not None:
        alerts = GuardianService.list_gate_alerts(db, school_id, class_group_ids=filter_class_ids)
    else:
        alerts = GuardianService.list_gate_alerts(db, school_id)
    classes = db.query(ClassGroup).filter(ClassGroup.school_id == school_id).all()

    is_json = request.headers.get("accept", "").startswith("application/json")
    if is_json:
        now_utc = datetime.now(timezone.utc)
        return [_serialize_gate_alert(a, now_utc) for a in alerts]

    return templates.TemplateResponse(
        request=request,
        name="staff/classroom_alerts.html",
        context={
            "current_user": current_user,
            "school": current_user.school,
            "alerts": alerts,
            "classes": classes,
            "selected_class_id": parsed_class_id,
            "staff_assigned_class": staff_assigned_class,
            "staff_assigned_classes": staff_assigned_classes,
            "filter_class_ids": filter_class_ids,
            "today_date": today_lagos()
        }
    )


def _alert_class_info(alert: GateAlert) -> Tuple[Optional[int], str]:
    """Return the student's live profile class ID and display name, falling back to the alert snapshot."""
    if alert.student is not None:
        return (
            alert.student.class_group_id,
            alert.student.class_group.name if alert.student.class_group else "Unassigned",
        )
    return (
        alert.class_group_id,
        alert.class_group.name if alert.class_group else "General",
    )


def _serialize_gate_alert(alert: GateAlert, now_utc: datetime) -> Dict[str, Any]:
    """Serialize a GateAlert record with Lagos timestamps for arrival, dispatch, and release."""
    live_class_id, live_class_name = _alert_class_info(alert)
    seconds_ago = (
        int((now_utc - (alert.created_at if alert.created_at.tzinfo else alert.created_at.replace(tzinfo=timezone.utc))).total_seconds())
        if alert.created_at
        else 0
    )
    return {
        "id": alert.id,
        "student_id": alert.student_id,
        "student_name": alert.student.full_name if alert.student else "Unknown",
        "student_photo_url": alert.student.photo_url if alert.student else None,
        "admission_number": alert.student.admission_number if alert.student else "",
        "class_name": live_class_name,
        "class_group_id": live_class_id,
        "collector_name": alert.collector_name,
        "collector_relationship": alert.collector_relationship,
        "collector_photo_url": alert.collector_photo_url,
        "status": alert.status,
        "created_at": to_lagos(alert.created_at).isoformat() if alert.created_at else None,
        "created_at_str": format_lagos(alert.created_at, "%I:%M:%S %p", ""),
        "dispatched_at": to_lagos(alert.dispatched_at).isoformat() if alert.dispatched_at else None,
        "dispatched_at_str": format_lagos(alert.dispatched_at, "%I:%M:%S %p", ""),
        "released_at": to_lagos(alert.released_at).isoformat() if alert.released_at else None,
        "released_at_str": format_lagos(alert.released_at, "%I:%M:%S %p", ""),
        "seconds_ago": seconds_ago,
    }


def _resolve_alert_class_filter(
    assigned_class_ids: List[int],
    class_id: Optional[str],
) -> Tuple[Optional[int], Optional[List[int]]]:
    """Resolve optional class_id query filter while enforcing staff class assignments."""
    parsed_class_id: Optional[int] = None
    filter_class_ids: Optional[List[int]] = None

    normalized = str(class_id).strip().lower() if class_id is not None else ""
    if normalized in ("", "assigned"):
        if len(assigned_class_ids) == 1:
            parsed_class_id = assigned_class_ids[0]
        elif len(assigned_class_ids) > 1:
            filter_class_ids = assigned_class_ids
    elif normalized == "all":
        pass
    elif normalized.isdigit():
        parsed_class_id = int(normalized)

    return parsed_class_id, filter_class_ids


def _build_live_alerts_payload(
    db: Session,
    school_id: int,
    assigned_class_ids: List[int],
    class_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Build the JSON payload for live classroom alerts polling and SSE push streams."""
    parsed_class_id, filter_class_ids = _resolve_alert_class_filter(assigned_class_ids, class_id)
    if parsed_class_id is not None:
        alerts = GuardianService.list_gate_alerts(db, school_id, class_group_id=parsed_class_id, limit=30)
    elif filter_class_ids is not None:
        alerts = GuardianService.list_gate_alerts(db, school_id, class_group_ids=filter_class_ids, limit=30)
    else:
        alerts = GuardianService.list_gate_alerts(db, school_id, limit=30)
    now_utc = datetime.now(timezone.utc)
    serialized_alerts = [_serialize_gate_alert(a, now_utc) for a in alerts]

    return {
        "pending_count": sum(1 for a in alerts if a.status == "PENDING"),
        "alerts": serialized_alerts,
    }


def _load_stream_alerts_payload(
    school_id: int,
    assigned_class_ids: List[int],
    class_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Fetch live alerts using a short-lived DB session so SSE connections hold no idle connections."""
    db = SessionLocal()
    try:
        return _build_live_alerts_payload(db, school_id, assigned_class_ids, class_id)
    finally:
        db.close()


@router.get("/api/live-alerts")
def get_live_alerts_api(
    class_id: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.STAFF, UserRole.SCHOOL_ADMIN))
):
    """Real-time polling endpoint for classroom alert chime and reactive dispatch updates."""
    staff_prof = current_user.staff_profile
    assigned_class_ids = list(staff_prof.assigned_class_ids) if staff_prof else []
    return _build_live_alerts_payload(db, current_user.school_id, assigned_class_ids, class_id)


@router.get("/api/live-alerts/stream")
async def stream_live_alerts_api(
    request: Request,
    class_id: Optional[str] = None,
    max_events: Optional[int] = None,
    current_user: User = Depends(require_role(UserRole.STAFF, UserRole.SCHOOL_ADMIN)),
):
    """Server-Sent Events (SSE) stream pushing classroom arrival alerts instantly upon gate scan."""
    school_id = current_user.school_id
    staff_prof = current_user.staff_profile
    assigned_class_ids = list(staff_prof.assigned_class_ids) if staff_prof else []

    async def event_generator():
        subscriber = alert_stream_broker.subscribe(school_id)
        _, queue = subscriber
        emitted = 0
        try:
            initial_payload = await run_in_threadpool(
                _load_stream_alerts_payload, school_id, assigned_class_ids, class_id
            )
            yield f"event: alerts\ndata: {json.dumps(initial_payload)}\n\n"
            emitted += 1
            if max_events is not None and emitted >= max_events:
                return

            while not await request.is_disconnected():
                try:
                    await asyncio.wait_for(queue.get(), timeout=25.0)
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
                    continue

                # Coalesce any rapid back-to-back updates into one query/push
                while not queue.empty():
                    try:
                        queue.get_nowait()
                    except asyncio.QueueEmpty:
                        break

                payload = await run_in_threadpool(
                    _load_stream_alerts_payload, school_id, assigned_class_ids, class_id
                )
                yield f"event: alerts\ndata: {json.dumps(payload)}\n\n"
                emitted += 1
                if max_events is not None and emitted >= max_events:
                    return
        except asyncio.CancelledError:
            pass
        finally:
            alert_stream_broker.unsubscribe(school_id, subscriber)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/api/alerts/{alert_id}/dispatch")
def dispatch_student_alert(
    alert_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.STAFF, UserRole.SCHOOL_ADMIN))
):
    """Class teacher confirms child has been sent from the classroom to the gate."""
    school_id = current_user.school_id
    alert, err = GuardianService.mark_alert_dispatched(db, school_id, alert_id, current_user.id)
    if err:
        raise HTTPException(status_code=400, detail=err)
    return {
        "success": True,
        "message": f"{alert.student.full_name} marked as dispatched to the gate.",
        "alert_id": alert.id,
        "status": alert.status
    }


# ==========================================
# 7. Class Teacher Operations Dashboard
# ==========================================

@router.get("/teacher-dashboard")
def class_teacher_dashboard(
    request: Request,
    class_id: Optional[str] = None,
    date_val: Optional[str] = None,
    search: Optional[str] = None,
    message: Optional[str] = None,
    error: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.STAFF, UserRole.SCHOOL_ADMIN))
):
    """
    Class Teacher Hub:
    Displays the teacher's classroom overview, full list of enrolled pupils,
    daily attendance records, emergency contacts, authorized guardians,
    and real-time gate arrival alerts for child pickup dispatch.
    """
    school_id = current_user.school_id
    staff_prof = current_user.staff_profile
    assigned_class_ids = staff_prof.assigned_class_ids if staff_prof else []
    staff_assigned_class = staff_prof.assigned_class if (staff_prof and staff_prof.assigned_class) else None
    staff_assigned_classes = staff_prof.assigned_classes_list if staff_prof else []

    # Resolve target class group
    parsed_class_id: Optional[int] = None
    if class_id is not None and str(class_id).strip().isdigit():
        parsed_class_id = int(str(class_id).strip())
    elif class_id is None:
        parsed_class_id = assigned_class_ids[0] if assigned_class_ids else None

    # Parse target date
    target_date = today_lagos()
    raw_date_str = (date_val or request.query_params.get("date", "")).strip()
    if raw_date_str:
        try:
            target_date = datetime.strptime(raw_date_str, "%Y-%m-%d").date()
        except (ValueError, TypeError):
            target_date = today_lagos()

    data = StaffService.get_class_teacher_dashboard_data(
        db=db,
        school_id=school_id,
        class_group_id=parsed_class_id,
        target_date=target_date,
        search=search
    )

    is_json = request.headers.get("accept", "").startswith("application/json") or request.query_params.get("format") == "json"
    if is_json:
        return {
            "school_id": school_id,
            "class_id": data["class_group"].id if data["class_group"] else None,
            "class_name": data["class_group"].name if data["class_group"] else None,
            "selected_date": data["selected_date"].isoformat(),
            "metrics": data["metrics"],
            "pupils_count": len(data["pupils"]),
            "pupils": [
                {
                    "id": p["id"],
                    "first_name": p["first_name"],
                    "last_name": p["last_name"],
                    "full_name": p["full_name"],
                    "admission_number": p["admission_number"],
                    "gender": p["gender"],
                    "photo_url": p["photo_url"],
                    "attendance_status": p["attendance_status"],
                    "arrival_info": p["arrival_info"],
                    "pickup_info": p["pickup_info"],
                    "active_alert": p["active_alert"],
                    "guardians": p["guardians"],
                    "emergency_contact": p["emergency_contact"]
                }
                for p in data["pupils"]
            ],
            "alerts_count": len(data["alerts"]),
            "alerts": data["alerts"]
        }

    return templates.TemplateResponse(
        request=request,
        name="staff/teacher_dashboard.html",
        context={
            "current_user": current_user,
            "school": current_user.school,
            "is_operational": current_user.school.is_operational if current_user.school else True,
            "class_group": data["class_group"],
            "classes": data["classes"],
            "selected_class_id": data["class_group"].id if data["class_group"] else None,
            "staff_assigned_class": staff_assigned_class,
            "staff_assigned_classes": staff_assigned_classes,
            "selected_date": data["selected_date"],
            "today_date": today_lagos(),
            "metrics": data["metrics"],
            "pupils": data["pupils"],
            "alerts": data["alerts"],
            "pending_alerts": data["pending_alerts"],
            "dispatched_alerts": data["dispatched_alerts"],
            "assigned_teachers": data["assigned_teachers"],
            "search_term": search or "",
            "message": message,
            "error": error
        }
    )


@router.get("/class-dashboard")
def class_dashboard_alias(
    request: Request,
    class_id: Optional[str] = None,
    date_val: Optional[str] = None,
    search: Optional[str] = None,
    current_user: User = Depends(require_role(UserRole.STAFF, UserRole.SCHOOL_ADMIN))
):
    """Direct alias for class teacher dashboard."""
    params = []
    if class_id:
        params.append(f"class_id={quote_plus(str(class_id))}")
    if date_val:
        params.append(f"date_val={quote_plus(str(date_val))}")
    if search:
        params.append(f"search={quote_plus(str(search))}")
    qs = ("?" + "&".join(params)) if params else ""
    return RedirectResponse(url=f"/staff/teacher-dashboard{qs}", status_code=303)


@router.get("/my-class")
def my_class_alias(
    current_user: User = Depends(require_role(UserRole.STAFF, UserRole.SCHOOL_ADMIN))
):
    """Direct alias for staff's assigned classroom dashboard."""
    return RedirectResponse(url="/staff/teacher-dashboard", status_code=303)


@router.get("/teacher-dashboard/export")
def export_class_attendance_endpoint(
    class_id: int,
    date_val: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.STAFF, UserRole.SCHOOL_ADMIN))
):
    """Download attendance and pupil roster for a class as CSV."""
    target_date = today_lagos()
    if date_val:
        try:
            target_date = datetime.strptime(date_val.strip(), "%Y-%m-%d").date()
        except (ValueError, TypeError):
            target_date = today_lagos()

    csv_data = StaffService.export_class_attendance_csv(
        db=db,
        school_id=current_user.school_id,
        class_group_id=class_id,
        target_date=target_date
    )
    filename = f"class_{class_id}_attendance_{target_date}.csv"
    return Response(
        content=csv_data,
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'}
    )


@router.post("/teacher-dashboard/dispatch/{alert_id}")
def dispatch_student_alert_from_teacher_dashboard(
    alert_id: int,
    request: Request,
    class_id: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.STAFF, UserRole.SCHOOL_ADMIN))
):
    """Release/dispatch student from classroom to gate with browser form fallback."""
    alert, err = GuardianService.mark_alert_dispatched(db, current_user.school_id, alert_id, current_user.id)
    target_cid = class_id or (str(alert.class_group_id) if alert and alert.class_group_id else "")
    class_param = f"class_id={target_cid}&" if target_cid else ""

    if err:
        if request.headers.get("accept", "").startswith("application/json"):
            raise HTTPException(status_code=400, detail=err)
        return RedirectResponse(
            url=f"/staff/teacher-dashboard?{class_param}error={quote_plus(err)}",
            status_code=303
        )

    msg = f"{alert.student.full_name} has been sent from classroom to the school gate."
    if request.headers.get("accept", "").startswith("application/json"):
        return {"success": True, "message": msg, "alert_id": alert.id, "status": alert.status}

    return RedirectResponse(
        url=f"/staff/teacher-dashboard?{class_param}message={quote_plus(msg)}",
        status_code=303
    )
