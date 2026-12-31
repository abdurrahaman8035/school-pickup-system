"""Parent portal service managing linked children, attendance state, and transaction history."""

from datetime import date, datetime, timezone
from typing import Any, Dict, List, Optional
from fastapi import HTTPException, status
from sqlalchemy.orm import Session, joinedload

from app.models.school import School
from app.models.student import Student, StudentGuardian
from app.models.subscription import SchoolSubscription
from app.models.user import ParentProfile
from app.models.attendance import ArrivalRecord, ArrivalStatus, PickupRecord
from app.models.qr_pass import QRPass, QRPassStatus
from app.timezone import format_lagos, today_lagos


class ParentService:
    """Provides business logic for the parent portal."""

    @staticmethod
    def get_parent_profile(db: Session, user_id: int) -> ParentProfile:
        """Retrieve parent profile for the authenticated user."""
        profile = db.query(ParentProfile).filter(ParentProfile.user_id == user_id).first()
        if not profile:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Parent profile not found for this user account."
            )
        return profile

    @staticmethod
    def evaluate_student_attendance(
        db: Session,
        school_id: int,
        student_id: int,
        target_date: Optional[date] = None
    ) -> Dict[str, Any]:
        """
        Determine the real-time campus attendance state for a student on a specific date.
        Returns status ('ON_CAMPUS', 'PICKED_UP', 'NOT_ARRIVED') with timestamps.
        """
        check_date = target_date or today_lagos()
        arrival = (
            db.query(ArrivalRecord)
            .options(
                joinedload(ArrivalRecord.pickup_record)
                .joinedload(PickupRecord.collector)
                .joinedload(ParentProfile.user)
            )
            .filter(
                ArrivalRecord.school_id == school_id,
                ArrivalRecord.student_id == student_id,
                ArrivalRecord.arrival_date == check_date
            )
            .first()
        )

        return ParentService._format_attendance_from_arrival(arrival)

    @staticmethod
    def _extract_collector_name(pickup: Optional[PickupRecord]) -> Optional[str]:
        """Resolve the human collector name from a PickupRecord (guardian profile or emergency notes)."""
        if not pickup:
            return None
        if pickup.collector and pickup.collector.user:
            return pickup.collector.user.full_name
        notes = (pickup.notes or "").strip()
        if "Collector=" in notes:
            after = notes.split("Collector=", 1)[1]
            # Format: "Collector=Jane Doe (+234...). Reason: ..."
            name_part = after.split(" (", 1)[0].split(".", 1)[0].strip()
            if name_part:
                return f"{name_part} (Emergency)"
        if pickup.staff:
            return pickup.staff.full_name
        return "Authorized Collector"

    @staticmethod
    def _format_attendance_from_arrival(arrival: Optional[ArrivalRecord]) -> Dict[str, Any]:
        """Format attendance state dict from an already-fetched ArrivalRecord."""

        if not arrival:
            return {
                "status": "NOT_ARRIVED",
                "label": "Not on Campus",
                "badge_class": "bg-secondary",
                "arrival_time": None,
                "pickup_time": None,
                "collector_name": None,
                "notes": None
            }

        if arrival.status == ArrivalStatus.ON_CAMPUS:
            return {
                "status": "ON_CAMPUS",
                "label": "Currently on Campus",
                "badge_class": "bg-success",
                "arrival_time": arrival.arrival_time,
                "pickup_time": None,
                "collector_name": None,
                "notes": arrival.notes
            }

        if arrival.status == ArrivalStatus.PICKED_UP:
            pickup = arrival.pickup_record
            return {
                "status": "PICKED_UP",
                "label": "Picked Up & Departed",
                "badge_class": "bg-primary",
                "arrival_time": arrival.arrival_time,
                "pickup_time": pickup.pickup_time if pickup else None,
                "collector_name": ParentService._extract_collector_name(pickup),
                "notes": pickup.notes if pickup else arrival.notes
            }

        return {
            "status": "ABSENT",
            "label": "Marked Absent",
            "badge_class": "bg-danger",
            "arrival_time": None,
            "pickup_time": None,
            "collector_name": None,
            "notes": arrival.notes
        }

    @staticmethod
    def get_parent_children(db: Session, parent_profile_id: int) -> List[Dict[str, Any]]:
        """
        Retrieve all explicitly linked children for this parent.
        Computes real-time attendance status and checks for active QR passes.
        """
        links = (
            db.query(StudentGuardian)
            .options(
                joinedload(StudentGuardian.student).joinedload(Student.class_group),
                joinedload(StudentGuardian.student)
                .joinedload(Student.school)
                .joinedload(School.subscription)
                .joinedload(SchoolSubscription.plan),
            )
            .filter(
                StudentGuardian.parent_id == parent_profile_id,
                StudentGuardian.is_active == True
            )
            .all()
        )

        now_utc = datetime.now(timezone.utc)
        today = today_lagos()
        active_links = [l for l in links if l.student and l.student.is_active]
        student_ids = [l.student.id for l in active_links]

        arrivals_by_student: Dict[int, ArrivalRecord] = {}
        qr_by_student: Dict[int, QRPass] = {}

        if student_ids:
            today_arrivals = (
                db.query(ArrivalRecord)
                .options(
                    joinedload(ArrivalRecord.pickup_record)
                    .joinedload(PickupRecord.collector)
                    .joinedload(ParentProfile.user)
                )
                .filter(
                    ArrivalRecord.student_id.in_(student_ids),
                    ArrivalRecord.arrival_date == today
                )
                .all()
            )
            arrivals_by_student = {(a.school_id, a.student_id): a for a in today_arrivals}

            active_qrs = (
                db.query(QRPass)
                .filter(
                    QRPass.student_id.in_(student_ids),
                    QRPass.parent_id == parent_profile_id,
                    QRPass.status == QRPassStatus.ACTIVE
                )
                .order_by(QRPass.id.desc())
                .all()
            )
            for qr in active_qrs:
                if qr.student_id not in qr_by_student and qr.is_valid_now(now_utc):
                    qr_by_student[qr.student_id] = qr

        children = []

        for link in active_links:
            student = link.student
            arrival = arrivals_by_student.get((student.school_id, student.id))
            attendance = ParentService._format_attendance_from_arrival(arrival)
            active_qr = qr_by_student.get(student.id)

            children.append({
                "id": student.id,
                "student_id": student.id,
                "photo_url": student.photo_url,
                "admission_number": student.admission_number,
                "first_name": student.first_name,
                "last_name": student.last_name,
                "full_name": student.full_name,
                "class_name": student.class_group.name if student.class_group else "Unassigned",
                "class_group_name": student.class_group.name if student.class_group else "Unassigned",
                "school_id": student.school_id,
                "school_name": student.school.name,
                "school_logo_url": student.school.logo_url if student.school else None,
                "is_school_operational": student.school.is_operational if student.school else True,
                "relationship": link.relationship_type.value if hasattr(link.relationship_type, "value") else str(link.relationship_type),
                "relationship_to_parent": link.relationship_type.value if hasattr(link.relationship_type, "value") else str(link.relationship_type),
                "can_dropoff": link.can_dropoff,
                "can_pickup": link.can_pickup,
                "is_authorized_pickup_now": link.is_currently_authorized_for_pickup(now_utc),
                "attendance": attendance,
                "active_qr_pass": {
                    "id": active_qr.id,
                    "purpose": active_qr.purpose.value if hasattr(active_qr.purpose, "value") else str(active_qr.purpose),
                    "expires_at": active_qr.expires_at.isoformat()
                } if active_qr else None
            })

        return children

    @staticmethod
    def get_child_detail(
        db: Session,
        parent_profile_id: int,
        student_id: int
    ) -> Dict[str, Any]:
        """
        Retrieve full details and recent transaction history for a specific child.
        Strictly verifies that the child is linked to this parent.
        """
        link = (
            db.query(StudentGuardian)
            .options(
                joinedload(StudentGuardian.student).joinedload(Student.class_group),
                joinedload(StudentGuardian.student)
                .joinedload(Student.school)
                .joinedload(School.subscription),
            )
            .filter(
                StudentGuardian.parent_id == parent_profile_id,
                StudentGuardian.student_id == student_id,
                StudentGuardian.is_active == True
            )
            .first()
        )

        if not link:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Student not linked to your parent account."
            )

        student = link.student
        attendance = ParentService.evaluate_student_attendance(db, student.school_id, student.id)

        # Retrieve recent arrival & pickup records for this student
        recent_arrivals = (
            db.query(ArrivalRecord)
            .options(
                joinedload(ArrivalRecord.staff),
                joinedload(ArrivalRecord.pickup_record).joinedload(PickupRecord.staff),
                joinedload(ArrivalRecord.pickup_record)
                .joinedload(PickupRecord.collector)
                .joinedload(ParentProfile.user),
            )
            .filter(ArrivalRecord.student_id == student.id)
            .order_by(ArrivalRecord.arrival_date.desc())
            .limit(10)
            .all()
        )

        history = []
        for arr in recent_arrivals:
            pickup = arr.pickup_record
            collector_name = ParentService._extract_collector_name(pickup)
            history.append({
                "date": arr.arrival_date.isoformat(),
                "arrival_time": format_lagos(arr.arrival_time, "%I:%M %p", "—"),
                "arrival_staff": arr.staff.full_name if arr.staff else "—",
                "pickup_time": format_lagos(pickup.pickup_time, "%I:%M %p", "—") if pickup else "—",
                "pickup_collector": collector_name or "—",
                "pickup_staff": pickup.staff.full_name if pickup and pickup.staff else "—",
                "status": arr.status.value if hasattr(arr.status, "value") else str(arr.status)
            })

        return {
            "student_id": student.id,
            "admission_number": student.admission_number,
            "first_name": student.first_name,
            "last_name": student.last_name,
            "full_name": student.full_name,
            "photo_url": student.photo_url,
            "class_name": student.class_group.name if student.class_group else "Unassigned",
            "school_id": student.school_id,
            "school_name": student.school.name,
            "school_logo_url": student.school.logo_url if student.school else None,
            "is_school_operational": student.school.is_operational if student.school else True,
            "relationship": link.relationship_type.value if hasattr(link.relationship_type, "value") else str(link.relationship_type),
            "can_dropoff": link.can_dropoff,
            "can_pickup": link.can_pickup,
            "is_authorized_pickup_now": link.is_currently_authorized_for_pickup(datetime.now(timezone.utc)),
            "restrictions_note": link.restrictions_note,
            "attendance": attendance,
            "history": history
        }

    @staticmethod
    def get_parent_transaction_feed(
        db: Session,
        parent_profile_id: int,
        limit: int = 15
    ) -> List[Dict[str, Any]]:
        """Retrieve recent transactions for all children linked to this parent."""
        links = db.query(StudentGuardian).filter(
            StudentGuardian.parent_id == parent_profile_id,
            StudentGuardian.is_active == True
        ).all()
        student_ids = [l.student_id for l in links]

        if not student_ids:
            return []

        arrivals = (
            db.query(ArrivalRecord)
            .options(
                joinedload(ArrivalRecord.student),
                joinedload(ArrivalRecord.school),
                joinedload(ArrivalRecord.pickup_record)
                .joinedload(PickupRecord.collector)
                .joinedload(ParentProfile.user),
            )
            .filter(ArrivalRecord.student_id.in_(student_ids))
            .order_by(ArrivalRecord.id.desc())
            .limit(limit)
            .all()
        )

        feed = []
        for arr in arrivals:
            feed.append({
                "type": "ARRIVAL",
                "title": f"Arrival: {arr.student.full_name}",
                "student_name": arr.student.full_name,
                "student_photo_url": arr.student.photo_url,
                "school_name": arr.school.name,
                "timestamp": arr.arrival_time,
                "status": arr.status.value if hasattr(arr.status, "value") else str(arr.status),
                "collector_name": None,
                "notes": arr.notes
            })
            if arr.pickup_record:
                feed.append({
                    "type": "PICKUP",
                    "title": f"Pick-Up: {arr.student.full_name}",
                    "student_name": arr.student.full_name,
                    "student_photo_url": arr.student.photo_url,
                    "school_name": arr.school.name,
                    "timestamp": arr.pickup_record.pickup_time,
                    "status": "COMPLETED",
                    "collector_name": ParentService._extract_collector_name(arr.pickup_record),
                    "notes": arr.pickup_record.notes
                })

        feed.sort(key=lambda x: x["timestamp"], reverse=True)
        return feed[:limit]
