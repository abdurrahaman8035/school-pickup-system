"""User, role definitions, and staff/parent profile models."""

from enum import Enum
from typing import List, Optional, TYPE_CHECKING
from sqlalchemy import String, Boolean, ForeignKey, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin

if TYPE_CHECKING:
    from app.models.school import School
    from app.models.student import StudentGuardian
    from app.models.qr_pass import QRPass
    from app.models.audit import AuditLog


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
    audit_logs: Mapped[List["AuditLog"]] = relationship(
        "AuditLog", back_populates="actor", foreign_keys="AuditLog.actor_user_id"
    )

    @property
    def full_name(self) -> str:
        return f"{self.first_name} {self.last_name}".strip()

    @property
    def display_school(self) -> Optional["School"]:
        """The primary educational institution entity for this user context."""
        if self.school:
            return self.school
        if self.parent_profile and self.parent_profile.student_links:
            for link in self.parent_profile.student_links:
                if link.student and link.student.school:
                    return link.student.school
        return None

    def __repr__(self) -> str:
        return f"<User id={self.id} email='{self.email}' role='{self.role}'>"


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

    user: Mapped["User"] = relationship("User", back_populates="staff_profile")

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
