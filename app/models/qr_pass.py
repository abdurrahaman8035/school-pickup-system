"""Purpose-specific, short-lived QR pass models with cryptographic token hashing."""

from datetime import datetime, timezone
from enum import Enum
from typing import Optional, TYPE_CHECKING
from sqlalchemy import String, ForeignKey, DateTime, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin

if TYPE_CHECKING:
    from app.models.school import School
    from app.models.user import ParentProfile, User
    from app.models.student import Student


class QRPassPurpose(str, Enum):
    """The explicit intended operational purpose for this QR pass."""
    DROP_OFF = "DROP_OFF"
    PICKUP = "PICKUP"


class QRPassStatus(str, Enum):
    """Lifecycle state of the QR pass."""
    ACTIVE = "ACTIVE"
    USED = "USED"
    EXPIRED = "EXPIRED"
    REVOKED = "REVOKED"


class QRPass(Base, TimestampMixin):
    """
    Short-lived, purpose-specific QR pass generated on the parent's smartphone.
    Stores a SHA-256 hash of the bearer token to prevent offline forgery and leakage.
    """

    __tablename__ = "qr_passes"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    school_id: Mapped[int] = mapped_column(
        ForeignKey("schools.id", ondelete="CASCADE"), index=True, nullable=False
    )
    parent_id: Mapped[int] = mapped_column(
        ForeignKey("parent_profiles.id", ondelete="CASCADE"), index=True, nullable=False
    )
    student_id: Mapped[int] = mapped_column(
        ForeignKey("students.id", ondelete="CASCADE"), index=True, nullable=False
    )
    purpose: Mapped[QRPassPurpose] = mapped_column(String(50), index=True, nullable=False)
    
    # Cryptographic hash (SHA-256) of the bearer token; raw token is NEVER stored in database
    token_hash: Mapped[str] = mapped_column(String(128), unique=True, index=True, nullable=False)
    
    status: Mapped[QRPassStatus] = mapped_column(
        String(50), default=QRPassStatus.ACTIVE, index=True, nullable=False
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True, nullable=False)
    used_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    used_by_staff_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    revoked_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    revocation_reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    # Relationships
    school: Mapped["School"] = relationship("School", back_populates="qr_passes")
    parent: Mapped["ParentProfile"] = relationship("ParentProfile", back_populates="qr_passes")
    student: Mapped["Student"] = relationship("Student", back_populates="qr_passes")
    used_by_staff: Mapped[Optional["User"]] = relationship("User", foreign_keys=[used_by_staff_id])

    def is_valid_now(self, now: Optional[datetime] = None) -> bool:
        """Check if pass is active and within expiration time."""
        current_time = now or datetime.now(timezone.utc)
        if self.status != QRPassStatus.ACTIVE:
            return False
        exp = self.expires_at if self.expires_at.tzinfo else self.expires_at.replace(tzinfo=timezone.utc)
        cur = current_time if current_time.tzinfo else current_time.replace(tzinfo=timezone.utc)
        if cur >= exp:
            return False
        return True

    def __repr__(self) -> str:
        return f"<QRPass id={self.id} purpose='{self.purpose}' status='{self.status}' student_id={self.student_id}>"
