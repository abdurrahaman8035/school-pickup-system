"""Model for parent-submitted guardian addition requests awaiting school admin approval."""

from datetime import datetime, timezone
from typing import Optional, TYPE_CHECKING
from sqlalchemy import String, Boolean, Text, ForeignKey, DateTime
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin

if TYPE_CHECKING:
    from app.models.school import School
    from app.models.user import User, ParentProfile
    from app.models.student import Student


class GuardianRequest(Base, TimestampMixin):
    """
    Request submitted by a parent to add a new authorized guardian for their child.
    Must be reviewed and approved by a School Administrator before the new guardian
    can log in or access the portal.
    """

    __tablename__ = "guardian_requests"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    school_id: Mapped[int] = mapped_column(
        ForeignKey("schools.id", ondelete="CASCADE"), index=True, nullable=False
    )
    parent_user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False
    )
    student_id: Mapped[int] = mapped_column(
        ForeignKey("students.id", ondelete="CASCADE"), index=True, nullable=False
    )
    first_name: Mapped[str] = mapped_column(String(100), nullable=False)
    last_name: Mapped[str] = mapped_column(String(100), nullable=False)
    email: Mapped[str] = mapped_column(String(255), nullable=False)
    username: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    phone_number: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    relationship_type: Mapped[str] = mapped_column(String(50), default="OTHER", nullable=False)
    display_password: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    hashed_password: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    photo_url: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    can_pickup: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    can_dropoff: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(50), default="PENDING", index=True, nullable=False)
    reviewed_by_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    reviewed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    rejection_reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_parent_profile_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("parent_profiles.id", ondelete="SET NULL"), nullable=True
    )

    # Relationships
    school: Mapped["School"] = relationship("School")
    requesting_parent: Mapped["User"] = relationship("User", foreign_keys=[parent_user_id])
    student: Mapped["Student"] = relationship("Student")
    reviewed_by: Mapped[Optional["User"]] = relationship("User", foreign_keys=[reviewed_by_id])
    created_parent_profile: Mapped[Optional["ParentProfile"]] = relationship(
        "ParentProfile", foreign_keys=[created_parent_profile_id]
    )

    @property
    def full_name(self) -> str:
        return f"{self.first_name} {self.last_name}".strip()

    @property
    def is_pending(self) -> bool:
        return self.status == "PENDING"

    @property
    def is_approved(self) -> bool:
        return self.status == "APPROVED"

    @property
    def is_rejected(self) -> bool:
        return self.status == "REJECTED"

    def __repr__(self) -> str:
        return f"<GuardianRequest id={self.id} student_id={self.student_id} status='{self.status}'>"
