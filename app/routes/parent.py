"""Parent portal routes for child status monitoring, selection, and history."""

from typing import Optional
from fastapi import APIRouter, Depends, Form, HTTPException, Request, Response, status
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies import require_role
from app.models.user import User, UserRole, ParentProfile
from app.services.parent_service import ParentService

router = APIRouter(prefix="/parent", tags=["Parent Portal"])
templates = Jinja2Templates(directory="app/templates")


@router.get("/dashboard")
async def parent_dashboard(
    request: Request,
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
            "recent_feed": recent_feed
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
