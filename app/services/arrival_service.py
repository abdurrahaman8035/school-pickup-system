"""Arrival management service for recording QR and manual student check-ins with duplicate prevention."""

from datetime import date, datetime, timezone
import json
from typing import Optional, List, Dict, Any, Union
from fastapi import HTTPException, status
from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError

from app.models.attendance import ArrivalRecord, ArrivalStatus
from app.models.student import Student
from app.models.qr_pass import QRPass, QRPassStatus
from app.models.audit import AuditLog
from app.models.user import User
from app.services.qr_service import QRService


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
        today = date.today()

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
                    detail=f"Student {student.full_name} is already checked in on campus today (arrived at {existing.arrival_time.strftime('%H:%M')})."
                )
            elif status_str == ArrivalStatus.PICKED_UP.value:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Student {student.full_name} has already arrived and completed pickup for today."
                )

        # 3. If a QR pass was used, consume it and verify it belongs to this student and school
        if qr_pass_id:
            qr_pass = db.query(QRPass).filter(
                QRPass.id == qr_pass_id,
                QRPass.school_id == school_id,
                QRPass.student_id == student_id
            ).first()
            if not qr_pass:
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

        # 4. Create new ArrivalRecord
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

        try:
            db.flush()
        except IntegrityError:
            db.rollback()
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Concurrent arrival recorded for {student.full_name}. Duplicate entry prevented."
            )

        # 5. Audit Log
        staff_user = db.query(User).filter(User.id == staff_user_id).first()
        staff_name = staff_user.full_name if staff_user else f"Staff #{staff_user_id}"
        event_name = "ARRIVAL_QR_CONFIRMED" if qr_pass_id else "ARRIVAL_MANUAL_CONFIRMED"

        audit_entry = AuditLog(
            school_id=school_id,
            actor_user_id=staff_user_id,
            event_type=event_name,
            target_type="Student",
            target_id=str(student.id),
            ip_address=client_ip or "127.0.0.1",
            details_json=json.dumps({
                "student_name": student.full_name,
                "admission_number": student.admission_number,
                "arrival_id": arrival.id,
                "arrival_date": str(today),
                "staff_name": staff_name,
                "qr_pass_id": qr_pass_id,
                "notes": notes
            })
        )
        db.add(audit_entry)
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
        today = date.today()
        return (
            db.query(ArrivalRecord)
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
        today = date.today()

        total_enrolled = db.query(Student).filter(
            Student.school_id == school_id,
            Student.is_active == True
        ).count()

        arrivals_today = db.query(ArrivalRecord).filter(
            ArrivalRecord.school_id == school_id,
            ArrivalRecord.arrival_date == today
        ).all()

        total_arrived = len(arrivals_today)
        on_campus_count = sum(
            1 for a in arrivals_today
            if (a.status.value if hasattr(a.status, "value") else str(a.status)) == ArrivalStatus.ON_CAMPUS.value
        )
        picked_up_count = sum(
            1 for a in arrivals_today
            if (a.status.value if hasattr(a.status, "value") else str(a.status)) == ArrivalStatus.PICKED_UP.value
        )
        not_arrived_count = max(0, total_enrolled - total_arrived)

        return {
            "total_enrolled": total_enrolled,
            "total_arrived": total_arrived,
            "on_campus_count": on_campus_count,
            "picked_up_count": picked_up_count,
            "not_arrived_count": not_arrived_count,
            "attendance_rate_pct": round((total_arrived / total_enrolled * 100), 1) if total_enrolled > 0 else 0.0
        }
