"""Scanner API routes for staff QR code validation and verification."""

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies import require_role
from app.models.user import User, UserRole
from app.schemas.qr import QRPassValidateRequest, QRPassValidationResult
from app.services.qr_service import QRService

router = APIRouter(prefix="/api/scanner", tags=["Scanner API"])


@router.post("/validate", response_model=QRPassValidationResult)
async def validate_scanned_qr(
    req: QRPassValidateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.STAFF, UserRole.SCHOOL_ADMIN))
):
    """
    Validate a parent-phone displayed QR code.
    Re-checks school tenant isolation, expiration, purpose matching, and current guardian pickup authorization.
    """
    return QRService.validate_qr_pass(
        db=db,
        scanned_payload=req.payload,
        expected_purpose=req.expected_purpose,
        scanner_school_id=current_user.school_id,
        scanner_staff_user_id=current_user.id
    )
