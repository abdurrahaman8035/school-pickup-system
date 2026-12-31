"""Model for gate arrival alerts notifying class teachers to release students."""

from datetime import datetime, timezone
from typing import Optional, TYPE_CHECKING
from sqlalchemy import String, ForeignKey, DateTime
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin

if TYPE_CHECKING:
    from app.models.school import School
    from app.models.student import Student, ClassGroup
    from app.models.user import User, ParentProfile
    from app.models.qr_pass import QRPass


class GateAlert(Base, TimestampMixin):
    """
    Live alert dispatched when a parent/guardian scans a pickup pass at the gate.
    Notifies classroom teachers immediately so the student can be sent to the gate
    without making parents wait.
    """

    __tablename__ = "gate_alerts"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    school_id: Mapped[int] = mapped_column(
        ForeignKey("schools.id", ondelete="CASCADE"), index=True, nullable=False
    )
    student_id: Mapped[int] = mapped_column(
        ForeignKey("students.id", ondelete="CASCADE"), index=True, nullable=False
    )
    class_group_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("class_groups.id", ondelete="SET NULL"), index=True, nullable=True
    )
    collector_parent_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("parent_profiles.id", ondelete="SET NULL"), nullable=True
    )
    collector_name: Mapped[str] = mapped_column(String(255), nullable=False)
    collector_relationship: Mapped[str] = mapped_column(String(50), default="GUARDIAN", nullable=False)
    collector_photo_url: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    qr_pass_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("qr_passes.id", ondelete="SET NULL"), nullable=True
    )
    status: Mapped[str] = mapped_column(String(50), default="PENDING", index=True, nullable=False)  # PENDING, DISPATCHED, RELEASED
    dispatched_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    dispatched_by_user_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    released_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    # Relationships
    school: Mapped["School"] = relationship("School")
    student: Mapped["Student"] = relationship("Student")
    class_group: Mapped[Optional["ClassGroup"]] = relationship("ClassGroup")
    collector: Mapped[Optional["ParentProfile"]] = relationship("ParentProfile")
    dispatched_by: Mapped[Optional["User"]] = relationship("User", foreign_keys=[dispatched_by_user_id])
    qr_pass: Mapped[Optional["QRPass"]] = relationship("QRPass")

    @property
    def is_pending(self) -> bool:
        return self.status == "PENDING"

    @property
    def is_dispatched(self) -> bool:
        return self.status == "DISPATCHED"

    @property
    def is_released(self) -> bool:
        return self.status == "RELEASED"

    def __repr__(self) -> str:
        return f"<GateAlert id={self.id} student_id={self.student_id} status='{self.status}'>"
