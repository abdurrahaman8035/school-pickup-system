"""Student and Class management domain service with tenant isolation and audit logging."""

import csv
import io
import json
import os
import re
import uuid
from typing import Any, List, Optional, Tuple
from fastapi import HTTPException, status
from sqlalchemy import func, or_
from sqlalchemy.orm import Session, joinedload, selectinload

from app.models.audit import AuditLog
from app.models.gate_alert import GateAlert
from app.models.student import Student, ClassGroup, SchoolSection, StudentGuardian
from app.models.school import School
from app.models.subscription import SchoolSubscription
from app.models.user import User, StaffProfile, StaffClassAssignment, UserRole, ParentProfile
from app.schemas.student import StudentCreateRequest, StudentUpdateRequest, ClassGroupCreateRequest


def sanitize_csv_field(val: Optional[str]) -> str:
    """
    Sanitize text fields against CSV formula injection attacks (CSV Injection / CWE-1236).
    If a cell begins with '=', '+', '-', '@', '\t', or '\r', prefix with an apostrophe.
    """
    if not val:
        return ""
    text = str(val).strip()
    if text and text[0] in ("=", "+", "-", "@", "\t", "\r"):
        return f"'{text}"
    return text


def _sync_student_alert_classes(
    db: Session,
    school_id: int,
    student_ids: List[int],
    class_group_id: Optional[int],
) -> int:
    """Keep denormalized GateAlert.class_group_id aligned after student class changes."""
    if not student_ids:
        return 0
    return (
        db.query(GateAlert)
        .filter(
            GateAlert.school_id == school_id,
            GateAlert.student_id.in_(student_ids),
            GateAlert.class_group_id.is_distinct_from(class_group_id),
        )
        .update({"class_group_id": class_group_id}, synchronize_session=False)
    )


class StudentService:
    """Manages students and class groups for a specific school tenant."""

    ALLOWED_PHOTO_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
    MAX_PHOTO_SIZE_BYTES = 5 * 1024 * 1024  # 5 MB

    @staticmethod
    async def save_uploaded_student_photo(
        file: Any,
        prefix: str = "student"
    ) -> Tuple[Optional[str], Optional[str]]:
        """Validate and persist uploaded student photograph to app/static/uploads/students/."""
        if not file or not getattr(file, "filename", None):
            return None, None

        filename = file.filename.strip()
        if not filename:
            return None, None

        ext = os.path.splitext(filename)[1].lower()
        if ext not in StudentService.ALLOWED_PHOTO_EXTENSIONS:
            allowed_str = ", ".join(sorted(StudentService.ALLOWED_PHOTO_EXTENSIONS))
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

        if len(content) > StudentService.MAX_PHOTO_SIZE_BYTES:
            return None, "Student photo exceeds maximum allowed size of 5MB."

        from app.security.validators import validate_uploaded_file_bytes, verify_safe_target_path
        validation_err = validate_uploaded_file_bytes(
            filename=filename,
            content=content,
            allowed_extensions=StudentService.ALLOWED_PHOTO_EXTENSIONS,
            max_size_bytes=StudentService.MAX_PHOTO_SIZE_BYTES,
            max_size_label="5MB",
            item_label="Student photo"
        )
        if validation_err:
            return None, validation_err

        static_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), "static", "uploads", "students")
        os.makedirs(static_dir, exist_ok=True)

        safe_prefix = re.sub(r"[^A-Za-z0-9]", "_", prefix.strip()).strip("_").lower() or "student"
        unique_name = f"photo_{safe_prefix}_{uuid.uuid4().hex[:8]}{ext}"
        target_path = os.path.join(static_dir, unique_name)

        if not verify_safe_target_path(static_dir, target_path):
            return None, "Invalid file path."

        with open(target_path, "wb") as f_out:
            f_out.write(content)

        return f"/static/uploads/students/{unique_name}", None

    @staticmethod
    def sanitize_csv_cell(val: Optional[str]) -> str:
        """Sanitize field against spreadsheet formula injection."""
        return sanitize_csv_field(val)


    @staticmethod
    def list_students(
        db: Session,
        school_id: int,
        class_id: Optional[int] = None,
        search: Optional[str] = None,
        is_active: Optional[bool] = None
    ) -> List[Student]:
        """Query students belonging strictly to the requested school tenant."""
        query = (
            db.query(Student)
            .options(
                joinedload(Student.class_group),
                selectinload(Student.guardian_links)
            )
            .filter(Student.school_id == school_id)
        )

        if class_id is not None:
            query = query.filter(Student.class_group_id == class_id)

        if is_active is not None:
            query = query.filter(Student.is_active == is_active)

        if search:
            search_pattern = f"%{search.strip()}%"
            query = query.filter(
                or_(
                    Student.admission_number.ilike(search_pattern),
                    Student.first_name.ilike(search_pattern),
                    Student.last_name.ilike(search_pattern)
                )
            )

        return query.order_by(Student.last_name.asc(), Student.first_name.asc()).all()

    @staticmethod
    def get_student(db: Session, school_id: int, student_id: int) -> Optional[Student]:
        """Retrieve a specific student ensuring strict school tenant isolation."""
        return (
            db.query(Student)
            .options(
                joinedload(Student.class_group),
                selectinload(Student.guardian_links)
                .joinedload(StudentGuardian.parent)
                .joinedload(ParentProfile.user),
            )
            .filter(
                Student.id == student_id,
                Student.school_id == school_id
            )
            .first()
        )

    @staticmethod
    def create_student(
        db: Session,
        school_id: int,
        actor_user_id: int,
        data: StudentCreateRequest,
        client_ip: Optional[str] = "127.0.0.1"
    ) -> Student:
        """Register a new student within the specified school tenant."""
        school = db.query(School).filter(School.id == school_id).first()
        if school and not school.is_operational:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Your subscription plan has expired. You need to subscribe again to register students."
            )

        clean_adm = data.admission_number.strip().upper()

        # Check plan student capacity limit
        sub = school.subscription if school else None
        max_students = sub.plan.max_students if sub and sub.plan else None
        if max_students is not None and max_students > 0:
            current_count = db.query(Student).filter(Student.school_id == school_id).count()
            if current_count >= max_students:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"You have reached your plan capacity limit of {max_students} students. Please upgrade your subscription plan to add more students."
                )

        # Check for duplicate admission number within this school
        existing = db.query(Student).filter(
            Student.school_id == school_id,
            Student.admission_number == clean_adm
        ).first()
        if existing:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Admission number '{clean_adm}' already exists in your school."
            )

        # Validate class group if provided
        if data.class_group_id:
            class_group = db.query(ClassGroup).filter(
                ClassGroup.id == data.class_group_id,
                ClassGroup.school_id == school_id
            ).first()
            if not class_group:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Selected class group does not belong to your school."
                )

        student = Student(
            school_id=school_id,
            admission_number=clean_adm,
            first_name=data.first_name.strip(),
            last_name=data.last_name.strip(),
            gender=data.gender.strip() if data.gender else None,
            class_group_id=data.class_group_id,
            photo_url=data.photo_url.strip() if getattr(data, "photo_url", None) else None,
            is_active=True
        )
        db.add(student)
        db.commit()
        db.refresh(student)
        return student

    @staticmethod
    def update_student(
        db: Session,
        school_id: int,
        student_id: int,
        actor_user_id: int,
        data: StudentUpdateRequest,
        client_ip: Optional[str] = "127.0.0.1"
    ) -> Student:
        """Update student profile details ensuring tenant boundary."""
        student = StudentService.get_student(db, school_id, student_id)
        if not student:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Student not found in your school."
            )

        # Validate class group if changed
        if data.class_group_id:
            class_group = db.query(ClassGroup).filter(
                ClassGroup.id == data.class_group_id,
                ClassGroup.school_id == school_id
            ).first()
            if not class_group:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Selected class group does not belong to your school."
                )

        changes = {}
        if student.first_name != data.first_name.strip():
            changes["first_name"] = [student.first_name, data.first_name.strip()]
            student.first_name = data.first_name.strip()

        if student.last_name != data.last_name.strip():
            changes["last_name"] = [student.last_name, data.last_name.strip()]
            student.last_name = data.last_name.strip()

        if student.gender != data.gender:
            changes["gender"] = [student.gender, data.gender]
            student.gender = data.gender

        if student.class_group_id != data.class_group_id:
            changes["class_group_id"] = [student.class_group_id, data.class_group_id]
            student.class_group_id = data.class_group_id

        if hasattr(data, "photo_url") and data.photo_url is not None:
            new_photo = data.photo_url.strip() if isinstance(data.photo_url, str) else data.photo_url
            new_photo = new_photo or None
            if student.photo_url != new_photo:
                changes["photo_url"] = [student.photo_url, new_photo]
                student.photo_url = new_photo

        if student.is_active != data.is_active:
            changes["is_active"] = [student.is_active, data.is_active]
            student.is_active = data.is_active

        alerts_updated = 0
        if "class_group_id" in changes:
            alerts_updated = _sync_student_alert_classes(
                db, school_id, [student.id], student.class_group_id
            )

        db.commit()
        db.refresh(student)
        if alerts_updated:
            from app.services.alert_stream import alert_stream_broker
            alert_stream_broker.publish(school_id)
        return student

    @staticmethod
    def migrate_students_class(
        db: Session,
        school_id: int,
        target_class_id: Optional[int],
        student_ids: Optional[List[int]] = None,
        source_class_id: Optional[int] = None,
        only_active: bool = True,
        actor_user_id: Optional[int] = None,
        ip_address: Optional[str] = None,
    ) -> dict:
        """Bulk-migrate multiple students (by explicit IDs or whole source class) into a target class."""
        if not target_class_id or int(target_class_id) <= 0:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Please select a valid destination class.",
            )

        target_class = (
            db.query(ClassGroup)
            .filter(ClassGroup.id == int(target_class_id), ClassGroup.school_id == school_id)
            .first()
        )
        if not target_class:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Destination class not found in this school.",
            )

        unique_ids: List[int] = []
        if student_ids:
            seen = set()
            for raw_id in student_ids:
                try:
                    sid = int(raw_id)
                except (TypeError, ValueError):
                    continue
                if sid > 0 and sid not in seen:
                    seen.add(sid)
                    unique_ids.append(sid)

        if unique_ids:
            query = db.query(Student).filter(
                Student.school_id == school_id,
                Student.id.in_(unique_ids),
            )
            students_to_move = query.all()
            if not students_to_move:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="No matching students were found to migrate.",
                )
            source_label = "selected students"
        elif source_class_id is not None:
            src_id = int(source_class_id)
            if src_id == target_class.id:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Source class and destination class must be different.",
                )
            query = db.query(Student).filter(Student.school_id == school_id)
            if src_id == 0:
                query = query.filter(Student.class_group_id.is_(None))
                source_label = "Unassigned"
            else:
                src_class = (
                    db.query(ClassGroup)
                    .filter(ClassGroup.id == src_id, ClassGroup.school_id == school_id)
                    .first()
                )
                if not src_class:
                    raise HTTPException(
                        status_code=status.HTTP_404_NOT_FOUND,
                        detail="Source class not found in this school.",
                    )
                query = query.filter(Student.class_group_id == src_id)
                source_label = src_class.name

            if only_active:
                query = query.filter(Student.is_active == True)

            students_to_move = query.all()
            if not students_to_move:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"No {'active ' if only_active else ''}students found in '{source_label}' to migrate.",
                )
        else:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Please select at least one student or choose a source class to migrate.",
            )

        migrated_ids: List[int] = []
        skipped_count = 0
        for st in students_to_move:
            if st.class_group_id == target_class.id:
                skipped_count += 1
                continue
            st.class_group_id = target_class.id
            migrated_ids.append(st.id)

        if actor_user_id is not None and migrated_ids:
            audit = AuditLog(
                school_id=school_id,
                actor_user_id=actor_user_id,
                event_type="STUDENTS_BULK_CLASS_MIGRATED",
                target_type="class_group",
                target_id=str(target_class.id),
                details_json=json.dumps({
                    "target_class_id": target_class.id,
                    "target_class_name": target_class.name,
                    "source_class_id": source_class_id,
                    "migrated_count": len(migrated_ids),
                    "skipped_count": skipped_count,
                    "student_ids": migrated_ids,
                }),
                ip_address=ip_address,
            )
            db.add(audit)

        alerts_updated = _sync_student_alert_classes(db, school_id, migrated_ids, target_class.id)

        db.commit()

        if alerts_updated:
            from app.services.alert_stream import alert_stream_broker
            alert_stream_broker.publish(school_id)

        migrated_count = len(migrated_ids)
        if migrated_count == 0:
            msg = f"All {skipped_count} selected student(s) are already in '{target_class.name}'."
        else:
            msg = f"Successfully migrated {migrated_count} student{'s' if migrated_count != 1 else ''} to '{target_class.name}'."
            if skipped_count:
                msg += f" ({skipped_count} already in target class.)"

        return {
            "success": True,
            "migrated_count": migrated_count,
            "skipped_count": skipped_count,
            "target_class_id": target_class.id,
            "target_class_name": target_class.name,
            "student_ids": migrated_ids,
            "message": msg,
        }

    @staticmethod
    def list_classes(db: Session, school_id: int) -> List[ClassGroup]:
        """List all class groups for a school."""
        return (
            db.query(ClassGroup)
            .options(
                joinedload(ClassGroup.section),
                selectinload(ClassGroup.students)
            )
            .filter(ClassGroup.school_id == school_id)
            .order_by(ClassGroup.name.asc())
            .all()
        )

    @staticmethod
    def _resolve_active_school_teacher(db: Session, school_id: int, teacher_user_id: int) -> User:
        """Verify an assigned class teacher exists, is active, and belongs strictly to this school."""
        teacher_user = db.query(User).filter(
            User.id == teacher_user_id,
            User.school_id == school_id,
            User.is_active == True,
            User.role.in_([UserRole.STAFF, UserRole.SCHOOL_ADMIN]),
        ).first()
        if not teacher_user:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Selected teacher does not exist or is inactive in your school.",
            )
        return teacher_user

    @staticmethod
    def _apply_primary_class_teacher(
        db: Session,
        school_id: int,
        class_id: int,
        teacher_user: Optional[User],
        unassign_existing: bool = False,
    ) -> None:
        """Assign or unassign the primary class teacher and keep StaffClassAssignment in sync."""
        target_sp: Optional[StaffProfile] = None
        if teacher_user is not None:
            target_sp = teacher_user.staff_profile
            if target_sp is None:
                target_sp = StaffProfile(user_id=teacher_user.id)
                db.add(target_sp)
                db.flush()

        if unassign_existing:
            current_teachers = db.query(StaffProfile).join(User).filter(
                User.school_id == school_id,
                StaffProfile.assigned_class_id == class_id,
            ).all()
            for sp in current_teachers:
                if target_sp is None or sp.id != target_sp.id:
                    sp.assigned_class_id = None

            assign_del_q = db.query(StaffClassAssignment).filter(
                StaffClassAssignment.school_id == school_id,
                StaffClassAssignment.class_group_id == class_id,
            )
            if target_sp is not None:
                assign_del_q = assign_del_q.filter(StaffClassAssignment.staff_profile_id != target_sp.id)
            assign_del_q.delete(synchronize_session=False)

        if target_sp is not None:
            target_sp.assigned_class_id = class_id
            existing_link = db.query(StaffClassAssignment).filter(
                StaffClassAssignment.staff_profile_id == target_sp.id,
                StaffClassAssignment.class_group_id == class_id,
            ).first()
            if not existing_link:
                db.add(StaffClassAssignment(
                    school_id=school_id,
                    staff_profile_id=target_sp.id,
                    class_group_id=class_id,
                ))

    @staticmethod
    def create_class(
        db: Session,
        school_id: int,
        actor_user_id: int,
        data: ClassGroupCreateRequest,
        client_ip: Optional[str] = "127.0.0.1",
        assigned_teacher_id: Optional[int] = None,
        section_id: Optional[int] = None
    ) -> ClassGroup:
        """Create a new class group within a school and optionally assign a class teacher and section."""
        school = db.query(School).filter(School.id == school_id).first()
        if school and not school.is_operational:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Your school account or subscription is currently inactive or suspended. Adding classes is disabled."
            )

        clean_name = data.name.strip()
        existing = db.query(ClassGroup).filter(
            ClassGroup.school_id == school_id,
            ClassGroup.name.ilike(clean_name)
        ).first()
        if existing:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Class '{clean_name}' already exists in your school."
            )

        resolved_sec_id = section_id if section_id is not None else getattr(data, "section_id", None)
        if resolved_sec_id:
            sec = db.query(SchoolSection).filter(
                SchoolSection.id == resolved_sec_id,
                SchoolSection.school_id == school_id
            ).first()
            if not sec:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Selected academic section does not exist in your school."
                )
        else:
            resolved_sec_id = None

        teacher_user: Optional[User] = None
        if assigned_teacher_id and assigned_teacher_id > 0:
            teacher_user = StudentService._resolve_active_school_teacher(db, school_id, assigned_teacher_id)

        class_group = ClassGroup(
            school_id=school_id,
            name=clean_name,
            grade_level=data.grade_level.strip() if data.grade_level else None,
            section_id=resolved_sec_id
        )
        db.add(class_group)
        db.flush()

        if teacher_user is not None:
            StudentService._apply_primary_class_teacher(db, school_id, class_group.id, teacher_user)

        db.commit()
        db.refresh(class_group)
        return class_group

    @staticmethod
    def update_class(
        db: Session,
        school_id: int,
        class_id: int,
        name: str,
        grade_level: Optional[str] = None,
        assigned_teacher_id: Optional[int] = None,
        section_id: Optional[int] = None
    ) -> ClassGroup:
        """Update an existing class group name, grade level, section, and assigned class teacher."""
        class_group = db.query(ClassGroup).filter(
            ClassGroup.id == class_id,
            ClassGroup.school_id == school_id
        ).first()
        if not class_group:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Class not found."
            )

        clean_name = name.strip()
        if not clean_name:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Class name cannot be empty."
            )

        existing = db.query(ClassGroup).filter(
            ClassGroup.school_id == school_id,
            ClassGroup.name.ilike(clean_name),
            ClassGroup.id != class_id
        ).first()
        if existing:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Another class named '{clean_name}' already exists in your school."
            )

        class_group.name = clean_name
        class_group.grade_level = grade_level.strip() if grade_level else None

        if section_id is not None:
            if section_id <= 0:
                class_group.section_id = None
            else:
                sec = db.query(SchoolSection).filter(
                    SchoolSection.id == section_id,
                    SchoolSection.school_id == school_id
                ).first()
                if not sec:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail="Selected academic section does not exist in your school."
                    )
                class_group.section_id = sec.id

        if assigned_teacher_id is not None:
            teacher_user = (
                StudentService._resolve_active_school_teacher(db, school_id, assigned_teacher_id)
                if assigned_teacher_id > 0
                else None
            )
            StudentService._apply_primary_class_teacher(
                db, school_id, class_id, teacher_user, unassign_existing=True
            )

        db.commit()
        db.refresh(class_group)
        return class_group

    @staticmethod
    def list_sections(db: Session, school_id: int) -> List[dict]:
        """List all academic sections for a school tenant with class counts and pupil counts (batched)."""
        sections = db.query(SchoolSection).filter(
            SchoolSection.school_id == school_id
        ).order_by(SchoolSection.name.asc()).all()
        if not sections:
            return []

        section_ids = [s.id for s in sections]
        all_classes = (
            db.query(ClassGroup)
            .filter(
                ClassGroup.school_id == school_id,
                ClassGroup.section_id.in_(section_ids),
            )
            .order_by(ClassGroup.name.asc())
            .all()
        )
        classes_by_section: dict[int, List[ClassGroup]] = {sid: [] for sid in section_ids}
        all_class_ids: List[int] = []
        for cg in all_classes:
            if cg.section_id in classes_by_section:
                classes_by_section[cg.section_id].append(cg)
                all_class_ids.append(cg.id)

        counts_by_class: dict[int, int] = {}
        if all_class_ids:
            count_rows = (
                db.query(Student.class_group_id, func.count(Student.id))
                .filter(
                    Student.school_id == school_id,
                    Student.class_group_id.in_(all_class_ids),
                    Student.is_active == True,
                )
                .group_by(Student.class_group_id)
                .all()
            )
            counts_by_class = {cid: cnt for cid, cnt in count_rows}

        results = []
        for s in sections:
            assigned_classes = classes_by_section.get(s.id, [])
            class_ids = [c.id for c in assigned_classes]
            student_count = sum(counts_by_class.get(cid, 0) for cid in class_ids)
            results.append({
                "section": s,
                "id": s.id,
                "name": s.name,
                "description": s.description,
                "classes": assigned_classes,
                "class_ids": class_ids,
                "class_count": len(assigned_classes),
                "student_count": student_count
            })
        return results

    @staticmethod
    def get_section(db: Session, school_id: int, section_id: int) -> Optional[SchoolSection]:
        """Retrieve a specific section strictly enforcing tenant isolation."""
        return db.query(SchoolSection).filter(
            SchoolSection.id == section_id,
            SchoolSection.school_id == school_id
        ).first()

    @staticmethod
    def create_section(
        db: Session,
        school_id: int,
        name: str,
        description: Optional[str] = None,
        class_ids: Optional[List[int]] = None
    ) -> SchoolSection:
        """Create a new academic section and optionally assign class groups."""
        school = db.query(School).filter(School.id == school_id).first()
        if school and not school.is_operational:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Your school account or subscription is currently inactive or suspended. Adding sections is disabled."
            )

        clean_name = name.strip()
        if not clean_name:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Section name cannot be empty."
            )

        existing = db.query(SchoolSection).filter(
            SchoolSection.school_id == school_id,
            SchoolSection.name.ilike(clean_name)
        ).first()
        if existing:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Section '{clean_name}' already exists in your school."
            )

        section = SchoolSection(
            school_id=school_id,
            name=clean_name,
            description=description.strip() if description else None
        )
        db.add(section)
        db.commit()
        db.refresh(section)

        if class_ids:
            clean_class_ids = [cid for cid in class_ids if cid > 0]
            if clean_class_ids:
                db.query(ClassGroup).filter(
                    ClassGroup.school_id == school_id,
                    ClassGroup.id.in_(clean_class_ids)
                ).update({"section_id": section.id}, synchronize_session=False)
                db.commit()
                db.refresh(section)

        return section

    @staticmethod
    def update_section(
        db: Session,
        school_id: int,
        section_id: int,
        name: str,
        description: Optional[str] = None,
        class_ids: Optional[List[int]] = None
    ) -> SchoolSection:
        """Update an existing section name, description, and assigned classes."""
        section = db.query(SchoolSection).filter(
            SchoolSection.id == section_id,
            SchoolSection.school_id == school_id
        ).first()
        if not section:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Section not found."
            )

        clean_name = name.strip()
        if not clean_name:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Section name cannot be empty."
            )

        existing = db.query(SchoolSection).filter(
            SchoolSection.school_id == school_id,
            SchoolSection.name.ilike(clean_name),
            SchoolSection.id != section_id
        ).first()
        if existing:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Another section named '{clean_name}' already exists in your school."
            )

        section.name = clean_name
        section.description = description.strip() if description else None

        if class_ids is not None:
            # Unlink classes currently assigned to this section that are NOT in class_ids
            db.query(ClassGroup).filter(
                ClassGroup.school_id == school_id,
                ClassGroup.section_id == section_id,
                ~ClassGroup.id.in_(class_ids)
            ).update({"section_id": None}, synchronize_session=False)

            # Assign new classes
            if class_ids:
                db.query(ClassGroup).filter(
                    ClassGroup.school_id == school_id,
                    ClassGroup.id.in_(class_ids)
                ).update({"section_id": section_id}, synchronize_session=False)

        db.commit()
        db.refresh(section)
        return section

    @staticmethod
    def delete_section(
        db: Session,
        school_id: int,
        section_id: int
    ) -> Tuple[bool, str]:
        """Safely delete an academic section, unlinking classes without deleting pupils or classes."""
        section = db.query(SchoolSection).filter(
            SchoolSection.id == section_id,
            SchoolSection.school_id == school_id
        ).first()
        if not section:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Section not found."
            )

        section_name = section.name

        # Unassign any classes belonging to this section
        unlinked_count = db.query(ClassGroup).filter(
            ClassGroup.school_id == school_id,
            ClassGroup.section_id == section_id
        ).update({"section_id": None}, synchronize_session=False)

        db.delete(section)
        db.commit()

        msg = f"Section '{section_name}' deleted successfully."
        if unlinked_count:
            msg += f" {unlinked_count} class group(s) have been unlinked safely."
        return True, msg

    @staticmethod
    def assign_classes_to_section(
        db: Session,
        school_id: int,
        section_id: int,
        class_ids: List[int]
    ) -> SchoolSection:
        """Assign or reassign a list of class IDs to a section."""
        section = db.query(SchoolSection).filter(
            SchoolSection.id == section_id,
            SchoolSection.school_id == school_id
        ).first()
        if not section:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Section not found."
            )

        # Unassign classes currently linked to this section
        db.query(ClassGroup).filter(
            ClassGroup.school_id == school_id,
            ClassGroup.section_id == section_id
        ).update({"section_id": None}, synchronize_session=False)

        # Assign specified classes
        clean_ids = [cid for cid in class_ids if cid > 0]
        if clean_ids:
            db.query(ClassGroup).filter(
                ClassGroup.school_id == school_id,
                ClassGroup.id.in_(clean_ids)
            ).update({"section_id": section.id}, synchronize_session=False)

        db.commit()
        db.refresh(section)
        return section

    @staticmethod
    def delete_class(
        db: Session,
        school_id: int,
        class_id: int
    ) -> Tuple[bool, str]:
        """Safely delete a class group, moving enrolled pupils to unassigned."""
        class_group = db.query(ClassGroup).filter(
            ClassGroup.id == class_id,
            ClassGroup.school_id == school_id
        ).first()
        if not class_group:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Class not found."
            )

        class_name = class_group.name

        # Reassign pupils to None (Unassigned)
        enrolled_pupils = db.query(Student).filter(
            Student.class_group_id == class_id,
            Student.school_id == school_id
        ).all()
        pupil_ids = [pupil.id for pupil in enrolled_pupils]
        for pupil in enrolled_pupils:
            pupil.class_group_id = None

        alerts_updated = _sync_student_alert_classes(db, school_id, pupil_ids, None)

        # Unassign any staff
        assigned_staff = db.query(StaffProfile).join(User).filter(
            User.school_id == school_id,
            StaffProfile.assigned_class_id == class_id
        ).all()
        for sp in assigned_staff:
            sp.assigned_class_id = None

        db.delete(class_group)
        db.commit()

        if alerts_updated:
            from app.services.alert_stream import alert_stream_broker
            alert_stream_broker.publish(school_id)

        msg = f"Class '{class_name}' deleted successfully."
        if enrolled_pupils:
            msg += f" {len(enrolled_pupils)} pupil(s) have been moved to Unassigned."
        return True, msg

    @staticmethod
    def get_classes_summary(db: Session, school_id: int) -> List[dict]:
        """List all classes for a school with pupil count and assigned teachers."""
        classes = (
            db.query(ClassGroup)
            .options(joinedload(ClassGroup.section))
            .filter(ClassGroup.school_id == school_id)
            .order_by(ClassGroup.name.asc())
            .all()
        )
        if not classes:
            return []

        class_ids = [c.id for c in classes]

        # 1. Batch pupil counts grouped by class_group_id
        count_rows = (
            db.query(Student.class_group_id, func.count(Student.id))
            .filter(
                Student.school_id == school_id,
                Student.class_group_id.in_(class_ids),
                Student.is_active == True,
            )
            .group_by(Student.class_group_id)
            .all()
        )
        counts_by_class = {cid: cnt for cid, cnt in count_rows}

        # 2. Batch teacher assignments (both StaffClassAssignment join table and legacy assigned_class_id)
        class_user_ids: dict[int, set[int]] = {cid: set() for cid in class_ids}
        all_user_ids: set[int] = set()

        assign_rows = (
            db.query(StaffClassAssignment.class_group_id, StaffProfile.user_id)
            .join(StaffProfile, StaffClassAssignment.staff_profile_id == StaffProfile.id)
            .filter(
                StaffClassAssignment.school_id == school_id,
                StaffClassAssignment.class_group_id.in_(class_ids),
            )
            .all()
        )
        for cid, uid in assign_rows:
            if cid in class_user_ids:
                class_user_ids[cid].add(uid)
                all_user_ids.add(uid)

        direct_rows = (
            db.query(StaffProfile.assigned_class_id, StaffProfile.user_id)
            .filter(StaffProfile.assigned_class_id.in_(class_ids))
            .all()
        )
        for cid, uid in direct_rows:
            if cid in class_user_ids:
                class_user_ids[cid].add(uid)
                all_user_ids.add(uid)

        users_by_id: dict[int, User] = {}
        if all_user_ids:
            active_teachers = (
                db.query(User)
                .filter(
                    User.school_id == school_id,
                    User.id.in_(list(all_user_ids)),
                    User.is_active == True,
                )
                .order_by(User.first_name, User.last_name)
                .all()
            )
            users_by_id = {u.id: u for u in active_teachers}

        results = []
        for c in classes:
            teachers = [
                u for u in users_by_id.values()
                if u.id in class_user_ids.get(c.id, ())
            ]
            results.append({
                "class_group": c,
                "id": c.id,
                "name": c.name,
                "grade_level": c.grade_level,
                "section_id": c.section_id,
                "section_name": c.section.name if c.section else None,
                "section": c.section,
                "student_count": counts_by_class.get(c.id, 0),
                "teachers": teachers,
                "primary_teacher": teachers[0] if teachers else None,
            })
        return results

    @staticmethod
    def get_class_detail(db: Session, school_id: int, class_id: int) -> Optional[dict]:
        """Fetch complete class detail: class group info, teachers, enrolled pupils with guardians."""
        class_group = (
            db.query(ClassGroup)
            .options(joinedload(ClassGroup.section))
            .filter(
                ClassGroup.id == class_id,
                ClassGroup.school_id == school_id
            )
            .first()
        )
        if not class_group:
            return None

        students = (
            db.query(Student)
            .options(selectinload(Student.guardian_links))
            .filter(
                Student.school_id == school_id,
                Student.class_group_id == class_id,
                Student.is_active == True
            )
            .order_by(Student.first_name.asc(), Student.last_name.asc())
            .all()
        )

        assigned_uids_table = [
            r[0] for r in db.query(StaffProfile.user_id)
            .join(StaffClassAssignment, StaffClassAssignment.staff_profile_id == StaffProfile.id)
            .filter(
                StaffClassAssignment.school_id == school_id,
                StaffClassAssignment.class_group_id == class_id
            ).all()
        ]
        assigned_uids_direct = [
            r[0] for r in db.query(StaffProfile.user_id)
            .filter(StaffProfile.assigned_class_id == class_id)
            .all()
        ]
        all_uids = list(set(assigned_uids_table + assigned_uids_direct))
        teachers = (
            db.query(User)
            .filter(
                User.school_id == school_id,
                User.id.in_(all_uids),
                User.is_active == True
            )
            .order_by(User.first_name, User.last_name)
            .all()
        ) if all_uids else []

        return {
            "class_group": class_group,
            "id": class_group.id,
            "name": class_group.name,
            "grade_level": class_group.grade_level,
            "section_id": class_group.section_id,
            "section_name": class_group.section.name if class_group.section else None,
            "section": class_group.section,
            "student_count": len(students),
            "students": students,
            "teachers": teachers,
            "primary_teacher": teachers[0] if teachers else None
        }

    @staticmethod
    def export_students_csv(db: Session, school_id: int) -> str:
        """
        Export school student directory as a secure CSV string.
        Applies formula injection protection to all string outputs.
        """
        students = StudentService.list_students(db, school_id)
        output = io.StringIO()
        writer = csv.writer(output, quoting=csv.QUOTE_MINIMAL)

        # Header row
        writer.writerow(["ID", "Admission Number", "First Name", "Last Name", "Gender", "Class", "Status"])

        for s in students:
            writer.writerow([
                s.id,
                sanitize_csv_field(s.admission_number),
                sanitize_csv_field(s.first_name),
                sanitize_csv_field(s.last_name),
                sanitize_csv_field(s.gender or ""),
                sanitize_csv_field(s.class_group.name if s.class_group else "Unassigned"),
                "Active" if s.is_active else "Inactive"
            ])

        return output.getvalue()

    @staticmethod
    def generate_sample_csv_template() -> str:
        """
        Generate a sample/demo CSV template that administrators can download,
        fill out, and upload for bulk student registration.
        """
        output = io.StringIO()
        writer = csv.writer(output, lineterminator="\n")
        writer.writerow(["admission_number", "first_name", "last_name", "gender", "class_name"])
        writer.writerow(["DEMO/2026/001", "Zainab", "Aliyu", "Female", "Primary 1A"])
        writer.writerow(["DEMO/2026/002", "David", "Okafor", "Male", "Primary 1A"])
        writer.writerow(["DEMO/2026/003", "Fatima", "Bello", "Female", "Primary 1B"])
        writer.writerow(["DEMO/2026/004", "Emeka", "Nnamdi", "Male", "Primary 2A"])
        writer.writerow(["DEMO/2026/005", "Amina", "Suleiman", "Female", "Primary 2B"])
        writer.writerow(["DEMO/2026/006", "Tobi", "Balogun", "Male", "Primary 3A"])
        writer.writerow(["DEMO/2026/007", "Chukwuemeka", "Eze", "Male", "Primary 3B"])
        writer.writerow(["DEMO/2026/008", "Hauwa", "Abubakar", "Female", "Primary 4A"])
        return output.getvalue()

    @staticmethod
    def import_students_csv(
        db: Session,
        school_id: int,
        actor_user_id: int,
        file_bytes: bytes,
        auto_create_classes: bool = True,
        client_ip: Optional[str] = "127.0.0.1"
    ) -> dict:
        """
        Bulk import students from CSV content.
        Validates columns, enforces student capacity limits, checks for duplicates,
        safely resolves or creates class groups, and logs an audit entry.
        """
        school = db.query(School).filter(School.id == school_id).first()
        if school and not school.is_operational:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Your subscription plan has expired. You need to subscribe again to import students."
            )

        if not file_bytes:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Uploaded CSV file is empty. Please select a valid file."
            )

        # 1. Decode bytes handling both UTF-8 (with or without BOM) and fallback encodings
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
            if clean_h in ("admission_number", "admission_no", "admission", "student_id", "reg_no", "adm_no", "admission#"):
                header_map["admission_number"] = idx
            elif clean_h in ("first_name", "firstname", "given_name", "first"):
                header_map["first_name"] = idx
            elif clean_h in ("last_name", "lastname", "surname", "family_name", "last"):
                header_map["last_name"] = idx
            elif clean_h in ("gender", "sex"):
                header_map["gender"] = idx
            elif clean_h in ("class_name", "class", "grade", "class_group", "classroom", "grade_level"):
                header_map["class_name"] = idx

        for req_col in ("admission_number", "first_name", "last_name"):
            if req_col not in header_map:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"CSV header is missing required column '{req_col}'. Required: admission_number, first_name, last_name."
                )

        # 3. Check subscription capacity
        sub = db.query(SchoolSubscription).filter(SchoolSubscription.school_id == school_id).first()
        max_students = sub.plan.max_students if sub and sub.plan else None
        current_count = db.query(Student).filter(Student.school_id == school_id).count()

        # 4. Fetch existing records for duplicate check
        existing_admissions = {
            adm[0].upper() for adm in db.query(Student.admission_number).filter(Student.school_id == school_id).all()
        }
        classes_by_name = {
            c.name.strip().lower(): c for c in db.query(ClassGroup).filter(ClassGroup.school_id == school_id).all()
        }

        # 5. Row-by-row validation
        errors = []
        parsed_students = []
        seen_in_file = set()

        for row_idx, row in enumerate(rows[1:], start=2):
            if not any(field.strip() for field in row):
                continue  # Skip trailing blank lines

            def get_field(col_name: str) -> str:
                idx = header_map.get(col_name)
                return row[idx].strip() if idx is not None and idx < len(row) else ""

            raw_adm = get_field("admission_number")
            first_name = get_field("first_name")
            last_name = get_field("last_name")
            raw_gender = get_field("gender")
            raw_class = get_field("class_name")

            if not raw_adm:
                errors.append(f"Row {row_idx}: Admission number is missing.")
                continue

            clean_adm = raw_adm.upper()

            if not first_name:
                errors.append(f"Row {row_idx} ({clean_adm}): First name is missing.")
                continue
            if not last_name:
                errors.append(f"Row {row_idx} ({clean_adm}): Last name is missing.")
                continue

            if clean_adm in seen_in_file:
                errors.append(f"Row {row_idx}: Duplicate admission number '{clean_adm}' within the CSV file.")
                continue
            seen_in_file.add(clean_adm)

            if clean_adm in existing_admissions:
                errors.append(f"Row {row_idx}: Admission number '{clean_adm}' already exists in your school.")
                continue

            gender = None
            if raw_gender:
                g_low = raw_gender.lower()
                if g_low in ("m", "male"):
                    gender = "Male"
                elif g_low in ("f", "female"):
                    gender = "Female"
                else:
                    gender = raw_gender.capitalize()

            parsed_students.append({
                "admission_number": clean_adm,
                "first_name": first_name,
                "last_name": last_name,
                "gender": gender,
                "class_name": raw_class or None,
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

        if not parsed_students:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="No student rows found in the CSV file to import."
            )

        # Enforce quota check
        if max_students is not None and (current_count + len(parsed_students) > max_students):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Import would exceed your plan capacity limit of {max_students} students. Currently {current_count} enrolled; attempting to import {len(parsed_students)}."
            )

        # 6. Resolve classes and insert students
        created_classes = []
        new_students = []

        for item in parsed_students:
            class_group_id = None
            c_name = item["class_name"]
            if c_name:
                norm_c = c_name.strip()
                c_key = norm_c.lower()
                if c_key in classes_by_name:
                    class_group_id = classes_by_name[c_key].id
                elif auto_create_classes:
                    new_class = ClassGroup(school_id=school_id, name=norm_c)
                    db.add(new_class)
                    db.flush()
                    classes_by_name[c_key] = new_class
                    created_classes.append(norm_c)
                    class_group_id = new_class.id

            student = Student(
                school_id=school_id,
                admission_number=item["admission_number"],
                first_name=item["first_name"],
                last_name=item["last_name"],
                gender=item["gender"],
                class_group_id=class_group_id,
                is_active=True
            )
            db.add(student)
            new_students.append(student)

        db.commit()

        success_msg = f"Successfully imported {len(new_students)} student(s)."
        if created_classes:
            success_msg += f" Created {len(created_classes)} new class group(s): {', '.join(created_classes[:3])}{'...' if len(created_classes) > 3 else ''}."

        return {
            "status": "success",
            "imported_count": len(new_students),
            "classes_created_count": len(created_classes),
            "message": success_msg
        }
