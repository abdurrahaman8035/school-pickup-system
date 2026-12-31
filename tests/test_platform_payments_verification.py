"""Automated tests for Platform Super Admin Subscription Payments verification and side menu."""

import uuid
from datetime import datetime, timezone
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.models.school import School
from app.models.subscription import SchoolSubscription, SubscriptionPlan, SubscriptionStatus, SubscriptionPayment
from app.models.user import User


@pytest.fixture
def super_admin_client(client: TestClient) -> TestClient:
    """Authenticated client for Platform Super Administrator."""
    client.get("/auth/logout")
    resp = client.post(
        "/auth/login",
        json={"email": "superadmin@schoolpickup.local", "password": "Password123!"}
    )
    assert resp.status_code == 200, "Super admin login must succeed"
    return client


def test_platform_admin_side_menu_includes_payments(super_admin_client: TestClient):
    """Verify that the Platform Admin side menu includes the link to Payments."""
    resp = super_admin_client.get("/platform/dashboard")
    assert resp.status_code == 200
    html = resp.text

    assert 'href="/platform/payments"' in html
    assert "Payments" in html
    assert "bi-credit-card-2-front" in html


def test_platform_dashboard_shows_subscription_payments_records(super_admin_client: TestClient):
    """Verify that subscription payments records are displayed on the platform admin dashboard for verification."""
    # Ensure there is at least one payment record in the database
    db: Session = SessionLocal()
    test_ref = f"PSK_TEST_{uuid.uuid4().hex[:8].upper()}"
    greenwood = db.query(School).filter_by(code="GWA-LAGOS").first()
    plan = db.query(SubscriptionPlan).first()

    payment = SubscriptionPayment(
        school_id=greenwood.id,
        plan_id=plan.id,
        reference=test_ref,
        amount_kobo=15000000,
        amount_naira=150000.0,
        amount_usd=111.11,
        fx_rate=1350.0,
        currency="NGN",
        billing_cycle="term",
        status="SUCCESS",
        gateway="PAYSTACK",
        paystack_channel="card",
        paid_at=datetime.now(timezone.utc),
    )
    db.add(payment)
    db.commit()
    db.close()

    try:
        # 1. HTML Dashboard Check
        resp = super_admin_client.get("/platform/dashboard")
        assert resp.status_code == 200
        html = resp.text

        assert "Subscription Payments &amp; Verification" in html or "Subscription Payments & Verification" in html
        assert "subscriptionPaymentsCard" in html
        assert test_ref in html
        assert "Greenwood Academy" in html
        assert "150,000.00" in html
        assert "Verified" in html
        assert 'href="/platform/payments"' in html

        # 2. JSON Dashboard Check
        json_resp = super_admin_client.get("/platform/dashboard", headers={"Accept": "application/json"})
        assert json_resp.status_code == 200
        data = json_resp.json()
        assert "recent_payments" in data
        refs = [p["reference"] for p in data["recent_payments"]]
        assert test_ref in refs
    finally:
        db2: Session = SessionLocal()
        p_to_del = db2.query(SubscriptionPayment).filter_by(reference=test_ref).first()
        if p_to_del:
            db2.delete(p_to_del)
            db2.commit()
        db2.close()


def test_platform_payments_ledger_page_and_filtering(super_admin_client: TestClient):
    """Verify the dedicated /platform/payments page, KPI summary stats, and search/filtering."""
    db: Session = SessionLocal()
    ref_succ = f"PSK_SUCC_{uuid.uuid4().hex[:8].upper()}"
    ref_pend = f"PSK_PEND_{uuid.uuid4().hex[:8].upper()}"
    greenwood = db.query(School).filter_by(code="GWA-LAGOS").first()
    plan = db.query(SubscriptionPlan).first()

    p_succ = SubscriptionPayment(
        school_id=greenwood.id,
        plan_id=plan.id,
        reference=ref_succ,
        amount_kobo=20000000,
        amount_naira=200000.0,
        amount_usd=148.15,
        fx_rate=1350.0,
        currency="NGN",
        billing_cycle="session",
        status="SUCCESS",
        gateway="PAYSTACK",
        paystack_channel="bank",
        paid_at=datetime.now(timezone.utc),
    )
    p_pend = SubscriptionPayment(
        school_id=greenwood.id,
        plan_id=plan.id,
        reference=ref_pend,
        amount_kobo=8000000,
        amount_naira=80000.0,
        amount_usd=59.26,
        fx_rate=1350.0,
        currency="NGN",
        billing_cycle="term",
        status="PENDING",
        gateway="PAYSTACK",
        paystack_channel="card",
    )
    db.add(p_succ)
    db.add(p_pend)
    db.commit()
    db.close()

    try:
        # 1. Full HTML Ledger
        resp = super_admin_client.get("/platform/payments")
        assert resp.status_code == 200
        html = resp.text
        assert "Subscription Payments Ledger" in html
        assert ref_succ in html
        assert ref_pend in html
        assert "Verified (SUCCESS)" in html or "Verified &amp; Active" in html
        assert "Pending Verification" in html

        # 2. Filter by status=SUCCESS
        resp_succ = super_admin_client.get("/platform/payments?status=SUCCESS")
        assert resp_succ.status_code == 200
        assert ref_succ in resp_succ.text
        assert ref_pend not in resp_succ.text

        # 3. Filter by status=PENDING
        resp_pend = super_admin_client.get("/platform/payments?status=PENDING")
        assert resp_pend.status_code == 200
        assert ref_pend in resp_pend.text
        assert ref_succ not in resp_pend.text

        # 4. Search query
        resp_search = super_admin_client.get(f"/platform/payments?q={ref_succ}")
        assert resp_search.status_code == 200
        assert ref_succ in resp_search.text
        assert ref_pend not in resp_search.text

        # 5. JSON format
        resp_json = super_admin_client.get("/platform/payments?format=json")
        assert resp_json.status_code == 200
        data = resp_json.json()
        assert "summary" in data
        assert "payments" in data
        refs = [p["reference"] for p in data["payments"]]
        assert ref_succ in refs
        assert ref_pend in refs
    finally:
        db2: Session = SessionLocal()
        for r in [ref_succ, ref_pend]:
            p = db2.query(SubscriptionPayment).filter_by(reference=r).first()
            if p:
                db2.delete(p)
        db2.commit()
        db2.close()


def test_platform_verify_pending_payment(super_admin_client: TestClient):
    """Verify Super Admin can manually verify a pending payment, activating school subscription."""
    db: Session = SessionLocal()
    ref_pend = f"PSK_VERIFY_{uuid.uuid4().hex[:8].upper()}"
    greenwood = db.query(School).filter_by(code="GWA-LAGOS").first()
    plan = db.query(SubscriptionPlan).first()

    orig_plan_id = greenwood.subscription.plan_id if greenwood.subscription else None
    orig_status = greenwood.subscription.status if greenwood.subscription else None
    orig_expires_at = greenwood.subscription.expires_at if greenwood.subscription else None

    payment = SubscriptionPayment(
        school_id=greenwood.id,
        plan_id=plan.id,
        reference=ref_pend,
        amount_kobo=9500000,
        amount_naira=95000.0,
        amount_usd=70.37,
        fx_rate=1350.0,
        currency="NGN",
        billing_cycle="term",
        status="PENDING",
        gateway="PAYSTACK",
        paystack_channel="card",
    )
    db.add(payment)
    db.commit()
    payment_id = payment.id
    db.close()

    try:
        # Call verification endpoint
        verify_resp = super_admin_client.post(
            f"/platform/payments/{payment_id}/verify",
            headers={"Accept": "application/json"}
        )
        assert verify_resp.status_code == 200
        data = verify_resp.json()
        assert data["success"] is True
        assert data["status"] == "SUCCESS"

        # Verify DB state
        db2: Session = SessionLocal()
        refreshed_payment = db2.query(SubscriptionPayment).filter_by(id=payment_id).first()
        assert refreshed_payment.status == "SUCCESS"
        assert refreshed_payment.paid_at is not None

        # Verify school subscription is ACTIVE
        school = db2.query(School).filter_by(code="GWA-LAGOS").first()
        assert school.subscription is not None
        assert school.subscription.status == SubscriptionStatus.ACTIVE
        assert school.is_active is True
        db2.close()
    finally:
        db3: Session = SessionLocal()
        p = db3.query(SubscriptionPayment).filter_by(id=payment_id).first()
        if p:
            db3.delete(p)
        sch = db3.query(School).filter_by(code="GWA-LAGOS").first()
        if sch and sch.subscription and orig_plan_id:
            sch.subscription.plan_id = orig_plan_id
            sch.subscription.status = orig_status
            sch.subscription.expires_at = orig_expires_at
            sch.is_active = True
        db3.commit()
        db3.close()

