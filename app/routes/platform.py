"""Platform Super Administrator route controllers."""

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, JSONResponse
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies import require_role
from app.models.user import User, UserRole
from app.models.school import School

router = APIRouter(prefix="/platform", tags=["Platform Super Administrator"])


@router.get("/dashboard")
async def platform_dashboard(
    request: Request,
    current_user: User = Depends(require_role(UserRole.SUPER_ADMIN))
):
    """Platform Super Administrator dashboard."""
    is_json = request.headers.get("accept", "").startswith("application/json")
    if is_json:
        return JSONResponse({
            "message": f"Welcome {current_user.full_name} to Platform Control",
            "role": current_user.role
        })
    return HTMLResponse(
        f"<html><body><h1>Platform SuperAdmin Dashboard</h1><p>Welcome, {current_user.full_name}!</p></body></html>"
    )


@router.get("/schools")
async def list_all_schools(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.SUPER_ADMIN))
):
    """List all schools across the platform (Super Admin only)."""
    schools = db.query(School).all()
    return [
        {
            "id": s.id,
            "name": s.name,
            "code": s.code,
            "is_active": s.is_active,
            "timezone": s.timezone
        }
        for s in schools
    ]
