"""Parent portal routes for child status monitoring, selection, history, and QR pass generation."""

from datetime import datetime, timezone
from typing import Optional
from urllib.parse import quote_plus
from fastapi import APIRouter, Depends, Form, HTTPException, Request, Response, status
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_db
from app.dependencies import require_role
from app.models.user import User, UserRole, ParentProfile
from app.models.student import Student
from app.models.qr_pass import QRPassPurpose
from app.schemas.qr import QRPassGenerateRequest, QRPassResponse
from app.services.parent_service import ParentService
from app.services.qr_service import QRService, ensure_utc

settings = get_settings()
router = APIRouter(prefix="/parent", tags=["Parent Portal"])
templates = Jinja2Templates(directory="app/templates")


@router.get("/dashboard")
async def parent_dashboard(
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

    is_json = request.headers.get("accept", "").startswith("application/json")
    if is_json:
        return {
            "parent_id": parent_profile.id,
            "parent_name": current_user.full_name,
            "children": children,
            "recent_feed": recent_feed
        }

    return templates.TemplateResponse(
        request=request,
        name="parent/dashboard.html",
        context={
            "current_user": current_user,
            "parent_profile": parent_profile,
            "children": children,
            "recent_feed": recent_feed,
            "error": error,
            "message": message
        }
    )


@router.get("/children")
async def get_my_children(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.PARENT))
):
    """API endpoint returning only explicitly linked children for the authenticated parent."""
    parent_profile = ParentService.get_parent_profile(db, current_user.id)
    return ParentService.get_parent_children(db, parent_profile.id)


@router.get("/children/{student_id}")
async def get_child_detail(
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
async def generate_qr_pass_page(
    student_id: int,
    purpose: QRPassPurpose,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.PARENT))
):
    """
    Generate a purpose-specific QR pass and render the full-screen parent phone display.
    """
    client_ip = request.client.host if request.client else "127.0.0.1"
    parent_profile = ParentService.get_parent_profile(db, current_user.id)

    student = db.query(Student).filter(Student.id == student_id).first()
    if not student:
        raise HTTPException(status_code=404, detail="Student not found.")

    if student.school and not student.school.is_operational:
        msg = "Drop-off and pickup passes are currently unavailable. Please contact your school administrator for assistance."
        is_json = request.headers.get("accept", "").startswith("application/json")
        if is_json:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=msg)
        return RedirectResponse(
            url=f"/parent/dashboard?error={quote_plus(msg)}",
            status_code=status.HTTP_303_SEE_OTHER
        )

    qr_pass, raw_token, qr_data_uri = QRService.generate_qr_pass(
        db=db,
        school_id=student.school_id,
        parent_profile_id=parent_profile.id,
        student_id=student.id,
        purpose=purpose,
        client_ip=client_ip
    )

    now_utc = datetime.now(timezone.utc)
    pass_expires_at = ensure_utc(qr_pass.expires_at)
    seconds_remaining = max(0, int((pass_expires_at - now_utc).total_seconds()))

    is_json = request.headers.get("accept", "").startswith("application/json")
    if is_json:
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
        ).model_dump()

    return templates.TemplateResponse(
        request=request,
        name="parent/qr_display.html",
        context={
            "current_user": current_user,
            "student": student,
            "purpose": purpose.value if hasattr(purpose, "value") else str(purpose),
            "qr_pass": qr_pass,
            "qr_data_uri": qr_data_uri,
            "raw_token": raw_token,
            "seconds_remaining": seconds_remaining
        }
    )


@router.post("/qr/generate", response_model=QRPassResponse)
async def generate_qr_pass_api(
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
async def check_qr_pass_status(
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

    parent_profile = ParentService.get_parent_profile(db, current_user.id)
    qr_pass = db.query(QRPass).filter(
        QRPass.id == pass_id,
        QRPass.parent_id == parent_profile.id
    ).first()

    if not qr_pass:
        raise HTTPException(status_code=404, detail="QR Pass not found.")

    now_utc = datetime.now(timezone.utc)
    pass_expires_at = ensure_utc(qr_pass.expires_at)
    seconds_remaining = max(0, int((pass_expires_at - now_utc).total_seconds()))

    pass_status_str = qr_pass.status.value if hasattr(qr_pass.status, "value") else str(qr_pass.status)
    if pass_status_str == QRPassStatus.ACTIVE.value and seconds_remaining <= 0:
        pass_status_str = QRPassStatus.EXPIRED.value

    return {
        "pass_id": qr_pass.id,
        "status": pass_status_str,
        "seconds_remaining": seconds_remaining,
        "used_at": qr_pass.used_at.isoformat() if qr_pass.used_at else None
    }



# ==========================================
# History & Profile Settings Endpoints
# ==========================================

@router.get("/history")
async def get_history(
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
async def settings_page(
    request: Request,
    success: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.PARENT))
):
    """Render parent account settings form."""
    parent_profile = ParentService.get_parent_profile(db, current_user.id)
    return templates.TemplateResponse(
        request=request,
        name="parent/settings.html",
        context={
            "current_user": current_user,
            "parent_profile": parent_profile,
            "success": success
        }
    )


@router.post("/settings")
async def update_settings(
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
