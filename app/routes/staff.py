"""Staff portal route controllers."""

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, JSONResponse

from app.dependencies import require_role
from app.models.user import User, UserRole

router = APIRouter(prefix="/staff", tags=["Staff Portal"])


@router.get("/dashboard")
async def staff_dashboard(
    request: Request,
    current_user: User = Depends(require_role(UserRole.STAFF, UserRole.SCHOOL_ADMIN))
):
    """Staff dashboard displaying scanner shortcuts and on-campus attendance."""
    is_json = request.headers.get("accept", "").startswith("application/json")
    if is_json:
        return JSONResponse({
            "message": f"Welcome {current_user.full_name} to the Staff Operations Portal",
            "role": current_user.role,
            "school_id": current_user.school_id
        })
    return HTMLResponse(
        f"<html><body><h1>Staff Dashboard</h1><p>Welcome, {current_user.full_name}!</p></body></html>"
    )
