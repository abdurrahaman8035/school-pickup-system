"""Automated tests for unpaid invoice due date reminder emails (7 days and 3 days before due date)."""

from datetime import date, datetime, timedelta, timezone
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.models.invoice import Invoice, InvoiceStatus
from app.models.school import School
from app.models.user import User, UserRole
from app.models.audit import AuditLog
from app.services.email_service import EmailService
from app.services.invoice_service import InvoiceService


@pytest.fixture(autouse=True)
def clean_email_outbox():
    """Clear in-memory email registry before each test."""
    EmailService.clear_sent_emails()
    yield
    EmailService.clear_sent_emails()


@pytest.fixture
def super_admin_client(client: TestClient) -> TestClient:
    """Authenticate client as Super Admin."""
    client.post(
        "/auth/login",
        json={"email": "superadmin@schoolpickup.local", "password": "Password123!"}
    )
    return client


def test_send_7_day_due_date_reminder():
    """Verify that unpaid invoices due in exactly 7 days receive automated 7-day reminder emails."""
    with SessionLocal() as db:
        school = db.query(School).filter(School.code == "GWA-LAGOS").first()
        assert school is not None

        today = date.today()
        due_7d = today + timedelta(days=7)

        # Generate an invoice due in exactly 7 days
        invoice = Invoice(
            school_id=school.id,
            invoice_number=f"INV-TEST-7D-{today.strftime('%Y%m%d%H%M%S')}",
            academic_session="2026/2027",
            academic_term="First Term",
            student_count=50,
            fee_per_student_kobo=50000,
            amount_kobo=2500000,
            amount_naira=25000.0,
            status=InvoiceStatus.PENDING.value,
            issue_date=today - timedelta(days=7),
            due_date=due_7d,
            bank_name="Zenith Bank Plc",
            account_number="1012345678",
            account_name="5-Star Technologies Limited"
        )
        db.add(invoice)
        db.commit()
        inv_id = invoice.id

        # Run automated reminder sweep
        result = InvoiceService.send_due_date_reminders(db, target_date=today)
        assert result["reminders_7d_sent"] >= 1

        # Verify DB invoice updated
        db.refresh(invoice)
        assert invoice.reminder_7d_sent_at is not None
        assert invoice.reminder_3d_sent_at is None

        # Verify email sent
        sent = [e for e in EmailService.SENT_EMAILS if e["metadata"].get("invoice_id") == inv_id]
        assert len(sent) == 1
        assert "7 Days" in sent[0]["subject"] or "7 days" in sent[0]["subject"]
        assert school.contact_email.lower() in [r.lower() for r in sent[0]["to_emails"]]
        assert "₦25,000.00" in sent[0]["html_content"]

        # Verify Audit Log
        audit = db.query(AuditLog).filter(
            AuditLog.school_id == school.id,
            AuditLog.event_type == "INVOICE_7D_REMINDER_SENT",
            AuditLog.target_id == str(inv_id)
        ).first()
        assert audit is not None


def test_send_3_day_urgent_due_date_reminder():
    """Verify that unpaid invoices due in exactly 3 days receive urgent 3-day reminder emails."""
    with SessionLocal() as db:
        school = db.query(School).filter(School.code == "SPS-ABUJA").first()
        assert school is not None

        today = date.today()
        due_3d = today + timedelta(days=3)

        invoice = Invoice(
            school_id=school.id,
            invoice_number=f"INV-TEST-3D-{today.strftime('%Y%m%d%H%M%S')}",
            academic_session="2026/2027",
            academic_term="First Term",
            student_count=100,
            fee_per_student_kobo=50000,
            amount_kobo=5000000,
            amount_naira=50000.0,
            status=InvoiceStatus.PENDING.value,
            issue_date=today - timedelta(days=11),
            due_date=due_3d,
            bank_name="Zenith Bank Plc",
            account_number="1012345678",
            account_name="5-Star Technologies Limited"
        )
        db.add(invoice)
        db.commit()
        inv_id = invoice.id

        result = InvoiceService.send_due_date_reminders(db, target_date=today)
        assert result["reminders_3d_sent"] >= 1

        db.refresh(invoice)
        assert invoice.reminder_3d_sent_at is not None

        sent = [e for e in EmailService.SENT_EMAILS if e["metadata"].get("invoice_id") == inv_id]
        assert len(sent) == 1
        assert "URGENT" in sent[0]["subject"] or "3 Days" in sent[0]["subject"]
        assert "₦50,000.00" in sent[0]["html_content"]


def test_reminder_idempotency_prevents_duplicate_sends():
    """Verify running the check multiple times on the same day does NOT send duplicate emails."""
    with SessionLocal() as db:
        school = db.query(School).first()
        today = date.today()
        due_7d = today + timedelta(days=7)

        invoice = Invoice(
            school_id=school.id,
            invoice_number=f"INV-IDEMPOTENT-{today.strftime('%Y%m%d%H%M%S')}",
            academic_session="2026/2027",
            academic_term="First Term",
            student_count=20,
            fee_per_student_kobo=50000,
            amount_kobo=1000000,
            amount_naira=10000.0,
            status=InvoiceStatus.PENDING.value,
            issue_date=today - timedelta(days=7),
            due_date=due_7d,
            bank_name="Zenith Bank Plc",
            account_number="1012345678",
            account_name="5-Star Technologies Limited"
        )
        db.add(invoice)
        db.commit()
        inv_id = invoice.id

        # 1st sweep: sends reminder
        res1 = InvoiceService.send_due_date_reminders(db, target_date=today)
        sent_count_1 = len([e for e in EmailService.SENT_EMAILS if e["metadata"].get("invoice_id") == inv_id])
        assert sent_count_1 == 1

        # 2nd sweep: should NOT send again
        res2 = InvoiceService.send_due_date_reminders(db, target_date=today)
        sent_count_2 = len([e for e in EmailService.SENT_EMAILS if e["metadata"].get("invoice_id") == inv_id])
        assert sent_count_2 == 1  # No duplicate


def test_non_due_and_paid_invoices_not_sent():
    """Verify invoices due in other days (e.g. 5, 10, or already PAID) are not emailed."""
    with SessionLocal() as db:
        school = db.query(School).first()
        today = date.today()

        # Due in 5 days (not 7 or 3)
        inv_5d = Invoice(
            school_id=school.id,
            invoice_number=f"INV-5D-{today.strftime('%Y%m%d%H%M%S')}",
            academic_session="2026/2027",
            academic_term="First Term",
            student_count=10,
            fee_per_student_kobo=50000,
            amount_kobo=500000,
            amount_naira=5000.0,
            status=InvoiceStatus.PENDING.value,
            issue_date=today,
            due_date=today + timedelta(days=5),
            bank_name="Zenith Bank Plc",
            account_number="1012345678",
            account_name="5-Star Technologies Limited"
        )
        # Paid invoice due in 7 days
        inv_paid = Invoice(
            school_id=school.id,
            invoice_number=f"INV-PAID-{today.strftime('%Y%m%d%H%M%S')}",
            academic_session="2026/2027",
            academic_term="First Term",
            student_count=10,
            fee_per_student_kobo=50000,
            amount_kobo=500000,
            amount_naira=5000.0,
            status=InvoiceStatus.PAID.value,
            issue_date=today,
            due_date=today + timedelta(days=7),
            paid_at=datetime.now(timezone.utc),
            bank_name="Zenith Bank Plc",
            account_number="1012345678",
            account_name="5-Star Technologies Limited"
        )
        db.add_all([inv_5d, inv_paid])
        db.commit()

        EmailService.clear_sent_emails()
        InvoiceService.send_due_date_reminders(db, target_date=today)

        sent_ids = {e["metadata"].get("invoice_id") for e in EmailService.SENT_EMAILS}
        assert inv_5d.id not in sent_ids
        assert inv_paid.id not in sent_ids


def test_platform_admin_trigger_reminders_api(super_admin_client: TestClient):
    """Verify Super Admin can trigger due date reminder sweep via platform endpoint."""
    resp = super_admin_client.post(
        "/platform/invoices/send-reminders",
        json={"target_date": date.today().isoformat()},
        headers={"Accept": "application/json"}
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["success"] is True
    assert "result" in data
    assert "total_pending_checked" in data["result"]


def test_platform_admin_send_manual_reminder(super_admin_client: TestClient):
    """Verify Super Admin can send an on-demand reminder email for a specific invoice."""
    with SessionLocal() as db:
        invoice = db.query(Invoice).filter(Invoice.status == InvoiceStatus.PENDING.value).first()
        if not invoice:
            school = db.query(School).first()
            invoice, _ = InvoiceService.generate_invoice(db, school_id=school.id)
        inv_id = invoice.id

    EmailService.clear_sent_emails()

    resp = super_admin_client.post(
        f"/platform/invoices/{inv_id}/send-reminder",
        json={
            "recipient_email": "bursar@example.edu.ng",
            "custom_note": "Please process payment before term commencement."
        },
        headers={"Accept": "application/json"}
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["success"] is True
    assert "bursar@example.edu.ng" in data["message"]

    # Verify Email was recorded
    assert len(EmailService.SENT_EMAILS) == 1
    assert "bursar@example.edu.ng" in EmailService.SENT_EMAILS[0]["to_emails"]
    assert "Please process payment" in EmailService.SENT_EMAILS[0]["html_content"]
