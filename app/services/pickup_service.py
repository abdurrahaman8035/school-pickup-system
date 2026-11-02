"""Pickup management service for secure child release verification, duplicate prevention, and supervisor overrides."""

from datetime import date, datetime, timezone
import json
from typing import Optional, List, Dict, Any, Union
from fastapi import HTTPException, status
from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError

from app.models.attendance import ArrivalRecord, ArrivalStatus, PickupRecord, PickupVerificationOutcome
from app.models.student import Student, StudentGuardian
from app.models.user import User, ParentProfile
from app.models.qr_pass import QRPass, QRPassStatus
from app.models.audit import AuditLog
from app.services.qr_service import QRService


class PickupService:
    """Business logic for student departures, collector verification, and child release authorizations."""

    @staticmethod
    def get_eligible_pickup_arrival(
        db: Session,
        school_id: int,
        student_id: int
    ) -> ArrivalRecord:
        """
        Verify that a student has arrived today and is currently ON_CAMPUS awaiting pickup.
        """
        today = date.today()
        arrival = db.query(ArrivalRecord).filter(
            ArrivalRecord.school_id == school_id,
            ArrivalRecord.student_id == student_id,
            ArrivalRecord.arrival_date == today
        ).first()

        if not arrival:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Student has no arrival recorded for today. Child must be checked in before departure."
            )

        status_str = arrival.status.value if hasattr(arrival.status, "value") else str(arrival.status)
        if status_str == ArrivalStatus.PICKED_UP.value:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Student has already been picked up and released today."
            )
        elif status_str != ArrivalStatus.ON_CAMPUS.value:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Student cannot be released (current status: {status_str})."
            )

        return arrival

    @staticmethod
    def confirm_qr_pickup(
        db: Session,
        school_id: int,
        student_id: Union[int, str],
        parent_profile_id: int,
        staff_user_id: int,
        qr_pass_id: Optional[int] = None,
        notes: Optional[str] = None,
        client_ip: Optional[str] = None
    ) -> PickupRecord:
        """
        Execute the final release transaction following physical verification by gate staff.
        Enforces tenant isolation, active guardian pickup authorization, and atomic arrival session completion.
        """
        # 1. Verify student and school (supports lookup by integer ID or admission number)
        student = None
        sid_str = str(student_id).strip()
        if isinstance(student_id, int) or sid_str.isdigit():
            student = db.query(Student).filter(
                Student.id == int(sid_str),
                Student.school_id == school_id
            ).first()

        if not student:
            student = db.query(Student).filter(
                Student.admission_number.ilike(sid_str),
                Student.school_id == school_id
            ).first()

        if not student:
            raise HTTPException(status_code=404, detail="Student not found.")

        # Check school operational status
        if student.school and not student.school.is_operational:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Your school account or subscription is currently inactive or suspended. Please contact your school administrator for assistance."
            )

        # Ensure canonical integer student_id
        student_id = student.id

        # 2. Verify collector parent profile and school association
        collector_profile = db.query(ParentProfile).join(User).filter(
            ParentProfile.id == parent_profile_id,
            User.school_id == school_id
        ).first()
        if not collector_profile:
            raise HTTPException(status_code=403, detail="Collector is not registered in this school.")

        # 3. Check current guardian pickup authorization
        guardian_link = db.query(StudentGuardian).filter(
            StudentGuardian.school_id == school_id,
            StudentGuardian.student_id == student_id,
            StudentGuardian.parent_id == parent_profile_id,
            StudentGuardian.is_active == True,
            StudentGuardian.can_pickup == True
        ).first()
        if not guardian_link:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Collector {collector_profile.user.full_name} is NOT authorized to pick up {student.full_name}."
            )

        # 4. Verify arrival record is ON_CAMPUS
        arrival = PickupService.get_eligible_pickup_arrival(db, school_id, student_id)

        # 5. Consume QR pass if provided
        if qr_pass_id:
            qr_pass = db.query(QRPass).filter(
                QRPass.id == qr_pass_id,
                QRPass.school_id == school_id,
                QRPass.student_id == student_id
            ).first()
            if not qr_pass:
                raise HTTPException(status_code=400, detail="Invalid QR pass.")
            QRService.consume_pass(db, qr_pass.id, staff_user_id)

        # 6. Atomic Database Update:
        # Mark ArrivalRecord as PICKED_UP
        arrival.status = ArrivalStatus.PICKED_UP

        # Create PickupRecord
        pickup = PickupRecord(
            school_id=school_id,
            student_id=student.id,
            arrival_id=arrival.id,
            collector_parent_id=collector_profile.id,
            pickup_time=datetime.now(timezone.utc),
            staff_id=staff_user_id,
            qr_pass_id=qr_pass_id,
            verification_outcome=PickupVerificationOutcome.VERIFIED_GUARDIAN,
            notes=notes
        )
        db.add(pickup)

        try:
            db.flush()
        except IntegrityError:
            db.rollback()
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Concurrent pickup conflict. Child {student.full_name} was already released."
            )

        # 7. Audit Log
        staff_user = db.query(User).filter(User.id == staff_user_id).first()
        staff_name = staff_user.full_name if staff_user else f"Staff #{staff_user_id}"

        audit_entry = AuditLog(
            school_id=school_id,
            actor_user_id=staff_user_id,
            event_type="PICKUP_CONFIRMED",
            target_type="Student",
            target_id=str(student.id),
            ip_address=client_ip or "127.0.0.1",
            details_json=json.dumps({
                "student_name": student.full_name,
                "admission_number": student.admission_number,
                "collector_name": collector_profile.user.full_name,
                "collector_relationship": str(guardian_link.relationship_type),
                "staff_name": staff_name,
                "pickup_id": pickup.id,
                "qr_pass_id": qr_pass_id,
                "verification_outcome": PickupVerificationOutcome.VERIFIED_GUARDIAN.value,
                "notes": notes
            })
        )
        db.add(audit_entry)
        db.commit()
        db.refresh(pickup)
        return pickup

    @staticmethod
    def confirm_manual_pickup(
        db: Session,
        school_id: int,
        student_id: Union[int, str],
        parent_profile_id: int,
        staff_user_id: int,
        notes: str,
        client_ip: Optional[str] = None
    ) -> PickupRecord:
        """
        Record a manual pickup when the parent does not have their phone or QR pass.
        Still requires verifying that the collector is an active, authorized guardian.
        """
        return PickupService.confirm_qr_pickup(
            db=db,
            school_id=school_id,
            student_id=student_id,
            parent_profile_id=parent_profile_id,
            staff_user_id=staff_user_id,
            qr_pass_id=None,
            notes=f"Manual Pickup: {notes}",
            client_ip=client_ip
        )

    @staticmethod
    def emergency_override_pickup(
        db: Session,
        school_id: int,
        student_id: Union[int, str],
        staff_user_id: int,
        approver_admin_user_id: int,
        collector_name: str,
        collector_phone: str,
        reason: str,
        client_ip: Optional[str] = None
    ) -> PickupRecord:
        """
        Emergency Override: Release student to an individual who is NOT on the authorized guardian list.
        MANDATORY: Requires explicit sign-off from School Administrator or designated supervisor.
        Creates a high-visibility audit event.
        """
        if not reason or len(reason.strip()) < 10:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="A detailed justification (minimum 10 characters) is required for emergency override pickups."
            )

        student = None
        sid_str = str(student_id).strip()
        if isinstance(student_id, int) or sid_str.isdigit():
            student = db.query(Student).filter(
                Student.id == int(sid_str),
                Student.school_id == school_id
            ).first()

        if not student:
            student = db.query(Student).filter(
                Student.admission_number.ilike(sid_str),
                Student.school_id == school_id
            ).first()

        if not student:
            raise HTTPException(status_code=404, detail="Student not found.")

        # Check school operational status
        if student.school and not student.school.is_operational:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Your school account or subscription is currently inactive or suspended. Please contact your school administrator for assistance."
            )

        # Ensure canonical integer student_id
        student_id = student.id

        # Verify approver is a School Admin or Super Admin
        approver = db.query(User).filter(
            User.id == approver_admin_user_id,
            User.school_id == school_id,
            User.is_active == True
        ).first()
        if not approver:
            raise HTTPException(status_code=403, detail="Emergency approver is not valid or not active.")

        # Verify arrival record is ON_CAMPUS
        arrival = PickupService.get_eligible_pickup_arrival(db, school_id, student_id)

        # Transition status
        arrival.status = ArrivalStatus.PICKED_UP

        pickup = PickupRecord(
            school_id=school_id,
            student_id=student.id,
            arrival_id=arrival.id,
            collector_parent_id=None,
            pickup_time=datetime.now(timezone.utc),
            staff_id=staff_user_id,
            qr_pass_id=None,
            verification_outcome=PickupVerificationOutcome.EMERGENCY_OVERRIDE,
            emergency_approved_by_id=approver.id,
            notes=f"EMERGENCY OVERRIDE: Collector={collector_name} ({collector_phone}). Reason: {reason}"
        )
        db.add(pickup)

        try:
            db.flush()
        except IntegrityError:
            db.rollback()
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Concurrent conflict for {student.full_name}."
            )

        # High-visibility audit entry
        audit_entry = AuditLog(
            school_id=school_id,
            actor_user_id=staff_user_id,
            event_type="EMERGENCY_PICKUP_OVERRIDE",
            target_type="Student",
            target_id=str(student.id),
            ip_address=client_ip or "127.0.0.1",
            details_json=json.dumps({
                "student_name": student.full_name,
                "admission_number": student.admission_number,
                "emergency_collector_name": collector_name,
                "emergency_collector_phone": collector_phone,
                "approver_admin_id": approver.id,
                "approver_admin_name": approver.full_name,
                "reason": reason,
                "pickup_id": pickup.id
            })
        )
        db.add(audit_entry)
        db.commit()
        db.refresh(pickup)
        return pickup

    @staticmethod
    def get_today_pickups(
        db: Session,
        school_id: int,
        limit: int = 50
    ) -> List[PickupRecord]:
        """Fetch all pickups completed today in this school."""
        today = date.today()
        return (
            db.query(PickupRecord)
            .join(ArrivalRecord)
            .filter(
                PickupRecord.school_id == school_id,
                ArrivalRecord.arrival_date == today
            )
            .order_by(PickupRecord.pickup_time.desc())
            .limit(limit)
            .all()
        )
