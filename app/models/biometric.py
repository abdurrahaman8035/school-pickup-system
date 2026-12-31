"""Biometric / WebAuthn platform authenticator (fingerprint) credential model."""

from datetime import datetime
from typing import Optional, TYPE_CHECKING
from sqlalchemy import String, Integer, ForeignKey, Text, DateTime
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin

if TYPE_CHECKING:
    from app.models.user import User


class BiometricCredential(Base, TimestampMixin):
    """Stores a user's registered WebAuthn platform biometric (fingerprint) credential."""

    __tablename__ = "biometric_credentials"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False
    )
    credential_id: Mapped[str] = mapped_column(
        String(512), unique=True, index=True, nullable=False
    )
    public_key: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    public_key_alg: Mapped[int] = mapped_column(Integer, default=-7, nullable=False)
    sign_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    device_name: Mapped[str] = mapped_column(
        String(255), default="Fingerprint Device", nullable=False
    )
    transports: Mapped[Optional[str]] = mapped_column(
        String(255), default="internal", nullable=True
    )
    last_used_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    user: Mapped["User"] = relationship("User")

    def __repr__(self) -> str:
        return f"<BiometricCredential id={self.id} user_id={self.user_id} device='{self.device_name}'>"
