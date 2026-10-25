"""Immutable audit logging models for compliance and security auditing."""

from datetime import datetime, timezone
from typing import Optional, TYPE_CHECKING
from sqlalchemy import String, DateTime, ForeignKey, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base

if TYPE_CHECKING:
    from app.models.school import School
    from app.models.user import User


class AuditLog(Base):
    """
    Immutable audit event trail.
    Tracks critical actions including authentication, permissions changes,
    QR pass generation, arrivals, pickups, and emergency overrides.
    """

    __tablename__ = "audit_logs"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    school_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("schools.id", ondelete="CASCADE"), index=True, nullable=True
    )
    actor_user_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True, nullable=True
    )
    event_type: Mapped[str] = mapped_column(String(100), index=True, nullable=False)
    target_type: Mapped[str] = mapped_column(String(100), index=True, nullable=False)
    target_id: Mapped[Optional[str]] = mapped_column(String(100), index=True, nullable=True)
    ip_address: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    details_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), index=True, nullable=False
    )

    # Relationships
    school: Mapped[Optional["School"]] = relationship("School", back_populates="audit_logs")
    actor: Mapped[Optional["User"]] = relationship(
        "User", back_populates="audit_logs", foreign_keys=[actor_user_id]
    )

    def __repr__(self) -> str:
        return f"<AuditLog id={self.id} event='{self.event_type}' target='{self.target_type}:{self.target_id}'>"
