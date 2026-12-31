"""User, role definitions, and staff/parent profile models."""

from enum import Enum
from typing import List, Optional, TYPE_CHECKING
from sqlalchemy import String, Boolean, ForeignKey, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin

if TYPE_CHECKING:
    from app.models.school import School
    from app.models.student import StudentGuardian, ClassGroup
    from app.models.qr_pass import QRPass


class UserRole(str, Enum):
    """User access tiers in the platform."""
    SUPER_ADMIN = "SUPER_ADMIN"      # Platform Super Administrator
    SCHOOL_ADMIN = "SCHOOL_ADMIN"    # School Administrator
    STAFF = "STAFF"                  # School Staff (Gate officer / Teacher)
    PARENT = "PARENT"                # Parent or Legal Guardian


class User(Base, TimestampMixin):
    """Core authenticated user account."""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    school_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("schools.id", ondelete="CASCADE"), index=True, nullable=True
    )
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True, nullable=False)
    username: Mapped[Optional[str]] = mapped_column(String(100), unique=True, index=True, nullable=True)
    hashed_password: Mapped[str] = mapped_column(String(255), nullable=False)
    first_name: Mapped[str] = mapped_column(String(100), nullable=False)
    last_name: Mapped[str] = mapped_column(String(100), nullable=False)
    phone_number: Mapped[Optional[str]] = mapped_column(String(50), index=True, nullable=True)
    role: Mapped[UserRole] = mapped_column(String(50), index=True, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    is_verified: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    # Relationships
    school: Mapped[Optional["School"]] = relationship("School", back_populates="users")
    staff_profile: Mapped[Optional["StaffProfile"]] = relationship(
        "StaffProfile", back_populates="user", uselist=False, cascade="all, delete-orphan"
    )
    parent_profile: Mapped[Optional["ParentProfile"]] = relationship(
        "ParentProfile", back_populates="user", uselist=False, cascade="all, delete-orphan"
    )

    @property
    def full_name(self) -> str:
        return f"{self.first_name} {self.last_name}".strip()

    @property
    def photo_url(self) -> Optional[str]:
        """Uniform photo URL accessor across Parent and Staff user profiles."""
        if self.staff_profile and self.staff_profile.photo_url:
            return self.staff_profile.photo_url
        if self.parent_profile and self.parent_profile.photo_url:
            return self.parent_profile.photo_url
        return None

    @property
    def display_school(self) -> Optional["School"]:
        """The primary educational institution entity for this user context."""
        if "_cached_display_school" in self.__dict__:
            return self.__dict__["_cached_display_school"]
        if self.school:
            self.__dict__["_cached_display_school"] = self.school
            return self.school
        if self.school_id:
            try:
                from app.models.school import School
                from sqlalchemy.orm import object_session
                session = object_session(self)
                if session and session.is_active:
                    s = session.query(School).filter(School.id == self.school_id).first()
                    if s:
                        self.__dict__["_cached_display_school"] = s
                        return s
                from app.database import SessionLocal
                with SessionLocal() as db:
                    s = db.query(School).filter(School.id == self.school_id).first()
                    if s:
                        self.__dict__["_cached_display_school"] = s
                        return s
            except Exception:
                pass
        try:
            if self.parent_profile and self.parent_profile.student_links:
                for link in self.parent_profile.student_links:
                    if link.student and link.student.school:
                        self.__dict__["_cached_display_school"] = link.student.school
                        return link.student.school
        except Exception:
            pass
        return None

    @property
    def pending_guardian_requests_count(self) -> int:
        """Count of pending parent-submitted guardian addition requests awaiting admin review."""
        if self.role != UserRole.SCHOOL_ADMIN or not self.school_id:
            return 0
        if "_cached_pending_req_count" in self.__dict__:
            return self.__dict__["_cached_pending_req_count"]
        try:
            from sqlalchemy import func
            from app.models.guardian_request import GuardianRequest
            from sqlalchemy.orm import object_session
            session = object_session(self)
            if session and session.is_active:
                cnt = session.query(func.count(GuardianRequest.id)).filter(
                    GuardianRequest.school_id == self.school_id,
                    GuardianRequest.status == "PENDING"
                ).scalar() or 0
                self.__dict__["_cached_pending_req_count"] = cnt
                return cnt
            from app.database import SessionLocal
            with SessionLocal() as db:
                cnt = db.query(func.count(GuardianRequest.id)).filter(
                    GuardianRequest.school_id == self.school_id,
                    GuardianRequest.status == "PENDING"
                ).scalar() or 0
                self.__dict__["_cached_pending_req_count"] = cnt
                return cnt
        except Exception:
            return 0

    def __repr__(self) -> str:
        return f"<User id={self.id} email='{self.email}' role='{self.role}'>"


class StaffClassAssignment(Base, TimestampMixin):
    """Many-to-many relationship mapping between school staff/teachers and assigned class groups."""

    __tablename__ = "staff_class_assignments"
    __table_args__ = (
        UniqueConstraint("staff_profile_id", "class_group_id", name="uq_staff_class_assignment"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    school_id: Mapped[int] = mapped_column(
        ForeignKey("schools.id", ondelete="CASCADE"), index=True, nullable=False
    )
    staff_profile_id: Mapped[int] = mapped_column(
        ForeignKey("staff_profiles.id", ondelete="CASCADE"), index=True, nullable=False
    )
    class_group_id: Mapped[int] = mapped_column(
        ForeignKey("class_groups.id", ondelete="CASCADE"), index=True, nullable=False
    )

    # Relationships
    school: Mapped["School"] = relationship("School")
    staff_profile: Mapped["StaffProfile"] = relationship("StaffProfile", back_populates="class_assignments")
    class_group: Mapped["ClassGroup"] = relationship("ClassGroup")

    def __repr__(self) -> str:
        return f"<StaffClassAssignment staff_profile_id={self.staff_profile_id} class_group_id={self.class_group_id}>"


class StaffProfile(Base, TimestampMixin):
    """Operational profile and granular permissions for school staff."""

    __tablename__ = "staff_profiles"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), unique=True, nullable=False
    )
    employee_id: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    department: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    can_scan_qr: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    can_manual_release: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    can_approve_emergency: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    photo_url: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    assigned_class_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("class_groups.id", ondelete="SET NULL"), nullable=True
    )

    user: Mapped["User"] = relationship("User", back_populates="staff_profile")
    assigned_class: Mapped[Optional["ClassGroup"]] = relationship(
        "ClassGroup", foreign_keys=[assigned_class_id]
    )
    class_assignments: Mapped[List["StaffClassAssignment"]] = relationship(
        "StaffClassAssignment", back_populates="staff_profile", cascade="all, delete-orphan"
    )

    @property
    def assigned_classes_list(self) -> List["ClassGroup"]:
        """All class groups currently assigned to this staff member / teacher."""
        if self.class_assignments:
            classes = [a.class_group for a in self.class_assignments if a.class_group is not None]
            if classes:
                return sorted(classes, key=lambda c: c.name)
        if self.assigned_class:
            return [self.assigned_class]
        return []

    @property
    def assigned_class_ids(self) -> List[int]:
        """All class group IDs assigned to this staff member."""
        if self.class_assignments:
            ids = [a.class_group_id for a in self.class_assignments]
            if ids:
                return ids
        if self.assigned_class_id:
            return [self.assigned_class_id]
        return []

    @property
    def assigned_classes_names(self) -> List[str]:
        """Names of all assigned classes."""
        return [c.name for c in self.assigned_classes_list]

    @property
    def assigned_classes_display(self) -> str:
        """Human-readable representation of assigned classes."""
        names = self.assigned_classes_names
        return ", ".join(names) if names else "General / Gate"

    def __repr__(self) -> str:
        return f"<StaffProfile user_id={self.user_id} employee_id='{self.employee_id}'>"


class ParentProfile(Base, TimestampMixin):
    """Profile for parents and legal guardians managing authorized children."""

    __tablename__ = "parent_profiles"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), unique=True, nullable=False
    )
    address: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    emergency_contact_phone: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    identification_number: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    display_password: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    photo_url: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)

    # Relationships
    user: Mapped["User"] = relationship("User", back_populates="parent_profile")
    student_links: Mapped[List["StudentGuardian"]] = relationship(
        "StudentGuardian", back_populates="parent", cascade="all, delete-orphan"
    )
    qr_passes: Mapped[List["QRPass"]] = relationship(
        "QRPass", back_populates="parent", cascade="all, delete-orphan"
    )

    def __repr__(self) -> str:
        return f"<ParentProfile id={self.id} user_id={self.user_id}>"
