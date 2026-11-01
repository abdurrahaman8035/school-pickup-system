"""Reporting service for attendance metrics, daily gate summaries, audit logs, and CSV exports."""

import csv
from datetime import date, datetime, timezone
import io
import json
from typing import Optional, List, Dict, Any
from fastapi import HTTPException
from sqlalchemy.orm import Session
from sqlalchemy import func

from app.models.attendance import ArrivalRecord, ArrivalStatus, PickupRecord, PickupVerificationOutcome
from app.models.student import Student, ClassGroup
from app.models.user import User
from app.models.audit import AuditLog
from app.services.student_service import StudentService


class ReportingService:
    """Business logic for attendance reporting, release audits, and secure CSV exports."""

    @staticmethod
    def get_attendance_report(
        db: Session,
        school_id: int,
        start_date: Optional[date] = None,
        end_date: Optional[date] = None,
        class_id: Optional[int] = None
    ) -> Dict[str, Any]:
        """Generate structured attendance statistics and detailed records for a date range."""
        start = start_date or date.today()
        end = end_date or start

        query = db.query(ArrivalRecord).join(Student).filter(
            ArrivalRecord.school_id == school_id,
            ArrivalRecord.arrival_date >= start,
            ArrivalRecord.arrival_date <= end
        )

        if class_id:
            query = query.filter(Student.class_group_id == class_id)

        records = query.order_by(ArrivalRecord.arrival_date.desc(), ArrivalRecord.arrival_time.desc()).all()

        total_arrivals = len(records)
        picked_up_count = sum(
            1 for r in records
            if (r.status.value if hasattr(r.status, "value") else str(r.status)) == ArrivalStatus.PICKED_UP.value
        )
        on_campus_count = sum(
            1 for r in records
            if (r.status.value if hasattr(r.status, "value") else str(r.status)) == ArrivalStatus.ON_CAMPUS.value
        )

        return {
            "start_date": start,
            "end_date": end,
            "total_arrivals": total_arrivals,
            "picked_up_count": picked_up_count,
            "on_campus_count": on_campus_count,
            "records": records
        }

    @staticmethod
    def export_attendance_csv(
        db: Session,
        school_id: int,
        start_date: Optional[date] = None,
        end_date: Optional[date] = None
    ) -> str:
        """Export attendance history as CSV with spreadsheet formula injection protection."""
        report = ReportingService.get_attendance_report(db, school_id, start_date, end_date)
        records = report["records"]

        output = io.StringIO()
        writer = csv.writer(output, quoting=csv.QUOTE_MINIMAL)

        writer.writerow([
            "Arrival Date",
            "Student Name",
            "Admission Number",
            "Class",
            "Arrival Time (UTC)",
            "Recorded By Staff",
            "Current Status",
            "Check-In Method",
            "Notes"
        ])

        for a in records:
            method = "QR Pass" if a.qr_pass_id else "Manual Gate Check-In"
            status_str = a.status.value if hasattr(a.status, "value") else str(a.status)
            class_name = a.student.class_group.name if a.student.class_group else "General"
            staff_name = a.staff.full_name if a.staff else "Unknown"

            writer.writerow([
                str(a.arrival_date),
                StudentService.sanitize_csv_cell(a.student.full_name),
                StudentService.sanitize_csv_cell(a.student.admission_number),
                StudentService.sanitize_csv_cell(class_name),
                a.arrival_time.strftime("%H:%M:%S"),
                StudentService.sanitize_csv_cell(staff_name),
                status_str,
                method,
                StudentService.sanitize_csv_cell(a.notes or "")
            ])

        return output.getvalue()

    @staticmethod
    def get_pickups_report(
        db: Session,
        school_id: int,
        start_date: Optional[date] = None,
        end_date: Optional[date] = None
    ) -> List[PickupRecord]:
        """Fetch departure records for a date range in this school."""
        start = start_date or date.today()
        end = end_date or start

        return (
            db.query(PickupRecord)
            .join(ArrivalRecord)
            .join(Student)
            .filter(
                PickupRecord.school_id == school_id,
                ArrivalRecord.arrival_date >= start,
                ArrivalRecord.arrival_date <= end
            )
            .order_by(PickupRecord.pickup_time.desc())
            .all()
        )

    @staticmethod
    def export_pickups_csv(
        db: Session,
        school_id: int,
        start_date: Optional[date] = None,
        end_date: Optional[date] = None
    ) -> str:
        """Export child departure records to CSV with formula protection."""
        pickups = ReportingService.get_pickups_report(db, school_id, start_date, end_date)

        output = io.StringIO()
        writer = csv.writer(output, quoting=csv.QUOTE_MINIMAL)

        writer.writerow([
            "Date",
            "Student Name",
            "Admission Number",
            "Class",
            "Pickup Time (UTC)",
            "Authorized Collector",
            "Verification Outcome",
            "Authorizing Staff",
            "Notes"
        ])

        for p in pickups:
            collector_name = p.collector.user.full_name if p.collector and p.collector.user else "Emergency / Non-Guardian"
            class_name = p.student.class_group.name if p.student.class_group else "General"
            staff_name = p.staff.full_name if p.staff else "Unknown"
            outcome_str = p.verification_outcome.value if hasattr(p.verification_outcome, "value") else str(p.verification_outcome)

            writer.writerow([
                p.pickup_time.strftime("%Y-%m-%d"),
                StudentService.sanitize_csv_cell(p.student.full_name),
                StudentService.sanitize_csv_cell(p.student.admission_number),
                StudentService.sanitize_csv_cell(class_name),
                p.pickup_time.strftime("%H:%M:%S"),
                StudentService.sanitize_csv_cell(collector_name),
                outcome_str,
                StudentService.sanitize_csv_cell(staff_name),
                StudentService.sanitize_csv_cell(p.notes or "")
            ])

        return output.getvalue()

    @staticmethod
    def get_audit_logs(
        db: Session,
        school_id: int,
        event_type: Optional[str] = None,
        limit: int = 100
    ) -> List[AuditLog]:
        """Fetch audit log entries scoped strictly to the school."""
        query = db.query(AuditLog).filter(AuditLog.school_id == school_id)
        if event_type:
            query = query.filter(AuditLog.event_type == event_type)
        return query.order_by(AuditLog.created_at.desc()).limit(limit).all()

    @staticmethod
    def export_audit_logs_csv(
        db: Session,
        school_id: int,
        event_type: Optional[str] = None
    ) -> str:
        """Export school audit trail to CSV."""
        logs = ReportingService.get_audit_logs(db, school_id, event_type=event_type, limit=500)

        output = io.StringIO()
        writer = csv.writer(output, quoting=csv.QUOTE_MINIMAL)

        writer.writerow([
            "Timestamp (UTC)",
            "Event Type",
            "Actor Name",
            "Target Type",
            "Target ID",
            "IP Address",
            "Details JSON"
        ])

        for log in logs:
            actor_name = log.actor.full_name if log.actor else "System"
            writer.writerow([
                log.created_at.strftime("%Y-%m-%d %H:%M:%S"),
                log.event_type,
                StudentService.sanitize_csv_cell(actor_name),
                log.target_type,
                log.target_id or "",
                log.ip_address or "",
                StudentService.sanitize_csv_cell(log.details_json or "")
            ])

        return output.getvalue()
