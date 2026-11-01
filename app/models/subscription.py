"""SaaS subscription plans and school subscription models."""

from datetime import datetime, timezone
from enum import Enum
from typing import Optional, TYPE_CHECKING
from sqlalchemy import String, Integer, Boolean, DateTime, ForeignKey, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin

if TYPE_CHECKING:
    from app.models.school import School


class SubscriptionStatus(str, Enum):
    """Lifecycle status for a school's platform subscription."""
    TRIAL = "TRIAL"
    ACTIVE = "ACTIVE"
    PAST_DUE = "PAST_DUE"
    SUSPENDED = "SUSPENDED"
    CANCELLED = "CANCELLED"


class SubscriptionPlan(Base, TimestampMixin):
    """Available subscription tiers with resource limits."""

    __tablename__ = "subscription_plans"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    code: Mapped[str] = mapped_column(String(50), unique=True, index=True, nullable=False)
    max_students: Mapped[int] = mapped_column(Integer, default=200, nullable=False)
    max_staff: Mapped[int] = mapped_column(Integer, default=20, nullable=False)
    price_kobo: Mapped[int] = mapped_column(Integer, default=0, nullable=False)  # stored in minor units (cents)
    currency: Mapped[str] = mapped_column(String(10), default="USD", nullable=False)
    features_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    @property
    def price_dollars(self) -> float:
        """Subscription price in dollars (supports float or int)."""
        val = self.price_kobo / 100.0
        return int(val) if val.is_integer() else round(val, 2)

    @property
    def price_cents(self) -> int:
        """Subscription price in cents (minor currency unit)."""
        return self.price_kobo

    @property
    def price_formatted(self) -> str:
        """Formatted display price, e.g. '14.99' or 'Custom'."""
        if self.price_kobo == 0:
            return "Custom"
        val = self.price_kobo / 100.0
        return f"{val:.2f}" if not val.is_integer() else f"{int(val)}"

    def __repr__(self) -> str:
        return f"<SubscriptionPlan code='{self.code}' max_students={self.max_students}>"


class SchoolSubscription(Base, TimestampMixin):
    """Current subscription state for an enrolled school."""

    __tablename__ = "school_subscriptions"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    school_id: Mapped[int] = mapped_column(
        ForeignKey("schools.id", ondelete="CASCADE"), unique=True, nullable=False
    )
    plan_id: Mapped[int] = mapped_column(
        ForeignKey("subscription_plans.id", ondelete="RESTRICT"), nullable=False
    )
    status: Mapped[SubscriptionStatus] = mapped_column(
        String(50), default=SubscriptionStatus.TRIAL, nullable=False
    )
    starts_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False
    )
    expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    auto_renew: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    # Relationships
    school: Mapped["School"] = relationship("School", back_populates="subscription")
    plan: Mapped["SubscriptionPlan"] = relationship("SubscriptionPlan")

    def __repr__(self) -> str:
        return f"<SchoolSubscription school_id={self.school_id} status='{self.status}'>"
