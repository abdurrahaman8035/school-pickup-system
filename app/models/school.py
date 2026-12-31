"""School and tenant settings models."""

from datetime import date
from typing import List, Optional, TYPE_CHECKING
from sqlalchemy import String, Boolean, Text, ForeignKey, UniqueConstraint, Date, Integer
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin
from app.timezone import today_lagos

if TYPE_CHECKING:
    from app.models.user import User
    from app.models.student import Student, ClassGroup, SchoolSection
    from app.models.qr_pass import QRPass
    from app.models.attendance import ArrivalRecord, PickupRecord
    from app.models.subscription import SchoolSubscription, SubscriptionPayment
    from app.models.invoice import Invoice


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

    # Variable per-student term billing fee (stored in kobo: e.g. 50,000 kobo = ₦500, 100,000 kobo = ₦1,000)
    fee_per_student_kobo: Mapped[int] = mapped_column(Integer, default=50000, nullable=False)

    # Student capacity indication on platform admin (optional quota/target, e.g. 250, 500, 1000)
    student_capacity: Mapped[Optional[int]] = mapped_column(Integer, nullable=True, default=None)

    # Per-school configurable dashboard greeting (e.g. "Hello", "Hi", "Assalamu Alaikum Wa rahmatullah")
    greeting: Mapped[Optional[str]] = mapped_column(String(120), default="Hello", nullable=True)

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
    sections: Mapped[List["SchoolSection"]] = relationship(
        "SchoolSection", back_populates="school", cascade="all, delete-orphan"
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
    settings: Mapped[List["SchoolSetting"]] = relationship(
        "SchoolSetting", back_populates="school", cascade="all, delete-orphan"
    )
    subscription: Mapped[Optional["SchoolSubscription"]] = relationship(
        "SchoolSubscription", back_populates="school", uselist=False, cascade="all, delete-orphan"
    )
    payments: Mapped[List["SubscriptionPayment"]] = relationship(
        "SubscriptionPayment", back_populates="school", cascade="all, delete-orphan"
    )
    invoices: Mapped[List["Invoice"]] = relationship(
        "Invoice", back_populates="school", cascade="all, delete-orphan", order_by="desc(Invoice.id)"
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
            if self.subscription.is_expired or self.subscription.is_period_ended:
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
        if self.subscription.is_period_ended:
            return True
        if not self.subscription.expires_at and self.term_end_date:
            return today_lagos() >= self.term_end_date
        return False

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

    @property
    def display_greeting(self) -> str:
        """Per-school dashboard greeting fallback ('Hello' if unset or blank)."""
        g = (self.greeting or "").strip().rstrip(",!")
        return g if g else "Hello"

    @property
    def fee_per_student_naira(self) -> float:
        """Configured variable fee per student per term in Naira (e.g. 500.0 or 1000.0)."""
        return (self.fee_per_student_kobo or 50000) / 100.0

    @property
    def active_students_count(self) -> int:
        """Live count of currently registered active students for dynamic enrollment billing."""
        if "students" in self.__dict__ and self.__dict__["students"] is not None:
            return sum(1 for s in self.__dict__["students"] if getattr(s, "is_active", True))
        try:
            from sqlalchemy import func
            from sqlalchemy.orm import object_session
            from app.models.student import Student
            session = object_session(self)
            if session and session.is_active and self.id:
                return session.query(func.count(Student.id)).filter(
                    Student.school_id == self.id,
                    Student.is_active == True
                ).scalar() or 0
        except Exception:
            pass
        if hasattr(self, "students") and self.students is not None:
            return sum(1 for s in self.students if getattr(s, "is_active", True))
        return 0

    @property
    def total_students_count(self) -> int:
        """Count of all registered students."""
        if "students" in self.__dict__ and self.__dict__["students"] is not None:
            return len(self.__dict__["students"])
        try:
            from sqlalchemy import func
            from sqlalchemy.orm import object_session
            from app.models.student import Student
            session = object_session(self)
            if session and session.is_active and self.id:
                return session.query(func.count(Student.id)).filter(
                    Student.school_id == self.id
                ).scalar() or 0
        except Exception:
            pass
        if hasattr(self, "students") and self.students is not None:
            return len(self.students)
        return 0

    @property
    def capacity_display(self) -> str:
        """Human-readable capacity indication."""
        if self.student_capacity and self.student_capacity > 0:
            return f"{self.active_students_count} / {self.student_capacity} students"
        return f"{self.active_students_count} students (Flexible)"

    @property
    def capacity_indicator(self) -> str:
        """Capacity status indication for platform admin."""
        if self.student_capacity and self.student_capacity > 0:
            return f"{self.active_students_count}/{self.student_capacity}"
        return f"{self.active_students_count}"

    @property
    def capacity_percent(self) -> int:
        """Percentage of student capacity used."""
        if self.student_capacity and self.student_capacity > 0:
            return min(100, int((self.active_students_count / self.student_capacity) * 100))
        return 0

    @property
    def current_term_bill_kobo(self) -> int:
        """Dynamic term bill in kobo = live active registered students * specified fee per student."""
        return self.active_students_count * (self.fee_per_student_kobo or 50000)

    @property
    def current_term_bill_naira(self) -> float:
        """Dynamic term bill in Naira = live active registered students * specified fee per student."""
        return round(self.current_term_bill_kobo / 100.0, 2)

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
