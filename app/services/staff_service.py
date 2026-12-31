"""Staff management service for school administrators."""

import csv
import io
import json
import os
import re
import time
import uuid
from collections import defaultdict
from datetime import date, datetime, timezone
from typing import List, Optional, Dict, Any, Tuple
from fastapi import HTTPException, status
from sqlalchemy import or_
from sqlalchemy.orm import Session, joinedload, selectinload

from app.models.user import User, UserRole, StaffProfile, StaffClassAssignment, ParentProfile
from app.models.student import Student, ClassGroup, StudentGuardian, GuardianRelationshipType
from app.models.attendance import ArrivalRecord, PickupRecord, ArrivalStatus, PickupVerificationOutcome
from app.models.gate_alert import GateAlert
from app.models.school import School
from app.security.hashing import hash_password
from app.services.student_service import sanitize_csv_field
from app.timezone import format_lagos, lagos_day_start_utc, to_lagos, today_lagos


class StaffService:
    """Business logic for school staff account administration and role management."""

    ALLOWED_PHOTO_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
    MAX_PHOTO_SIZE_BYTES = 5 * 1024 * 1024  # 5 MB

    @staticmethod
    async def save_uploaded_staff_photo(
        file: Any,
        prefix: str = "staff"
    ) -> Tuple[Optional[str], Optional[str]]:
        """Validate and persist uploaded staff photograph to app/static/uploads/staff/."""
        if not file or not getattr(file, "filename", None):
            return None, None

        filename = file.filename.strip()
        if not filename:
            return None, None

        ext = os.path.splitext(filename)[1].lower()
        if ext not in StaffService.ALLOWED_PHOTO_EXTENSIONS:
            allowed_str = ", ".join(sorted(StaffService.ALLOWED_PHOTO_EXTENSIONS))
            return None, f"Unsupported image format '{ext}'. Allowed: {allowed_str}"

        # Read contents (handles async or sync)
        if hasattr(file, "read"):
            import inspect
            if inspect.iscoroutinefunction(file.read):
                content = await file.read()
            else:
                content = file.read()
        else:
            return None, "Invalid file upload object."

        if len(content) > StaffService.MAX_PHOTO_SIZE_BYTES:
            return None, "Staff photo exceeds maximum allowed size of 5MB."

        from app.security.validators import validate_uploaded_file_bytes, verify_safe_target_path
        validation_err = validate_uploaded_file_bytes(
            filename=filename,
            content=content,
            allowed_extensions=StaffService.ALLOWED_PHOTO_EXTENSIONS,
            max_size_bytes=StaffService.MAX_PHOTO_SIZE_BYTES,
            max_size_label="5MB",
            item_label="Staff photo"
        )
        if validation_err:
            return None, validation_err

        static_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), "static", "uploads", "staff")
        os.makedirs(static_dir, exist_ok=True)

        safe_prefix = re.sub(r"[^A-Za-z0-9]", "_", prefix.strip()).strip("_").lower() or "staff"
        unique_name = f"photo_{safe_prefix}_{uuid.uuid4().hex[:8]}{ext}"
        target_path = os.path.join(static_dir, unique_name)

        if not verify_safe_target_path(static_dir, target_path):
            return None, "Invalid file path."

        with open(target_path, "wb") as f_out:
            f_out.write(content)

        return f"/static/uploads/staff/{unique_name}", None

    @staticmethod
    def list_school_staff(db: Session, school_id: int, active_only: bool = False) -> List[User]:
        """List staff and admin accounts belonging strictly to this school."""
        query = (
            db.query(User)
            .options(
                joinedload(User.staff_profile).joinedload(StaffProfile.assigned_class),
                joinedload(User.staff_profile)
                .selectinload(StaffProfile.class_assignments)
                .joinedload(StaffClassAssignment.class_group),
            )
            .filter(
                User.school_id == school_id,
                User.role.in_([UserRole.STAFF, UserRole.SCHOOL_ADMIN])
            )
        )
        if active_only:
            query = query.filter(User.is_active == True)
        return query.order_by(User.role, User.last_name, User.first_name).all()

    @staticmethod
    def create_staff_user(
        db: Session,
        school_id: int,
        creator_admin_id: int,
        email: str,
        password: str,
        first_name: str,
        last_name: str,
        phone_number: Optional[str] = None,
        role: UserRole = UserRole.STAFF,
        assigned_class_id: Optional[int] = None,
        assigned_class_ids: Optional[List[int]] = None,
        photo_url: Optional[str] = None,
        client_ip: Optional[str] = None
    ) -> User:
        """Create a new staff member or school administrator for this school with single or multiple class assignments."""
        school = db.query(School).filter(School.id == school_id).first()
        if school and not school.is_operational:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Your subscription plan has expired. You need to subscribe again to add staff."
            )

        norm_email = email.strip().lower()

        # Check plan staff capacity limit
        sub = school.subscription if school else None
        max_staff = sub.plan.max_staff if sub and sub.plan else None
        if max_staff is not None and max_staff > 0:
            current_staff = db.query(User).filter(
                User.school_id == school_id,
                User.role.in_([UserRole.STAFF, UserRole.SCHOOL_ADMIN])
            ).count()
            if current_staff >= max_staff:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"You have reached your plan staff capacity limit of {max_staff} staff members. Please upgrade your subscription plan to add more staff."
                )

        # Check unique email across system
        existing = db.query(User).filter(User.email == norm_email).first()
        if existing:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"An account with email {norm_email} already exists."
            )

        if len(password) < 8:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Password must be at least 8 characters long."
            )

        # Resolve list of class IDs (support multiple and single fallback)
        resolved_class_ids: List[int] = []
        if assigned_class_ids is not None:
            resolved_class_ids = [int(cid) for cid in assigned_class_ids if str(cid).strip().isdigit()]
        elif assigned_class_id is not None:
            resolved_class_ids = [int(assigned_class_id)]

        # Deduplicate preserving order
        deduped = []
        seen = set()
        for cid in resolved_class_ids:
            if cid not in seen:
                seen.add(cid)
                deduped.append(cid)
        resolved_class_ids = deduped

        # Validate tenant isolation for all assigned classes
        if resolved_class_ids:
            valid_classes = db.query(ClassGroup).filter(
                ClassGroup.id.in_(resolved_class_ids),
                ClassGroup.school_id == school_id
            ).all()
            if len(valid_classes) != len(resolved_class_ids):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Assigned class group not found in this school."
                )

        new_user = User(
            school_id=school_id,
            email=norm_email,
            hashed_password=hash_password(password),
            first_name=first_name.strip(),
            last_name=last_name.strip(),
            phone_number=phone_number.strip() if phone_number else None,
            role=role,
            is_active=True,
            is_verified=True
        )
        db.add(new_user)
        db.flush()

        primary_class_id = resolved_class_ids[0] if resolved_class_ids else None

        # Create staff profile
        staff_prof = StaffProfile(
            user_id=new_user.id,
            employee_id=f"STF-{school_id}-{new_user.id:03d}",
            department="Operations",
            can_scan_qr=True,
            can_manual_release=True,
            photo_url=photo_url,
            assigned_class_id=primary_class_id
        )
        db.add(staff_prof)
        db.flush()

        # Insert multi-class assignments
        for cid in resolved_class_ids:
            assign = StaffClassAssignment(
                school_id=school_id,
                staff_profile_id=staff_prof.id,
                class_group_id=cid
            )
            db.add(assign)

        db.commit()
        db.refresh(new_user)
        return new_user

    @staticmethod
    def update_staff_assignment(
        db: Session,
        school_id: int,
        target_user_id: int,
        assigned_class_id: Optional[int] = None,
        assigned_class_ids: Optional[List[int]] = None,
        role: Optional[UserRole] = None,
        phone_number: Optional[str] = None
    ) -> User:
        """Assign or unassign an existing staff member to one or multiple classes for child release alerts."""
        target = db.query(User).filter(
            User.id == target_user_id,
            User.school_id == school_id
        ).first()

        if not target:
            raise HTTPException(status_code=404, detail="Staff account not found in your school.")

        # Resolve list of class IDs
        resolved_class_ids: List[int] = []
        if assigned_class_ids is not None:
            resolved_class_ids = [int(cid) for cid in assigned_class_ids if str(cid).strip().isdigit()]
        elif assigned_class_id is not None:
            resolved_class_ids = [int(assigned_class_id)]

        # Deduplicate
        deduped = []
        seen = set()
        for cid in resolved_class_ids:
            if cid not in seen:
                seen.add(cid)
                deduped.append(cid)
        resolved_class_ids = deduped

        if resolved_class_ids:
            valid_classes = db.query(ClassGroup).filter(
                ClassGroup.id.in_(resolved_class_ids),
                ClassGroup.school_id == school_id
            ).all()
            if len(valid_classes) != len(resolved_class_ids):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Assigned class group not found in this school."
                )

        primary_class_id = resolved_class_ids[0] if resolved_class_ids else None

        if not target.staff_profile:
            staff_prof = StaffProfile(
                user_id=target.id,
                employee_id=f"STF-{school_id}-{target.id:03d}",
                department="Operations",
                can_scan_qr=True,
                can_manual_release=True,
                assigned_class_id=primary_class_id
            )
            db.add(staff_prof)
            db.flush()
        else:
            target.staff_profile.assigned_class_id = primary_class_id

        # Update staff_class_assignments
        db.query(StaffClassAssignment).filter(
            StaffClassAssignment.staff_profile_id == target.staff_profile.id
        ).delete()

        for cid in resolved_class_ids:
            assign = StaffClassAssignment(
                school_id=school_id,
                staff_profile_id=target.staff_profile.id,
                class_group_id=cid
            )
            db.add(assign)

        if role:
            target.role = role
        if phone_number is not None:
            target.phone_number = phone_number.strip() if phone_number else None

        db.commit()
        db.refresh(target)
        return target

    @staticmethod
    def get_staff_profile_detail(db: Session, school_id: int, user_id: int) -> Optional[Dict[str, Any]]:
        """Fetch complete staff profile details including assigned classes and operational activity stats."""
        staff_user = db.query(User).filter(
            User.id == user_id,
            User.school_id == school_id,
            User.role.in_([UserRole.STAFF, UserRole.SCHOOL_ADMIN])
        ).first()

        if not staff_user:
            return None

        # Ensure staff_profile exists
        if not staff_user.staff_profile:
            sp = StaffProfile(
                user_id=staff_user.id,
                employee_id=f"STF-{school_id}-{staff_user.id:03d}",
                department="Operations",
                can_scan_qr=True,
                can_manual_release=True
            )
            db.add(sp)
            db.commit()
            db.refresh(staff_user)

        # Operational metrics
        total_arrivals = db.query(ArrivalRecord).filter(
            ArrivalRecord.school_id == school_id,
            ArrivalRecord.staff_id == user_id
        ).count()

        total_pickups = db.query(PickupRecord).filter(
            PickupRecord.school_id == school_id,
            PickupRecord.staff_id == user_id
        ).count()

        # Recent gate transaction scans (eager-loaded to eliminate N+1)
        recent_arrivals = (
            db.query(ArrivalRecord)
            .options(joinedload(ArrivalRecord.student))
            .filter(
                ArrivalRecord.school_id == school_id,
                ArrivalRecord.staff_id == user_id
            )
            .order_by(ArrivalRecord.arrival_date.desc(), ArrivalRecord.arrival_time.desc())
            .limit(10)
            .all()
        )

        recent_pickups = (
            db.query(PickupRecord)
            .options(
                joinedload(PickupRecord.student),
                joinedload(PickupRecord.collector).joinedload(ParentProfile.user),
            )
            .filter(
                PickupRecord.school_id == school_id,
                PickupRecord.staff_id == user_id
            )
            .order_by(PickupRecord.pickup_time.desc())
            .limit(10)
            .all()
        )

        all_classes = (
            db.query(ClassGroup)
            .filter(ClassGroup.school_id == school_id)
            .order_by(ClassGroup.name.asc())
            .all()
        )

        return {
            "user": staff_user,
            "staff_profile": staff_user.staff_profile,
            "photo_url": staff_user.staff_profile.photo_url if staff_user.staff_profile else None,
            "assigned_classes": staff_user.staff_profile.assigned_classes_list,
            "assigned_class_ids": staff_user.staff_profile.assigned_class_ids,
            "all_classes": all_classes,
            "stats": {
                "total_arrivals": total_arrivals,
                "total_pickups": total_pickups,
                "total_scans": total_arrivals + total_pickups
            },
            "recent_arrivals": recent_arrivals,
            "recent_pickups": recent_pickups
        }

    @staticmethod
    def update_staff_profile(
        db: Session,
        school_id: int,
        target_user_id: int,
        first_name: str,
        last_name: str,
        phone_number: Optional[str] = None,
        role: Optional[UserRole] = None,
        department: Optional[str] = None,
        employee_id: Optional[str] = None,
        can_scan_qr: bool = True,
        can_manual_release: bool = True,
        can_approve_emergency: bool = False,
        assigned_class_ids: Optional[List[int]] = None,
        photo_url: Optional[str] = None,
        remove_photo: bool = False
    ) -> User:
        """Update staff personal details, operational profile permissions, picture, and multi-class assignments."""
        target = db.query(User).filter(
            User.id == target_user_id,
            User.school_id == school_id
        ).first()

        if not target:
            raise HTTPException(status_code=404, detail="Staff account not found in your school.")

        target.first_name = first_name.strip()
        target.last_name = last_name.strip()
        if phone_number is not None:
            target.phone_number = phone_number.strip() if phone_number else None
        if role:
            target.role = role

        if not target.staff_profile:
            target.staff_profile = StaffProfile(
                user_id=target.id,
                employee_id=employee_id or f"STF-{school_id}-{target.id:03d}",
                department=department or "Operations",
                can_scan_qr=can_scan_qr,
                can_manual_release=can_manual_release,
                can_approve_emergency=can_approve_emergency,
                photo_url=photo_url
            )
            db.add(target.staff_profile)
            db.flush()
        else:
            if employee_id is not None:
                target.staff_profile.employee_id = employee_id.strip() if employee_id else None
            if department is not None:
                target.staff_profile.department = department.strip() if department else None
            target.staff_profile.can_scan_qr = can_scan_qr
            target.staff_profile.can_manual_release = can_manual_release
            target.staff_profile.can_approve_emergency = can_approve_emergency

            if remove_photo:
                target.staff_profile.photo_url = None
            elif photo_url is not None:
                target.staff_profile.photo_url = photo_url

        # Update assigned classes if provided
        if assigned_class_ids is not None:
            resolved_class_ids = [int(cid) for cid in assigned_class_ids if str(cid).strip().isdigit()]
            deduped = []
            seen = set()
            for cid in resolved_class_ids:
                if cid not in seen:
                    seen.add(cid)
                    deduped.append(cid)
            resolved_class_ids = deduped

            if resolved_class_ids:
                valid_classes = db.query(ClassGroup).filter(
                    ClassGroup.id.in_(resolved_class_ids),
                    ClassGroup.school_id == school_id
                ).all()
                if len(valid_classes) != len(resolved_class_ids):
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail="Assigned class group not found in this school."
                    )

            primary_class_id = resolved_class_ids[0] if resolved_class_ids else None
            target.staff_profile.assigned_class_id = primary_class_id

            db.query(StaffClassAssignment).filter(
                StaffClassAssignment.staff_profile_id == target.staff_profile.id
            ).delete()

            for cid in resolved_class_ids:
                assign = StaffClassAssignment(
                    school_id=school_id,
                    staff_profile_id=target.staff_profile.id,
                    class_group_id=cid
                )
                db.add(assign)

        db.commit()
        db.refresh(target)
        return target

    @staticmethod
    def delete_staff_user(
        db: Session,
        school_id: int,
        target_user_id: int,
        admin_user_id: int
    ) -> Tuple[bool, str]:
        """Delete or safely retire a staff member account enforcing tenant security and audit integrity."""
        if target_user_id == admin_user_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="You cannot delete your own logged-in administrator account."
            )

        target = db.query(User).filter(
            User.id == target_user_id,
            User.school_id == school_id
        ).first()

        if not target:
            raise HTTPException(status_code=404, detail="Staff account not found.")

        # Check if user has recorded gate transactions (ArrivalRecord or PickupRecord)
        arrivals_count = db.query(ArrivalRecord).filter(ArrivalRecord.staff_id == target_user_id).count()
        pickups_count = db.query(PickupRecord).filter(PickupRecord.staff_id == target_user_id).count()

        full_name = target.full_name

        if arrivals_count > 0 or pickups_count > 0:
            # Safely deactivate account and revoke access to protect historical gate audit logs
            target.is_active = False
            if target.staff_profile:
                db.query(StaffClassAssignment).filter(
                    StaffClassAssignment.staff_profile_id == target.staff_profile.id
                ).delete()
                target.staff_profile.assigned_class_id = None
                target.staff_profile.can_scan_qr = False
                target.staff_profile.can_manual_release = False
                target.staff_profile.can_approve_emergency = False
            db.commit()
            return True, f"Staff account {full_name} has existing audit records; access has been deactivated and class assignments removed."
        else:
            if target.staff_profile:
                db.query(StaffClassAssignment).filter(
                    StaffClassAssignment.staff_profile_id == target.staff_profile.id
                ).delete()
                db.delete(target.staff_profile)
            db.delete(target)
            db.commit()
            return True, f"Staff account {full_name} was deleted successfully."

    @staticmethod
    def toggle_staff_status(
        db: Session,
        school_id: int,
        target_user_id: int,
        admin_user_id: int,
        client_ip: Optional[str] = None
    ) -> User:
        """Activate or deactivate a staff member."""
        if target_user_id == admin_user_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Administrators cannot deactivate their own account."
            )

        target = db.query(User).filter(
            User.id == target_user_id,
            User.school_id == school_id
        ).first()

        if not target:
            raise HTTPException(status_code=404, detail="Staff account not found in your school.")

        target.is_active = not target.is_active

        db.commit()
        db.refresh(target)
        return target

    @staticmethod
    def export_staff_csv(db: Session, school_id: int) -> str:
        """Export all authorized staff and school admins for a school to CSV."""
        staff_members = StaffService.list_school_staff(db, school_id)
        output = io.StringIO()
        writer = csv.writer(output, quoting=csv.QUOTE_MINIMAL, lineterminator="\n")

        writer.writerow([
            "Staff ID", "First Name", "Last Name", "Email", "Phone Number",
            "Role", "Assigned Class", "Status"
        ])

        for u in staff_members:
            if u.staff_profile and u.staff_profile.assigned_classes_list:
                assigned_class_name = ", ".join([c.name for c in u.staff_profile.assigned_classes_list])
            elif u.staff_profile and u.staff_profile.assigned_class:
                assigned_class_name = u.staff_profile.assigned_class.name
            else:
                assigned_class_name = "General / All Classes"
            role_display = (
                "School Administrator"
                if (u.role.value == "SCHOOL_ADMIN" if hasattr(u.role, "value") else str(u.role) == "SCHOOL_ADMIN")
                else "Gate Operator"
            )
            writer.writerow([
                u.id,
                sanitize_csv_field(u.first_name),
                sanitize_csv_field(u.last_name),
                sanitize_csv_field(u.email),
                sanitize_csv_field(u.phone_number or ""),
                role_display,
                sanitize_csv_field(assigned_class_name),
                "Active" if u.is_active else "Deactivated"
            ])

        return output.getvalue()

    @staticmethod
    def generate_sample_csv_template() -> str:
        """
        Generate a sample/demo CSV template that administrators can download,
        review, or upload for bulk staff registration.
        """
        output = io.StringIO()
        writer = csv.writer(output, lineterminator="\n")
        writer.writerow(["first_name", "last_name", "email", "phone_number", "role", "assigned_class", "initial_password"])
        writer.writerow(["Ibrahim", "Musa", "demo.musa@sample-school.sch.ng", "+2348011223344", "STAFF", "General / Gate", "Password123!"])
        writer.writerow(["Ngozi", "Eze", "demo.ngozi@sample-school.sch.ng", "+2348022334455", "STAFF", "Primary 1 Gold", "Password123!"])
        writer.writerow(["Babatunde", "Adeleke", "demo.babatunde@sample-school.sch.ng", "+2348033445566", "STAFF", "Primary 2 Diamond", "Password123!"])
        writer.writerow(["Folake", "Alabi", "demo.folake@sample-school.sch.ng", "+2348044556677", "SCHOOL_ADMIN", "", "Password123!"])
        return output.getvalue()

    @staticmethod
    def import_staff_csv(
        db: Session,
        school_id: int,
        actor_user_id: int,
        file_bytes: bytes,
        auto_create_classes: bool = True,
        client_ip: Optional[str] = "127.0.0.1"
    ) -> dict:
        """
        Bulk import staff accounts from CSV content.
        Validates columns, checks subscription staff quota, checks email uniqueness,
        resolves or auto-creates classroom assignments, and provisions staff profiles.
        """
        school = db.query(School).filter(School.id == school_id).first()
        if school and not school.is_operational:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Your subscription plan has expired. You need to subscribe again to import staff."
            )

        if not file_bytes:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Uploaded CSV file is empty. Please select a valid file."
            )

        # 1. Decode bytes handling UTF-8 (with/without BOM) or fallback
        try:
            content = file_bytes.decode("utf-8-sig")
        except UnicodeDecodeError:
            try:
                content = file_bytes.decode("latin-1")
            except UnicodeDecodeError:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Invalid file encoding. Please ensure the CSV is encoded in UTF-8."
                )

        reader = csv.reader(io.StringIO(content))
        rows = list(reader)
        if not rows:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Uploaded CSV file contains no data."
            )

        # 2. Parse & map headers
        raw_headers = rows[0]
        headers = [h.strip().lower() for h in raw_headers]
        header_map = {}

        for idx, h in enumerate(headers):
            clean_h = h.replace(" ", "_").replace("-", "_")
            if clean_h in ("first_name", "firstname", "first", "given_name"):
                header_map["first_name"] = idx
            elif clean_h in ("last_name", "lastname", "last", "surname"):
                header_map["last_name"] = idx
            elif clean_h in ("email", "email_address", "emailaddress"):
                header_map["email"] = idx
            elif clean_h in ("phone_number", "phone", "mobile", "telephone", "phonenumber"):
                header_map["phone_number"] = idx
            elif clean_h in ("role", "staff_role", "assigned_role", "user_role"):
                header_map["role"] = idx
            elif clean_h in ("assigned_class", "class", "classroom", "class_name", "grade"):
                header_map["assigned_class"] = idx
            elif clean_h in ("initial_password", "password", "temp_password", "pwd"):
                header_map["initial_password"] = idx

        for req_col in ("first_name", "last_name", "email"):
            if req_col not in header_map:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"CSV header is missing required column '{req_col}'. Required columns: first_name, last_name, email."
                )

        # 3. Check subscription capacity
        sub = school.subscription if school else None
        max_staff = sub.plan.max_staff if sub and sub.plan else None
        current_count = db.query(User).filter(
            User.school_id == school_id,
            User.role.in_([UserRole.STAFF, UserRole.SCHOOL_ADMIN])
        ).count()

        # 4. Fetch existing records for duplicate check
        existing_emails = {
            e[0].lower() for e in db.query(User.email).all()
        }
        classes_by_name = {
            c.name.strip().lower(): c for c in db.query(ClassGroup).filter(ClassGroup.school_id == school_id).all()
        }

        # 5. Row-by-row validation
        errors = []
        parsed_staff = []
        seen_emails = set()

        for row_idx, row in enumerate(rows[1:], start=2):
            if not any(field.strip() for field in row):
                continue  # Skip trailing blank lines

            def get_field(col_name: str) -> str:
                idx = header_map.get(col_name)
                return row[idx].strip() if idx is not None and idx < len(row) else ""

            first_name = get_field("first_name")
            last_name = get_field("last_name")
            raw_email = get_field("email")
            phone_number = get_field("phone_number") or None
            raw_role = get_field("role")
            raw_class = get_field("assigned_class")
            raw_password = get_field("initial_password")

            if not first_name:
                errors.append(f"Row {row_idx}: First name is missing.")
                continue
            if not last_name:
                errors.append(f"Row {row_idx}: Last name is missing.")
                continue
            if not raw_email or "@" not in raw_email:
                errors.append(f"Row {row_idx}: Valid email address is missing.")
                continue

            clean_email = raw_email.lower()
            if clean_email in seen_emails:
                errors.append(f"Row {row_idx}: Duplicate email '{clean_email}' within the CSV file.")
                continue
            seen_emails.add(clean_email)

            if clean_email in existing_emails:
                errors.append(f"Row {row_idx}: Email '{clean_email}' is already registered in the system.")
                continue

            # Password
            password = raw_password if raw_password else "Password123!"
            if len(password) < 8:
                errors.append(f"Row {row_idx} ({clean_email}): Password must be at least 8 characters long.")
                continue

            # Role
            role = UserRole.STAFF
            if raw_role:
                r_clean = raw_role.strip().upper().replace(" ", "_")
                if r_clean in ("SCHOOL_ADMIN", "ADMIN", "ADMINISTRATOR", "SCHOOL_ADMINISTRATOR"):
                    role = UserRole.SCHOOL_ADMIN
                elif r_clean in ("STAFF", "GATE_OPERATOR", "TEACHER", "OPERATOR"):
                    role = UserRole.STAFF

            parsed_staff.append({
                "first_name": first_name,
                "last_name": last_name,
                "email": clean_email,
                "phone_number": phone_number,
                "role": role,
                "assigned_class": raw_class or None,
                "password": password,
                "row_idx": row_idx
            })

        if errors:
            detail_msg = f"Validation failed ({len(errors)} error{'s' if len(errors) > 1 else ''}): " + "; ".join(errors[:4])
            if len(errors) > 4:
                detail_msg += f" ... and {len(errors) - 4} more error(s)."
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=detail_msg
            )

        if not parsed_staff:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="No valid staff rows found in the CSV file to import."
            )

        # Capacity limit enforcement
        if max_staff is not None and max_staff > 0 and (current_count + len(parsed_staff) > max_staff):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Import would exceed your plan capacity limit of {max_staff} staff members. Currently {current_count} registered; attempting to import {len(parsed_staff)}."
            )

        # 6. Resolve classes and insert staff accounts
        new_users = []
        for item in parsed_staff:
            class_id = None
            raw_c = item["assigned_class"]
            if raw_c:
                c_key = raw_c.strip().lower()
                if c_key in classes_by_name:
                    class_id = classes_by_name[c_key].id
                elif auto_create_classes and c_key not in (
                    "general", "gate", "none", "all", "all classes", "general / gate",
                    "general / all classes", "general gate", "-"
                ):
                    new_cg = ClassGroup(
                        school_id=school_id,
                        name=raw_c.strip()
                    )
                    db.add(new_cg)
                    db.flush()
                    classes_by_name[c_key] = new_cg
                    class_id = new_cg.id

            new_u = User(
                school_id=school_id,
                email=item["email"],
                hashed_password=hash_password(item["password"]),
                first_name=item["first_name"],
                last_name=item["last_name"],
                phone_number=item["phone_number"],
                role=item["role"],
                is_active=True,
                is_verified=True
            )
            db.add(new_u)
            db.flush()

            staff_prof = StaffProfile(
                user_id=new_u.id,
                employee_id=f"STF-{school_id}-{new_u.id:03d}",
                department="Operations",
                can_scan_qr=True,
                can_manual_release=True,
                assigned_class_id=class_id
            )
            db.add(staff_prof)
            new_users.append(new_u)

        db.commit()
        return {
            "status": "success",
            "imported_count": len(new_users),
            "message": f"Successfully imported {len(new_users)} staff member{'s' if len(new_users) != 1 else ''}."
        }

    @staticmethod
    def import_demo_staff(
        db: Session,
        school_id: int,
        actor_user_id: int,
        client_ip: Optional[str] = "127.0.0.1"
    ) -> dict:
        """
        Load a realistic set of demo staff members into the school for testing and demonstration.
        Ensures unique demo emails per school/timestamp to allow repeatable demonstration.
        """
        school = db.query(School).filter(School.id == school_id).first()
        code = (school.code or f"SCH{school_id}").lower().replace("-", "").replace("_", "")

        # Check existing emails to find unique demo identifiers
        existing = {e[0].lower() for e in db.query(User.email).all()}
        suffix = ""
        base_test = f"demo.musa.{code}@demo.sch.ng"
        if base_test in existing:
            suffix = f".{int(time.time()) % 10000}"

        demo_rows = [
            f"Ibrahim,Musa,demo.musa.{code}{suffix}@demo.sch.ng,+2348011223344,STAFF,,Password123!",
            f"Ngozi,Eze,demo.ngozi.{code}{suffix}@demo.sch.ng,+2348022334455,STAFF,Primary 1 Gold,Password123!",
            f"Babatunde,Adeleke,demo.babatunde.{code}{suffix}@demo.sch.ng,+2348033445566,STAFF,Primary 2 Diamond,Password123!",
            f"Folake,Alabi,demo.folake.{code}{suffix}@demo.sch.ng,+2348044556677,SCHOOL_ADMIN,,Password123!"
        ]
        csv_text = "first_name,last_name,email,phone_number,role,assigned_class,initial_password\n" + "\n".join(demo_rows)
        return StaffService.import_staff_csv(
            db=db,
            school_id=school_id,
            actor_user_id=actor_user_id,
            file_bytes=csv_text.encode("utf-8"),
            auto_create_classes=True,
            client_ip=client_ip
        )

    @staticmethod
    def get_class_teacher_dashboard_data(
        db: Session,
        school_id: int,
        class_group_id: Optional[int] = None,
        target_date: Optional[date] = None,
        search: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Compile full teacher dashboard data:
        - Class information and full pupil roster
        - Real-time daily attendance state (Present/In-Class, Picked Up, Not Arrived)
        - Gate arrival/pickup timestamps, check-in methods, and collector identities
        - Live gate pickup alerts with collector photos and dispatch status
        - Authorized emergency contacts and guardian authorization details
        """
        target_date = target_date or today_lagos()

        # Query all class groups for this school tenant
        classes = (
            db.query(ClassGroup)
            .filter(ClassGroup.school_id == school_id)
            .order_by(ClassGroup.name.asc())
            .all()
        )

        # Resolve target class group from already-fetched school classes (avoids duplicate DB query)
        class_group: Optional[ClassGroup] = None
        if class_group_id is not None:
            class_group = next((c for c in classes if c.id == class_group_id), None)

        if not class_group and classes:
            class_group = classes[0]

        if not class_group:
            return {
                "class_group": None,
                "classes": [],
                "selected_date": target_date,
                "metrics": {
                    "total_pupils": 0,
                    "present_count": 0,
                    "on_campus_count": 0,
                    "picked_up_count": 0,
                    "absent_count": 0,
                    "attendance_rate_pct": 0.0,
                    "pending_alerts_count": 0,
                    "dispatched_alerts_count": 0,
                    "total_alerts_count": 0
                },
                "pupils": [],
                "alerts": [],
                "pending_alerts": [],
                "dispatched_alerts": [],
                "assigned_teachers": []
            }

        # Query pupils in this class
        student_query = db.query(Student).filter(
            Student.school_id == school_id,
            Student.class_group_id == class_group.id,
            Student.is_active == True
        )
        if search:
            s_pat = f"%{search.strip()}%"
            student_query = student_query.filter(
                or_(
                    Student.first_name.ilike(s_pat),
                    Student.last_name.ilike(s_pat),
                    Student.admission_number.ilike(s_pat)
                )
            )
        students = student_query.order_by(Student.last_name.asc(), Student.first_name.asc()).all()
        student_ids = [s.id for s in students]

        # Query daily arrival records ONLY for pupils in this class (instead of scanning entire school)
        arrival_by_student = {}
        if student_ids:
            arrivals = (
                db.query(ArrivalRecord)
                .options(
                    joinedload(ArrivalRecord.staff),
                    joinedload(ArrivalRecord.pickup_record).joinedload(PickupRecord.collector).joinedload(ParentProfile.user),
                    joinedload(ArrivalRecord.pickup_record).joinedload(PickupRecord.staff),
                )
                .filter(
                    ArrivalRecord.school_id == school_id,
                    ArrivalRecord.student_id.in_(student_ids),
                    ArrivalRecord.arrival_date == target_date
                )
                .all()
            )
            arrival_by_student = {a.student_id: a for a in arrivals}

        # Query active or today's gate alerts for this class's live student roster
        day_start_utc = lagos_day_start_utc(target_date)
        all_alerts = []
        if student_ids:
            all_alerts = (
                db.query(GateAlert)
                .options(joinedload(GateAlert.student).joinedload(Student.class_group))
                .filter(
                    GateAlert.school_id == school_id,
                    GateAlert.student_id.in_(student_ids),
                    or_(
                        GateAlert.status.in_(["PENDING", "DISPATCHED"]),
                        GateAlert.created_at >= day_start_utc,
                    ),
                )
                .order_by(GateAlert.created_at.desc())
                .limit(100)
                .all()
            )
        active_alerts_by_student = {}
        for ga in all_alerts:
            if ga.status in ("PENDING", "DISPATCHED") and ga.student_id not in active_alerts_by_student:
                active_alerts_by_student[ga.student_id] = ga

        # Query authorized guardians for pupils (eager-loaded)
        guardian_links = []
        if student_ids:
            guardian_links = (
                db.query(StudentGuardian)
                .options(joinedload(StudentGuardian.parent).joinedload(ParentProfile.user))
                .filter(
                    StudentGuardian.school_id == school_id,
                    StudentGuardian.student_id.in_(student_ids),
                    StudentGuardian.is_active == True
                )
                .all()
            )

        guardians_by_student = defaultdict(list)
        for gl in guardian_links:
            parent_prof = gl.parent
            p_user = parent_prof.user if parent_prof else None
            p_photo = parent_prof.photo_url if parent_prof else None
            p_phone = (
                p_user.phone_number
                if p_user and p_user.phone_number
                else (parent_prof.emergency_contact_phone if parent_prof else None)
            )
            rel_raw = (
                gl.relationship_type.value
                if hasattr(gl.relationship_type, "value")
                else str(gl.relationship_type)
            )
            rel_title = rel_raw.replace("_", " ").title()
            guardians_by_student[gl.student_id].append({
                "id": gl.id,
                "name": p_user.full_name if p_user else "Authorized Guardian",
                "relationship": rel_title,
                "relationship_raw": rel_raw,
                "phone": p_phone,
                "photo_url": p_photo,
                "can_pickup": gl.can_pickup,
                "can_dropoff": gl.can_dropoff
            })

        # Compile pupil roster with attendance and pickup details
        now_utc = datetime.now(timezone.utc)
        pupil_list = []
        total_pupils = len(students)
        present_count = 0
        on_campus_count = 0
        picked_up_count = 0
        absent_count = 0

        for s in students:
            arr = arrival_by_student.get(s.id)
            active_alert = active_alerts_by_student.get(s.id)
            g_list = guardians_by_student.get(s.id, [])
            emergency_phone = next((g["phone"] for g in g_list if g.get("phone")), None)

            arrival_info = None
            pickup_info = None

            if arr:
                arr_status = arr.status.value if hasattr(arr.status, "value") else str(arr.status)
                if arr_status in (ArrivalStatus.PICKED_UP.value, "PICKED_UP"):
                    attendance_status = "PICKED_UP"
                    present_count += 1
                    picked_up_count += 1
                elif arr_status in (ArrivalStatus.ON_CAMPUS.value, "ON_CAMPUS"):
                    attendance_status = "ON_CAMPUS"
                    present_count += 1
                    on_campus_count += 1
                else:
                    attendance_status = "ABSENT"
                    absent_count += 1

                arr_time_str = format_lagos(arr.arrival_time, "%I:%M %p", None)
                arrival_info = {
                    "arrival_time": to_lagos(arr.arrival_time),
                    "arrival_time_str": arr_time_str,
                    "checkin_method": "QR Scanner" if arr.qr_pass_id else "Gate Staff Check-In",
                    "staff_name": arr.staff.full_name if arr.staff else "Gate Staff",
                    "notes": arr.notes
                }

                if arr.pickup_record:
                    pr = arr.pickup_record
                    col_user = pr.collector.user if pr.collector else None
                    col_name = col_user.full_name if col_user else (pr.notes or "Authorized Collector")
                    col_phone = col_user.phone_number if col_user else None
                    col_photo = pr.collector.photo_url if pr.collector else None
                    outcome_val = (
                        pr.verification_outcome.value
                        if hasattr(pr.verification_outcome, "value")
                        else str(pr.verification_outcome)
                    )
                    pickup_info = {
                        "pickup_time": to_lagos(pr.pickup_time),
                        "pickup_time_str": format_lagos(pr.pickup_time, "%I:%M %p", None),
                        "collector_name": col_name,
                        "collector_phone": col_phone,
                        "collector_photo_url": col_photo,
                        "outcome": outcome_val,
                        "staff_name": pr.staff.full_name if pr.staff else "Gate Staff",
                        "notes": pr.notes
                    }
            else:
                attendance_status = "NOT_ARRIVED"
                absent_count += 1

            alert_info = None
            if active_alert:
                c_dt = (
                    active_alert.created_at
                    if active_alert.created_at.tzinfo
                    else active_alert.created_at.replace(tzinfo=timezone.utc)
                )
                sec_ago = int((now_utc - c_dt).total_seconds()) if active_alert.created_at else 0
                alert_info = {
                    "id": active_alert.id,
                    "status": active_alert.status,
                    "collector_name": active_alert.collector_name,
                    "collector_relationship": active_alert.collector_relationship,
                    "collector_photo_url": active_alert.collector_photo_url,
                    "created_at": to_lagos(active_alert.created_at),
                    "created_at_str": format_lagos(active_alert.created_at, "%I:%M %p", None),
                    "seconds_ago": sec_ago
                }

            pupil_list.append({
                "id": s.id,
                "first_name": s.first_name,
                "last_name": s.last_name,
                "full_name": s.full_name,
                "admission_number": s.admission_number,
                "gender": s.gender or "Unspecified",
                "photo_url": s.photo_url,
                "attendance_status": attendance_status,
                "arrival_info": arrival_info,
                "pickup_info": pickup_info,
                "active_alert": alert_info,
                "guardians": g_list,
                "emergency_contact": emergency_phone
            })

        attendance_rate = round((present_count / total_pupils * 100), 1) if total_pupils > 0 else 0.0
        pending_alerts_list = [ga for ga in all_alerts if ga.status == "PENDING"]
        dispatched_alerts_list = [ga for ga in all_alerts if ga.status == "DISPATCHED"]

        metrics = {
            "total_pupils": total_pupils,
            "present_count": present_count,
            "on_campus_count": on_campus_count,
            "picked_up_count": picked_up_count,
            "absent_count": absent_count,
            "attendance_rate_pct": attendance_rate,
            "pending_alerts_count": len(pending_alerts_list),
            "dispatched_alerts_count": len(dispatched_alerts_list),
            "total_alerts_count": len(all_alerts)
        }

        formatted_alerts = []
        for ga in all_alerts[:30]:
            c_dt = (
                ga.created_at
                if ga.created_at.tzinfo
                else ga.created_at.replace(tzinfo=timezone.utc)
            )
            formatted_alerts.append({
                "id": ga.id,
                "student_id": ga.student_id,
                "student_name": ga.student.full_name if ga.student else "Unknown",
                "student_photo_url": ga.student.photo_url if ga.student else None,
                "admission_number": ga.student.admission_number if ga.student else "",
                "class_name": class_group.name,
                "class_group_id": class_group.id,
                "collector_name": ga.collector_name,
                "collector_relationship": ga.collector_relationship,
                "collector_photo_url": ga.collector_photo_url,
                "status": ga.status,
                "created_at": to_lagos(ga.created_at),
                "created_at_str": format_lagos(ga.created_at, "%I:%M %p", None),
                "dispatched_at": to_lagos(ga.dispatched_at),
                "seconds_ago": int((now_utc - c_dt).total_seconds()) if ga.created_at else 0
            })

        assigned_teachers = (
            db.query(User)
            .join(StaffProfile, StaffProfile.user_id == User.id)
            .filter(
                User.school_id == school_id,
                StaffProfile.assigned_class_id == class_group.id,
                User.is_active == True
            )
            .all()
        )

        return {
            "class_group": class_group,
            "classes": classes,
            "selected_date": target_date,
            "metrics": metrics,
            "pupils": pupil_list,
            "alerts": formatted_alerts,
            "pending_alerts": [a for a in formatted_alerts if a["status"] == "PENDING"],
            "dispatched_alerts": [a for a in formatted_alerts if a["status"] == "DISPATCHED"],
            "assigned_teachers": assigned_teachers
        }

    @staticmethod
    def export_class_attendance_csv(
        db: Session,
        school_id: int,
        class_group_id: int,
        target_date: Optional[date] = None
    ) -> str:
        """Export class pupil attendance roster as CSV protected against spreadsheet formula injection."""
        data = StaffService.get_class_teacher_dashboard_data(
            db=db,
            school_id=school_id,
            class_group_id=class_group_id,
            target_date=target_date
        )
        class_name = data["class_group"].name if data["class_group"] else "Class"
        pupils = data["pupils"]

        output = io.StringIO()
        writer = csv.writer(output)

        writer.writerow([
            "Admission Number",
            "Student Name",
            "Gender",
            "Class",
            "Date",
            "Attendance Status",
            "Arrival Time",
            "Check-In Method",
            "Departure Time",
            "Picked Up By",
            "Pickup Outcome",
            "Emergency Contact"
        ])

        for p in pupils:
            arr_time = p["arrival_info"]["arrival_time_str"] if p["arrival_info"] else ""
            arr_method = p["arrival_info"]["checkin_method"] if p["arrival_info"] else ""
            pickup_time = p["pickup_info"]["pickup_time_str"] if p["pickup_info"] else ""
            collector = p["pickup_info"]["collector_name"] if p["pickup_info"] else ""
            outcome = p["pickup_info"]["outcome"] if p["pickup_info"] else ""
            status_label = {
                "ON_CAMPUS": "Present (In Class)",
                "PICKED_UP": "Picked Up / Dismissed",
                "NOT_ARRIVED": "Not Arrived / Absent",
                "ABSENT": "Absent"
            }.get(p["attendance_status"], p["attendance_status"])

            writer.writerow([
                sanitize_csv_field(p["admission_number"]),
                sanitize_csv_field(p["full_name"]),
                sanitize_csv_field(p["gender"]),
                sanitize_csv_field(class_name),
                str(data["selected_date"]),
                sanitize_csv_field(status_label),
                sanitize_csv_field(arr_time),
                sanitize_csv_field(arr_method),
                sanitize_csv_field(pickup_time),
                sanitize_csv_field(collector),
                sanitize_csv_field(outcome),
                sanitize_csv_field(p["emergency_contact"] or "")
            ])

        return output.getvalue()
