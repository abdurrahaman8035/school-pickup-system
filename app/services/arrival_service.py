"""Arrival management service for recording QR and manual student check-ins with duplicate prevention."""

from datetime import date, datetime, timezone
import json
from typing import Optional, List, Dict, Any, Union
from fastapi import HTTPException, status
from sqlalchemy import func
from sqlalchemy.orm import Session, joinedload
from sqlalchemy.exc import IntegrityError

from app.models.attendance import ArrivalRecord, ArrivalStatus
from app.models.student import Student
from app.models.qr_pass import QRPass, QRPassStatus
from app.models.user import User
from app.services.qr_service import QRService
from app.timezone import format_lagos, today_lagos


class ArrivalService:
    """Business logic for student arrivals, gate entry check-ins, and duplicate prevention."""

    @staticmethod
    def record_arrival(
        db: Session,
        school_id: int,
        student_id: Union[int, str],
        staff_user_id: int,
        qr_pass_id: Optional[int] = None,
        notes: Optional[str] = None,
        client_ip: Optional[str] = None
    ) -> ArrivalRecord:
        """
        Record a student arrival at the school gate.
        Enforces strict duplicate prevention per calendar day and school tenant boundary.
        """
        today = today_lagos()

        # 1. Verify student exists in this school (supports lookup by integer ID or admission number)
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
            raise HTTPException(status_code=404, detail="Student not found in your school.")

        # Check school operational status
        if student.school and not student.school.is_operational:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Your school account or subscription is currently inactive or suspended. Please contact your school administrator for assistance."
            )

        # Ensure canonical student_id
        student_id = student.id

        # 2. Check for existing arrival today (Duplicate Prevention)
        existing = db.query(ArrivalRecord).filter(
            ArrivalRecord.school_id == school_id,
            ArrivalRecord.student_id == student_id,
            ArrivalRecord.arrival_date == today
        ).first()

        if existing:
            status_str = existing.status.value if hasattr(existing.status, "value") else str(existing.status)
            if status_str == ArrivalStatus.ON_CAMPUS.value:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Student {student.full_name} is already checked in on campus today (arrived at {format_lagos(existing.arrival_time, '%H:%M')})."
                )
            elif status_str == ArrivalStatus.PICKED_UP.value:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Student {student.full_name} has already arrived and completed pickup for today."
                )

        # 3. If a QR pass was used, consume it and verify it belongs to this student and school
        qr_pass = None
        if qr_pass_id:
            qr_pass = db.query(QRPass).filter(
                QRPass.id == qr_pass_id,
                QRPass.school_id == school_id
            ).first()
            if not qr_pass or student_id not in qr_pass.all_student_ids:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Invalid QR pass or pass does not match this student."
                )
            pass_status = qr_pass.status.value if hasattr(qr_pass.status, "value") else str(qr_pass.status)
            if pass_status != QRPassStatus.ACTIVE.value:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"QR pass is no longer active (current status: {pass_status})."
                )
            QRService.consume_pass(db, qr_pass.id, staff_user_id)

        # 4. Create new ArrivalRecord for primary student
        arrival = ArrivalRecord(
            school_id=school_id,
            student_id=student.id,
            arrival_date=today,
            arrival_time=datetime.now(timezone.utc),
            staff_id=staff_user_id,
            qr_pass_id=qr_pass_id,
            status=ArrivalStatus.ON_CAMPUS,
            notes=notes
        )
        db.add(arrival)

        # Also record arrival for all additional siblings included in this multi-child pass
        if qr_pass and qr_pass.additional_student_ids:
            for sibling_id in qr_pass.all_student_ids:
                if sibling_id == student.id:
                    continue
                sibling_existing = db.query(ArrivalRecord).filter(
                    ArrivalRecord.school_id == school_id,
                    ArrivalRecord.student_id == sibling_id,
                    ArrivalRecord.arrival_date == today
                ).first()
                if not sibling_existing:
                    sib_arrival = ArrivalRecord(
                        school_id=school_id,
                        student_id=sibling_id,
                        arrival_date=today,
                        arrival_time=datetime.now(timezone.utc),
                        staff_id=staff_user_id,
                        qr_pass_id=qr_pass_id,
                        status=ArrivalStatus.ON_CAMPUS,
                        notes=notes
                    )
                    db.add(sib_arrival)

        try:
            db.flush()
        except IntegrityError:
            db.rollback()
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Concurrent arrival recorded for {student.full_name}. Duplicate entry prevented."
            )

        db.commit()
        db.refresh(arrival)
        return arrival

    @staticmethod
    def get_today_arrivals(
        db: Session,
        school_id: int,
        limit: int = 50
    ) -> List[ArrivalRecord]:
        """Fetch all arrivals for today in this school."""
        today = today_lagos()
        return (
            db.query(ArrivalRecord)
            .options(
                joinedload(ArrivalRecord.student).joinedload(Student.class_group),
                joinedload(ArrivalRecord.staff),
                joinedload(ArrivalRecord.pickup_record)
            )
            .filter(
                ArrivalRecord.school_id == school_id,
                ArrivalRecord.arrival_date == today
            )
            .order_by(ArrivalRecord.arrival_time.desc())
            .limit(limit)
            .all()
        )

    @staticmethod
    def get_attendance_metrics(
        db: Session,
        school_id: int
    ) -> Dict[str, Any]:
        """Calculate real-time gate metrics for today."""
        today = today_lagos()

        total_enrolled = db.query(func.count(Student.id)).filter(
            Student.school_id == school_id,
            Student.is_active == True
        ).scalar() or 0

        status_rows = (
            db.query(ArrivalRecord.status, func.count(ArrivalRecord.id))
            .filter(
                ArrivalRecord.school_id == school_id,
                ArrivalRecord.arrival_date == today
            )
            .group_by(ArrivalRecord.status)
            .all()
        )

        total_arrived = 0
        on_campus_count = 0
        picked_up_count = 0
        for row_status, cnt in status_rows:
            status_val = row_status.value if hasattr(row_status, "value") else str(row_status)
            total_arrived += cnt
            if status_val == ArrivalStatus.ON_CAMPUS.value:
                on_campus_count += cnt
            elif status_val == ArrivalStatus.PICKED_UP.value:
                picked_up_count += cnt

        not_arrived_count = max(0, total_enrolled - total_arrived)

        return {
            "total_enrolled": total_enrolled,
            "total_arrived": total_arrived,
            "on_campus_count": on_campus_count,
            "picked_up_count": picked_up_count,
            "not_arrived_count": not_arrived_count,
            "attendance_rate_pct": round((total_arrived / total_enrolled * 100), 1) if total_enrolled > 0 else 0.0
        }
