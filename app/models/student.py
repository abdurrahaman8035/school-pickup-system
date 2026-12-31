"""Student, class groupings, and guardian authorization relationship models."""

from datetime import datetime
from enum import Enum
from typing import List, Optional, TYPE_CHECKING
from sqlalchemy import String, Boolean, ForeignKey, Text, UniqueConstraint, DateTime
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin

if TYPE_CHECKING:
    from app.models.school import School
    from app.models.user import ParentProfile, StaffClassAssignment
    from app.models.qr_pass import QRPass
    from app.models.attendance import ArrivalRecord, PickupRecord


class GuardianRelationshipType(str, Enum):
    """Categorization of guardian relationship to the student."""
    MOTHER = "MOTHER"
    FATHER = "FATHER"
    LEGAL_GUARDIAN = "LEGAL_GUARDIAN"
    AUTHORIZED_RELATIVE = "AUTHORIZED_RELATIVE"
    DESIGNATED_DRIVER = "DESIGNATED_DRIVER"
    EMERGENCY_CONTACT = "EMERGENCY_CONTACT"
    OTHER = "OTHER"


class SchoolSection(Base, TimestampMixin):
    """Academic section or division grouping within a school (e.g. Early Years, Nursery, Primary, Secondary)."""

    __tablename__ = "school_sections"
    __table_args__ = (
        UniqueConstraint("school_id", "name", name="uq_school_section_name"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    school_id: Mapped[int] = mapped_column(
        ForeignKey("schools.id", ondelete="CASCADE"), index=True, nullable=False
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    description: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)

    # Relationships
    school: Mapped["School"] = relationship("School", back_populates="sections")
    classes: Mapped[List["ClassGroup"]] = relationship("ClassGroup", back_populates="section")

    def __repr__(self) -> str:
        return f"<SchoolSection id={self.id} school_id={self.school_id} name='{self.name}'>"


class ClassGroup(Base, TimestampMixin):
    """Class or year group within a specific school."""

    __tablename__ = "class_groups"
    __table_args__ = (
        UniqueConstraint("school_id", "name", name="uq_school_class_name"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    school_id: Mapped[int] = mapped_column(
        ForeignKey("schools.id", ondelete="CASCADE"), index=True, nullable=False
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    grade_level: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    section_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("school_sections.id", ondelete="SET NULL"), index=True, nullable=True
    )

    # Relationships
    school: Mapped["School"] = relationship("School", back_populates="class_groups")
    students: Mapped[List["Student"]] = relationship("Student", back_populates="class_group")
    section: Mapped[Optional["SchoolSection"]] = relationship("SchoolSection", back_populates="classes")
    teacher_assignments: Mapped[List["StaffClassAssignment"]] = relationship(
        "StaffClassAssignment", back_populates="class_group", cascade="all, delete-orphan"
    )

    def __repr__(self) -> str:
        return f"<ClassGroup id={self.id} school_id={self.school_id} name='{self.name}'>"


class Student(Base, TimestampMixin):
    """Enrolled student record strictly bound to a tenant school."""

    __tablename__ = "students"
    __table_args__ = (
        UniqueConstraint("school_id", "admission_number", name="uq_school_student_admission"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    school_id: Mapped[int] = mapped_column(
        ForeignKey("schools.id", ondelete="CASCADE"), index=True, nullable=False
    )
    admission_number: Mapped[str] = mapped_column(String(50), index=True, nullable=False)
    first_name: Mapped[str] = mapped_column(String(100), nullable=False)
    last_name: Mapped[str] = mapped_column(String(100), nullable=False)
    gender: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    class_group_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("class_groups.id", ondelete="SET NULL"), index=True, nullable=True
    )
    photo_url: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    # Relationships
    school: Mapped["School"] = relationship("School", back_populates="students")
    class_group: Mapped[Optional["ClassGroup"]] = relationship("ClassGroup", back_populates="students")
    guardian_links: Mapped[List["StudentGuardian"]] = relationship(
        "StudentGuardian", back_populates="student", cascade="all, delete-orphan"
    )
    qr_passes: Mapped[List["QRPass"]] = relationship(
        "QRPass", back_populates="student", cascade="all, delete-orphan"
    )
    arrival_records: Mapped[List["ArrivalRecord"]] = relationship(
        "ArrivalRecord", back_populates="student", cascade="all, delete-orphan"
    )
    pickup_records: Mapped[List["PickupRecord"]] = relationship(
        "PickupRecord", back_populates="student", cascade="all, delete-orphan"
    )

    @property
    def full_name(self) -> str:
        return f"{self.first_name} {self.last_name}".strip()

    @property
    def guardians(self) -> List["StudentGuardian"]:
        return self.guardian_links

    def __repr__(self) -> str:
        return f"<Student id={self.id} school_id={self.school_id} admission='{self.admission_number}'>"


class StudentGuardian(Base, TimestampMixin):
    """
    Explicit authorization link between a student and an authorized guardian.
    A biological or family relationship does NOT automatically grant pickup rights:
    permissions must be explicitly set and actively valid.
    """

    __tablename__ = "student_guardians"
    __table_args__ = (
        UniqueConstraint("student_id", "parent_id", name="uq_student_parent_link"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    school_id: Mapped[int] = mapped_column(
        ForeignKey("schools.id", ondelete="CASCADE"), index=True, nullable=False
    )
    student_id: Mapped[int] = mapped_column(
        ForeignKey("students.id", ondelete="CASCADE"), index=True, nullable=False
    )
    parent_id: Mapped[int] = mapped_column(
        ForeignKey("parent_profiles.id", ondelete="CASCADE"), index=True, nullable=False
    )
    relationship_type: Mapped[GuardianRelationshipType] = mapped_column(
        String(50), default=GuardianRelationshipType.MOTHER, nullable=False
    )
    can_dropoff: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    can_pickup: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    valid_from: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    valid_until: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    restrictions_note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    # Relationships
    student: Mapped["Student"] = relationship("Student", back_populates="guardian_links")
    parent: Mapped["ParentProfile"] = relationship("ParentProfile", back_populates="student_links")

    def is_currently_authorized_for_pickup(self, now: datetime) -> bool:
        """Evaluate whether pickup authorization is active at the given timestamp."""
        if not self.is_active or not self.can_pickup:
            return False
        if self.valid_from and now < self.valid_from:
            return False
        if self.valid_until and now > self.valid_until:
            return False
        return True

    def __repr__(self) -> str:
        return f"<StudentGuardian student_id={self.student_id} parent_id={self.parent_id} can_pickup={self.can_pickup}>"
