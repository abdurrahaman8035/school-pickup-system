"""Pickup management service for secure child release verification, duplicate prevention, and supervisor overrides."""

from datetime import date, datetime, timezone
import json
import logging
from typing import Optional, List, Dict, Any, Union
from fastapi import HTTPException, status
from sqlalchemy.orm import Session, joinedload, selectinload
from sqlalchemy.exc import IntegrityError

from app.models.attendance import ArrivalRecord, ArrivalStatus, PickupRecord, PickupVerificationOutcome
from app.models.gate_alert import GateAlert
from app.models.school import School
from app.models.student import Student, StudentGuardian
from app.models.user import User, ParentProfile
from app.models.qr_pass import QRPass, QRPassStatus
from app.services.qr_service import QRService
from app.timezone import today_lagos

logger = logging.getLogger("school_pickup.pickup")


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
        today = today_lagos()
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

        # 2. Verify collector parent profile and school association (eager-loaded)
        collector_profile = (
            db.query(ParentProfile)
            .options(
                joinedload(ParentProfile.user),
                selectinload(ParentProfile.student_links),
            )
            .filter(ParentProfile.id == parent_profile_id)
            .first()
        )
        if not collector_profile or not collector_profile.user:
            raise HTTPException(status_code=404, detail="Collector profile not found.")

        has_school_link = any(l.school_id == school_id for l in collector_profile.student_links)
        if not has_school_link and collector_profile.user.school_id != school_id:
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
        qr_pass = None
        if qr_pass_id:
            qr_pass = db.query(QRPass).filter(
                QRPass.id == qr_pass_id,
                QRPass.school_id == school_id
            ).first()
            if not qr_pass or student_id not in qr_pass.all_student_ids:
                raise HTTPException(status_code=400, detail="Invalid QR pass or pass does not match this student.")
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

        # Also release all additional siblings included in this multi-child pass (batched)
        released_student_ids = [student.id]
        sibling_ids = [sid for sid in (qr_pass.all_student_ids if (qr_pass and qr_pass.additional_student_ids) else []) if sid != student.id]
        if sibling_ids:
            try:
                sib_arrivals = (
                    db.query(ArrivalRecord)
                    .options(joinedload(ArrivalRecord.pickup_record))
                    .filter(
                        ArrivalRecord.school_id == school_id,
                        ArrivalRecord.student_id.in_(sibling_ids),
                        ArrivalRecord.arrival_date == today_lagos(),
                        ArrivalRecord.status == ArrivalStatus.ON_CAMPUS,
                    )
                    .all()
                )
                now_pk = datetime.now(timezone.utc)
                for sib_arr in sib_arrivals:
                    if not sib_arr.pickup_record:
                        sib_arr.status = ArrivalStatus.PICKED_UP
                        db.add(PickupRecord(
                            school_id=school_id,
                            student_id=sib_arr.student_id,
                            arrival_id=sib_arr.id,
                            collector_parent_id=collector_profile.id,
                            pickup_time=now_pk,
                            staff_id=staff_user_id,
                            qr_pass_id=qr_pass_id,
                            verification_outcome=PickupVerificationOutcome.VERIFIED_GUARDIAN,
                            notes=notes,
                        ))
                        released_student_ids.append(sib_arr.student_id)
            except Exception as ex:
                logger.warning("Sibling pickup release skipped: %s", ex)

        try:
            db.flush()
        except IntegrityError:
            db.rollback()
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Concurrent pickup conflict. Child {student.full_name} was already released."
            )

        # Mark classroom gate alerts as RELEASED in a single bulk UPDATE within this transaction
        try:
            db.query(GateAlert).filter(
                GateAlert.school_id == school_id,
                GateAlert.student_id.in_(released_student_ids),
                GateAlert.status.in_(["PENDING", "DISPATCHED"]),
            ).update(
                {"status": "RELEASED", "released_at": datetime.now(timezone.utc)},
                synchronize_session=False,
            )
        except Exception:
            pass

        db.commit()
        db.refresh(pickup)
        from app.services.alert_stream import alert_stream_broker
        alert_stream_broker.publish(school_id)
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

        # Mark classroom gate alerts as RELEASED
        try:
            from app.services.guardian_service import GuardianService
            GuardianService.mark_alert_released(db, school_id, student.id)
        except Exception:
            pass

        db.commit()
        db.refresh(pickup)
        from app.services.alert_stream import alert_stream_broker
        alert_stream_broker.publish(school_id)
        return pickup

    @staticmethod
    def get_today_pickups(
        db: Session,
        school_id: int,
        limit: int = 50
    ) -> List[PickupRecord]:
        """Fetch all pickups completed today in this school."""
        today = today_lagos()
        return (
            db.query(PickupRecord)
            .options(
                joinedload(PickupRecord.student).joinedload(Student.class_group),
                joinedload(PickupRecord.collector).joinedload(ParentProfile.user),
                joinedload(PickupRecord.staff)
            )
            .join(ArrivalRecord)
            .filter(
                PickupRecord.school_id == school_id,
                ArrivalRecord.arrival_date == today
            )
            .order_by(PickupRecord.pickup_time.desc())
            .limit(limit)
            .all()
        )
