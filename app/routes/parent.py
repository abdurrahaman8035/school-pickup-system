"""Parent portal route controllers."""

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.templating import Jinja2Templates

from app.dependencies import require_role
from app.models.user import User, UserRole

router = APIRouter(prefix="/parent", tags=["Parent Portal"])
templates = Jinja2Templates(directory="app/templates")


@router.get("/dashboard")
async def parent_dashboard(
    request: Request,
    current_user: User = Depends(require_role(UserRole.PARENT))
):
    """Parent dashboard displaying authorized children and pass status."""
    is_json = request.headers.get("accept", "").startswith("application/json")
    if is_json:
        return JSONResponse({
            "message": f"Welcome {current_user.full_name} to the Parent Portal",
            "role": current_user.role,
            "school_id": current_user.school_id
        })
    return HTMLResponse(
        f"<html><body><h1>Parent Dashboard</h1><p>Welcome, {current_user.full_name}!</p></body></html>"
    )
