"""Reporting service for attendance metrics, daily gate summaries, audit logs, and CSV exports."""

import csv
from datetime import date, datetime, timezone
import io
import json
from typing import Optional, List, Dict, Any
from fastapi import HTTPException
from sqlalchemy.orm import Session, joinedload, selectinload
from sqlalchemy import func

from app.models.attendance import ArrivalRecord, ArrivalStatus, PickupRecord, PickupVerificationOutcome
from app.models.student import Student, ClassGroup, StudentGuardian
from app.models.user import ParentProfile, User
from app.services.student_service import StudentService
from app.timezone import format_lagos, today_lagos


class ReportingService:
    """Business logic for attendance reporting, release audits, and secure CSV exports."""

    @staticmethod
    def get_attendance_report(
        db: Session,
        school_id: int,
        start_date: Optional[date] = None,
        end_date: Optional[date] = None,
        class_id: Optional[int] = None,
        status: Optional[str] = None
    ) -> Dict[str, Any]:
        """Generate structured attendance statistics and detailed records for a date range with campus status filtering."""
        start = start_date or today_lagos()
        end = end_date or start

        query = (
            db.query(ArrivalRecord)
            .options(
                joinedload(ArrivalRecord.student).joinedload(Student.class_group),
                joinedload(ArrivalRecord.student)
                .selectinload(Student.guardian_links)
                .joinedload(StudentGuardian.parent)
                .joinedload(ParentProfile.user),
                joinedload(ArrivalRecord.staff),
                joinedload(ArrivalRecord.pickup_record),
            )
            .join(Student)
            .filter(
                ArrivalRecord.school_id == school_id,
                ArrivalRecord.arrival_date >= start,
                ArrivalRecord.arrival_date <= end
            )
        )

        if class_id:
            query = query.filter(Student.class_group_id == class_id)

        all_records = query.order_by(ArrivalRecord.arrival_date.desc(), ArrivalRecord.arrival_time.desc()).all()

        total_arrivals = len(all_records)
        picked_up_count = sum(
            1 for r in all_records
            if (r.status.value if hasattr(r.status, "value") else str(r.status)) == ArrivalStatus.PICKED_UP.value
        )
        on_campus_count = sum(
            1 for r in all_records
            if (r.status.value if hasattr(r.status, "value") else str(r.status)) == ArrivalStatus.ON_CAMPUS.value
        )

        # Filter by campus presence status if specified
        normalized_status = (status or "").strip().upper()
        if normalized_status == "ON_CAMPUS":
            records = [
                r for r in all_records
                if (r.status.value if hasattr(r.status, "value") else str(r.status)) == ArrivalStatus.ON_CAMPUS.value
            ]
        elif normalized_status in ["OTHERWISE", "PICKED_UP", "DEPARTED", "OFF_CAMPUS"]:
            records = [
                r for r in all_records
                if (r.status.value if hasattr(r.status, "value") else str(r.status)) != ArrivalStatus.ON_CAMPUS.value
            ]
        else:
            records = all_records

        return {
            "start_date": start,
            "end_date": end,
            "selected_status": normalized_status or None,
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
        end_date: Optional[date] = None,
        class_id: Optional[int] = None,
        status: Optional[str] = None
    ) -> str:
        """Export attendance history as CSV with spreadsheet formula injection protection."""
        report = ReportingService.get_attendance_report(db, school_id, start_date, end_date, class_id=class_id, status=status)
        records = report["records"]

        output = io.StringIO()
        writer = csv.writer(output, quoting=csv.QUOTE_MINIMAL)

        writer.writerow([
            "Arrival Date",
            "Student Name",
            "Admission Number",
            "Class",
            "Arrival Time (Africa/Lagos)",
            "Recorded By Staff",
            "Current Status",
            "Check-In Method",
            "Guardian(s) Contact"
        ])

        for a in records:
            method = "QR Pass" if a.qr_pass_id else "Manual Gate Check-In"
            status_str = a.status.value if hasattr(a.status, "value") else str(a.status)
            class_name = a.student.class_group.name if a.student.class_group else "General"
            staff_name = a.staff.full_name if a.staff else "Unknown"
            guardian_contacts = []
            for link in (a.student.guardian_links if a.student else []):
                if link.is_active and link.parent and link.parent.user:
                    rel = link.relationship_type.value if hasattr(link.relationship_type, "value") else str(link.relationship_type)
                    phone = f" ({link.parent.user.phone_number})" if link.parent.user.phone_number else ""
                    guardian_contacts.append(f"{link.parent.user.full_name} [{rel}]{phone}")

            writer.writerow([
                str(a.arrival_date),
                StudentService.sanitize_csv_cell(a.student.full_name),
                StudentService.sanitize_csv_cell(a.student.admission_number),
                StudentService.sanitize_csv_cell(class_name),
                format_lagos(a.arrival_time, "%I:%M:%S %p"),
                StudentService.sanitize_csv_cell(staff_name),
                status_str,
                method,
                StudentService.sanitize_csv_cell("; ".join(guardian_contacts) if guardian_contacts else "None linked")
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
        start = start_date or today_lagos()
        end = end_date or start

        return (
            db.query(PickupRecord)
            .options(
                joinedload(PickupRecord.student).joinedload(Student.class_group),
                joinedload(PickupRecord.collector).joinedload(ParentProfile.user),
                joinedload(PickupRecord.staff),
            )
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
            "Pickup Time (Africa/Lagos)",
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
                format_lagos(p.pickup_time, "%Y-%m-%d"),
                StudentService.sanitize_csv_cell(p.student.full_name),
                StudentService.sanitize_csv_cell(p.student.admission_number),
                StudentService.sanitize_csv_cell(class_name),
                format_lagos(p.pickup_time, "%H:%M:%S"),
                StudentService.sanitize_csv_cell(collector_name),
                outcome_str,
                StudentService.sanitize_csv_cell(staff_name),
                StudentService.sanitize_csv_cell(p.notes or "")
            ])

        return output.getvalue()
