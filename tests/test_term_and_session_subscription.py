"""Automated tests for Academic Term Dates configuration (max 4-month rule) and Full Session subscription with 10% discount."""

from datetime import date, datetime, timezone, timedelta
import json
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.models.school import School
from app.models.subscription import SchoolSubscription, SubscriptionPlan, SubscriptionStatus, SubscriptionPayment
from app.models.audit import AuditLog
from app.services.subscription_service import SubscriptionService
from app.services.exchange_rate_service import ExchangeRateService


def test_term_dates_validation_unit():
    """Verify validation logic enforces end > start and duration <= 4 months."""
    # 1. Valid: 3 months
    start = date(2026, 9, 1)
    end = date(2026, 12, 1)
    valid, err = SubscriptionService.validate_term_dates(start, end)
    assert valid is True
    assert err is None

    # 2. Valid: exactly 4 calendar months
    end_4mo = date(2027, 1, 1)
    valid, err = SubscriptionService.validate_term_dates(start, end_4mo)
    assert valid is True
    assert err is None

    # 3. Invalid: end date is after 4 calendar months (e.g. 4 months + 2 days)
    end_invalid = date(2027, 1, 3)
    valid, err = SubscriptionService.validate_term_dates(start, end_invalid)
    assert valid is False
    assert "cannot exceed 4 months" in err

    # 4. Invalid: end date before or equal to start date
    valid, err = SubscriptionService.validate_term_dates(start, start)
    assert valid is False
    assert "after term start date" in err

    valid, err = SubscriptionService.validate_term_dates(start, date(2026, 8, 20))
    assert valid is False
    assert "after term start date" in err


def test_calculate_pricing_session_10_percent_discount():
    """Verify pricing calculation for single term vs full session (3 terms with 10% OFF)."""
    with SessionLocal() as db:
        plan = db.query(SubscriptionPlan).filter(SubscriptionPlan.price_kobo > 0).first()
        assert plan is not None

        rate = 1400.0  # mock fx rate

        # 1. Single Term
        term_res = SubscriptionService.calculate_pricing(plan, billing_cycle="term", fx_rate=rate)
        assert term_res["billing_cycle"] == "term"
        assert term_res["terms_count"] == 1
        assert term_res["discount_percent"] == 0.0
        assert term_res["final_usd"] == plan.price_dollars
        assert term_res["discount_usd"] == 0.0

        # 2. Full Academic Session (3 terms, 10% off)
        session_res = SubscriptionService.calculate_pricing(plan, billing_cycle="session", fx_rate=rate)
        assert session_res["billing_cycle"] == "session"
        assert session_res["terms_count"] == 3
        assert session_res["discount_percent"] == 10.0
        expected_undiscounted = round(plan.price_dollars * 3, 2)
        expected_discount = round(expected_undiscounted * 0.10, 2)
        expected_final = round(expected_undiscounted - expected_discount, 2)
        assert session_res["undiscounted_usd"] == expected_undiscounted
        assert session_res["discount_usd"] == expected_discount
        assert session_res["final_usd"] == expected_final
        assert session_res["naira_savings"] > 0
        assert session_res["amount_naira"] < session_res["undiscounted_naira"]


def test_school_admin_sets_term_dates_within_4_months(client: TestClient):
    """Verify school admin can set term start and end dates within 4 months."""
    # Log in as Greenwood school admin
    login_resp = client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )
    assert login_resp.status_code == 200

    # JSON POST to /admin/term/update
    payload = {
        "current_term": "First Term",
        "academic_session": "2026/2027",
        "term_start_date": "2026-09-15",
        "term_end_date": "2026-12-18",
    }
    resp = client.post("/admin/term/update", json=payload, headers={"Accept": "application/json"})
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "success"
    assert data["current_term"] == "First Term"
    assert data["academic_session"] == "2026/2027"
    assert data["term_start_date"] == "2026-09-15"
    assert data["term_end_date"] == "2026-12-18"
    assert data["term_duration_days"] == (date(2026, 12, 18) - date(2026, 9, 15)).days

    # Verify database state
    with SessionLocal() as db:
        school = db.query(School).filter(School.code == "GWA-LAGOS").first()
        assert school is not None
        assert school.current_term == "First Term"
        assert school.academic_session == "2026/2027"
        assert school.term_start_date == date(2026, 9, 15)
        assert school.term_end_date == date(2026, 12, 18)
        assert school.term_duration_days <= 124

        # Verify audit log
        audit = db.query(AuditLog).filter(
            AuditLog.school_id == school.id,
            AuditLog.event_type == "SCHOOL_TERM_DATES_UPDATED"
        ).order_by(AuditLog.id.desc()).first()
        assert audit is not None


def test_school_admin_sets_term_dates_exceeding_4_months_rejected(client: TestClient):
    """Verify school admin cannot set a term duration longer than 4 months."""
    login_resp = client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )
    assert login_resp.status_code == 200

    # 5-month duration: Sept 1 to Feb 1
    payload = {
        "current_term": "First Term",
        "academic_session": "2026/2027",
        "term_start_date": "2026-09-01",
        "term_end_date": "2027-02-05",
    }
    resp = client.post("/admin/term/update", json=payload, headers={"Accept": "application/json"})
    assert resp.status_code == 400
    assert "cannot exceed 4 months" in resp.json()["detail"]


def test_paystack_initialize_with_whole_session_and_10_percent_discount(client: TestClient):
    """Verify Paystack initialization for 'session' applies 10% discount."""
    login_resp = client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )
    assert login_resp.status_code == 200

    # Initialize Paystack checkout with billing_cycle = session
    init_resp = client.post(
        "/admin/subscription/paystack/initialize",
        json={"billing_cycle": "session"},
        headers={"Accept": "application/json"}
    )
    assert init_resp.status_code == 200
    data = init_resp.json()
    assert data["status"] == "success"
    assert data["billing_cycle"] == "session"
    assert data["discount_percent"] == 10.0
    assert data["discount_amount_usd"] > 0
    assert data["amount_usd"] < data["original_amount_usd"]

    ref = data["reference"]

    # Check SubscriptionPayment in DB
    with SessionLocal() as db:
        payment = db.query(SubscriptionPayment).filter_by(reference=ref).first()
        assert payment is not None
        assert payment.billing_cycle == "session"
        assert payment.discount_percent == 10.0
        assert payment.original_amount_usd > 0
        assert payment.discount_amount_usd > 0


def test_paystack_callback_activates_whole_session_365_days(client: TestClient):
    """Verify Paystack verification of whole session extends subscription by 365 days."""
    login_resp = client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )
    assert login_resp.status_code == 200

    # Initialize session checkout
    init_resp = client.post(
        "/admin/subscription/paystack/initialize",
        json={"billing_cycle": "session"},
        headers={"Accept": "application/json"}
    )
    assert init_resp.status_code == 200
    ref = init_resp.json()["reference"]

    # Simulate callback
    cb_resp = client.get(f"/admin/subscription/paystack/callback?reference={ref}", follow_redirects=False)
    assert cb_resp.status_code == 303
    assert "payment_success=1" in cb_resp.headers["location"]

    # Verify in DB: 365 days granted
    with SessionLocal() as db:
        school = db.query(School).filter(School.code == "GWA-LAGOS").first()
        assert school.is_active is True
        sub = school.subscription
        assert sub is not None
        assert sub.status == SubscriptionStatus.ACTIVE
        assert sub.billing_cycle == "session"
        assert sub.is_session_subscription is True

        # Check days remaining is around 365 days
        now_utc = datetime.now(timezone.utc)
        sub_exp = sub.expires_at if sub.expires_at.tzinfo else sub.expires_at.replace(tzinfo=timezone.utc)
        diff_days = (sub_exp - now_utc).days
        assert diff_days >= 350  # at least ~365 days


def test_school_admin_dashboard_displays_term_and_session_pricing(client: TestClient):
    """Verify School Admin dashboard displays term schedule and both Term and Session pricing."""
    login_resp = client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )
    assert login_resp.status_code == 200

    # HTML dashboard view
    resp = client.get("/admin/dashboard")
    assert resp.status_code == 200
    assert "Academic Term & Schedule" in resp.text
    assert "Configure Term Dates" in resp.text
    assert "Full Session (3 Terms)" in resp.text
    assert "10% OFF" in resp.text

    # JSON dashboard view
    json_resp = client.get("/admin/dashboard", headers={"Accept": "application/json"})
    assert json_resp.status_code == 200
    data = json_resp.json()
    assert "term_pricing" in data
    assert "session_pricing" in data
    assert data["session_pricing"]["discount_percent"] == 10.0
    assert data["current_term"] is not None
    assert data["academic_session"] is not None


def test_platform_super_admin_school_detail_displays_synced_term_schedule(client: TestClient):
    """Verify platform super admin school details page displays synced term schedule and coverage."""
    # Log in as platform super admin
    login_resp = client.post(
        "/auth/login",
        json={"email": "superadmin@schoolpickup.local", "password": "Password123!"}
    )
    assert login_resp.status_code == 200

    with SessionLocal() as db:
        school = db.query(School).filter(School.code == "GWA-LAGOS").first()
        assert school is not None
        school_id = school.id

    resp = client.get(f"/platform/schools/{school_id}")
    assert resp.status_code == 200
    assert "Subscription &amp; Term Schedule" in resp.text or "Subscription & Term Schedule" in resp.text
    assert "Academic Term &amp; Session" in resp.text or "Academic Term & Session" in resp.text
    assert "Academic Term Schedule" in resp.text
    assert "Subscription Coverage" in resp.text
    assert "Adjust Term &amp; Subscription" in resp.text or "Adjust Term & Subscription" in resp.text


def test_platform_super_admin_updates_school_subscription_and_syncs_all(client: TestClient):
    """Verify changes made on school details page sync school term dates, session, subscription cycle, and operational status."""
    login_resp = client.post(
        "/auth/login",
        json={"email": "superadmin@schoolpickup.local", "password": "Password123!"}
    )
    assert login_resp.status_code == 200

    with SessionLocal() as db:
        school = db.query(School).filter(School.code == "GWA-LAGOS").first()
        plan = db.query(SubscriptionPlan).filter(SubscriptionPlan.price_kobo > 0).first()
        school_id = school.id
        plan_id = plan.id

    # Update through Platform Super Admin route
    payload = {
        "plan_id": plan_id,
        "status": "ACTIVE",
        "billing_cycle": "session",
        "current_term": "Second Term",
        "academic_session": "2026/2027",
        "starts_at": "2027-01-10",
        "expires_at": "2027-12-31",
    }
    resp = client.post(f"/platform/schools/{school_id}/subscription", json=payload, headers={"Accept": "application/json"})
    assert resp.status_code == 200
    assert resp.json()["status"] == "success"

    # Verify everything synced in DB
    with SessionLocal() as db:
        sch = db.query(School).filter_by(id=school_id).first()
        assert sch.current_term == "Second Term"
        assert sch.academic_session == "2026/2027"
        assert sch.term_start_date == date(2027, 1, 10)
        assert sch.term_end_date == date(2027, 12, 31)
        assert sch.is_active is True

        sub = sch.subscription
        assert sub is not None
        assert sub.billing_cycle == "session"
        assert sub.status == SubscriptionStatus.ACTIVE
        assert sub.starts_at.date() == date(2027, 1, 10)
        assert sub.expires_at.date() == date(2027, 12, 31)


def test_platform_super_admin_single_term_rejects_exceeding_4_months(client: TestClient):
    """Verify updating a single-term subscription on school details page rejects durations > 4 months."""
    login_resp = client.post(
        "/auth/login",
        json={"email": "superadmin@schoolpickup.local", "password": "Password123!"}
    )
    assert login_resp.status_code == 200

    with SessionLocal() as db:
        school = db.query(School).filter(School.code == "GWA-LAGOS").first()
        plan = db.query(SubscriptionPlan).filter(SubscriptionPlan.price_kobo > 0).first()
        school_id = school.id
        plan_id = plan.id

    # Single term with 5 months duration
    payload = {
        "plan_id": plan_id,
        "status": "ACTIVE",
        "billing_cycle": "term",
        "current_term": "First Term",
        "academic_session": "2026/2027",
        "starts_at": "2026-09-01",
        "expires_at": "2027-02-15",
    }
    resp = client.post(f"/platform/schools/{school_id}/subscription", json=payload, headers={"Accept": "application/json"})
    assert resp.status_code == 400
    assert "cannot exceed 4 months" in resp.json()["detail"]


def test_subscribing_with_custom_term_dates_sets_schedule_and_activates(client: TestClient):
    """Verify admin can choose their term beginning and ending dates when subscribing, and callback activates with those dates."""
    login_resp = client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )
    assert login_resp.status_code == 200

    today = datetime.now(timezone.utc).date()
    start_str = today.strftime("%Y-%m-%d")
    end_str = (today + timedelta(days=85)).strftime("%Y-%m-%d")

    # Initialize payment with custom term dates
    init_resp = client.post(
        "/admin/subscription/paystack/initialize",
        json={
            "billing_cycle": "term",
            "current_term": "First Term",
            "academic_session": "2026/2027",
            "term_start_date": start_str,
            "term_end_date": end_str,
        },
        headers={"Accept": "application/json"}
    )
    assert init_resp.status_code == 200
    data = init_resp.json()
    assert data["status"] == "success"
    assert data["term_start_date"] == start_str
    assert data["term_end_date"] == end_str
    assert data["current_term"] == "First Term"

    ref = data["reference"]

    # Verify pending payment metadata
    with SessionLocal() as db:
        payment = db.query(SubscriptionPayment).filter_by(reference=ref).first()
        assert payment is not None
        meta = json.loads(payment.metadata_json)
        assert meta["term_start_date"] == start_str
        assert meta["term_end_date"] == end_str
        assert meta["current_term"] == "First Term"

    # Simulate callback
    cb_resp = client.get(f"/admin/subscription/paystack/callback?reference={ref}", follow_redirects=False)
    assert cb_resp.status_code == 303
    assert "payment_success=1" in cb_resp.headers["location"]

    # Verify School and Subscription in DB
    with SessionLocal() as db:
        school = db.query(School).filter(School.code == "GWA-LAGOS").first()
        assert school.is_active is True
        assert school.term_start_date == today
        assert school.term_end_date == (today + timedelta(days=85))
        assert school.current_term == "First Term"

        sub = school.subscription
        assert sub is not None
        assert sub.status == SubscriptionStatus.ACTIVE
        assert sub.starts_at.date() == today
        assert sub.expires_at.date() == (today + timedelta(days=85))


def test_subscribing_rejects_term_duration_exceeding_4_months(client: TestClient):
    """Verify initializing subscription rejects term dates exceeding 4 months duration."""
    login_resp = client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )
    assert login_resp.status_code == 200

    today = datetime.now(timezone.utc).date()
    start_str = today.strftime("%Y-%m-%d")
    end_str = (today + timedelta(days=150)).strftime("%Y-%m-%d")  # 5 months

    init_resp = client.post(
        "/admin/subscription/paystack/initialize",
        json={
            "billing_cycle": "term",
            "term_start_date": start_str,
            "term_end_date": end_str,
        },
        headers={"Accept": "application/json"}
    )
    assert init_resp.status_code == 400
    assert "cannot exceed 4 months" in init_resp.json()["detail"]


def test_subscribing_rejects_end_date_before_or_equal_to_start_date(client: TestClient):
    """Verify initializing subscription rejects end date <= start date."""
    login_resp = client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )
    assert login_resp.status_code == 200

    today = datetime.now(timezone.utc).date()
    start_str = today.strftime("%Y-%m-%d")
    end_str = (today - timedelta(days=5)).strftime("%Y-%m-%d")

    init_resp = client.post(
        "/admin/subscription/paystack/initialize",
        json={
            "billing_cycle": "term",
            "term_start_date": start_str,
            "term_end_date": end_str,
        },
        headers={"Accept": "application/json"}
    )
    assert init_resp.status_code == 400


def test_subscribing_full_session_with_chosen_term_dates(client: TestClient):
    """Verify choosing term dates while subscribing to a full academic session sets term dates and 365-day coverage."""
    login_resp = client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )
    assert login_resp.status_code == 200

    today = datetime.now(timezone.utc).date()
    start_str = today.strftime("%Y-%m-%d")
    end_str = (today + timedelta(days=90)).strftime("%Y-%m-%d")

    init_resp = client.post(
        "/admin/subscription/paystack/initialize",
        json={
            "billing_cycle": "session",
            "current_term": "First Term",
            "academic_session": "2026/2027",
            "term_start_date": start_str,
            "term_end_date": end_str,
        },
        headers={"Accept": "application/json"}
    )
    assert init_resp.status_code == 200
    data = init_resp.json()
    ref = data["reference"]

    # Simulate callback
    cb_resp = client.get(f"/admin/subscription/paystack/callback?reference={ref}", follow_redirects=False)
    assert cb_resp.status_code == 303

    with SessionLocal() as db:
        school = db.query(School).filter(School.code == "GWA-LAGOS").first()
        assert school.term_start_date == today
        assert school.term_end_date == (today + timedelta(days=90))

        sub = school.subscription
        assert sub.billing_cycle == "session"
        assert sub.status == SubscriptionStatus.ACTIVE
        diff_days = (sub.expires_at.date() - today).days
        assert diff_days >= 365


def test_dashboard_modal_includes_term_date_fields(client: TestClient):
    """Verify School Admin dashboard Paystack modal renders term date choosing fields."""
    login_resp = client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )
    assert login_resp.status_code == 200

    resp = client.get("/admin/dashboard")
    assert resp.status_code == 200
    assert "Choose Term Dates" in resp.text
    assert "Term Beginning (Start Date)" in resp.text
    assert "Term Ending (End Date)" in resp.text
    assert "subModalTermStart" in resp.text
    assert "subModalTermEnd" in resp.text
    assert "btnProceedToPaystack" in resp.text


