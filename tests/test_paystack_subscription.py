"""Automated tests for Paystack subscription payments and live FX rate integration."""

import pytest
from datetime import datetime, timezone, timedelta
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.models.school import School
from app.models.subscription import SchoolSubscription, SubscriptionPlan, SubscriptionStatus, SubscriptionPayment
from app.models.audit import AuditLog
from app.services.exchange_rate_service import ExchangeRateService
from app.services.paystack_service import PaystackService
from app.services.subscription_service import SubscriptionService


def test_exchange_rate_service_fetch_and_convert():
    """Verify ExchangeRateService returns valid rate, formats strings, and converts correctly."""
    rate = ExchangeRateService.get_usd_to_ngn_rate()
    assert isinstance(rate, float)
    assert rate > 500.0  # Rate should be reasonable market rate

    # Check conversions
    usd_val = 14.99
    ngn_val = ExchangeRateService.convert_usd_to_ngn(usd_val, rate=rate)
    assert ngn_val == round(usd_val * rate, 2)

    kobo_val = ExchangeRateService.convert_cents_to_kobo(1499, rate=rate)
    assert kobo_val == int(round((14.99) * rate * 100))

    # Check info dictionary
    info = ExchangeRateService.get_rate_info()
    assert "rate" in info
    assert "rate_formatted" in info
    assert "display" in info
    assert "$1.00 USD = ₦" in info["display"]


def test_school_admin_dashboard_shows_live_fx_rate_and_naira_equivalent(client: TestClient):
    """Verify school admin dashboard displays the live FX rate, calculated Naira equivalent, and Paystack button."""
    # Log in as school admin (Greenwood)
    login_resp = client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )
    assert login_resp.status_code == 200

    # HTML view
    response = client.get("/admin/dashboard")
    assert response.status_code == 200
    assert "Current FX Rate (Live)" in response.text
    assert "$1.00 = ₦" in response.text
    assert "Naira Equivalent" in response.text
    assert "Paystack" in response.text
    assert "paystackPaymentModal" in response.text

    # JSON view
    json_resp = client.get("/admin/dashboard", headers={"Accept": "application/json"})
    assert json_resp.status_code == 200
    data = json_resp.json()
    assert "fx_rate" in data
    assert "fx_rate_formatted" in data
    assert "plan_naira_equivalent" in data
    assert data["fx_rate"] > 500.0
    assert data["subscription"]["naira_equivalent"] > 0


def test_super_admin_dashboard_shows_live_fx_rate_and_naira_mrr(client: TestClient):
    """Verify platform super admin dashboard displays the live FX rate and Naira revenue metrics."""
    # Log in as platform super admin
    login_resp = client.post(
        "/auth/login",
        json={"email": "superadmin@schoolpickup.local", "password": "Password123!"}
    )
    assert login_resp.status_code == 200

    # HTML view of platform dashboard
    response = client.get("/platform/dashboard")
    assert response.status_code == 200
    assert "Live FX:" in response.text
    assert "$1.00 = ₦" in response.text
    assert "Platform Revenue" in response.text
    assert "≈ ₦" in response.text

    # JSON view of platform metrics
    json_resp = client.get("/platform/dashboard", headers={"Accept": "application/json"})
    assert json_resp.status_code == 200
    metrics = json_resp.json()["metrics"]
    assert "fx_rate" in metrics
    assert "fx_rate_formatted" in metrics
    assert "total_mrr_naira" in metrics
    assert metrics["fx_rate"] > 500.0
    assert metrics["total_mrr_naira"] > 0

    # Platform subscription plans page
    plans_resp = client.get("/platform/plans")
    assert plans_resp.status_code == 200
    assert "Live FX:" in plans_resp.text
    assert "≈ ₦" in plans_resp.text


def test_paystack_initialize_and_mock_checkout_flow(client: TestClient):
    """Verify initializing Paystack transaction creates SubscriptionPayment and returns authorization URL."""
    # Log in as school admin
    client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )

    init_resp = client.post(
        "/admin/subscription/paystack/initialize",
        headers={"Accept": "application/json"}
    )
    assert init_resp.status_code == 200
    data = init_resp.json()
    assert data["status"] == "success"
    assert "authorization_url" in data
    assert "reference" in data
    assert data["reference"].startswith("PSK_")
    assert data["amount_naira"] > 0
    assert data["amount_kobo"] > 0
    assert data["fx_rate"] > 500.0

    # Verify pending payment persisted in DB
    db: Session = SessionLocal()
    try:
        payment = db.query(SubscriptionPayment).filter_by(reference=data["reference"]).first()
        assert payment is not None
        assert payment.status == "PENDING"
        assert payment.gateway == "PAYSTACK"
        assert payment.amount_naira == data["amount_naira"]

        # Test simulated checkout page
        checkout_resp = client.get(data["authorization_url"])
        assert checkout_resp.status_code == 200
        assert "Paystack Checkout" in checkout_resp.text
        assert data["reference"] in checkout_resp.text
    finally:
        db.close()


def test_paystack_callback_activates_subscription_and_reactivates_school(client: TestClient):
    """Verify successful Paystack payment callback activates an expired/suspended school and its subscription."""
    db: Session = SessionLocal()
    school = None
    try:
        school = db.query(School).filter_by(code="GWA-LAGOS").first()
        assert school is not None

        # Simulate school being expired and suspended
        sub = school.subscription
        assert sub is not None
        original_status = sub.status
        original_expires_at = sub.expires_at

        sub.status = SubscriptionStatus.SUSPENDED
        sub.expires_at = datetime.now(timezone.utc) - timedelta(days=5)
        school.is_active = False
        db.commit()

        # Log in as school admin
        client.post(
            "/auth/login",
            json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
        )

        # Initialize payment
        init_resp = client.post(
            "/admin/subscription/paystack/initialize",
            headers={"Accept": "application/json"}
        )
        assert init_resp.status_code == 200
        ref = init_resp.json()["reference"]

        # Trigger callback
        callback_resp = client.get(
            f"/admin/subscription/paystack/callback?reference={ref}",
            follow_redirects=False
        )
        assert callback_resp.status_code == 303
        assert "payment_success=1" in callback_resp.headers["location"]
        assert ref in callback_resp.headers["location"]

        # Verify DB state has updated: school is reactivated and subscription is ACTIVE
        db.refresh(school)
        db.refresh(sub)
        payment = db.query(SubscriptionPayment).filter_by(reference=ref).first()

        assert school.is_active is True
        assert school.term_start_date == datetime.now(timezone.utc).date()
        assert school.term_end_date == datetime.now(timezone.utc).date() + timedelta(days=90)
        assert sub.status == SubscriptionStatus.ACTIVE
        assert sub.is_expired is False
        sub_exp = sub.expires_at if sub.expires_at.tzinfo else sub.expires_at.replace(tzinfo=timezone.utc)
        assert sub_exp > datetime.now(timezone.utc)
        diff_days = (sub_exp.date() - datetime.now(timezone.utc).date()).days
        assert diff_days == 90
        assert payment.status == "SUCCESS"
        assert payment.paid_at is not None

        # Verify audit log recorded
        audit = db.query(AuditLog).filter_by(
            school_id=school.id,
            event_type="SUBSCRIPTION_PAYMENT_SUCCESS"
        ).order_by(AuditLog.id.desc()).first()
        assert audit is not None
        assert ref in audit.details_json

        # Restore
        sub.status = original_status
        sub.expires_at = original_expires_at
        school.is_active = True
        db.commit()
    finally:
        db.close()


def test_paystack_callback_invalid_reference_handled(client: TestClient):
    """Verify invalid reference redirects with helpful error parameter without crashing."""
    client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )

    response = client.get(
        "/admin/subscription/paystack/callback?reference=NONEXISTENT_REF",
        follow_redirects=False
    )
    assert response.status_code == 303
    assert "payment_error=" in response.headers["location"]


def test_rbac_non_admin_cannot_initialize_paystack(client: TestClient):
    """Verify parents cannot initialize school subscription payments."""
    # Log in as parent
    client.post(
        "/auth/login",
        json={"email": "funke.adeyemi@example.ng", "password": "Password123!"}
    )

    response = client.post("/admin/subscription/paystack/initialize")
    assert response.status_code == 403
