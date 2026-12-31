"""Term invoice models for manual bank transfer billing."""

from datetime import date, datetime, timedelta, timezone
from enum import Enum
from typing import Optional, TYPE_CHECKING
from sqlalchemy import String, Integer, Float, Date, DateTime, ForeignKey, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin
from app.timezone import today_lagos

if TYPE_CHECKING:
    from app.models.school import School
    from app.models.subscription import SubscriptionPayment


class InvoiceStatus(str, Enum):
    """Lifecycle status for an academic term invoice."""
    PENDING = "PENDING"
    PAID = "PAID"
    CANCELLED = "CANCELLED"
    OVERDUE = "OVERDUE"


class Invoice(Base, TimestampMixin):
    """
    Term invoice issued to an institution at the end of an academic term
    for manual bank transfer payment.
    """

    __tablename__ = "invoices"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    school_id: Mapped[int] = mapped_column(
        ForeignKey("schools.id", ondelete="CASCADE"), index=True, nullable=False
    )
    invoice_number: Mapped[str] = mapped_column(String(50), unique=True, index=True, nullable=False)
    academic_session: Mapped[str] = mapped_column(String(50), default="2026/2027", nullable=False)
    academic_term: Mapped[str] = mapped_column(String(50), default="First Term", nullable=False)
    student_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    fee_per_student_kobo: Mapped[int] = mapped_column(Integer, default=50000, nullable=False)
    subtotal_kobo: Mapped[Optional[int]] = mapped_column(Integer, default=None, nullable=True)
    vat_percent: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    vat_amount_kobo: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    amount_kobo: Mapped[int] = mapped_column(Integer, nullable=False)
    amount_naira: Mapped[float] = mapped_column(Float, nullable=False)
    status: Mapped[str] = mapped_column(String(30), default=InvoiceStatus.PENDING.value, index=True, nullable=False)
    issue_date: Mapped[date] = mapped_column(Date, default=today_lagos, nullable=False)
    due_date: Mapped[date] = mapped_column(Date, nullable=False)
    paid_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    # Bank transfer payment instructions
    bank_name: Mapped[str] = mapped_column(String(100), default="Zenith Bank Plc", nullable=False)
    account_number: Mapped[str] = mapped_column(String(50), default="1012345678", nullable=False)
    account_name: Mapped[str] = mapped_column(String(100), default="5-Star Technologies Limited", nullable=False)
    bank_reference: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)  # Teller / transfer proof narration
    receipt_url: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)  # Uploaded payment receipt (img, pdf)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    # Automated Email Due Date Reminders (Sent 7 and 3 days before due_date)
    reminder_7d_sent_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    reminder_3d_sent_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    payment_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("subscription_payments.id", ondelete="SET NULL"), nullable=True
    )

    # Relationships
    school: Mapped["School"] = relationship("School", back_populates="invoices")
    payment: Mapped[Optional["SubscriptionPayment"]] = relationship("SubscriptionPayment")

    @property
    def fee_per_student_naira(self) -> float:
        """Fee per student formatted in Naira."""
        return self.fee_per_student_kobo / 100.0

    @property
    def subtotal_kobo_resolved(self) -> int:
        """Return persisted subtotal in kobo, falling back safely for legacy rows."""
        if self.subtotal_kobo is not None:
            return int(self.subtotal_kobo)
        return max(0, int(self.amount_kobo or 0) - int(self.vat_amount_kobo or 0))

    @property
    def subtotal_naira(self) -> float:
        """Invoice subtotal before VAT formatted in Naira."""
        return round(self.subtotal_kobo_resolved / 100.0, 2)

    @property
    def vat_amount_naira(self) -> float:
        """Invoice VAT amount formatted in Naira."""
        return round(int(self.vat_amount_kobo or 0) / 100.0, 2)

    @property
    def effective_vat_percent(self) -> float:
        """Normalized VAT percentage applied to this invoice."""
        return round(float(self.vat_percent or 0.0), 2)

    @property
    def vat_percent_display(self) -> str:
        """Compact percentage string without trailing zeroes (e.g. '7.5', '0')."""
        return f"{self.effective_vat_percent:g}"

    @property
    def vat_label(self) -> str:
        """Human-readable VAT line item label."""
        if self.effective_vat_percent > 0:
            return f"VAT ({self.vat_percent_display}%)"
        return "VAT / Sales Tax (0% Exempt)"

    @property
    def subtotal_naira_formatted(self) -> str:
        """Formatted Nigerian Naira subtotal string."""
        return f"₦{self.subtotal_naira:,.2f}"

    @property
    def vat_amount_naira_formatted(self) -> str:
        """Formatted Nigerian Naira VAT amount string."""
        return f"₦{self.vat_amount_naira:,.2f}"

    @property
    def amount_naira_formatted(self) -> str:
        """Formatted invoice total with Naira symbol."""
        return f"₦{self.amount_naira:,.2f}"

    @property
    def is_paid(self) -> bool:
        return self.status == InvoiceStatus.PAID.value

    @property
    def is_pending(self) -> bool:
        return self.status == InvoiceStatus.PENDING.value

    @property
    def has_receipt(self) -> bool:
        """Return True if an uploaded payment receipt is attached."""
        return bool(self.receipt_url and self.receipt_url.strip())

    @property
    def is_receipt_pdf(self) -> bool:
        """Return True if the uploaded payment receipt is a PDF document."""
        if not self.receipt_url:
            return False
        return self.receipt_url.strip().lower().endswith(".pdf")

    def days_until_due(self, target_date: Optional[date] = None) -> int:
        """Calculate days remaining until the due date relative to target_date (or today)."""
        ref_date = target_date or today_lagos()
        return (self.due_date - ref_date).days

    @property
    def reminder_status_label(self) -> str:
        """Human-readable description of reminder emails dispatched for this invoice."""
        if self.reminder_7d_sent_at and self.reminder_3d_sent_at:
            return "7d & 3d Reminders Sent"
        elif self.reminder_3d_sent_at:
            return "3d Urgent Reminder Sent"
        elif self.reminder_7d_sent_at:
            return "7d Reminder Sent"
        return "No Reminders Sent"

    @property
    def status_badge_class(self) -> str:
        if self.is_paid:
            return "bg-success-subtle text-success border border-success-subtle"
        elif self.status == InvoiceStatus.CANCELLED.value:
            return "bg-secondary-subtle text-secondary border border-secondary-subtle"
        elif self.status == InvoiceStatus.OVERDUE.value:
            return "bg-danger-subtle text-danger border border-danger-subtle"
        return "bg-warning-subtle text-warning-emphasis border border-warning-subtle"

    def __repr__(self) -> str:
        return f"<Invoice id={self.id} num='{self.invoice_number}' school_id={self.school_id} amount=₦{self.amount_naira:.2f} status='{self.status}'>"
