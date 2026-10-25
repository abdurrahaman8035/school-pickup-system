"""School administration route controllers."""

from typing import List
from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, JSONResponse
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies import require_role, verify_school_access
from app.models.user import User, UserRole
from app.models.student import Student

router = APIRouter(prefix="/admin", tags=["School Administration"])


@router.get("/dashboard")
async def admin_dashboard(
    request: Request,
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN))
):
    """School Administrator dashboard."""
    is_json = request.headers.get("accept", "").startswith("application/json")
    if is_json:
        return JSONResponse({
            "message": f"Welcome {current_user.full_name} to the School Admin Portal",
            "role": current_user.role,
            "school_id": current_user.school_id
        })
    return HTMLResponse(
        f"<html><body><h1>Admin Dashboard</h1><p>Welcome, {current_user.full_name}!</p></body></html>"
    )


@router.get("/schools/{school_id}/students")
async def get_school_students(
    school_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN, UserRole.STAFF))
):
    """
    Protected tenant student retrieval endpoint.
    Strictly verifies that current_user belongs to requested school_id.
    """
    verify_school_access(school_id, current_user)
    students = db.query(Student).filter(Student.school_id == school_id).all()
    return [
        {
            "id": s.id,
            "admission_number": s.admission_number,
            "name": s.full_name,
            "school_id": s.school_id
        }
        for s in students
    ]
