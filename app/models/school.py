"""School and tenant settings models."""

from datetime import date
from typing import List, Optional, TYPE_CHECKING
from sqlalchemy import String, Boolean, Text, ForeignKey, UniqueConstraint, Date
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin

if TYPE_CHECKING:
    from app.models.user import User
    from app.models.student import Student, ClassGroup
    from app.models.qr_pass import QRPass
    from app.models.attendance import ArrivalRecord, PickupRecord
    from app.models.audit import AuditLog
    from app.models.subscription import SchoolSubscription, SubscriptionPayment


class School(Base, TimestampMixin):
    """Multi-tenant School entity representing an independent institution."""

    __tablename__ = "schools"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    code: Mapped[str] = mapped_column(String(50), unique=True, index=True, nullable=False)
    address: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    contact_email: Mapped[str] = mapped_column(String(255), nullable=False)
    contact_phone: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    timezone: Mapped[str] = mapped_column(String(100), default="Africa/Lagos", nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    logo_url: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)

    # Academic Term & Session Schedule
    current_term: Mapped[Optional[str]] = mapped_column(String(50), default="First Term", nullable=True)
    academic_session: Mapped[Optional[str]] = mapped_column(String(50), default="2026/2027", nullable=True)
    term_start_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    term_end_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)

    # Relationships
    users: Mapped[List["User"]] = relationship(
        "User", back_populates="school", cascade="all, delete-orphan"
    )
    students: Mapped[List["Student"]] = relationship(
        "Student", back_populates="school", cascade="all, delete-orphan"
    )
    class_groups: Mapped[List["ClassGroup"]] = relationship(
        "ClassGroup", back_populates="school", cascade="all, delete-orphan"
    )
    qr_passes: Mapped[List["QRPass"]] = relationship(
        "QRPass", back_populates="school", cascade="all, delete-orphan"
    )
    arrival_records: Mapped[List["ArrivalRecord"]] = relationship(
        "ArrivalRecord", back_populates="school", cascade="all, delete-orphan"
    )
    pickup_records: Mapped[List["PickupRecord"]] = relationship(
        "PickupRecord", back_populates="school", cascade="all, delete-orphan"
    )
    audit_logs: Mapped[List["AuditLog"]] = relationship(
        "AuditLog", back_populates="school", cascade="all, delete-orphan"
    )
    settings: Mapped[List["SchoolSetting"]] = relationship(
        "SchoolSetting", back_populates="school", cascade="all, delete-orphan"
    )
    subscription: Mapped[Optional["SchoolSubscription"]] = relationship(
        "SchoolSubscription", back_populates="school", uselist=False, cascade="all, delete-orphan"
    )
    payments: Mapped[List["SubscriptionPayment"]] = relationship(
        "SubscriptionPayment", back_populates="school", cascade="all, delete-orphan"
    )

    @property
    def is_operational(self) -> bool:
        """
        True if the school is active and its subscription is currently active / not expired.
        When False, the school is considered inactive or suspended. Users can log in,
        but cannot add students/staff or access drop-off and pickup.
        """
        if not self.is_active:
            return False
        if self.subscription:
            status_val = self.subscription.status.value if hasattr(self.subscription.status, "value") else str(self.subscription.status)
            if status_val in ["SUSPENDED", "CANCELLED", "PAST_DUE"]:
                return False
            if self.subscription.is_expired:
                return False
        return True

    @property
    def is_suspended_or_inactive(self) -> bool:
        """True if the school is suspended, deactivated, or its subscription plan has expired."""
        return not self.is_operational

    @property
    def is_period_ended(self) -> bool:
        """True if the end of the school's subscription period has been reached."""
        if not self.subscription:
            return True
        return self.subscription.is_period_ended

    @property
    def end_of_period_reached(self) -> bool:
        """Alias for is_period_ended."""
        return self.is_period_ended

    @property
    def term_duration_days(self) -> Optional[int]:
        """Number of calendar days for the current configured term."""
        if self.term_start_date and self.term_end_date:
            return (self.term_end_date - self.term_start_date).days
        return None

    @property
    def term_start_date_formatted(self) -> str:
        if self.term_start_date:
            return self.term_start_date.strftime("%d %B %Y")
        return "Not Set"

    @property
    def term_end_date_formatted(self) -> str:
        if self.term_end_date:
            return self.term_end_date.strftime("%d %B %Y")
        return "Not Set"

    @property
    def term_display(self) -> str:
        """Display label for term and session, e.g. 'First Term (2026/2027)'."""
        term = self.current_term or "First Term"
        session = self.academic_session or "2026/2027"
        return f"{term} ({session})"

    def __repr__(self) -> str:
        return f"<School id={self.id} code='{self.code}' name='{self.name}'>"


class SchoolSetting(Base, TimestampMixin):
    """Configurable settings for each individual school tenant."""

    __tablename__ = "school_settings"
    __table_args__ = (
        UniqueConstraint("school_id", "key", name="uq_school_setting_key"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    school_id: Mapped[int] = mapped_column(
        ForeignKey("schools.id", ondelete="CASCADE"), index=True, nullable=False
    )
    key: Mapped[str] = mapped_column(String(100), nullable=False)
    value: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)

    school: Mapped["School"] = relationship("School", back_populates="settings")

    def __repr__(self) -> str:
        return f"<SchoolSetting school_id={self.school_id} key='{self.key}'>"
