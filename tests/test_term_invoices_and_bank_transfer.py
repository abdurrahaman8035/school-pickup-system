"""Automated tests for Academic Term Invoices, Manual Bank Transfer Settlement, and School Activation."""

import io
import os
import pytest
from datetime import date, datetime, timezone, timedelta
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.models.school import School
from app.models.student import Student
from app.models.subscription import SchoolSubscription, SubscriptionStatus, SubscriptionPayment
from app.models.invoice import Invoice, InvoiceStatus
from app.models.audit import AuditLog
from app.services.invoice_service import InvoiceService
from app.services.platform_service import PlatformService


def test_invoice_service_generation_and_variable_pricing():
    """Verify InvoiceService accurately calculates variable per-student rates and generates bank details."""
    with SessionLocal() as db:
        school = db.query(School).filter(School.code == "GWA-LAGOS").first()
        assert school is not None

        # Count active students
        active_students = db.query(Student).filter(Student.school_id == school.id, Student.is_active == True).count()
        assert active_students > 0

        # Set custom fee per student for Greenwood
        school.fee_per_student_kobo = 150000  # ₦1,500
        db.commit()

        invoice, err = InvoiceService.generate_invoice(
            db=db,
            school_id=school.id,
            academic_session="2026/2027",
            academic_term="First Term",
            notes="End of term invoicing"
        )
        assert err is None
        assert invoice is not None
        assert invoice.invoice_number.startswith("INV-")
        assert invoice.student_count == active_students
        assert invoice.fee_per_student_kobo == 150000
        assert invoice.amount_kobo == active_students * 150000
        assert invoice.amount_naira == active_students * 1500.0
        assert invoice.status == InvoiceStatus.PENDING.value
        assert invoice.bank_name != ""
        assert invoice.account_number != ""
        assert invoice.account_name != ""


def test_school_admin_view_invoices_and_submit_transfer(client: TestClient):
    """Verify School Admin can view invoices ledger, view printable invoice, and submit transfer reference."""
    # 1. Login as School Admin
    login_resp = client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )
    assert login_resp.status_code == 200

    # Ensure an invoice exists for school
    with SessionLocal() as db:
        school = db.query(School).filter(School.code == "GWA-LAGOS").first()
        invoice = db.query(Invoice).filter(Invoice.school_id == school.id, Invoice.status == InvoiceStatus.PENDING.value).first()
        if not invoice:
            invoice, err = InvoiceService.generate_invoice(
                db=db,
                school_id=school.id,
                academic_session="2026/2027",
                academic_term="Second Term"
            )
            assert err is None
        inv_id = invoice.id
        inv_num = invoice.invoice_number

    # 2. View School Admin invoices list
    list_resp = client.get("/admin/invoices")
    assert list_resp.status_code == 200
    assert "Invoices" in list_resp.text
    assert inv_num in list_resp.text

    # 3. View printable invoice detail
    detail_resp = client.get(f"/admin/invoices/{inv_id}")
    assert detail_resp.status_code == 200
    assert inv_num in detail_resp.text
    assert "5-Star Technologies Limited" in detail_resp.text or "SafePik" in detail_resp.text
    assert "Payment Instructions" in detail_resp.text

    # 4. Submit bank transfer details
    transfer_ref = "TRF-GTB-GWA-987654"
    submit_resp = client.post(
        f"/admin/invoices/{inv_id}/submit-transfer",
        data={
            "bank_reference": transfer_ref,
            "notes": "Payment processed via corporate mobile app"
        },
        follow_redirects=True
    )
    assert submit_resp.status_code == 200
    assert "submitted successfully" in submit_resp.text

    # Verify reference recorded
    with SessionLocal() as db:
        updated_inv = db.query(Invoice).filter(Invoice.id == inv_id).first()
        assert updated_inv.bank_reference == transfer_ref


def test_platform_super_admin_confirm_payment_activates_school(client: TestClient):
    """Verify Platform Super Admin confirming bank transfer payment activates the school."""
    # 1. Setup a school that is inactive/suspended
    with SessionLocal() as db:
        school = db.query(School).filter(School.code == "GWA-LAGOS").first()
        school.is_active = False
        if school.subscription:
            school.subscription.status = SubscriptionStatus.SUSPENDED
        db.commit()

        # Create pending invoice
        invoice, err = InvoiceService.generate_invoice(
            db=db,
            school_id=school.id,
            academic_session="2026/2027",
            academic_term="Third Term"
        )
        assert err is None
        inv_id = invoice.id
        inv_num = invoice.invoice_number

    # 2. Login as Platform Super Admin
    login_resp = client.post(
        "/auth/login",
        json={"email": "superadmin@schoolpickup.local", "password": "Password123!"}
    )
    assert login_resp.status_code == 200

    # 3. View platform invoices ledger
    plat_list_resp = client.get("/platform/invoices")
    assert plat_list_resp.status_code == 200
    assert inv_num in plat_list_resp.text
    assert "Academic Term Invoices" in plat_list_resp.text

    # 4. View platform invoice detail
    plat_detail_resp = client.get(f"/platform/invoices/{inv_id}")
    assert plat_detail_resp.status_code == 200
    assert inv_num in plat_detail_resp.text
    assert "Confirm Bank Payment" in plat_detail_resp.text

    # 5. Confirm payment & activate school
    confirm_resp = client.post(
        f"/platform/invoices/{inv_id}/activate-payment",
        data={
            "bank_reference": "TXN-ZENITH-CONFIRMED-8812",
            "notes": "Verified against Zenith corporate bank statement"
        },
        follow_redirects=True
    )
    assert confirm_resp.status_code == 200
    assert "confirmed" in confirm_resp.text

    # 6. Verify school is activated, subscription is active, and invoice is PAID
    with SessionLocal() as db:
        inv = db.query(Invoice).filter(Invoice.id == inv_id).first()
        assert inv.status == InvoiceStatus.PAID.value
        assert inv.paid_at is not None
        assert inv.bank_reference == "TXN-ZENITH-CONFIRMED-8812"

        activated_school = db.query(School).filter(School.id == school.id).first()
        assert activated_school.is_active is True
        assert activated_school.is_operational is True
        assert activated_school.subscription.status == SubscriptionStatus.ACTIVE

        # Check SubscriptionPayment record
        payment = db.query(SubscriptionPayment).filter(SubscriptionPayment.id == inv.payment_id).first()
        assert payment is not None
        assert payment.gateway == "MANUAL_BANK_TRANSFER"
        assert payment.status == "SUCCESS"

        # Check AuditLog
        audit = db.query(AuditLog).filter(
            AuditLog.event_type == "SCHOOL_ACTIVATED_VIA_BANK_TRANSFER",
            AuditLog.target_id == str(school.id)
        ).first()
        assert audit is not None


def test_platform_super_admin_generate_single_and_batch_invoices(client: TestClient):
    """Verify Platform Super Admin can generate single and batch term invoices."""
    # Login as Super Admin
    client.post(
        "/auth/login",
        json={"email": "superadmin@schoolpickup.local", "password": "Password123!"}
    )

    with SessionLocal() as db:
        school = db.query(School).filter(School.code == "GWA-LAGOS").first()
        school_id = school.id

    # 1. Single invoice generation
    gen_resp = client.post(
        "/platform/invoices/generate",
        data={
            "school_id": str(school_id),
            "academic_session": "2027/2028",
            "academic_term": "First Term",
            "notes": "Upcoming term billing"
        },
        follow_redirects=True
    )
    assert gen_resp.status_code == 200
    assert "generated successfully" in gen_resp.text

    # 2. Batch invoice generation
    batch_resp = client.post(
        "/platform/invoices/generate-batch",
        data={
            "academic_session": "2027/2028",
            "academic_term": "Second Term"
        },
        follow_redirects=True
    )
    assert batch_resp.status_code == 200
    assert "term invoice" in batch_resp.text


def test_rbac_invoices_protected_from_unauthorized_users(client: TestClient):
    """Verify unauthorized roles (staff, parents) cannot access invoice management endpoints."""
    # Test unauthenticated
    client.post("/auth/logout")
    assert client.get("/platform/invoices").status_code in (302, 303, 401, 403)
    assert client.get("/admin/invoices").status_code in (302, 303, 401, 403)

    # Test as Staff
    staff_login = client.post(
        "/auth/login",
        json={"email": "staff1@greenwood.edu.ng", "password": "Password123!"}
    )
    if staff_login.status_code == 200:
        assert client.get("/platform/invoices").status_code in (302, 303, 403)
        assert client.get("/admin/invoices").status_code in (302, 303, 403)


def test_school_admin_submit_transfer_with_image_and_pdf_receipts(client: TestClient):
    """
    Verify School Admin can submit a bank transfer reference along with
    a payment receipt file (supporting both image formats like PNG/JPG and PDF documents),
    and that the receipt is persisted and viewable by both School Admin and Platform Super Admin.
    """
    # 1. Login as School Admin
    login_resp = client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )
    assert login_resp.status_code == 200

    with SessionLocal() as db:
        school = db.query(School).filter(School.code == "GWA-LAGOS").first()
        invoice = db.query(Invoice).filter(Invoice.school_id == school.id, Invoice.status == InvoiceStatus.PENDING.value).first()
        if not invoice:
            invoice, err = InvoiceService.generate_invoice(
                db=db,
                school_id=school.id,
                academic_session="2026/2027",
                academic_term="Second Term"
            )
            assert err is None
        inv_id = invoice.id

    # 2. Test Invalid File Extension rejection
    fake_exe = io.BytesIO(b"MZ\x90\x00malicious binary content")
    invalid_resp = client.post(
        f"/admin/invoices/{inv_id}/submit-transfer",
        data={
            "bank_reference": "TRF-INVALID-EXT-001",
            "notes": "Testing file type security"
        },
        files={"receipt_file": ("exploit.exe", fake_exe, "application/octet-stream")},
        follow_redirects=True
    )
    assert invalid_resp.status_code == 200
    assert "Unsupported receipt file format" in invalid_resp.text

    # 3. Submit with valid Image Receipt (PNG)
    png_content = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15c4\x00\x00\x00\rIDATx\x9cc`\x00\x00\x00\x02\x00\x01H\xaf\xa4q\x00\x00\x00\x00IEND\xaeB`\x82"
    png_file = io.BytesIO(png_content)
    submit_png_resp = client.post(
        f"/admin/invoices/{inv_id}/submit-transfer",
        data={
            "bank_reference": "TRF-ZENITH-PNG-77192",
            "notes": "Paid via corporate portal screenshot attached"
        },
        files={"receipt_file": ("transfer_teller.png", png_file, "image/png")},
        follow_redirects=True
    )
    assert submit_png_resp.status_code == 200
    assert "submitted successfully" in submit_png_resp.text
    assert "payment receipt" in submit_png_resp.text

    # Verify receipt saved and linked in database
    with SessionLocal() as db:
        inv = db.query(Invoice).filter(Invoice.id == inv_id).first()
        assert inv.bank_reference == "TRF-ZENITH-PNG-77192"
        assert inv.receipt_url is not None
        assert inv.receipt_url.startswith("/static/uploads/receipts/")
        assert inv.receipt_url.endswith(".png")
        assert inv.has_receipt is True
        assert inv.is_receipt_pdf is False

        # Verify file exists on disk
        receipt_disk_path = os.path.join("app", inv.receipt_url.lstrip("/"))
        assert os.path.exists(receipt_disk_path)

    # Verify rendered on School Admin page
    admin_detail_resp = client.get(f"/admin/invoices/{inv_id}")
    assert admin_detail_resp.status_code == 200
    assert "Uploaded Payment Receipt Proof" in admin_detail_resp.text
    assert inv.receipt_url in admin_detail_resp.text

    # 4. Submit updated with PDF Receipt (PDF Document)
    pdf_content = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF"
    pdf_file = io.BytesIO(pdf_content)
    submit_pdf_resp = client.post(
        f"/admin/invoices/{inv_id}/submit-transfer",
        data={
            "bank_reference": "TRF-ZENITH-PDF-99214",
            "notes": "Official e-receipt PDF from bank"
        },
        files={"receipt_file": ("bank_statement_receipt.pdf", pdf_file, "application/pdf")},
        follow_redirects=True
    )
    assert submit_pdf_resp.status_code == 200
    assert "submitted successfully" in submit_pdf_resp.text

    with SessionLocal() as db:
        inv = db.query(Invoice).filter(Invoice.id == inv_id).first()
        assert inv.bank_reference == "TRF-ZENITH-PDF-99214"
        assert inv.receipt_url.endswith(".pdf")
        assert inv.has_receipt is True
        assert inv.is_receipt_pdf is True

    # 5. Check Super Admin invoice view & activation modal contains the PDF receipt
    client.post(
        "/auth/login",
        json={"email": "superadmin@schoolpickup.local", "password": "Password123!"}
    )
    plat_detail_resp = client.get(f"/platform/invoices/{inv_id}")
    assert plat_detail_resp.status_code == 200
    assert "Uploaded Payment Receipt" in plat_detail_resp.text or "Receipt Proof" in plat_detail_resp.text
    assert "View PDF" in plat_detail_resp.text

    # 6. Platform Super Admin confirms payment with receipt attached
    confirm_resp = client.post(
        f"/platform/invoices/{inv_id}/activate-payment",
        data={
            "payment_reference": "TRF-ZENITH-PDF-99214",
            "notes": "Verified receipt PDF against bank statement"
        },
        follow_redirects=True
    )
    assert confirm_resp.status_code == 200

    with SessionLocal() as db:
        final_inv = db.query(Invoice).filter(Invoice.id == inv_id).first()
        assert final_inv.status == InvoiceStatus.PAID.value
        payment = db.query(SubscriptionPayment).filter(SubscriptionPayment.id == final_inv.payment_id).first()
        assert payment is not None
        assert "receipt_url" in payment.metadata_json
        assert final_inv.receipt_url in payment.metadata_json


def test_platform_admin_customize_invoice_template_settings_and_print_isolation(client: TestClient):
    """
    Verify:
    1. Platform Super Admin can edit Invoice Template Settings in /platform/settings.
    2. Customized template values persist in PlatformService.
    3. Both School Admin and Platform Super Admin invoice pages display the customized branding,
       title, legal terms, and footer note.
    4. Print isolation rules are applied with #invoiceDocument and .d-print-none.
    """
    # 1. Login as Platform Super Admin
    login_resp = client.post(
        "/auth/login",
        json={"email": "superadmin@schoolpickup.local", "password": "Password123!"}
    )
    assert login_resp.status_code == 200

    # 2. View settings page and verify template fields are rendered
    settings_view = client.get("/platform/settings")
    assert settings_view.status_code == 200
    assert "invoice_header_title" in settings_view.text
    assert "invoice_company_name" in settings_view.text
    assert "invoice_terms_and_conditions" in settings_view.text
    assert "invoice_footer_note" in settings_view.text

    # 3. Update Invoice Template settings
    custom_title = "COMMERCIAL TAX INVOICE AND SETTLEMENT ADVICE"
    custom_company = "SafePik Institutional Safety Systems Ltd"
    custom_tagline = "Enterprise Campus Security and Verified Pickups"
    custom_terms = "Official institutional licensing terms: payment required within 14 calendar days."
    custom_footer = "Custom Platform Corporate Footer - SafePik Group."
    custom_signatory = "Chief Financial Controller"

    update_resp = client.post(
        "/platform/settings",
        data={
            "invoice_header_title": custom_title,
            "invoice_company_name": custom_company,
            "invoice_company_tagline": custom_tagline,
            "invoice_terms_and_conditions": custom_terms,
            "invoice_footer_note": custom_footer,
            "invoice_authorized_signatory": custom_signatory,
            "invoice_company_address": "15 Adeola Odeku Street, Victoria Island, Lagos",
            "invoice_support_phone": "+234 800 SAFEKID",
            "invoice_support_email": "accounts@safepik.ng",
            "invoice_tax_rc_number": "RC: 2049182",
            "invoice_due_days": "21",
            "default_term_rate_naira": "1500",
            "bank_name": "Zenith Bank Plc",
            "account_number": "1012345678",
            "account_name": "5-Star Technologies Limited",
        },
        follow_redirects=True
    )
    assert update_resp.status_code == 200
    assert "Platform settings saved successfully" in update_resp.text

    # 4. Verify PlatformService returns updated template settings
    saved_settings = PlatformService.get_platform_settings()
    assert saved_settings.get("invoice_header_title") == custom_title
    assert saved_settings.get("invoice_company_name") == custom_company
    assert saved_settings.get("invoice_company_tagline") == custom_tagline
    assert saved_settings.get("invoice_terms_and_conditions") == custom_terms
    assert saved_settings.get("invoice_footer_note") == custom_footer
    assert saved_settings.get("invoice_authorized_signatory") == custom_signatory

    # Ensure an invoice exists to inspect
    with SessionLocal() as db:
        inv = db.query(Invoice).first()
        if not inv:
            school = db.query(School).first()
            inv, _ = InvoiceService.generate_invoice(db, school_id=school.id)
        inv_id = inv.id

    # 5. Check Platform Super Admin invoice view renders customized template and print isolation
    plat_inv_resp = client.get(f"/platform/invoices/{inv_id}")
    assert plat_inv_resp.status_code == 200
    assert custom_title in plat_inv_resp.text
    assert custom_company in plat_inv_resp.text
    assert custom_terms in plat_inv_resp.text
    assert custom_footer in plat_inv_resp.text
    assert custom_signatory in plat_inv_resp.text
    # Verify no logo in invoice header and print isolation elements exist
    assert "invoice-company-logo" not in plat_inv_resp.text
    assert "invoice-brand-shield" not in plat_inv_resp.text
    assert "id=\"invoiceDocument\"" in plat_inv_resp.text
    assert "d-print-none" in plat_inv_resp.text
    assert "@media print" in plat_inv_resp.text

    # 6. Check School Admin invoice view also reflects customized template, no invoice logo, and print isolation
    client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )
    admin_inv_resp = client.get(f"/admin/invoices/{inv_id}")
    assert admin_inv_resp.status_code == 200
    assert "invoice-company-logo" not in admin_inv_resp.text
    assert "invoice-brand-shield" not in admin_inv_resp.text
    assert custom_title in admin_inv_resp.text
    assert custom_company in admin_inv_resp.text
    assert custom_footer in admin_inv_resp.text
    assert "id=\"invoiceDocument\"" in admin_inv_resp.text
    assert "window.print()" in admin_inv_resp.text


def test_invoice_payment_status_toggle_and_reversal(client: TestClient):
    """Verify ledger toggle switch and reversal undo accidental invoice payment & school activation."""
    with SessionLocal() as db:
        school = db.query(School).filter(School.code == "SPS-ABUJA").first()
        assert school is not None
        school.is_active = False
        if school.subscription:
            school.subscription.status = SubscriptionStatus.SUSPENDED
        db.commit()

        invoice, err = InvoiceService.generate_invoice(
            db=db,
            school_id=school.id,
            academic_session="2026/2027",
            academic_term="Second Term",
        )
        assert err is None
        inv_id = invoice.id
        school_id = school.id

    # 1. Login as Super Admin and verify toggle switch exists for PENDING invoice in ledger
    client.post(
        "/auth/login",
        json={"email": "superadmin@schoolpickup.local", "password": "Password123!"}
    )
    ledger_pending = client.get("/platform/invoices")
    assert ledger_pending.status_code == 200
    assert f'id="invStatusSwitch{inv_id}"' in ledger_pending.text
    assert f'data-target-modal="#confirmPaymentModal{inv_id}"' in ledger_pending.text

    # 2. Activate invoice via toggle endpoint (PENDING -> PAID)
    toggle_on = client.post(
        f"/platform/invoices/{inv_id}/toggle-payment",
        json={"payment_reference": "MISTAKE-TXN-001"},
        headers={"Accept": "application/json"},
    )
    assert toggle_on.status_code == 200
    assert toggle_on.json()["school_status"] == "ACTIVE"

    with SessionLocal() as db:
        inv = db.query(Invoice).filter(Invoice.id == inv_id).first()
        sch = db.query(School).filter(School.id == school_id).first()
        pay_id = inv.payment_id
        assert inv.status == InvoiceStatus.PAID.value
        assert pay_id is not None
        assert sch.is_active is True
        assert sch.subscription.status == SubscriptionStatus.ACTIVE

    # 3. Verify ledger now shows checked toggle & Reverse button, and invoice detail shows Reverse option
    ledger_paid = client.get("/platform/invoices")
    assert ledger_paid.status_code == 200
    assert f'data-target-modal="#reversePaymentModal{inv_id}"' in ledger_paid.text
    assert f'/platform/invoices/{inv_id}/reverse-payment' in ledger_paid.text

    detail_paid = client.get(f"/platform/invoices/{inv_id}")
    assert detail_paid.status_code == 200
    assert "Reverse Payment &amp; Activation" in detail_paid.text

    # 4. Non-super-admin must receive 403 when attempting reversal
    client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )
    forbidden_rev = client.post(
        f"/platform/invoices/{inv_id}/reverse-payment",
        json={"reason": "Unauthorized"},
        headers={"Accept": "application/json"},
    )
    assert forbidden_rev.status_code == 403

    # 5. Super Admin reverses the mistaken activation -> invoice back to PENDING, school restored to SUSPENDED
    client.post(
        "/auth/login",
        json={"email": "superadmin@schoolpickup.local", "password": "Password123!"}
    )
    rev_resp = client.post(
        f"/platform/invoices/{inv_id}/reverse-payment",
        json={"reason": "Activated wrong school by mistake"},
        headers={"Accept": "application/json"},
    )
    assert rev_resp.status_code == 200
    rev_data = rev_resp.json()
    assert rev_data["invoice_status"] == "PENDING"
    assert rev_data["school_status"] == "INACTIVE"
    assert rev_data["subscription_status"] == "SUSPENDED"

    with SessionLocal() as db:
        inv_after = db.query(Invoice).filter(Invoice.id == inv_id).first()
        sch_after = db.query(School).filter(School.id == school_id).first()
        pay_after = db.query(SubscriptionPayment).filter(SubscriptionPayment.id == pay_id).first()
        audit_rev = db.query(AuditLog).filter(
            AuditLog.event_type == "SCHOOL_INVOICE_ACTIVATION_REVERSED",
            AuditLog.target_id == str(school_id),
        ).first()

        assert inv_after.status == InvoiceStatus.PENDING.value
        assert inv_after.paid_at is None
        assert inv_after.payment_id is None
        assert sch_after.is_active is False
        assert sch_after.subscription.status == SubscriptionStatus.SUSPENDED
        assert pay_after.status == "REVERSED"
        assert audit_rev is not None

    # 6. Re-activate the same invoice with the exact same reference -> must succeed without UNIQUE constraint error
    reactivate_resp = client.post(
        f"/platform/invoices/{inv_id}/activate-payment",
        json={"payment_reference": "MISTAKE-TXN-001"},
        headers={"Accept": "application/json"},
    )
    assert reactivate_resp.status_code == 200
    assert reactivate_resp.json()["school_status"] == "ACTIVE"

    with SessionLocal() as db:
        inv_re = db.query(Invoice).filter(Invoice.id == inv_id).first()
        pay_re = db.query(SubscriptionPayment).filter(SubscriptionPayment.id == inv_re.payment_id).first()
        assert inv_re.status == InvoiceStatus.PAID.value
        assert pay_re is not None
        assert pay_re.status == "SUCCESS"
        assert pay_re.reference == "MISTAKE-TXN-001"


def test_invoices_ledger_live_search_filter_markup(client: TestClient):
    """Verify Academic Term Invoices Ledger renders live client-side filter controls and row data attributes."""
    with SessionLocal() as db:
        school = db.query(School).filter(School.code == "SPS-ABUJA").first()
        assert school is not None
        invoice, err = InvoiceService.generate_invoice(
            db=db,
            school_id=school.id,
            academic_session="2026/2027",
            academic_term="Third Term",
        )
        assert err is None
        invoice.bank_reference = "TRF-LIVE-CHECK-88"
        db.commit()
        inv_number = invoice.invoice_number

    client.post(
        "/auth/login",
        json={"email": "superadmin@schoolpickup.local", "password": "Password123!"}
    )
    resp = client.get("/platform/invoices")
    assert resp.status_code == 200
    html = resp.text

    assert 'id="invoiceSearchInput"' in html
    assert 'id="clearInvoiceSearch"' in html
    assert 'id="invoiceCountBadge"' in html
    assert 'class="invoice-item-row"' in html
    assert f'data-invoice="{inv_number.lower()}"' in html
    assert 'data-code="sps-abuja"' in html
    assert 'data-ref="trf-live-check-88"' in html
    assert 'id="noLiveInvoiceMatch"' in html
    assert "function filterInvoicesLive()" in html
    assert "resetInvoiceSearch()" in html


def test_school_detail_shows_payments_invoices_history_and_activate_reverse(client: TestClient):
    """Verify school detail page shows invoices & payment history with working activate/reverse redirects."""
    with SessionLocal() as db:
        school = db.query(School).filter(School.code == "SPS-ABUJA").first()
        assert school is not None
        school.is_active = False
        if school.subscription:
            school.subscription.status = SubscriptionStatus.SUSPENDED
        db.commit()

        invoice, err = InvoiceService.generate_invoice(
            db=db,
            school_id=school.id,
            academic_session="2026/2027",
            academic_term="First Term",
        )
        assert err is None
        inv_id = invoice.id
        inv_num = invoice.invoice_number
        school_id = school.id

    client.post(
        "/auth/login",
        json={"email": "superadmin@schoolpickup.local", "password": "Password123!"}
    )

    # 1. School detail page includes invoices & payments cards and toggle/activate controls
    detail_resp = client.get(f"/platform/schools/{school_id}")
    assert detail_resp.status_code == 200
    html = detail_resp.text
    assert 'id="schoolInvoicesCard"' in html
    assert 'id="schoolPaymentsCard"' in html
    assert inv_num in html
    assert f'id="schoolInvStatusSwitch{inv_id}"' in html
    assert f'data-target-modal="#confirmPaymentModal{inv_id}"' in html
    assert f'name="next_url" value="/platform/schools/{school_id}"' in html

    # 2. Activate invoice from school page -> redirects back to school page and shows SUCCESS payment record
    act_resp = client.post(
        f"/platform/invoices/{inv_id}/activate-payment",
        data={
            "payment_reference": "SCH-PAGE-REF-991",
            "next_url": f"/platform/schools/{school_id}",
        },
        follow_redirects=False,
    )
    assert act_resp.status_code == 303
    assert act_resp.headers["location"].startswith(f"/platform/schools/{school_id}?success=")

    detail_after_act = client.get(f"/platform/schools/{school_id}")
    assert detail_after_act.status_code == 200
    assert "SCH-PAGE-REF-991" in detail_after_act.text
    assert f'data-target-modal="#reversePaymentModal{inv_id}"' in detail_after_act.text

    # 3. Reverse invoice payment from school page -> redirects back to school page and marks REVERSED
    rev_resp = client.post(
        f"/platform/invoices/{inv_id}/reverse-payment",
        data={
            "reason": "Reversed directly from school profile",
            "next_url": f"/platform/schools/{school_id}",
        },
        follow_redirects=False,
    )
    assert rev_resp.status_code == 303
    assert rev_resp.headers["location"].startswith(f"/platform/schools/{school_id}?success=")

    detail_after_rev = client.get(f"/platform/schools/{school_id}")
    assert detail_after_rev.status_code == 200
    assert "REVERSED" in detail_after_rev.text
    assert f'data-target-modal="#confirmPaymentModal{inv_id}"' in detail_after_rev.text


def test_school_financial_statement_generation_and_date_range(client: TestClient):
    """Verify generating printable HTML, CSV, and JSON statements filtered by date range from school page."""
    with SessionLocal() as db:
        school = db.query(School).filter(School.code == "SPS-ABUJA").first()
        assert school is not None
        school_id = school.id

        # Older invoice + payment outside target range (2025-05-10)
        old_inv, err_old = InvoiceService.generate_invoice(
            db=db,
            school_id=school_id,
            academic_session="2024/2025",
            academic_term="Third Term",
        )
        assert err_old is None
        old_inv.issue_date = date(2025, 5, 10)
        old_inv.due_date = date(2025, 5, 24)
        old_pay = SubscriptionPayment(
            school_id=school_id,
            reference="OLD-STMT-REF-2025",
            amount_kobo=250000,
            amount_naira=2500.0,
            amount_usd=1.85,
            fx_rate=1350.0,
            currency="NGN",
            billing_cycle="term",
            status="SUCCESS",
            gateway="MANUAL_BANK_TRANSFER",
            paid_at=datetime(2025, 5, 12, 10, 0, tzinfo=timezone.utc),
        )
        db.add(old_pay)

        # In-range invoice + payment (2026-10-15)
        new_inv, err_new = InvoiceService.generate_invoice(
            db=db,
            school_id=school_id,
            academic_session="2026/2027",
            academic_term="First Term",
        )
        assert err_new is None
        new_inv.issue_date = date(2026, 10, 15)
        new_inv.due_date = date(2026, 10, 29)
        new_inv.status = InvoiceStatus.PAID.value
        new_inv.bank_reference = "IN-RANGE-TRF-2026"
        new_pay = SubscriptionPayment(
            school_id=school_id,
            reference="IN-RANGE-TRF-2026",
            amount_kobo=500000,
            amount_naira=5000.0,
            amount_usd=3.70,
            fx_rate=1350.0,
            currency="NGN",
            billing_cycle="term",
            status="SUCCESS",
            gateway="MANUAL_BANK_TRANSFER",
            paid_at=datetime(2026, 10, 16, 12, 30, tzinfo=timezone.utc),
        )
        db.add(new_pay)
        db.commit()

        old_inv_num = old_inv.invoice_number
        new_inv_num = new_inv.invoice_number

    client.post(
        "/auth/login",
        json={"email": "superadmin@schoolpickup.local", "password": "Password123!"}
    )

    # 1. School detail page includes statement modal and link
    school_page = client.get(f"/platform/schools/{school_id}")
    assert school_page.status_code == 200
    assert 'id="schoolStatementModal"' in school_page.text
    assert f'action="/platform/schools/{school_id}/statement"' in school_page.text
    assert "Generate Statement" in school_page.text

    # 2. Printable HTML statement filtered to October 2026
    stmt_html_resp = client.get(
        f"/platform/schools/{school_id}/statement",
        params={"start_date": "2026-10-01", "end_date": "2026-10-31", "record_type": "ALL"},
    )
    assert stmt_html_resp.status_code == 200
    stmt_html = stmt_html_resp.text
    assert 'id="statementDocument"' in stmt_html
    assert new_inv_num in stmt_html
    assert "IN-RANGE-TRF-2026" in stmt_html
    assert old_inv_num not in stmt_html
    assert "OLD-STMT-REF-2025" not in stmt_html

    # 3. JSON output verifies counts & summary amounts inside period
    stmt_json_resp = client.get(
        f"/platform/schools/{school_id}/statement",
        params={"start_date": "2026-10-01", "end_date": "2026-10-31", "format": "json"},
    )
    assert stmt_json_resp.status_code == 200
    data = stmt_json_resp.json()
    assert data["summary"]["invoice_count"] == 1
    assert data["summary"]["payment_count"] == 1
    assert data["summary"]["total_verified_payments_naira"] == 5000.0
    assert [i["invoice_number"] for i in data["invoices"]] == [new_inv_num]
    assert [p["reference"] for p in data["payments"]] == ["IN-RANGE-TRF-2026"]

    # 4. record_type=INVOICES excludes payments
    inv_only_json = client.get(
        f"/platform/schools/{school_id}/statement",
        params={"start_date": "2026-10-01", "end_date": "2026-10-31", "record_type": "INVOICES", "format": "json"},
    ).json()
    assert inv_only_json["summary"]["invoice_count"] == 1
    assert inv_only_json["summary"]["payment_count"] == 0

    # 5. CSV export includes in-range records only
    csv_resp = client.get(
        f"/platform/schools/{school_id}/statement",
        params={"start_date": "2026-10-01", "end_date": "2026-10-31", "format": "csv"},
    )
    assert csv_resp.status_code == 200
    assert csv_resp.headers["content-type"].startswith("text/csv")
    assert "attachment;" in csv_resp.headers.get("content-disposition", "")
    assert new_inv_num in csv_resp.text
    assert "IN-RANGE-TRF-2026" in csv_resp.text
    assert old_inv_num not in csv_resp.text
    assert "OLD-STMT-REF-2025" not in csv_resp.text

    # 6. Invalid date range rejected cleanly
    bad_range = client.get(
        f"/platform/schools/{school_id}/statement",
        params={"start_date": "2026-11-01", "end_date": "2026-10-01", "format": "json"},
    )
    assert bad_range.status_code == 400
    assert "after end date" in bad_range.json()["message"].lower()


def test_platform_invoices_and_payments_filter_empty_school_id(client: TestClient):
    """Submitting platform invoices/payments filter form with All Schools (school_id='') must not 422."""
    with SessionLocal() as db:
        school = db.query(School).filter(School.code == "SPS-ABUJA").first()
        assert school is not None
        school_id = school.id

    client.post(
        "/auth/login",
        json={"email": "superadmin@schoolpickup.local", "password": "Password123!"},
    )

    for path in ("/platform/invoices", "/platform/payments"):
        empty_school_resp = client.get(
            path,
            params={"q": "", "status": "ALL", "school_id": ""},
        )
        assert empty_school_resp.status_code == 200

        specific_school_resp = client.get(
            path,
            params={"q": "", "status": "ALL", "school_id": str(school_id)},
        )
        assert specific_school_resp.status_code == 200

        invalid_school_resp = client.get(
            path,
            params={"school_id": "invalid-id"},
        )
        assert invalid_school_resp.status_code == 422


def test_platform_settings_vat_calculation_and_display_on_all_invoices(client: TestClient):
    """Verify configurable VAT percentage on platform settings calculates & renders across all invoices."""
    with SessionLocal() as db:
        school = db.query(School).filter(School.code == "GWA-LAGOS").first()
        assert school is not None
        school.fee_per_student_kobo = 100000  # ₦1,000 per student for crisp math
        db.commit()
        school_id = school.id
        active_students = db.query(Student).filter(Student.school_id == school.id, Student.is_active == True).count()
        assert active_students > 0

        # Ensure a PAID invoice exists so we can assert settled invoices are not mutated
        paid_inv = Invoice(
            school_id=school.id,
            invoice_number="INV-PAID-VAT-IMMUTABLE-1",
            academic_session="2025/2026",
            academic_term="Third Term",
            student_count=active_students,
            fee_per_student_kobo=100000,
            subtotal_kobo=active_students * 100000,
            vat_percent=0.0,
            vat_amount_kobo=0,
            amount_kobo=active_students * 100000,
            amount_naira=float(active_students * 1000.0),
            status=InvoiceStatus.PAID.value,
            issue_date=date(2026, 6, 1),
            due_date=date(2026, 6, 15),
            bank_name="Zenith Bank Plc",
            account_number="1012345678",
            account_name="5-Star Technologies Limited",
        )
        db.add(paid_inv)
        db.commit()
        paid_inv_id = paid_inv.id
        paid_orig_naira = paid_inv.amount_naira

    # Login as Super Admin
    login_resp = client.post(
        "/auth/login",
        json={"email": "superadmin@schoolpickup.local", "password": "Password123!"},
    )
    assert login_resp.status_code == 200

    # 1. Verify VAT input field appears on Platform Settings page
    settings_page = client.get("/platform/settings")
    assert settings_page.status_code == 200
    assert 'name="invoice_vat_percent"' in settings_page.text

    try:
        # 2. Save 7.5% VAT in Platform Settings
        save_resp = client.post(
            "/platform/settings",
            data={"invoice_vat_percent": "7.5"},
            follow_redirects=True,
        )
        assert save_resp.status_code == 200
        assert PlatformService.get_platform_settings()["invoice_vat_percent"] == 7.5

        # 3. Generate a new invoice via Platform Admin and confirm exact Subtotal + VAT + Total
        gen_resp = client.post(
            "/platform/invoices/generate?format=json",
            json={
                "school_id": school_id,
                "academic_term": "First Term",
                "academic_session": "2026/2027",
                "notes": "VAT calculation test invoice",
            },
        )
        assert gen_resp.status_code == 201
        gen_data = gen_resp.json()["invoice"]
        inv_id = gen_data["id"]

        expected_subtotal = round(active_students * 1000.0, 2)
        expected_vat_kobo = int(round((active_students * 100000) * 0.075))
        expected_total = round((active_students * 100000 + expected_vat_kobo) / 100.0, 2)

        assert gen_data["vat_percent"] == 7.5
        assert gen_data["subtotal_naira"] == expected_subtotal
        assert gen_data["vat_amount_naira"] == round(expected_vat_kobo / 100.0, 2)
        assert gen_data["amount_naira"] == expected_total

        expected_vat_fmt = f"₦{gen_data['vat_amount_naira']:,.2f}"
        expected_sub_fmt = f"₦{expected_subtotal:,.2f}"
        expected_tot_fmt = f"₦{expected_total:,.2f}"

        # 4. Check Platform Invoices list, Platform Invoice Detail, and School Statement render VAT
        plat_list = client.get("/platform/invoices")
        assert plat_list.status_code == 200
        assert "VAT (7.5%)" in plat_list.text
        assert expected_vat_fmt in plat_list.text
        assert expected_tot_fmt in plat_list.text

        plat_detail = client.get(f"/platform/invoices/{inv_id}")
        assert plat_detail.status_code == 200
        assert "VAT (7.5%)" in plat_detail.text
        assert expected_sub_fmt in plat_detail.text
        assert expected_vat_fmt in plat_detail.text
        assert expected_tot_fmt in plat_detail.text

        plat_detail_json = client.get(f"/platform/invoices/{inv_id}?format=json").json()
        assert plat_detail_json["vat_percent"] == 7.5
        assert plat_detail_json["vat_amount_naira"] == gen_data["vat_amount_naira"]

        stmt_resp = client.get(f"/platform/schools/{school_id}/statement")
        assert stmt_resp.status_code == 200
        assert "VAT (7.5%)" in stmt_resp.text
        assert expected_tot_fmt in stmt_resp.text

        # 5. Check School Admin Invoices list & detail render VAT and calculation
        admin_login = client.post(
            "/auth/login",
            json={"email": "admin@greenwood.edu.ng", "password": "Password123!"},
        )
        assert admin_login.status_code == 200

        adm_list = client.get("/admin/invoices")
        assert adm_list.status_code == 200
        assert "VAT (7.5%)" in adm_list.text
        assert expected_vat_fmt in adm_list.text
        assert expected_tot_fmt in adm_list.text

        adm_detail = client.get(f"/admin/invoices/{inv_id}")
        assert adm_detail.status_code == 200
        assert "VAT (7.5%)" in adm_detail.text
        assert expected_sub_fmt in adm_detail.text
        assert expected_vat_fmt in adm_detail.text
        assert expected_tot_fmt in adm_detail.text

        adm_detail_json = client.get(
            f"/admin/invoices/{inv_id}",
            headers={"Accept": "application/json"},
        ).json()
        assert adm_detail_json["vat_percent"] == 7.5
        assert adm_detail_json["amount_naira"] == expected_total

        # 6. Updating VAT on Platform Settings (to 10%) recalculates PENDING invoice, leaves PAID intact
        client.post(
            "/auth/login",
            json={"email": "superadmin@schoolpickup.local", "password": "Password123!"},
        )
        upd_resp = client.post(
            "/platform/settings",
            json={"invoice_vat_percent": 10},
        )
        assert upd_resp.status_code == 200
        with SessionLocal() as db:
            refreshed_pending = db.query(Invoice).filter(Invoice.id == inv_id).first()
            refreshed_paid = db.query(Invoice).filter(Invoice.id == paid_inv_id).first()
            assert refreshed_pending.effective_vat_percent == 10.0
            assert refreshed_pending.subtotal_naira == expected_subtotal
            assert refreshed_pending.vat_amount_naira == round((active_students * 100000 * 0.10) / 100.0, 2)
            assert refreshed_pending.amount_naira == round(expected_subtotal * 1.10, 2)
            assert refreshed_paid.amount_naira == paid_orig_naira
            assert refreshed_paid.effective_vat_percent == 0.0
    finally:
        # Reset VAT back to 0.0 for clean test isolation
        PlatformService.update_platform_settings({"invoice_vat_percent": 0.0})


def test_multi_bank_accounts_and_single_invoice_vat_and_bank_selection(client: TestClient):
    """
    Verify:
    1. Platform Admin can configure multiple company bank accounts and set the default account.
    2. Single invoice generation offers With/Without VAT toggle and receiving bank account selector.
    3. Both Platform & School Admin invoice views/APIs show the selected bank account and VAT choice.
    """
    with SessionLocal() as db:
        school = db.query(School).filter(School.code == "GWA-LAGOS").first()
        assert school is not None
        school.fee_per_student_kobo = 100000  # ₦1,000
        db.commit()
        school_id = school.id
        active_students = db.query(Student).filter(Student.school_id == school.id, Student.is_active == True).count()
        assert active_students > 0

    login_resp = client.post(
        "/auth/login",
        json={"email": "superadmin@schoolpickup.local", "password": "Password123!"},
    )
    assert login_resp.status_code == 200

    try:
        # 1. Configure VAT = 7.5% and TWO company bank accounts (setting second as default first)
        form_payload = {
            "invoice_vat_percent": "7.5",
            "bank_account_id": ["acct_1", "acct_2"],
            "bank_account_label": ["Primary Operating", "Secondary Tax Account"],
            "bank_account_bank_name": ["Zenith Bank Plc", "GTBank Plc"],
            "bank_account_number": ["1012345678", "0123456789"],
            "bank_account_name": ["5-Star Technologies Limited", "5-Star Tech Escrow"],
            "default_bank_index": "1",
        }
        save_resp = client.post("/platform/settings", data=form_payload, follow_redirects=True)
        assert save_resp.status_code == 200
        assert "Platform settings saved successfully" in save_resp.text

        cfg = PlatformService.get_platform_settings()
        assert len(cfg["bank_accounts"]) == 2
        assert cfg["default_bank_account_id"] == "acct_2"
        assert cfg["bank_name"] == "GTBank Plc"
        assert cfg["account_number"] == "0123456789"
        assert cfg["invoice_vat_percent"] == 7.5

        # Switch default back to first account via form while keeping both accounts
        form_payload["default_bank_index"] = "0"
        client.post("/platform/settings", data=form_payload, follow_redirects=True)
        cfg2 = PlatformService.get_platform_settings()
        assert cfg2["default_bank_account_id"] == "acct_1"
        assert cfg2["bank_name"] == "Zenith Bank Plc"

        # 2. Verify Settings, Invoices modal, and School Detail modal show controls & accounts
        settings_html = client.get("/platform/settings").text
        assert "GTBank Plc" in settings_html
        assert "0123456789" in settings_html
        assert 'id="addBankAccountBtn"' in settings_html

        inv_page_html = client.get("/platform/invoices").text
        assert 'name="apply_vat"' in inv_page_html
        assert 'name="bank_account_id"' in inv_page_html
        assert "GTBank Plc" in inv_page_html

        sch_page_html = client.get(f"/platform/schools/{school_id}").text
        assert 'name="apply_vat"' in sch_page_html
        assert 'name="bank_account_id"' in sch_page_html
        assert "GTBank Plc" in sch_page_html

        # 3. Generate Single Invoice WITHOUT VAT and specifically to 2nd bank account (acct_2)
        gen_no_vat = client.post(
            "/platform/invoices/generate?format=json",
            json={
                "school_id": school_id,
                "academic_term": "Second Term",
                "academic_session": "2026/2027",
                "apply_vat": False,
                "bank_account_id": "acct_2",
                "notes": "VAT-exempt invoice to secondary account",
            },
        )
        assert gen_no_vat.status_code == 201
        inv_a = gen_no_vat.json()["invoice"]
        inv_a_id = inv_a["id"]
        expected_sub = round(active_students * 1000.0, 2)
        assert inv_a["vat_percent"] == 0.0
        assert inv_a["vat_amount_naira"] == 0.0
        assert inv_a["subtotal_naira"] == expected_sub
        assert inv_a["amount_naira"] == expected_sub
        assert inv_a["bank_name"] == "GTBank Plc"
        assert inv_a["account_number"] == "0123456789"
        assert inv_a["account_name"] == "5-Star Tech Escrow"

        # Verify Platform Detail HTML + JSON preserve acct_2 and 0% Exempt (NOT overwritten by default Zenith Bank!)
        plat_a_html = client.get(f"/platform/invoices/{inv_a_id}").text
        assert "GTBank Plc" in plat_a_html
        assert "0123456789" in plat_a_html
        assert "VAT / Sales Tax (0% Exempt)" in plat_a_html

        plat_a_json = client.get(f"/platform/invoices/{inv_a_id}?format=json").json()
        assert plat_a_json["bank_name"] == "GTBank Plc"
        assert plat_a_json["account_number"] == "0123456789"

        # Verify School Admin sees GTBank Plc + 0% Exempt
        client.post("/auth/login", json={"email": "admin@greenwood.edu.ng", "password": "Password123!"})
        adm_a_html = client.get(f"/admin/invoices/{inv_a_id}").text
        assert "GTBank Plc" in adm_a_html
        assert "0123456789" in adm_a_html
        assert "VAT / Sales Tax (0% Exempt)" in adm_a_html

        # 4. Generate Single Invoice WITH VAT via form data and default bank account (acct_1)
        client.post("/auth/login", json={"email": "superadmin@schoolpickup.local", "password": "Password123!"})
        gen_with_vat = client.post(
            "/platform/invoices/generate",
            data={
                "school_id": str(school_id),
                "academic_term": "Third Term",
                "academic_session": "2026/2027",
                "apply_vat": "true",
                "bank_account_id": "acct_1",
            },
            follow_redirects=False,
        )
        assert gen_with_vat.status_code == 303
        redirect_loc = gen_with_vat.headers["location"]
        inv_b_id = int(redirect_loc.split("/platform/invoices/")[1].split("?")[0])
        plat_b_json = client.get(f"/platform/invoices/{inv_b_id}?format=json").json()
        assert plat_b_json["vat_percent"] == 7.5
        assert plat_b_json["bank_name"] == "Zenith Bank Plc"
        assert plat_b_json["account_number"] == "1012345678"

        # 5. Updating VAT to 10% updates inv_b (VAT-enabled) but preserves inv_a (Without VAT) and acct_2
        client.post("/platform/settings", json={"invoice_vat_percent": 10})
        with SessionLocal() as db:
            db_a = db.query(Invoice).filter(Invoice.id == inv_a_id).first()
            db_b = db.query(Invoice).filter(Invoice.id == inv_b_id).first()
            assert db_a.effective_vat_percent == 0.0
            assert db_a.amount_naira == expected_sub
            assert db_a.account_number == "0123456789"
            assert db_b.effective_vat_percent == 10.0

        # 6. Invalid bank_account_id is cleanly rejected
        bad_acct_resp = client.post(
            "/platform/invoices/generate?format=json",
            json={"school_id": school_id, "bank_account_id": "nonexistent_acct"},
        )
        assert bad_acct_resp.status_code == 400
    finally:
        PlatformService.update_platform_settings({
            "invoice_vat_percent": 0.0,
            "default_bank_account_id": "acct_1",
            "bank_accounts": [
                {
                    "id": "acct_1",
                    "label": "Primary Account",
                    "bank_name": "Zenith Bank Plc",
                    "account_number": "1012345678",
                    "account_name": "5-Star Technologies Limited",
                    "is_default": True,
                }
            ],
        })




