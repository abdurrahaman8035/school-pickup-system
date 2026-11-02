"""Purpose-specific QR pass generation, token hashing, and server-side validation service."""

import base64
from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
import secrets
from typing import Optional, Tuple
from fastapi import HTTPException, status
import segno
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models.student import Student, StudentGuardian
from app.models.user import ParentProfile, User
from app.models.qr_pass import QRPass, QRPassPurpose, QRPassStatus
from app.models.attendance import ArrivalRecord, ArrivalStatus
from app.models.audit import AuditLog
from app.schemas.qr import QRPassValidationResult

settings = get_settings()
PAYLOAD_PREFIX = "SPQR"


def to_str(val) -> str:
    """Helper to convert enum or string to string safely."""
    if val is None:
        return ""
    return val.value if hasattr(val, "value") else str(val)


def ensure_utc(dt: Optional[datetime]) -> Optional[datetime]:
    """Ensure a datetime object is timezone-aware in UTC."""
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


class QRService:
    """Manages high-entropy QR tokens, Segno image generation, and strict server verification."""

    @staticmethod
    def generate_qr_pass(
        db: Session,
        school_id: int,
        parent_profile_id: int,
        student_id: int,
        purpose: QRPassPurpose,
        client_ip: Optional[str] = "127.0.0.1"
    ) -> Tuple[QRPass, str, str]:
        """
        Generate a purpose-specific, short-lived QR pass for a selected child.
        Returns (qr_pass, raw_token, qr_data_uri).
        """
        now_utc = datetime.now(timezone.utc)

        # 1. Verify student exists in this school
        student = db.query(Student).filter(
            Student.id == student_id,
            Student.school_id == school_id,
            Student.is_active == True
        ).first()
        if not student:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Student record not found or inactive."
            )

        # Check school operational status
        if student.school and not student.school.is_operational:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Drop-off and pickup passes are currently unavailable. Please contact your school administrator for assistance."
            )

        # 2. Verify parent profile exists and is linked to the student
        link = db.query(StudentGuardian).filter(
            StudentGuardian.school_id == school_id,
            StudentGuardian.student_id == student_id,
            StudentGuardian.parent_id == parent_profile_id,
            StudentGuardian.is_active == True
        ).first()
        if not link:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You do not have an approved guardian link for this child."
            )

        # 3. Check authorization for requested purpose
        if purpose == QRPassPurpose.DROP_OFF:
            if not link.can_dropoff:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="You are not authorized for drop-off transactions for this student."
                )
        elif purpose == QRPassPurpose.PICKUP:
            if not link.is_currently_authorized_for_pickup(now_utc):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="You are not currently authorized to pick up this student."
                )

        # 4. Single Active Pass Rule:
        # Invalidate any existing ACTIVE pass for this parent, student, and purpose
        active_passes = db.query(QRPass).filter(
            QRPass.school_id == school_id,
            QRPass.parent_id == parent_profile_id,
            QRPass.student_id == student_id,
            QRPass.purpose == purpose,
            QRPass.status == QRPassStatus.ACTIVE
        ).all()
        for p in active_passes:
            p.status = QRPassStatus.REVOKED
            p.revoked_at = now_utc
            p.revocation_reason = "Superceded by newly generated pass"

        # 5. Generate high-entropy bearer token (256-bit random)
        raw_token = secrets.token_urlsafe(32)
        token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()

        # Configurable expiration window (default 2 minutes / 120s)
        expires_at = now_utc + timedelta(seconds=settings.QR_EXPIRATION_SECONDS)

        qr_pass = QRPass(
            school_id=school_id,
            parent_id=parent_profile_id,
            student_id=student_id,
            purpose=purpose,
            token_hash=token_hash,
            status=QRPassStatus.ACTIVE,
            expires_at=expires_at
        )
        db.add(qr_pass)
        db.flush()

        # 6. Audit log entry (DO NOT LOG RAW TOKEN)
        audit = AuditLog(
            school_id=school_id,
            actor_user_id=link.parent.user_id,
            event_type="QR_GENERATED",
            target_type="QRPass",
            target_id=str(qr_pass.id),
            ip_address=client_ip,
            details_json=json.dumps({
                "student_id": student_id,
                "purpose": to_str(purpose),
                "expires_at": expires_at.isoformat()
            })
        )
        db.add(audit)
        db.commit()
        db.refresh(qr_pass)

        # 7. Generate clean SVG QR code using Segno
        qr_payload = f"{PAYLOAD_PREFIX}:{to_str(purpose)}:{raw_token}"
        qr = segno.make(qr_payload, error="m")
        buf = io.BytesIO()
        qr.save(buf, kind="svg", scale=8, dark="#000000", light="#FFFFFF")
        svg_content = buf.getvalue().decode("utf-8")
        b64_svg = base64.b64encode(svg_content.encode("utf-8")).decode("ascii")
        qr_data_uri = f"data:image/svg+xml;base64,{b64_svg}"

        return qr_pass, raw_token, qr_data_uri

    @staticmethod
    def parse_qr_payload(scanned_payload: str) -> Tuple[Optional[str], Optional[str]]:
        """
        Parse scanned QR payload string.
        Expects format 'SPQR:<PURPOSE>:<RAW_TOKEN>' or raw token string.
        """
        scanned_payload = scanned_payload.strip()
        if scanned_payload.startswith(f"{PAYLOAD_PREFIX}:"):
            parts = scanned_payload.split(":")
            if len(parts) == 3:
                return parts[1], parts[2]
        return None, scanned_payload

    @staticmethod
    def validate_qr_pass(
        db: Session,
        scanned_payload: str,
        expected_purpose: QRPassPurpose,
        scanner_school_id: int,
        scanner_staff_user_id: int
    ) -> QRPassValidationResult:
        """
        Validate a scanned QR code payload on the backend.
        Re-checks school tenant isolation, expiration, purpose matching, and current pickup rights.
        """
        payload_purpose, raw_token = QRService.parse_qr_payload(scanned_payload)
        now_utc = datetime.now(timezone.utc)

        if not raw_token:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Malformed or empty QR code payload."
            )

        token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
        qr_pass = db.query(QRPass).filter(QRPass.token_hash == token_hash).first()

        if not qr_pass:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Unrecognized QR pass: pass does not exist or has an invalid token."
            )

        # 1. School Tenant Isolation
        if qr_pass.school_id != scanner_school_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Cross-school QR pass rejected: this student belongs to another institution."
            )

        # 2. Purpose Match (Drop-Off scanner cannot scan Pickup passes and vice versa)
        if to_str(qr_pass.purpose) != to_str(expected_purpose):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Wrong scanner mode: presented a {to_str(qr_pass.purpose)} pass to a {to_str(expected_purpose)} scanner."
            )

        # 3. Status checks
        pass_status = to_str(qr_pass.status)
        if pass_status == to_str(QRPassStatus.USED):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="This QR pass has already been used and consumed."
            )

        if pass_status == to_str(QRPassStatus.REVOKED):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"This QR pass has been revoked: {qr_pass.revocation_reason or 'Authorization removed'}."
            )

        # 4. Expiration check
        pass_expires_at = ensure_utc(qr_pass.expires_at)
        if pass_status == to_str(QRPassStatus.EXPIRED) or now_utc >= pass_expires_at:
            if pass_status != to_str(QRPassStatus.EXPIRED):
                qr_pass.status = QRPassStatus.EXPIRED
                db.commit()
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="This QR pass has expired. The parent must generate a fresh pass."
            )

        # 5. Check parent account active state
        parent_user = qr_pass.parent.user
        if not parent_user.is_active:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Parent user account is currently deactivated."
            )

        # 6. Re-check current guardian authorization in database
        link = db.query(StudentGuardian).filter(
            StudentGuardian.school_id == qr_pass.school_id,
            StudentGuardian.student_id == qr_pass.student_id,
            StudentGuardian.parent_id == qr_pass.parent_id,
            StudentGuardian.is_active == True
        ).first()

        if not link:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Guardian authorization link is no longer active for this student."
            )

        if to_str(expected_purpose) == to_str(QRPassPurpose.PICKUP) and not link.is_currently_authorized_for_pickup(now_utc):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Guardian pickup authorization has expired or was revoked."
            )

        # Check current on-campus attendance
        today = datetime.now(timezone.utc).date()
        arrival = db.query(ArrivalRecord).filter(
            ArrivalRecord.school_id == qr_pass.school_id,
            ArrivalRecord.student_id == qr_pass.student_id,
            ArrivalRecord.arrival_date == today
        ).first()

        on_campus_status = to_str(arrival.status) if arrival else "NOT_ARRIVED"
        student = qr_pass.student

        return QRPassValidationResult(
            is_valid=True,
            qr_pass_id=qr_pass.id,
            purpose=to_str(qr_pass.purpose),
            school_id=qr_pass.school_id,
            student_id=student.id,
            student_name=student.full_name,
            student_admission=student.admission_number,
            class_name=student.class_group.name if student.class_group else "Unassigned",
            parent_id=qr_pass.parent_id,
            parent_name=parent_user.full_name,
            parent_phone=parent_user.phone_number,
            relationship=to_str(link.relationship_type),
            can_pickup=link.can_pickup,
            can_dropoff=link.can_dropoff,
            restrictions_note=link.restrictions_note,
            on_campus_status=on_campus_status,
            arrival_record_id=arrival.id if arrival else None
        )

    @staticmethod
    def consume_pass(db: Session, qr_pass_id: int, staff_user_id: int) -> QRPass:
        """Atomically transition pass status to USED upon completed transaction."""
        now_utc = datetime.now(timezone.utc)
        qr_pass = db.query(QRPass).filter(QRPass.id == qr_pass_id).first()
        if not qr_pass:
            raise HTTPException(status_code=404, detail="QR Pass not found.")

        pass_status = to_str(qr_pass.status)
        if pass_status != to_str(QRPassStatus.ACTIVE):
            raise HTTPException(status_code=400, detail=f"Cannot consume pass in '{pass_status}' state.")

        qr_pass.status = QRPassStatus.USED
        qr_pass.used_at = now_utc
        qr_pass.used_by_staff_id = staff_user_id
        db.commit()
        db.refresh(qr_pass)
        return qr_pass
