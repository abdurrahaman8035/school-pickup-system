"""Guardian linking and explicit pickup authorization domain service."""

from datetime import datetime, timezone
import json
from typing import List, Optional
from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.models.student import Student, StudentGuardian
from app.models.user import ParentProfile
from app.models.qr_pass import QRPass, QRPassPurpose, QRPassStatus
from app.models.audit import AuditLog
from app.schemas.student import GuardianLinkRequest, GuardianLinkUpdateRequest


class GuardianService:
    """Manages guardian-student links and explicit pickup authorizations."""

    @staticmethod
    def list_guardians_for_student(
        db: Session,
        school_id: int,
        student_id: int
    ) -> List[StudentGuardian]:
        """List all linked guardians and their authorization permissions for a student."""
        return db.query(StudentGuardian).filter(
            StudentGuardian.school_id == school_id,
            StudentGuardian.student_id == student_id
        ).all()

    @staticmethod
    def link_guardian(
        db: Session,
        school_id: int,
        student_id: int,
        actor_user_id: int,
        data: GuardianLinkRequest,
        client_ip: Optional[str] = "127.0.0.1"
    ) -> StudentGuardian:
        """
        Link an authorized guardian to a student with explicit drop-off and pickup permissions.
        """
        # Verify student exists in this school
        student = db.query(Student).filter(
            Student.id == student_id,
            Student.school_id == school_id
        ).first()
        if not student:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Student not found in your school."
            )

        # Verify parent profile exists
        parent_profile = db.query(ParentProfile).filter(
            ParentProfile.id == data.parent_id
        ).first()
        if not parent_profile:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Parent / Guardian profile not found."
            )

        # Check for existing link
        existing = db.query(StudentGuardian).filter(
            StudentGuardian.student_id == student_id,
            StudentGuardian.parent_id == data.parent_id
        ).first()
        if existing:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="This guardian is already linked to the student."
            )

        link = StudentGuardian(
            school_id=school_id,
            student_id=student_id,
            parent_id=data.parent_id,
            relationship_type=data.relationship_type,
            can_dropoff=data.can_dropoff,
            can_pickup=data.can_pickup,
            valid_from=data.valid_from,
            valid_until=data.valid_until,
            restrictions_note=data.restrictions_note.strip() if data.restrictions_note else None,
            is_active=True
        )
        db.add(link)
        db.flush()

        audit = AuditLog(
            school_id=school_id,
            actor_user_id=actor_user_id,
            event_type="GUARDIAN_LINKED",
            target_type="StudentGuardian",
            target_id=str(link.id),
            ip_address=client_ip,
            details_json=json.dumps({
                "student_id": student_id,
                "parent_id": data.parent_id,
                "relationship": link.relationship_type.value if hasattr(link.relationship_type, "value") else str(link.relationship_type),
                "can_pickup": link.can_pickup
            })
        )
        db.add(audit)
        db.commit()
        db.refresh(link)
        return link

    @staticmethod
    def update_guardian_authorization(
        db: Session,
        school_id: int,
        link_id: int,
        actor_user_id: int,
        data: GuardianLinkUpdateRequest,
        client_ip: Optional[str] = "127.0.0.1"
    ) -> StudentGuardian:
        """
        Update guardian pickup permissions.
        CRITICAL CHILD SAFETY RULE:
        If pickup authorization is revoked or disabled, all active PICKUP QR passes
        for this student and parent are IMMEDIATELY revoked in the same transaction.
        """
        link = db.query(StudentGuardian).filter(
            StudentGuardian.id == link_id,
            StudentGuardian.school_id == school_id
        ).first()
        if not link:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Guardian authorization link not found."
            )

        was_authorized = link.can_pickup and link.is_active
        now_utc = datetime.now(timezone.utc)

        # Apply updates
        if data.relationship_type:
            link.relationship_type = data.relationship_type
        link.can_dropoff = data.can_dropoff
        link.can_pickup = data.can_pickup
        link.valid_from = data.valid_from
        link.valid_until = data.valid_until
        link.restrictions_note = data.restrictions_note.strip() if data.restrictions_note else None
        link.is_active = data.is_active

        is_now_authorized = link.can_pickup and link.is_active

        # If authorization was revoked, invalidate outstanding active passes immediately
        revoked_passes_count = 0
        if was_authorized and not is_now_authorized:
            active_passes = db.query(QRPass).filter(
                QRPass.school_id == school_id,
                QRPass.student_id == link.student_id,
                QRPass.parent_id == link.parent_id,
                QRPass.purpose == QRPassPurpose.PICKUP,
                QRPass.status == QRPassStatus.ACTIVE
            ).all()

            for p in active_passes:
                p.status = QRPassStatus.REVOKED
                p.revoked_at = now_utc
                p.revocation_reason = "Guardian pickup authorization was revoked by school administration."
                revoked_passes_count += 1

        event_name = "PERMISSION_REVOKED" if (was_authorized and not is_now_authorized) else "PERMISSION_CHANGED"
        audit = AuditLog(
            school_id=school_id,
            actor_user_id=actor_user_id,
            event_type=event_name,
            target_type="StudentGuardian",
            target_id=str(link.id),
            ip_address=client_ip,
            details_json=json.dumps({
                "student_id": link.student_id,
                "parent_id": link.parent_id,
                "can_pickup": link.can_pickup,
                "is_active": link.is_active,
                "revoked_qr_passes_count": revoked_passes_count
            })
        )
        db.add(audit)
        db.commit()
        db.refresh(link)
        return link

    @staticmethod
    def revoke_guardian(
        db: Session,
        school_id: int,
        link_id: int,
        actor_user_id: int,
        reason: Optional[str] = "Revoked by school administrator",
        client_ip: Optional[str] = "127.0.0.1"
    ) -> bool:
        """Completely revoke a guardian's authorization for a student."""
        update_data = GuardianLinkUpdateRequest(
            can_pickup=False,
            can_dropoff=False,
            is_active=False,
            restrictions_note=reason
        )
        GuardianService.update_guardian_authorization(
            db, school_id, link_id, actor_user_id, update_data, client_ip
        )
        return True
