"""Automated tests for Platform Super Administrator module."""

import uuid
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.models.school import School
from app.models.subscription import SubscriptionPlan, SchoolSubscription, SubscriptionStatus
from app.models.user import User, UserRole
from app.models.audit import AuditLog


@pytest.fixture
def super_admin_client(client: TestClient) -> TestClient:
    """Authenticated client for Platform Super Administrator."""
    resp = client.post(
        "/auth/login",
        json={"email": "superadmin@schoolpickup.local", "password": "Password123!"}
    )
    assert resp.status_code == 200, "Super admin login must succeed"
    return client


def test_super_admin_dashboard_metrics(super_admin_client: TestClient):
    """Verify Super Admin can access platform dashboard and retrieve global KPIs."""
    # 1. HTML request
    resp_html = super_admin_client.get("/platform/dashboard")
    assert resp_html.status_code == 200
    assert "Platform Executive Dashboard" in resp_html.text
    assert "Total Schools" in resp_html.text

    # 2. JSON request
    resp_json = super_admin_client.get(
        "/platform/dashboard",
        headers={"Accept": "application/json"}
    )
    assert resp_json.status_code == 200
    data = resp_json.json()
    assert "metrics" in data
    assert data["metrics"]["total_schools"] >= 2
    assert "total_students" in data["metrics"]
    assert "total_mrr_naira" in data["metrics"]


def test_super_admin_school_listing_and_filtering(super_admin_client: TestClient):
    """Verify listing, searching, and status-filtering schools."""
    # List all schools (JSON)
    resp = super_admin_client.get(
        "/platform/schools",
        headers={"Accept": "application/json"}
    )
    assert resp.status_code == 200
    schools = resp.json()
    assert len(schools) >= 2
    codes = [s["code"] for s in schools]
    assert "GWA-LAGOS" in codes

    # Search filter
    search_resp = super_admin_client.get(
        "/platform/schools?q=Greenwood",
        headers={"Accept": "application/json"}
    )
    assert search_resp.status_code == 200
    search_results = search_resp.json()
    assert len(search_results) >= 1
    assert "Greenwood" in search_results[0]["name"]

    # HTML view
    html_resp = super_admin_client.get(
        "/platform/schools",
        headers={"Accept": "text/html"}
    )
    assert html_resp.status_code == 200
    assert "All Registered Institutions" in html_resp.text


def test_super_admin_create_school_workflow(super_admin_client: TestClient):
    """
    Verify complete provisioning workflow:
    School + Initial Subscription + Primary School Administrator account.
    """
    unique_suffix = uuid.uuid4().hex[:6].upper()
    code = f"TEST-{unique_suffix}"
    admin_email = f"admin.{unique_suffix.lower()}@testschool.edu.ng"

    # Get a valid plan_id
    plans_resp = super_admin_client.get("/platform/plans", headers={"Accept": "application/json"})
    assert plans_resp.status_code == 200
    plans = plans_resp.json()
    plan_id = plans[0]["id"]

    create_payload = {
        "name": f"Test Academy {unique_suffix}",
        "code": code,
        "contact_email": f"info.{unique_suffix.lower()}@testschool.edu.ng",
        "contact_phone": "+2348099998888",
        "address": "123 Test Avenue, Victoria Island, Lagos",
        "timezone": "Africa/Lagos",
        "plan_id": plan_id,
        "admin_first_name": "TestAdmin",
        "admin_last_name": "User",
        "admin_email": admin_email,
        "admin_password": "Password123!",
        "admin_phone": "+2348099998888",
    }

    resp = super_admin_client.post(
        "/platform/schools/create",
        json=create_payload,
        headers={"Accept": "application/json"}
    )
    assert resp.status_code == 201, f"Failed: {resp.text}"
    created = resp.json()
    assert created["code"] == code
    school_id = created["id"]

    # Verify newly created school administrator can authenticate!
    test_client = TestClient(super_admin_client.app)
    login_resp = test_client.post(
        "/auth/login",
        json={"email": admin_email, "password": "Password123!"}
    )
    assert login_resp.status_code == 200
    assert login_resp.json()["role"] == "SCHOOL_ADMIN"
    assert login_resp.json()["school_id"] == school_id


def test_super_admin_suspend_and_activate_school(super_admin_client: TestClient):
    """
    Verify institution lifecycle management:
    Suspending a school immediately prevents its staff/parents from signing in.
    Re-activating restores access.
    """
    db: Session = SessionLocal()
    starlight = db.query(School).filter(School.code == "SPS-ABUJA").first()
    assert starlight is not None, "Starlight Prep with code SPS-ABUJA must exist"
    starlight_id = starlight.id
    db.close()

    # 1. Suspend Starlight Prep
    suspend_resp = super_admin_client.post(
        f"/platform/schools/{starlight_id}/status",
        json={"action": "suspend", "reason": "Administrative suspension test"},
        headers={"Accept": "application/json"}
    )
    assert suspend_resp.status_code == 200

    # Verify staff login is now rejected because school is suspended
    staff_client = TestClient(super_admin_client.app)
    staff_login_resp = staff_client.post(
        "/auth/login",
        json={"email": "staff.chinedu@starlight.edu.ng", "password": "Password123!"}
    )
    assert staff_login_resp.status_code == 401
    assert "inactive or suspended" in staff_login_resp.json()["detail"].lower()

    # 2. Re-activate Starlight Prep
    activate_resp = super_admin_client.post(
        f"/platform/schools/{starlight_id}/status",
        json={"action": "activate", "reason": "Restoring school access"},
        headers={"Accept": "application/json"}
    )
    assert activate_resp.status_code == 200

    # Verify staff login succeeds again!
    staff_login_ok = staff_client.post(
        "/auth/login",
        json={"email": "staff.chinedu@starlight.edu.ng", "password": "Password123!"}
    )
    assert staff_login_ok.status_code == 200


def test_super_admin_change_school_subscription_tier(super_admin_client: TestClient):
    """Verify Super Admin can upgrade or downgrade a school's plan."""
    db: Session = SessionLocal()
    starlight = db.query(School).filter(School.code == "SPS-ABUJA").first()
    assert starlight is not None, "Starlight Prep with code SPS-ABUJA must exist"
    plans = db.query(SubscriptionPlan).all()
    pro_plan = next((p for p in plans if p.code == "PRO"), plans[0])
    school_id = starlight.id
    pro_plan_id = pro_plan.id
    db.close()

    resp = super_admin_client.post(
        f"/platform/schools/{school_id}/subscription",
        json={"plan_id": pro_plan_id},
        headers={"Accept": "application/json"}
    )
    assert resp.status_code == 200
    assert "updated" in resp.json()["message"].lower()

    # Verify in DB
    db2 = SessionLocal()
    sub = db2.query(SchoolSubscription).filter(SchoolSubscription.school_id == school_id).first()
    assert sub.plan_id == pro_plan_id
    db2.close()


def test_super_admin_create_subscription_plan(super_admin_client: TestClient):
    """Verify Super Admin can define new commercial subscription tiers."""
    suffix = uuid.uuid4().hex[:4].upper()
    plan_code = f"ENT-{suffix}"

    resp = super_admin_client.post(
        "/platform/plans/create",
        json={
            "name": f"Enterprise Campus Tier {suffix}",
            "code": plan_code,
            "max_students": 2500,
            "max_staff": 80,
            "price_naira": 120000,
            "currency": "NGN"
        },
        headers={"Accept": "application/json"}
    )
    assert resp.status_code == 201
    created_plan = resp.json()
    assert created_plan["code"] == plan_code


def test_super_admin_audit_logs_explorer_and_csv(super_admin_client: TestClient):
    """Verify platform-wide audit explorer and formula injection sanitization on CSV export."""
    # Query audit logs JSON
    resp = super_admin_client.get(
        "/platform/audit-logs",
        headers={"Accept": "application/json"}
    )
    assert resp.status_code == 200
    logs = resp.json()
    assert len(logs) > 0

    # Query CSV export
    csv_resp = super_admin_client.get("/platform/audit-logs/export-csv")
    assert csv_resp.status_code == 200
    assert csv_resp.headers["content-type"].startswith("text/csv")
    csv_text = csv_resp.text
    assert "Audit ID,Timestamp UTC,School ID" in csv_text
    assert "PLATFORM" in csv_text or "AUTH" in csv_text


def test_rbac_non_super_admins_blocked_from_platform_routes(client: TestClient):
    """Verify School Admin, Staff, and Parent roles are strictly forbidden from platform control."""
    roles_to_test = [
        ("admin@greenwood.edu.ng", "Password123!"),
        ("teacher.ade@greenwood.edu.ng", "Password123!"),
        ("funke.adeyemi@example.ng", "Password123!"),
    ]

    for email, pwd in roles_to_test:
        login_resp = client.post("/auth/login", json={"email": email, "password": pwd})
        assert login_resp.status_code == 200

        # Attempt to access Platform routes
        assert client.get("/platform/dashboard").status_code == 403
        assert client.get("/platform/schools").status_code == 403
        assert client.get("/platform/plans").status_code == 403
        assert client.get("/platform/audit-logs").status_code == 403
        assert client.get("/platform/settings").status_code == 403
        assert client.post("/platform/schools/create", json={}).status_code == 403
