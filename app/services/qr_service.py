"""Purpose-specific QR pass generation, token hashing, and server-side validation service."""

import base64
from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
import secrets
from typing import Optional, Tuple, List, Dict, Any
from fastapi import HTTPException, status
import segno
from sqlalchemy.orm import Session, joinedload

from app.config import get_settings
from app.models.student import Student, StudentGuardian
from app.models.user import ParentProfile, User
from app.timezone import today_lagos
from app.models.qr_pass import QRPass, QRPassPurpose, QRPassStatus
from app.models.attendance import ArrivalRecord, ArrivalStatus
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
        client_ip: Optional[str] = "127.0.0.1",
        additional_student_ids: Optional[List[int]] = None
    ) -> Tuple[QRPass, str, str]:
        """
        Generate a purpose-specific, short-lived QR pass for one or multiple selected children.
        Returns (qr_pass, raw_token, qr_data_uri).
        """
        now_utc = datetime.now(timezone.utc)

        all_target_ids: List[int] = [student_id]
        if additional_student_ids:
            for sid in additional_student_ids:
                if sid not in all_target_ids:
                    all_target_ids.append(sid)

        # 1. Batch-fetch all target students and guardian links in 2 queries (eliminating N+1 loop)
        from app.models.school import School
        student_rows = (
            db.query(Student)
            .options(joinedload(Student.school).joinedload(School.subscription))
            .filter(
                Student.id.in_(all_target_ids),
                Student.school_id == school_id,
                Student.is_active == True,
            )
            .all()
        )
        students_by_id = {st.id: st for st in student_rows}

        link_rows = (
            db.query(StudentGuardian)
            .filter(
                StudentGuardian.school_id == school_id,
                StudentGuardian.student_id.in_(all_target_ids),
                StudentGuardian.parent_id == parent_profile_id,
                StudentGuardian.is_active == True,
            )
            .all()
        )
        links_by_student_id = {lk.student_id: lk for lk in link_rows}

        verified_students: List[Student] = []
        for sid in all_target_ids:
            st = students_by_id.get(sid)
            if not st:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"Student ID {sid} record not found or inactive."
                )

            if st.school and not st.school.is_operational:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Drop-off and pickup passes are currently unavailable. Please contact your school administrator for assistance."
                )

            link = links_by_student_id.get(sid)
            if not link:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=f"You do not have an approved guardian link for {st.full_name}."
                )

            if purpose == QRPassPurpose.DROP_OFF:
                if not link.can_dropoff:
                    raise HTTPException(
                        status_code=status.HTTP_403_FORBIDDEN,
                        detail=f"You are not authorized for drop-off transactions for {st.full_name}."
                    )
            elif purpose == QRPassPurpose.PICKUP:
                if not link.is_currently_authorized_for_pickup(now_utc):
                    raise HTTPException(
                        status_code=status.HTTP_403_FORBIDDEN,
                        detail=f"You are not currently authorized to pick up {st.full_name}."
                    )
            verified_students.append(st)

        # 2. Single Active Pass Rule (1 query total instead of looping over all_target_ids):
        # Invalidate any existing ACTIVE pass for this parent and purpose that covers any of these students
        target_id_set = set(all_target_ids)
        active_passes = db.query(QRPass).filter(
            QRPass.school_id == school_id,
            QRPass.parent_id == parent_profile_id,
            QRPass.purpose == purpose,
            QRPass.status == QRPassStatus.ACTIVE
        ).all()
        for p in active_passes:
            if target_id_set.intersection(p.all_student_ids):
                p.status = QRPassStatus.REVOKED
                p.revoked_at = now_utc
                p.revocation_reason = "Superceded by newly generated pass"

        # 3. Generate high-entropy bearer token (256-bit random)
        raw_token = secrets.token_urlsafe(32)
        token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()

        # Configurable expiration window (default 2 minutes / 120s)
        expires_at = now_utc + timedelta(seconds=settings.QR_EXPIRATION_SECONDS)

        add_ids_str = ",".join(str(i) for i in all_target_ids[1:]) if len(all_target_ids) > 1 else None

        qr_pass = QRPass(
            school_id=school_id,
            parent_id=parent_profile_id,
            student_id=student_id,
            additional_student_ids=add_ids_str,
            purpose=purpose,
            token_hash=token_hash,
            status=QRPassStatus.ACTIVE,
            expires_at=expires_at
        )
        db.add(qr_pass)
        db.commit()
        db.refresh(qr_pass)

        # 4. Generate clean SVG QR code using Segno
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
        if not scanned_payload or len(scanned_payload) > 512:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Malformed or empty QR code payload."
            )

        payload_purpose, raw_token = QRService.parse_qr_payload(scanned_payload)
        now_utc = datetime.now(timezone.utc)

        if not raw_token or "\x00" in raw_token:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Malformed or empty QR code payload."
            )

        token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
        qr_pass = (
            db.query(QRPass)
            .options(
                joinedload(QRPass.parent).joinedload(ParentProfile.user),
            )
            .filter(QRPass.token_hash == token_hash)
            .first()
        )

        if not qr_pass or not secrets.compare_digest(qr_pass.token_hash, token_hash):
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

        parent_photo_url = parent_user.parent_profile.photo_url if parent_user.parent_profile else None
        today = today_lagos()

        # 6. Re-check current guardian authorization in database for ALL students in this pass (batched)
        all_sids = qr_pass.all_student_ids
        students_info: List[Dict[str, Any]] = []
        alert_dispatched = False
        alert_messages: List[str] = []
        primary_link = None
        primary_arrival = None

        students_map = {}
        links_map = {}
        arrivals_map = {}
        if all_sids:
            students_rows = (
                db.query(Student)
                .options(joinedload(Student.class_group))
                .filter(
                    Student.id.in_(all_sids),
                    Student.school_id == scanner_school_id,
                )
                .all()
            )
            students_map = {st.id: st for st in students_rows}

            link_rows = (
                db.query(StudentGuardian)
                .filter(
                    StudentGuardian.school_id == qr_pass.school_id,
                    StudentGuardian.student_id.in_(all_sids),
                    StudentGuardian.parent_id == qr_pass.parent_id,
                    StudentGuardian.is_active == True,
                )
                .all()
            )
            links_map = {lk.student_id: lk for lk in link_rows}

            arrival_rows = (
                db.query(ArrivalRecord)
                .filter(
                    ArrivalRecord.school_id == qr_pass.school_id,
                    ArrivalRecord.student_id.in_(all_sids),
                    ArrivalRecord.arrival_date == today,
                )
                .all()
            )
            arrivals_map = {ar.student_id: ar for ar in arrival_rows}

        for sid in all_sids:
            st = students_map.get(sid)
            if not st:
                continue

            link = links_map.get(sid)

            if not link:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=f"Guardian authorization link is no longer active for student {st.full_name}."
                )

            if to_str(expected_purpose) == to_str(QRPassPurpose.PICKUP) and not link.is_currently_authorized_for_pickup(now_utc):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=f"Guardian pickup authorization for {st.full_name} has expired or was revoked."
                )

            if sid == qr_pass.student_id:
                primary_link = link

            # Check attendance today
            arr = arrivals_map.get(sid)
            if sid == qr_pass.student_id:
                primary_arrival = arr

            st_status = to_str(arr.status) if arr else "NOT_ARRIVED"

            # Alert class teacher if this is a pickup pass scanned at the gate
            if to_str(expected_purpose) == to_str(QRPassPurpose.PICKUP):
                try:
                    from app.services.guardian_service import GuardianService
                    GuardianService.create_or_get_gate_alert(
                        db=db,
                        school_id=qr_pass.school_id,
                        student_id=st.id,
                        collector_name=parent_user.full_name,
                        collector_relationship=to_str(link.relationship_type),
                        collector_parent_id=qr_pass.parent_id,
                        collector_photo_url=parent_photo_url,
                        qr_pass_id=qr_pass.id
                    )
                    class_lbl = st.class_group.name if st.class_group else "Class"
                    alert_dispatched = True
                    alert_messages.append(f"{st.full_name} ({class_lbl})")
                except Exception as e:
                    logger.error("Failed to trigger gate dispatch alert for %s: %s", st.id, e)

            students_info.append({
                "id": st.id,
                "student_id": st.id,
                "student_name": st.full_name,
                "first_name": st.first_name,
                "student_admission": st.admission_number,
                "class_name": st.class_group.name if st.class_group else "General",
                "photo_url": st.photo_url,
                "attendance_status": st_status
            })

        if not primary_link and students_info:
            primary_link = db.query(StudentGuardian).filter(
                StudentGuardian.school_id == qr_pass.school_id,
                StudentGuardian.student_id == students_info[0]["id"],
                StudentGuardian.parent_id == qr_pass.parent_id,
                StudentGuardian.is_active == True
            ).first()

        student = qr_pass.student
        on_campus_status = to_str(primary_arrival.status) if primary_arrival else "NOT_ARRIVED"
        student_photo_url = student.photo_url

        if len(students_info) > 1:
            combined_names = " & ".join(s["student_name"] for s in students_info)
            combined_admissions = ", ".join(s["student_admission"] for s in students_info)
            combined_classes = ", ".join(s["class_name"] for s in students_info)
        else:
            combined_names = student.full_name
            combined_admissions = student.admission_number
            combined_classes = student.class_group.name if student.class_group else "Unassigned"

        alert_message = f"Classroom teacher alerted for {', '.join(alert_messages)} to release to gate." if alert_messages else None

        return QRPassValidationResult(
            is_valid=True,
            qr_pass_id=qr_pass.id,
            purpose=to_str(qr_pass.purpose),
            school_id=qr_pass.school_id,
            student_id=student.id,
            student_name=combined_names,
            student_admission=combined_admissions,
            class_name=combined_classes,
            parent_id=qr_pass.parent_id,
            parent_name=parent_user.full_name,
            parent_phone=parent_user.phone_number,
            relationship=to_str(primary_link.relationship_type) if primary_link else "Guardian",
            can_pickup=primary_link.can_pickup if primary_link else False,
            can_dropoff=primary_link.can_dropoff if primary_link else False,
            restrictions_note=primary_link.restrictions_note if primary_link else None,
            on_campus_status=on_campus_status,
            arrival_record_id=primary_arrival.id if primary_arrival else None,
            parent_photo_url=parent_photo_url,
            student_photo_url=student_photo_url,
            alert_dispatched=alert_dispatched,
            alert_message=alert_message,
            students=students_info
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
