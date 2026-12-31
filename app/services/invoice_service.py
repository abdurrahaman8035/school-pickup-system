"""Service for generating academic term invoices, processing manual bank transfers, and activating school institutions."""

from datetime import date, datetime, timedelta, timezone
import json
import logging
import os
import re
from typing import Any, Dict, List, Optional, Tuple
import uuid
from sqlalchemy import or_
from sqlalchemy.orm import Session, joinedload

from app.models.invoice import Invoice, InvoiceStatus
from app.models.school import School
from app.models.student import Student
from app.models.subscription import SchoolSubscription, SubscriptionPayment, SubscriptionStatus
from app.models.audit import AuditLog
from app.models.user import User, UserRole
from app.services.email_service import EmailService
from app.services.platform_service import PlatformService
from app.timezone import today_lagos

logger = logging.getLogger("school_pickup.invoice")


class InvoiceService:
    """Business logic for generating term invoices, manual bank transfer reconciliation, and school activation."""

    ALLOWED_RECEIPT_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".pdf"}
    MAX_RECEIPT_SIZE_BYTES = 10 * 1024 * 1024  # 10 MB

    @staticmethod
    async def save_uploaded_receipt(
        file: Any,
        invoice_number: str = "invoice"
    ) -> Tuple[Optional[str], Optional[str]]:
        """
        Validate and persist uploaded payment receipt (img, pdf) to app/static/uploads/receipts/.
        Returns (web_path, error_message).
        """
        if not file or not getattr(file, "filename", None):
            return None, None

        filename = file.filename.strip()
        if not filename:
            return None, None

        ext = os.path.splitext(filename)[1].lower()
        if ext not in InvoiceService.ALLOWED_RECEIPT_EXTENSIONS:
            allowed_str = ", ".join(sorted(InvoiceService.ALLOWED_RECEIPT_EXTENSIONS))
            return None, f"Unsupported receipt file format '{ext}'. Allowed: {allowed_str} (Images & PDF documents)."

        # Read contents (handles async or sync)
        if hasattr(file, "read"):
            import inspect
            if inspect.iscoroutinefunction(file.read):
                content = await file.read()
            else:
                content = file.read()
        else:
            return None, "Invalid file upload object."

        if len(content) > InvoiceService.MAX_RECEIPT_SIZE_BYTES:
            return None, "Receipt file exceeds maximum allowed size of 10MB."

        from app.security.validators import validate_uploaded_file_bytes, verify_safe_target_path
        validation_err = validate_uploaded_file_bytes(
            filename=filename,
            content=content,
            allowed_extensions=InvoiceService.ALLOWED_RECEIPT_EXTENSIONS,
            max_size_bytes=InvoiceService.MAX_RECEIPT_SIZE_BYTES,
            max_size_label="10MB",
            item_label="Receipt file"
        )
        if validation_err:
            return None, validation_err

        static_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), "static", "uploads", "receipts")
        os.makedirs(static_dir, exist_ok=True)

        safe_prefix = re.sub(r"[^A-Za-z0-9]", "_", invoice_number.strip()).strip("_").lower() or "receipt"
        unique_name = f"receipt_{safe_prefix}_{uuid.uuid4().hex[:8]}{ext}"
        target_path = os.path.join(static_dir, unique_name)

        if not verify_safe_target_path(static_dir, target_path):
            return None, "Invalid file path."

        with open(target_path, "wb") as f_out:
            f_out.write(content)

        return f"/static/uploads/receipts/{unique_name}", None

    @staticmethod
    def calculate_vat_breakdown(subtotal_kobo: int, vat_percent: float = 0.0) -> Tuple[int, float, int, int, float]:
        """
        Compute canonical VAT breakdown in kobo and Naira.
        Returns (subtotal_kobo, normalized_vat_percent, vat_amount_kobo, total_amount_kobo, total_amount_naira).
        """
        safe_subtotal = max(0, int(subtotal_kobo or 0))
        try:
            normalized_vat = round(float(vat_percent or 0.0), 2)
        except (TypeError, ValueError):
            normalized_vat = 0.0
        normalized_vat = max(0.0, min(100.0, normalized_vat))
        vat_amount_kobo = int(round(safe_subtotal * (normalized_vat / 100.0)))
        total_amount_kobo = safe_subtotal + vat_amount_kobo
        total_amount_naira = round(total_amount_kobo / 100.0, 2)
        return safe_subtotal, normalized_vat, vat_amount_kobo, total_amount_kobo, total_amount_naira

    @staticmethod
    def generate_invoice(
        db: Session,
        school_id: int,
        session_str: Optional[str] = None,
        term_str: Optional[str] = None,
        academic_session: Optional[str] = None,
        academic_term: Optional[str] = None,
        due_days: Optional[int] = None,
        notes: Optional[str] = None,
        apply_vat: bool = True,
        bank_account_id: Optional[str] = None,
    ) -> Tuple[Optional[Invoice], Optional[str]]:
        """
        Generate a new term invoice for an institution based on current active registered students.
        Calculation: Subtotal = Active Students * School's Term Fee Per Student; Total = Subtotal + VAT.
        """
        school = db.query(School).filter(School.id == school_id).first()
        if not school:
            return None, "Institution not found."

        active_students = db.query(Student).filter(
            Student.school_id == school_id,
            Student.is_active == True
        ).count()

        # Retrieve global bank account instructions & rate defaults from platform settings
        platform_settings = PlatformService.get_platform_settings()
        default_rate_naira = float(platform_settings.get("default_term_rate_naira", 500.0) or 500.0)
        default_fee_kobo = int(round(default_rate_naira * 100))

        # Variable fee per student (in kobo)
        fee_kobo = school.fee_per_student_kobo if school.fee_per_student_kobo and school.fee_per_student_kobo > 0 else default_fee_kobo

        # Charge for registered active students. If school currently has 0 registered students,
        # charge 1 student rate minimum so institution can activate for the term.
        billable_student_count = max(active_students, 1) if active_students == 0 else active_students
        raw_subtotal_kobo = billable_student_count * fee_kobo
        configured_vat_percent = float(platform_settings.get("invoice_vat_percent", 0.0) or 0.0) if apply_vat else 0.0
        subtotal_kobo, vat_percent, vat_amount_kobo, total_amount_kobo, total_amount_naira = (
            InvoiceService.calculate_vat_breakdown(raw_subtotal_kobo, configured_vat_percent)
        )

        selected_account, account_err = PlatformService.resolve_bank_account(bank_account_id)
        if account_err or not selected_account:
            return None, account_err or "Selected receiving bank account was not found."

        bank_name = selected_account["bank_name"]
        account_number = selected_account["account_number"]
        account_name = selected_account["account_name"]
        effective_due_days = int(due_days if due_days is not None else (platform_settings.get("invoice_due_days", 14) or 14))

        term_name = academic_term or term_str or school.current_term or "First Term"
        academic_session = academic_session or session_str or school.academic_session or "2026/2027"

        # Unique invoice number, e.g. INV-2026-GWA-7A3B
        today_lagos_d = today_lagos()
        year_str = str(today_lagos_d.year)
        clean_code = school.code.replace("-", "").upper()[:6]
        unique_suffix = uuid.uuid4().hex[:4].upper()
        invoice_number = f"INV-{year_str}-{clean_code}-{unique_suffix}"

        issue_d = today_lagos_d
        due_d = issue_d + timedelta(days=effective_due_days)

        invoice = Invoice(
            school_id=school.id,
            invoice_number=invoice_number,
            academic_session=academic_session,
            academic_term=term_name,
            student_count=active_students,
            fee_per_student_kobo=fee_kobo,
            subtotal_kobo=subtotal_kobo,
            vat_percent=vat_percent,
            vat_amount_kobo=vat_amount_kobo,
            amount_kobo=total_amount_kobo,
            amount_naira=total_amount_naira,
            status=InvoiceStatus.PENDING.value,
            issue_date=issue_d,
            due_date=due_d,
            bank_name=bank_name,
            account_number=account_number,
            account_name=account_name,
            notes=notes,
        )
        db.add(invoice)
        db.commit()
        db.refresh(invoice)

        logger.info(
            "Generated invoice %s for school '%s' (%d students @ ₦%.2f = ₦%.2f)",
            invoice_number, school.name, active_students, fee_kobo / 100.0, total_amount_naira
        )
        return invoice, None

    @staticmethod
    def generate_batch_invoices(
        db: Session,
        session_str: Optional[str] = None,
        term_str: Optional[str] = None,
        due_days: int = 14,
    ) -> List[Invoice]:
        """
        Generate term invoices for all active schools at the end of an academic term.
        """
        schools = db.query(School).filter(School.is_active == True).all()
        created_invoices = []
        for school in schools:
            inv, err = InvoiceService.generate_invoice(
                db=db,
                school_id=school.id,
                session_str=session_str,
                term_str=term_str,
                due_days=due_days,
            )
            if inv:
                created_invoices.append(inv)
        return created_invoices

    @staticmethod
    def submit_transfer_details(
        db: Session,
        invoice_id: int,
        bank_reference: str,
        notes: Optional[str] = None,
        receipt_url: Optional[str] = None,
    ) -> Tuple[Optional[Invoice], Optional[str]]:
        """School administrator submits proof or narration of manual bank transfer."""
        invoice = db.query(Invoice).filter(Invoice.id == invoice_id).first()
        if not invoice:
            return None, "Invoice not found."

        invoice.bank_reference = bank_reference.strip()
        if receipt_url:
            invoice.receipt_url = receipt_url
        if notes:
            invoice.notes = f"{invoice.notes or ''}\nTransfer note: {notes.strip()}".strip()

        db.commit()
        db.refresh(invoice)
        return invoice, None

    @staticmethod
    def confirm_payment_and_activate_school(
        db: Session,
        invoice_id: int,
        actor_user_id: Optional[int] = None,
        payment_reference: Optional[str] = None,
        ip_address: str = "127.0.0.1",
    ) -> Tuple[Optional[Invoice], Optional[str]]:
        """
        Reconcile manual bank transfer payment, mark invoice PAID, and activate institution:
        1. Set invoice status to PAID with paid_at timestamp.
        2. Create / record verified SubscriptionPayment.
        3. Activate school's subscription to ACTIVE status (extending term period ~90 days).
        4. Activate school (is_active = True).
        5. Record security audit log.
        """
        invoice = db.query(Invoice).filter(Invoice.id == invoice_id).first()
        if not invoice:
            return None, "Invoice not found."

        school = invoice.school
        if not school:
            return None, "School associated with invoice not found."

        if invoice.status == InvoiceStatus.PAID.value:
            return None, f"Invoice {invoice.invoice_number} is already marked as PAID."

        now_utc = datetime.now(timezone.utc)
        previous_bank_reference = invoice.bank_reference
        effective_ref = payment_reference.strip() if payment_reference else (invoice.bank_reference or f"TRF-{uuid.uuid4().hex[:8].upper()}")

        # Ensure reference uniqueness in subscription_payments (e.g. if previously reversed or reused)
        existing_payment = db.query(SubscriptionPayment).filter(
            SubscriptionPayment.reference == effective_ref
        ).first()
        if existing_payment:
            if existing_payment.status == "REVERSED":
                # Free up the original bank reference on the reversed audit row so re-activation succeeds
                try:
                    existing_meta = json.loads(existing_payment.metadata_json) if existing_payment.metadata_json else {}
                except Exception:
                    existing_meta = {}
                existing_meta.setdefault("original_reference", existing_payment.reference)
                existing_payment.metadata_json = json.dumps(existing_meta)
                existing_payment.reference = f"{existing_payment.reference}__REV_{existing_payment.id}"
                db.flush()
            else:
                effective_ref = f"{effective_ref}-{uuid.uuid4().hex[:4].upper()}"

        sub = school.subscription
        previous_state = {
            "is_active": bool(school.is_active),
            "current_term": school.current_term,
            "academic_session": school.academic_session,
            "term_start_date": school.term_start_date.isoformat() if school.term_start_date else None,
            "term_end_date": school.term_end_date.isoformat() if school.term_end_date else None,
            "had_sub": sub is not None,
            "sub_status": (sub.status.value if hasattr(sub.status, "value") else str(sub.status)) if sub else None,
            "sub_starts_at": sub.starts_at.isoformat() if (sub and sub.starts_at) else None,
            "sub_expires_at": sub.expires_at.isoformat() if (sub and sub.expires_at) else None,
            "sub_billing_cycle": sub.billing_cycle if sub else None,
            "previous_bank_reference": previous_bank_reference,
        }

        # 1. Update Invoice
        invoice.status = InvoiceStatus.PAID.value
        invoice.paid_at = now_utc
        invoice.bank_reference = effective_ref

        # 2. Record Subscription Payment
        payment = SubscriptionPayment(
            school_id=school.id,
            subscription_id=sub.id if sub else None,
            plan_id=sub.plan_id if (sub and sub.plan_id) else None,
            student_count=invoice.student_count,
            fee_per_student_kobo=invoice.fee_per_student_kobo,
            reference=effective_ref,
            amount_kobo=invoice.amount_kobo,
            amount_naira=invoice.amount_naira,
            amount_usd=round(invoice.amount_naira / 1350.0, 2),
            fx_rate=1350.0,
            currency="NGN",
            billing_cycle="term",
            status="SUCCESS",
            gateway="MANUAL_BANK_TRANSFER",
            paystack_channel="bank_transfer",
            paid_at=now_utc,
            metadata_json=json.dumps({
                "invoice_number": invoice.invoice_number,
                "academic_term": invoice.academic_term,
                "academic_session": invoice.academic_session,
                "payment_type": "manual_bank_transfer",
                "receipt_url": invoice.receipt_url,
                "previous_state": previous_state,
            })
        )
        db.add(payment)
        db.flush()
        invoice.payment_id = payment.id

        # 3. Activate School & Subscription for the Term
        starts_at = now_utc
        expires_at = now_utc + timedelta(days=90)

        school.is_active = True
        school.term_start_date = starts_at.date()
        school.term_end_date = expires_at.date()
        school.current_term = invoice.academic_term
        school.academic_session = invoice.academic_session

        if not sub:
            sub = SchoolSubscription(
                school_id=school.id,
                plan_id=None,
                status=SubscriptionStatus.ACTIVE,
                starts_at=starts_at,
                expires_at=expires_at,
                billing_cycle="term",
            )
            db.add(sub)
        else:
            sub.status = SubscriptionStatus.ACTIVE
            sub.starts_at = starts_at
            sub.expires_at = expires_at
            sub.billing_cycle = "term"

        payment.subscription_id = sub.id

        # 4. Security Audit Log
        audit = AuditLog(
            school_id=school.id,
            actor_user_id=actor_user_id,
            event_type="SCHOOL_ACTIVATED_VIA_BANK_TRANSFER",
            target_type="School",
            target_id=str(school.id),
            ip_address=ip_address,
            details_json=json.dumps({
                "invoice_number": invoice.invoice_number,
                "amount_naira": invoice.amount_naira,
                "bank_reference": effective_ref,
                "school_name": school.name,
                "school_code": school.code,
                "academic_term": invoice.academic_term,
                "term_starts_at": starts_at.isoformat(),
                "term_expires_at": expires_at.isoformat(),
                "status": "ACTIVE",
            }),
        )
        db.add(audit)
        db.commit()
        db.refresh(invoice)
        db.refresh(school)

        logger.info(
            "Confirmed bank payment for invoice %s. Activated school '%s' (%s) through %s.",
            invoice.invoice_number, school.name, school.code, expires_at.strftime("%Y-%m-%d")
        )
        return invoice, None

    @staticmethod
    def reverse_payment_and_activation(
        db: Session,
        invoice_id: int,
        actor_user_id: Optional[int] = None,
        reason: Optional[str] = None,
        ip_address: str = "127.0.0.1",
    ) -> Tuple[Optional[Invoice], Optional[str]]:
        """
        Reverse a mistaken PAID / activated term invoice:
        1. Revert invoice status to PENDING and clear paid_at / payment_id.
        2. Mark linked SubscriptionPayment as REVERSED (excluded from revenue).
        3. Restore school & subscription to pre-activation state (or suspend if no snapshot).
        4. Record security audit log.
        """
        invoice = db.query(Invoice).filter(Invoice.id == invoice_id).first()
        if not invoice:
            return None, "Invoice not found."

        if invoice.status != InvoiceStatus.PAID.value:
            return None, f"Only PAID invoices can be reversed (current status: {invoice.status})."

        school = invoice.school
        if not school:
            return None, "School associated with invoice not found."

        prev_state: Optional[Dict[str, Any]] = None
        linked_payment = None
        if invoice.payment_id:
            linked_payment = db.query(SubscriptionPayment).filter(
                SubscriptionPayment.id == invoice.payment_id
            ).first()
            if linked_payment:
                linked_payment.status = "REVERSED"
                try:
                    meta = json.loads(linked_payment.metadata_json) if linked_payment.metadata_json else {}
                except Exception:
                    meta = {}
                prev_state = meta.get("previous_state")
                if "__REV_" not in (linked_payment.reference or ""):
                    meta["original_reference"] = linked_payment.reference
                    linked_payment.reference = f"{linked_payment.reference}__REV_{linked_payment.id}"
                linked_payment.metadata_json = json.dumps(meta)

        # Restore invoice back to PENDING
        invoice.status = InvoiceStatus.PENDING.value
        invoice.paid_at = None
        invoice.payment_id = None
        if prev_state and "previous_bank_reference" in prev_state:
            invoice.bank_reference = prev_state.get("previous_bank_reference")

        if reason and reason.strip():
            invoice.notes = f"{invoice.notes or ''}\nReversal note: {reason.strip()}".strip()

        # Restore School & Subscription prior state (or suspend if legacy invoice lacked snapshot)
        sub = school.subscription
        if prev_state:
            school.is_active = bool(prev_state.get("is_active", False))
            if prev_state.get("current_term") is not None:
                school.current_term = prev_state.get("current_term")
            if prev_state.get("academic_session") is not None:
                school.academic_session = prev_state.get("academic_session")

            ts_str = prev_state.get("term_start_date")
            te_str = prev_state.get("term_end_date")
            school.term_start_date = date.fromisoformat(ts_str) if ts_str else None
            school.term_end_date = date.fromisoformat(te_str) if te_str else None

            if sub and prev_state.get("had_sub"):
                raw_status = prev_state.get("sub_status") or SubscriptionStatus.SUSPENDED.value
                try:
                    sub.status = SubscriptionStatus(raw_status)
                except ValueError:
                    sub.status = SubscriptionStatus.SUSPENDED
                ss_str = prev_state.get("sub_starts_at")
                se_str = prev_state.get("sub_expires_at")
                sub.starts_at = datetime.fromisoformat(ss_str) if ss_str else sub.starts_at
                sub.expires_at = datetime.fromisoformat(se_str) if se_str else None
                if prev_state.get("sub_billing_cycle"):
                    sub.billing_cycle = prev_state.get("sub_billing_cycle")
        else:
            school.is_active = False
            if sub:
                sub.status = SubscriptionStatus.SUSPENDED

        audit = AuditLog(
            school_id=school.id,
            actor_user_id=actor_user_id,
            event_type="SCHOOL_INVOICE_ACTIVATION_REVERSED",
            target_type="School",
            target_id=str(school.id),
            ip_address=ip_address,
            details_json=json.dumps({
                "invoice_number": invoice.invoice_number,
                "amount_naira": invoice.amount_naira,
                "school_name": school.name,
                "school_code": school.code,
                "restored_is_active": school.is_active,
                "restored_subscription_status": (
                    sub.status.value if sub and hasattr(sub.status, "value") else str(sub.status)
                ) if sub else None,
                "reason": reason.strip() if reason else None,
            }),
        )
        db.add(audit)
        db.commit()
        db.refresh(invoice)
        db.refresh(school)

        logger.info(
            "Reversed paid invoice %s. School '%s' (%s) restored to is_active=%s.",
            invoice.invoice_number, school.name, school.code, school.is_active
        )
        return invoice, None

    @staticmethod
    def get_school_invoice_recipients(db: Session, school: School) -> List[str]:
        """Collect verified email addresses for a school: contact_email + all active school administrators."""
        recipients = set()
        if school and school.contact_email and school.contact_email.strip():
            recipients.add(school.contact_email.strip().lower())

        if school:
            admins = db.query(User).filter(
                User.school_id == school.id,
                User.role == UserRole.SCHOOL_ADMIN,
                User.is_active == True
            ).all()
            for admin in admins:
                if admin.email and admin.email.strip():
                    recipients.add(admin.email.strip().lower())

        return sorted(list(recipients))

    @staticmethod
    def send_due_date_reminders(
        db: Session,
        target_date: Optional[date] = None,
        base_url: str = "http://127.0.0.1:8000"
    ) -> Dict[str, Any]:
        """
        Scan all unpaid invoices and send automated reminder emails to school emails:
        - Exactly 7 days before due date (if reminder_7d_sent_at is None)
        - Exactly 3 days before due date (if reminder_3d_sent_at is None)
        Strictly idempotent: will not duplicate dispatches.
        """
        today_date = target_date or today_lagos()
        due_7d = today_date + timedelta(days=7)
        due_3d = today_date + timedelta(days=3)
        pending_invoices = (
            db.query(Invoice)
            .options(joinedload(Invoice.school))
            .filter(
                Invoice.status == InvoiceStatus.PENDING.value,
                Invoice.due_date.in_([due_7d, due_3d]),
            )
            .all()
        )

        reminders_7d_sent = 0
        reminders_3d_sent = 0
        details = []

        now_utc = datetime.now(timezone.utc)

        for inv in pending_invoices:
            if not inv.due_date:
                continue

            days_remaining = (inv.due_date - today_date).days
            need_7d = (days_remaining == 7 and not inv.reminder_7d_sent_at)
            need_3d = (days_remaining == 3 and not inv.reminder_3d_sent_at)
            if not (need_7d or need_3d):
                continue

            school = inv.school
            if not school:
                continue

            recipients = InvoiceService.get_school_invoice_recipients(db, school)
            if not recipients:
                logger.warning(
                    "No email recipients found for school '%s' on invoice %s",
                    school.name, inv.invoice_number
                )
                continue

            # 7-day reminder
            if need_7d:
                success, err = EmailService.send_invoice_reminder_email(
                    invoice=inv,
                    days_remaining=7,
                    recipient_emails=recipients,
                    base_url=base_url
                )
                if success:
                    inv.reminder_7d_sent_at = now_utc
                    reminders_7d_sent += 1
                    audit = AuditLog(
                        school_id=school.id,
                        event_type="INVOICE_7D_REMINDER_SENT",
                        target_type="Invoice",
                        target_id=str(inv.id),
                        details_json=json.dumps({
                            "invoice_number": inv.invoice_number,
                            "school_id": school.id,
                            "recipients": recipients,
                            "days_remaining": 7,
                            "amount_naira": inv.amount_naira,
                            "due_date": inv.due_date.isoformat(),
                        })
                    )
                    db.add(audit)
                    details.append({
                        "invoice_id": inv.id,
                        "invoice_number": inv.invoice_number,
                        "school_name": school.name,
                        "reminder_type": "7_days",
                        "recipients": recipients,
                        "status": "SENT"
                    })
                else:
                    logger.error("Failed to send 7-day reminder for invoice %s: %s", inv.invoice_number, err)

            # 3-day reminder
            elif need_3d:
                success, err = EmailService.send_invoice_reminder_email(
                    invoice=inv,
                    days_remaining=3,
                    recipient_emails=recipients,
                    base_url=base_url
                )
                if success:
                    inv.reminder_3d_sent_at = now_utc
                    reminders_3d_sent += 1
                    audit = AuditLog(
                        school_id=school.id,
                        event_type="INVOICE_3D_REMINDER_SENT",
                        target_type="Invoice",
                        target_id=str(inv.id),
                        details_json=json.dumps({
                            "invoice_number": inv.invoice_number,
                            "school_id": school.id,
                            "recipients": recipients,
                            "days_remaining": 3,
                            "amount_naira": inv.amount_naira,
                            "due_date": inv.due_date.isoformat(),
                        })
                    )
                    db.add(audit)
                    details.append({
                        "invoice_id": inv.id,
                        "invoice_number": inv.invoice_number,
                        "school_name": school.name,
                        "reminder_type": "3_days",
                        "recipients": recipients,
                        "status": "SENT"
                    })
                else:
                    logger.error("Failed to send 3-day reminder for invoice %s: %s", inv.invoice_number, err)

        if reminders_7d_sent > 0 or reminders_3d_sent > 0:
            db.commit()

        logger.info(
            "Due date reminders check completed for date %s: Checked %d invoices | Sent %d (7d: %d, 3d: %d)",
            today_date.isoformat(), len(pending_invoices), reminders_7d_sent + reminders_3d_sent,
            reminders_7d_sent, reminders_3d_sent
        )

        return {
            "total_pending_checked": len(pending_invoices),
            "target_date": today_date.isoformat(),
            "reminders_7d_sent": reminders_7d_sent,
            "reminders_3d_sent": reminders_3d_sent,
            "total_sent": reminders_7d_sent + reminders_3d_sent,
            "details": details,
        }

    @staticmethod
    def send_manual_invoice_reminder(
        db: Session,
        invoice_id: int,
        recipient_email: Optional[str] = None,
        custom_note: Optional[str] = None,
        actor_user_id: Optional[int] = None,
        ip_address: str = "127.0.0.1",
        base_url: str = "http://127.0.0.1:8000"
    ) -> Tuple[bool, str]:
        """Platform Super Admin sends an on-demand email reminder for an invoice."""
        inv = db.query(Invoice).filter(Invoice.id == invoice_id).first()
        if not inv:
            return False, "Invoice not found."

        school = inv.school
        if not school:
            return False, "School not found."

        if recipient_email and recipient_email.strip():
            recipients = [recipient_email.strip().lower()]
        else:
            recipients = InvoiceService.get_school_invoice_recipients(db, school)

        if not recipients:
            return False, "No valid recipient email address could be determined for this school."

        days_remaining = (inv.due_date - today_lagos()).days if inv.due_date else 0

        success, err = EmailService.send_invoice_reminder_email(
            invoice=inv,
            days_remaining=days_remaining,
            recipient_emails=recipients,
            base_url=base_url,
            custom_note=custom_note
        )

        if not success:
            return False, err or "Email dispatch failed."

        # Audit log
        audit = AuditLog(
            school_id=school.id,
            actor_user_id=actor_user_id,
            event_type="INVOICE_MANUAL_REMINDER_SENT",
            target_type="Invoice",
            target_id=str(inv.id),
            ip_address=ip_address,
            details_json=json.dumps({
                "invoice_number": inv.invoice_number,
                "recipients": recipients,
                "days_remaining": days_remaining,
                "custom_note": custom_note,
            })
        )
        db.add(audit)
        db.commit()

        return True, f"Reminder email successfully sent to {', '.join(recipients)}."
