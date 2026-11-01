"""Student and Class management domain service with tenant isolation and audit logging."""

import csv
import io
import json
from typing import List, Optional
from fastapi import HTTPException, status
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.models.student import Student, ClassGroup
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
        clean_adm = data.admission_number.strip().upper()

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
