"""SafePik subscription plans and school subscription models."""

from datetime import datetime, timezone
from enum import Enum
from typing import Optional, TYPE_CHECKING
from sqlalchemy import String, Integer, Boolean, DateTime, ForeignKey, Text, Float
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin
from app.timezone import today_lagos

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
    min_students: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    max_students: Mapped[int] = mapped_column(Integer, default=200, nullable=False)
    max_staff: Mapped[int] = mapped_column(Integer, default=20, nullable=False)
    price_kobo: Mapped[int] = mapped_column(Integer, default=0, nullable=False)  # stored in minor units (cents)
    currency: Mapped[str] = mapped_column(String(10), default="USD", nullable=False)
    billing_interval: Mapped[str] = mapped_column(String(50), default="term", nullable=False)
    description: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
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

    @property
    def price_display(self) -> str:
        """Formatted display price with Naira sign and interval, e.g. '₦59.99 / term' or 'Custom Pricing'."""
        if self.price_kobo == 0:
            return "Custom Pricing"
        val = self.price_kobo / 100.0
        val_str = f"{val:,.2f}" if not val.is_integer() else f"{int(val):,}"
        interval = f" / {self.billing_interval}" if self.billing_interval else ""
        return f"₦{val_str}{interval}"

    @property
    def capacity_display(self) -> str:
        """Dynamic display of student enrollment capacity reflecting min and max limits."""
        min_s = self.min_students if self.min_students is not None else 0
        max_s = self.max_students if self.max_students is not None else 0

        # Per-Student Variable Capacity
        if self.code in ("PER_STUDENT_TERM", "FREE_TRIAL") and (max_s >= 10000 or max_s == 0):
            return "Flexible (All registered students)"

        # Custom / Over quota tier (e.g. For schools with over 1,000 students)
        if min_s >= 1000 and (max_s >= 10000 or max_s <= min_s or max_s == 0):
            return f"Over {min_s:,} students"

        if (self.code and self.code.upper() == "CUSTOM") and (max_s >= 10000 or max_s == 0):
            return f"Over {min_s:,} students" if min_s > 0 else "Over 1,000 students"

        # Explicit student range, e.g. 501–1,000 students or 151–500 students
        if min_s > 1 and max_s > min_s:
            return f"{min_s:,}–{max_s:,} students"

        # Lower bound is 0 or 1, e.g. Up to 150 students
        if max_s > 0 and max_s < 10000:
            return f"Up to {max_s:,} students"

        if min_s > 0:
            return f"Over {min_s:,} students"

        return "Custom capacity"

    @property
    def features_dict(self) -> dict:
        """Parse features JSON into a dictionary."""
        if not self.features_json:
            return {}
        try:
            import json
            return json.loads(self.features_json)
        except Exception:
            return {}

    def __repr__(self) -> str:
        return f"<SubscriptionPlan code='{self.code}' min_students={self.min_students} max_students={self.max_students}>"


class SchoolSubscription(Base, TimestampMixin):
    """Current subscription state for an enrolled school."""

    __tablename__ = "school_subscriptions"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    school_id: Mapped[int] = mapped_column(
        ForeignKey("schools.id", ondelete="CASCADE"), unique=True, nullable=False
    )
    plan_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("subscription_plans.id", ondelete="SET NULL"), nullable=True
    )
    status: Mapped[SubscriptionStatus] = mapped_column(
        String(50), default=SubscriptionStatus.TRIAL, nullable=False
    )
    starts_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False
    )
    expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    auto_renew: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    billing_cycle: Mapped[str] = mapped_column(String(50), default="term", nullable=False)

    # Relationships
    school: Mapped["School"] = relationship("School", back_populates="subscription")
    plan: Mapped[Optional["SubscriptionPlan"]] = relationship("SubscriptionPlan")

    @property
    def is_trial(self) -> bool:
        """True if the school is currently in its complimentary free trial period."""
        status_val = self.status.value if hasattr(self.status, 'value') else str(self.status)
        return status_val == "TRIAL"

    @property
    def subscription_type(self) -> str:
        """Subscription type code: 'TRIAL' or 'PAID'."""
        return "TRIAL" if self.is_trial else "PAID"

    @property
    def subscription_type_display(self) -> str:
        """Human-readable display for the 2 official subscription types."""
        return "Free trial" if self.is_trial else "Paid subscription per child per term"

    @property
    def plan_type_display(self) -> str:
        """Display label for subscription license (2 types only: Free trial or Paid subscription per child per term)."""
        if self.is_trial:
            return "Free trial"
        if self.is_session_subscription:
            return "Paid subscription per child per term (Full Session)"
        return "Paid subscription per child per term"

    @property
    def starts_at_formatted(self) -> str:
        """Formatted start period date, e.g. '04 November 2026'."""
        if not self.starts_at:
            return "Not Set"
        return self.starts_at.strftime("%d %B %Y")

    @property
    def period_display(self) -> str:
        """Formatted period from start date to end date."""
        return f"{self.starts_at_formatted} – {self.expires_at_formatted}"

    @property
    def is_session_subscription(self) -> bool:
        """True if the subscription covers the full academic session (3 terms)."""
        return (self.billing_cycle or "term").lower() == "session"

    @property
    def plan_price_formatted(self) -> str:
        """Display formatted rate per child per term in Naira."""
        if self.is_trial:
            return "Free Trial"
        if self.school:
            return f"₦{self.school.fee_per_student_naira:,.0f} / child / term"
        return "₦500 / child / term"

    @property
    def plan_price_display(self) -> str:
        """Formatted charge display for this subscription in Naira."""
        if self.is_trial:
            return "Free Trial"
        if self.school:
            return f"₦{self.school.fee_per_student_naira:,.0f} / child / term"
        return "₦500 / child / term"

    @property
    def is_expired(self) -> bool:
        """True if the subscription expiration date has passed."""
        if not self.expires_at:
            return False
        now = datetime.now(timezone.utc)
        exp = self.expires_at
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=timezone.utc)
        return now >= exp

    @property
    def is_period_ended(self) -> bool:
        """True if the end of the subscription period has been reached."""
        if self.is_expired:
            return True
        if not self.expires_at:
            return False
        exp = self.expires_at
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=timezone.utc)
        # When configured from a date picker (saved as 23:59:59 or 00:00:00), reaching that date ends the period
        if (exp.hour == 23 and exp.minute == 59 and exp.second == 59) or (exp.hour == 0 and exp.minute == 0 and exp.second == 0):
            return today_lagos() >= exp.date()
        return False

    @property
    def end_of_period_reached(self) -> bool:
        """Alias for is_period_ended: True if the end date/time of the subscription period has arrived."""
        return self.is_period_ended

    @property
    def is_used_up(self) -> bool:
        """True if the subscription plan has been used up (period ended, 0 days, or terminal status)."""
        if self.is_period_ended or self.is_expired:
            return True
        if self.days_remaining is not None and self.days_remaining <= 0 and self.expires_at is not None:
            return True
        if self.status in [SubscriptionStatus.PAST_DUE, SubscriptionStatus.CANCELLED]:
            return True
        return False

    @property
    def is_expiring_soon(self) -> bool:
        """True if expiring within 14 days and not yet expired."""
        if self.is_expired or self.days_remaining is None:
            return False
        return self.days_remaining <= 14

    @property
    def banner_border_class(self) -> str:
        """Bootstrap border color for the dashboard card accent."""
        if self.is_expired:
            return "border-danger"
        if self.is_expiring_soon:
            return "border-warning"
        return "border-primary"

    @property
    def days_remaining(self) -> Optional[int]:
        """Number of full days remaining until expiration.
        
        Returns None if expires_at is not set (ongoing/unlimited).
        Returns 0 if expiring today or already expired.
        """
        if not self.expires_at:
            return None
        now = datetime.now(timezone.utc)
        exp = self.expires_at
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=timezone.utc)
        diff = exp - now
        total_seconds = diff.total_seconds()
        if total_seconds <= 0:
            return 0
        return int(total_seconds // 86400)

    @property
    def days_remaining_display(self) -> str:
        """Human-friendly display of days remaining to subscription end."""
        if not self.expires_at:
            return "Ongoing / Unlimited"
        if self.is_expired:
            return "Expired"
        days = self.days_remaining
        if days == 0:
            return "Expires today"
        elif days == 1:
            return "1 day remaining"
        else:
            return f"{days} days remaining"

    @property
    def expires_at_formatted(self) -> str:
        """Formatted expiration date, e.g. '02 March 2027'."""
        if not self.expires_at:
            return "Ongoing / Unlimited"
        return self.expires_at.strftime("%d %B %Y")

    @property
    def status_display(self) -> str:
        """Formatted status label for badge display."""
        if self.is_expired:
            return "EXPIRED"
        status_val = self.status.value if hasattr(self.status, 'value') else str(self.status)
        if status_val == "TRIAL":
            return "FREE TRIAL"
        return status_val.replace("_", " ").upper()

    @property
    def status_badge_class(self) -> str:
        """Bootstrap badge styling class based on status and time remaining."""
        if self.is_expired:
            return "bg-danger text-white"
        status_val = self.status.value if hasattr(self.status, 'value') else str(self.status)
        if status_val in ["CANCELLED", "SUSPENDED", "PAST_DUE"]:
            return "bg-danger text-white"
        if status_val == "TRIAL":
            return "bg-info text-white"
        if self.is_expiring_soon:
            return "bg-warning text-dark"
        return "bg-success text-white"

    @property
    def days_badge_class(self) -> str:
        """Badge text and subtle background class for days remaining indicator."""
        if self.is_expired:
            return "text-danger bg-danger-subtle border-danger-subtle"
        if self.is_expiring_soon:
            return "text-warning-emphasis bg-warning-subtle border-warning-subtle"
        return "text-success bg-success-subtle border-success-subtle"

    def __repr__(self) -> str:
        return f"<SchoolSubscription school_id={self.school_id} status='{self.status}'>"


class SubscriptionPayment(Base, TimestampMixin):
    """Ledger of subscription payments made via Paystack or other gateways."""

    __tablename__ = "subscription_payments"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    school_id: Mapped[int] = mapped_column(
        ForeignKey("schools.id", ondelete="CASCADE"), index=True, nullable=False
    )
    subscription_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("school_subscriptions.id", ondelete="SET NULL"), nullable=True
    )
    plan_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("subscription_plans.id", ondelete="SET NULL"), nullable=True
    )
    student_count: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    fee_per_student_kobo: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    reference: Mapped[str] = mapped_column(String(100), unique=True, index=True, nullable=False)
    amount_kobo: Mapped[int] = mapped_column(Integer, nullable=False)  # in kobo for Paystack
    amount_naira: Mapped[float] = mapped_column(Float, nullable=False)
    amount_usd: Mapped[float] = mapped_column(Float, nullable=False)
    fx_rate: Mapped[float] = mapped_column(Float, nullable=False)
    currency: Mapped[str] = mapped_column(String(10), default="NGN", nullable=False)
    billing_cycle: Mapped[str] = mapped_column(String(50), default="term", nullable=False)
    discount_percent: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    original_amount_usd: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    discount_amount_usd: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    status: Mapped[str] = mapped_column(String(50), default="PENDING", index=True, nullable=False)
    gateway: Mapped[str] = mapped_column(String(50), default="PAYSTACK", nullable=False)
    paystack_channel: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    paid_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    metadata_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    # Relationships
    school: Mapped["School"] = relationship("School", back_populates="payments")
    plan: Mapped[Optional["SubscriptionPlan"]] = relationship("SubscriptionPlan")
    subscription: Mapped[Optional["SchoolSubscription"]] = relationship("SchoolSubscription")

    @property
    def subscription_type_display(self) -> str:
        """Display name of subscription license type for payment receipt."""
        return "Paid subscription per child per term"

    @property
    def fee_per_student_naira(self) -> float:
        """Rate per student in Naira."""
        if self.fee_per_student_kobo is not None:
            return self.fee_per_student_kobo / 100.0
        if self.school:
            return self.school.fee_per_student_naira
        return 500.0

    @property
    def is_success(self) -> bool:
        return self.status == "SUCCESS"

    def __repr__(self) -> str:
        return f"<SubscriptionPayment id={self.id} school_id={self.school_id} ref='{self.reference}' amount=₦{self.amount_naira:.2f} status='{self.status}'>"

