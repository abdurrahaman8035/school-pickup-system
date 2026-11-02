"""Student and Class management domain service with tenant isolation and audit logging."""

import csv
import io
import json
from typing import List, Optional
from fastapi import HTTPException, status
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.models.student import Student, ClassGroup
from app.models.school import School
from app.models.subscription import SchoolSubscription
from app.models.audit import AuditLog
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


class StudentService:
    """Manages students and class groups for a specific school tenant."""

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
        query = db.query(Student).filter(Student.school_id == school_id)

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
        return db.query(Student).filter(
            Student.id == student_id,
            Student.school_id == school_id
        ).first()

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
            is_active=True
        )
        db.add(student)
        db.flush()

        # Record audit log
        audit = AuditLog(
            school_id=school_id,
            actor_user_id=actor_user_id,
            event_type="STUDENT_CREATED",
            target_type="Student",
            target_id=str(student.id),
            ip_address=client_ip,
            details_json=json.dumps({
                "admission_number": student.admission_number,
                "name": student.full_name,
                "class_group_id": student.class_group_id
            })
        )
        db.add(audit)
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

        if student.is_active != data.is_active:
            changes["is_active"] = [student.is_active, data.is_active]
            student.is_active = data.is_active

        # Record audit log
        audit = AuditLog(
            school_id=school_id,
            actor_user_id=actor_user_id,
            event_type="STUDENT_UPDATED",
            target_type="Student",
            target_id=str(student.id),
            ip_address=client_ip,
            details_json=json.dumps(changes)
        )
        db.add(audit)
        db.commit()
        db.refresh(student)
        return student

    @staticmethod
    def list_classes(db: Session, school_id: int) -> List[ClassGroup]:
        """List all class groups for a school."""
        return db.query(ClassGroup).filter(
            ClassGroup.school_id == school_id
        ).order_by(ClassGroup.name.asc()).all()

    @staticmethod
    def create_class(
        db: Session,
        school_id: int,
        actor_user_id: int,
        data: ClassGroupCreateRequest,
        client_ip: Optional[str] = "127.0.0.1"
    ) -> ClassGroup:
        """Create a new class group within a school."""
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

        class_group = ClassGroup(
            school_id=school_id,
            name=clean_name,
            grade_level=data.grade_level.strip() if data.grade_level else None
        )
        db.add(class_group)
        db.flush()

        audit = AuditLog(
            school_id=school_id,
            actor_user_id=actor_user_id,
            event_type="CLASS_CREATED",
            target_type="ClassGroup",
            target_id=str(class_group.id),
            ip_address=client_ip,
            details_json=json.dumps({"name": class_group.name, "grade_level": class_group.grade_level})
        )
        db.add(audit)
        db.commit()
        db.refresh(class_group)
        return class_group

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

        db.flush()

        # 7. Audit logging
        audit = AuditLog(
            school_id=school_id,
            actor_user_id=actor_user_id,
            event_type="STUDENTS_BULK_IMPORTED",
            target_type="Student",
            target_id=str(len(new_students)),
            ip_address=client_ip,
            details_json=json.dumps({
                "count": len(new_students),
                "new_classes_created": created_classes,
                "admissions_sample": [s.admission_number for s in new_students[:20]]
            })
        )
        db.add(audit)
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
