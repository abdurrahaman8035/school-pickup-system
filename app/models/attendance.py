"""Arrival and Pickup transaction records."""

from datetime import date, datetime, timezone
from enum import Enum
from typing import Optional, TYPE_CHECKING
from sqlalchemy import String, Date, DateTime, ForeignKey, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base

if TYPE_CHECKING:
    from app.models.school import School
    from app.models.student import Student
    from app.models.user import User, ParentProfile
    from app.models.qr_pass import QRPass


class ArrivalStatus(str, Enum):
    """Attendance state for an arrival session."""
    ON_CAMPUS = "ON_CAMPUS"
    PICKED_UP = "PICKED_UP"
    MARKED_ABSENT = "MARKED_ABSENT"


class PickupVerificationOutcome(str, Enum):
    """Result of collector identity and authorization checks during pickup."""
    VERIFIED_GUARDIAN = "VERIFIED_GUARDIAN"
    EMERGENCY_OVERRIDE = "EMERGENCY_OVERRIDE"
    REJECTED = "REJECTED"


class ArrivalRecord(Base):
    """Student campus arrival transaction."""

    __tablename__ = "arrival_records"
    __table_args__ = (
        # Ensure only one arrival session can exist per student per calendar date
        UniqueConstraint("school_id", "student_id", "arrival_date", name="uq_student_daily_arrival"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    school_id: Mapped[int] = mapped_column(
        ForeignKey("schools.id", ondelete="CASCADE"), index=True, nullable=False
    )
    student_id: Mapped[int] = mapped_column(
        ForeignKey("students.id", ondelete="CASCADE"), index=True, nullable=False
    )
    arrival_date: Mapped[date] = mapped_column(Date, index=True, nullable=False)
    arrival_time: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False
    )
    staff_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), index=True, nullable=False
    )
    qr_pass_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("qr_passes.id", ondelete="SET NULL"), nullable=True
    )
    status: Mapped[ArrivalStatus] = mapped_column(
        String(50), default=ArrivalStatus.ON_CAMPUS, index=True, nullable=False
    )
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False
    )

    # Relationships
    school: Mapped["School"] = relationship("School", back_populates="arrival_records")
    student: Mapped["Student"] = relationship("Student", back_populates="arrival_records")
    staff: Mapped["User"] = relationship("User", foreign_keys=[staff_id])
    qr_pass: Mapped[Optional["QRPass"]] = relationship("QRPass")
    pickup_record: Mapped[Optional["PickupRecord"]] = relationship(
        "PickupRecord", back_populates="arrival_record", uselist=False
    )

    def __repr__(self) -> str:
        return f"<ArrivalRecord id={self.id} student_id={self.student_id} date={self.arrival_date} status='{self.status}'>"


class PickupRecord(Base):
    """Verified student departure / pickup transaction."""

    __tablename__ = "pickup_records"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    school_id: Mapped[int] = mapped_column(
        ForeignKey("schools.id", ondelete="CASCADE"), index=True, nullable=False
    )
    student_id: Mapped[int] = mapped_column(
        ForeignKey("students.id", ondelete="CASCADE"), index=True, nullable=False
    )
    arrival_id: Mapped[int] = mapped_column(
        ForeignKey("arrival_records.id", ondelete="RESTRICT"), unique=True, index=True, nullable=False
    )
    collector_parent_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("parent_profiles.id", ondelete="RESTRICT"), nullable=True
    )
    pickup_time: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False
    )
    staff_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), index=True, nullable=False
    )
    qr_pass_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("qr_passes.id", ondelete="SET NULL"), nullable=True
    )
    verification_outcome: Mapped[PickupVerificationOutcome] = mapped_column(
        String(50), default=PickupVerificationOutcome.VERIFIED_GUARDIAN, nullable=False
    )
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    emergency_approved_by_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False
    )

    # Relationships
    school: Mapped["School"] = relationship("School", back_populates="pickup_records")
    student: Mapped["Student"] = relationship("Student", back_populates="pickup_records")
    arrival_record: Mapped["ArrivalRecord"] = relationship(
        "ArrivalRecord", back_populates="pickup_record"
    )
    collector: Mapped[Optional["ParentProfile"]] = relationship("ParentProfile")
    staff: Mapped["User"] = relationship("User", foreign_keys=[staff_id])
    emergency_approver: Mapped[Optional["User"]] = relationship(
        "User", foreign_keys=[emergency_approved_by_id]
    )
    qr_pass: Mapped[Optional["QRPass"]] = relationship("QRPass")

    def __repr__(self) -> str:
        return f"<PickupRecord id={self.id} student_id={self.student_id} outcome='{self.verification_outcome}'>"
