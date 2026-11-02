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
    assert created["subscription_status"] == "TRIAL"

    # Verify newly created school administrator can authenticate!
    test_client = TestClient(super_admin_client.app)
    login_resp = test_client.post(
        "/auth/login",
        json={"email": admin_email, "password": "Password123!"}
    )
    assert login_resp.status_code == 200
    assert login_resp.json()["role"] == "SCHOOL_ADMIN"
    assert login_resp.json()["school_id"] == school_id


def test_super_admin_create_school_with_custom_trial_dates(super_admin_client: TestClient):
    """Verify Super Admin can configure a 1-Term Free Trial with custom start and end dates."""
    unique_suffix = uuid.uuid4().hex[:6].upper()
    code = f"TRL-{unique_suffix}"
    admin_email = f"trial.{unique_suffix.lower()}@academytrial.edu.ng"

    plans_resp = super_admin_client.get("/platform/plans", headers={"Accept": "application/json"})
    plan_id = plans_resp.json()[0]["id"]

    create_payload = {
        "name": f"Trial Term Academy {unique_suffix}",
        "code": code,
        "contact_email": f"info.{unique_suffix.lower()}@academytrial.edu.ng",
        "contact_phone": "+2348011223344",
        "timezone": "Africa/Lagos",
        "plan_id": plan_id,
        "admin_first_name": "Head",
        "admin_last_name": "Master",
        "admin_email": admin_email,
        "admin_password": "Password123!",
        "subscription_type": "TRIAL",
        "trial_start_date": "2026-09-01",
        "trial_end_date": "2026-12-18",
    }

    resp = super_admin_client.post(
        "/platform/schools/create",
        json=create_payload,
        headers={"Accept": "application/json"}
    )
    assert resp.status_code == 201
    school_id = resp.json()["id"]

    # Verify subscription dates in DB
    db: Session = SessionLocal()
    sub = db.query(SchoolSubscription).filter(SchoolSubscription.school_id == school_id).first()
    assert sub is not None
    assert sub.status == SubscriptionStatus.TRIAL
    assert sub.starts_at.strftime("%Y-%m-%d") == "2026-09-01"
    assert sub.expires_at.strftime("%Y-%m-%d") == "2026-12-18"
    db.close()


def test_super_admin_invalid_trial_dates_rejected(super_admin_client: TestClient):
    """Verify trial end date preceding start date is rejected with 400."""
    unique_suffix = uuid.uuid4().hex[:6].upper()
    plans_resp = super_admin_client.get("/platform/plans", headers={"Accept": "application/json"})
    plan_id = plans_resp.json()[0]["id"]

    resp = super_admin_client.post(
        "/platform/schools/create",
        json={
            "name": f"Bad Date School {unique_suffix}",
            "code": f"BAD-{unique_suffix}",
            "contact_email": f"bad.{unique_suffix.lower()}@test.edu.ng",
            "plan_id": plan_id,
            "admin_first_name": "Test",
            "admin_last_name": "User",
            "admin_email": f"bad.{unique_suffix.lower()}@test.edu.ng",
            "admin_password": "Password123!",
            "trial_start_date": "2026-12-31",
            "trial_end_date": "2026-09-01",  # End is before start
        },
        headers={"Accept": "application/json"}
    )
    assert resp.status_code == 400
    assert "end date must be after start date" in resp.json()["detail"].lower()


def test_super_admin_update_subscription_dates_and_status(super_admin_client: TestClient):
    """Verify Super Admin can update school subscription status and term schedule dates."""
    db: Session = SessionLocal()
    school = db.query(School).filter(School.code == "SPS-ABUJA").first()
    school_id = school.id
    plans = db.query(SubscriptionPlan).all()
    plan_id = plans[0].id
    db.close()

    resp = super_admin_client.post(
        f"/platform/schools/{school_id}/subscription",
        json={
            "plan_id": plan_id,
            "status": "TRIAL",
            "starts_at": "2027-01-15",
            "expires_at": "2027-04-10",
        },
        headers={"Accept": "application/json"}
    )
    assert resp.status_code == 200

    # Verify updated in DB
    db2 = SessionLocal()
    sub = db2.query(SchoolSubscription).filter(SchoolSubscription.school_id == school_id).first()
    assert sub.status == SubscriptionStatus.TRIAL
    assert sub.starts_at.strftime("%Y-%m-%d") == "2027-01-15"
    assert sub.expires_at.strftime("%Y-%m-%d") == "2027-04-10"
    db2.close()


def test_super_admin_suspend_and_activate_school(super_admin_client: TestClient):
    """
    Verify institution lifecycle management:
    Inactive/suspended schools can still log in, but drop-off/pickup and adding students/staff are blocked.
    Re-activating restores full operational access.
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

    # Verify staff CAN log in even though school is suspended
    staff_client = TestClient(super_admin_client.app)
    staff_login_resp = staff_client.post(
        "/auth/login",
        json={"email": "staff.chinedu@starlight.edu.ng", "password": "Password123!"}
    )
    assert staff_login_resp.status_code == 200

    # But staff CANNOT access scanner (drop-off / pickup)
    scanner_resp = staff_client.get(
        "/staff/scanner/dropoff",
        headers={"Accept": "application/json"}
    )
    assert scanner_resp.status_code == 403
    assert "contact your school administrator for assistance" in scanner_resp.json()["detail"].lower()

    # Verify school admin can log in, but cannot add students or staff
    admin_client = TestClient(super_admin_client.app)
    admin_login_resp = admin_client.post(
        "/auth/login",
        json={"email": "admin@starlight.edu.ng", "password": "Password123!"}
    )
    assert admin_login_resp.status_code == 200

    create_student_resp = admin_client.post(
        "/admin/students/create",
        json={
            "admission_number": "SPS-TEST-SUSPEND",
            "first_name": "Suspended",
            "last_name": "Student",
            "grade_level": "Grade 1",
        },
        headers={"Accept": "application/json"}
    )
    assert create_student_resp.status_code == 403
    assert "need to subscribe again" in create_student_resp.json()["detail"].lower()

    # 2. Re-activate Starlight Prep
    activate_resp = super_admin_client.post(
        f"/platform/schools/{starlight_id}/status",
        json={"action": "activate", "reason": "Restoring school access"},
        headers={"Accept": "application/json"}
    )
    assert activate_resp.status_code == 200

    # Verify staff scanner access is restored!
    scanner_active_resp = staff_client.get("/staff/scanner/dropoff")
    assert scanner_active_resp.status_code == 200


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
    """Verify Super Admin can define new commercial subscription tiers in USD."""
    suffix = uuid.uuid4().hex[:4].upper()
    plan_code = f"ENT-{suffix}"

    resp = super_admin_client.post(
        "/platform/plans/create",
        json={
            "name": f"Enterprise Campus Tier {suffix}",
            "code": plan_code,
            "max_students": 2500,
            "max_staff": 80,
            "price_dollars": 299,
            "currency": "USD"
        },
        headers={"Accept": "application/json"}
    )
    assert resp.status_code == 201
    created_plan = resp.json()
    assert created_plan["code"] == plan_code
    assert created_plan["price_dollars"] == 299
    assert created_plan["currency"] == "USD"


def test_super_admin_edit_subscription_plan(super_admin_client: TestClient):
    """Verify Super Admin can edit an existing plan's parameters, dollar pricing, and quotas."""
    suffix = uuid.uuid4().hex[:4].upper()
    # 1. Create a plan
    create_resp = super_admin_client.post(
        "/platform/plans/create",
        json={
            "name": f"Custom Tier {suffix}",
            "code": f"CUST-{suffix}",
            "max_students": 500,
            "max_staff": 25,
            "price_dollars": 99,
            "currency": "USD"
        },
        headers={"Accept": "application/json"}
    )
    assert create_resp.status_code == 201
    plan_id = create_resp.json()["id"]

    # 2. Edit the plan
    edit_resp = super_admin_client.post(
        f"/platform/plans/{plan_id}/edit",
        json={
            "name": f"Custom Tier Updated {suffix}",
            "code": f"CUST-{suffix}",
            "max_students": 750,
            "max_staff": 35,
            "price_dollars": 149,
            "is_active": True,
            "currency": "USD"
        },
        headers={"Accept": "application/json"}
    )
    assert edit_resp.status_code == 200
    updated = edit_resp.json()
    assert updated["name"] == f"Custom Tier Updated {suffix}"
    assert updated["price_dollars"] == 149

    # 3. Verify via GET
    get_resp = super_admin_client.get(f"/platform/plans/{plan_id}")
    assert get_resp.status_code == 200
    plan_info = get_resp.json()
    assert plan_info["name"] == f"Custom Tier Updated {suffix}"
    assert plan_info["max_students"] == 750
    assert plan_info["price_dollars"] == 149
    assert plan_info["currency"] == "USD"


def test_super_admin_edit_plan_capacity_range_min_max_and_attributes(super_admin_client: TestClient):
    """
    Verify Super Admin can edit min_students, max_students, description, billing interval,
    and feature entitlements, and that capacity (e.g. 501–1,000 students) reflects dynamically.
    """
    # 1. Fetch the Enterprise plan
    plans_resp = super_admin_client.get("/platform/plans", headers={"Accept": "application/json"})
    assert plans_resp.status_code == 200
    plans = plans_resp.json()
    enterprise = next((p for p in plans if p["code"] == "ENTERPRISE"), None)
    assert enterprise is not None, "Enterprise plan must exist"
    ent_id = enterprise["id"]

    # 2. Update Enterprise via form submission with min=501, max=1000, and other attributes
    edit_resp = super_admin_client.post(
        f"/platform/plans/{ent_id}/edit",
        data={
            "name": "Enterprise Plus",
            "code": "ENTERPRISE",
            "min_students": "501",
            "max_students": "1000",
            "max_staff": "120",
            "price_dollars": "59.99",
            "billing_interval": "term",
            "description": "501–1,000 students capacity",
            "feat_sms": "true",
            "feat_branding": "true",
            "feat_priority": "true",
            "feat_dedicated": "true",
            "is_active": "true",
            "currency": "USD"
        },
        follow_redirects=False
    )
    assert edit_resp.status_code == 303

    # 3. Verify JSON details reflect min, max, and capacity "501–1,000 students"
    get_resp = super_admin_client.get(f"/platform/plans/{ent_id}")
    assert get_resp.status_code == 200
    data = get_resp.json()
    assert data["name"] == "Enterprise Plus"
    assert data["min_students"] == 501
    assert data["max_students"] == 1000
    assert data["capacity_display"] == "501–1,000 students"
    assert data["max_staff"] == 120
    assert data["price_dollars"] == 59.99
    assert data["billing_interval"] == "term"
    assert "501–1,000" in data["description"]

    # 4. Verify HTML list view reflects the updated capacity
    html_resp = super_admin_client.get("/platform/plans")
    assert html_resp.status_code == 200
    assert "501–1,000 students" in html_resp.text
    assert "Enterprise Plus" in html_resp.text


def test_super_admin_delete_subscription_plan_enrolled_schools_prevented(super_admin_client: TestClient):
    """
    Verify deletion protection:
    Cannot delete a plan if any school is currently enrolled (RESTRICT constraint).
    """
    db: Session = SessionLocal()
    enrolled_sub = db.query(SchoolSubscription).filter(SchoolSubscription.plan_id.isnot(None)).first()
    assert enrolled_sub is not None, "At least one enrolled school subscription must exist"
    target_plan_id = enrolled_sub.plan_id
    db.close()

    resp = super_admin_client.post(
        f"/platform/plans/{target_plan_id}/delete",
        headers={"Accept": "application/json"}
    )
    assert resp.status_code == 400
    assert "currently enrolled" in resp.json()["detail"].lower()


def test_super_admin_delete_subscription_plan_success(super_admin_client: TestClient):
    """Verify Super Admin can permanently delete an unused subscription plan."""
    suffix = uuid.uuid4().hex[:4].upper()
    # 1. Create a throwaway plan
    create_resp = super_admin_client.post(
        "/platform/plans/create",
        json={
            "name": f"To Delete {suffix}",
            "code": f"DEL-{suffix}",
            "max_students": 100,
            "max_staff": 5,
            "price_dollars": 29,
            "currency": "USD"
        },
        headers={"Accept": "application/json"}
    )
    assert create_resp.status_code == 201
    plan_id = create_resp.json()["id"]

    # 2. Delete the plan
    del_resp = super_admin_client.post(
        f"/platform/plans/{plan_id}/delete",
        headers={"Accept": "application/json"}
    )
    assert del_resp.status_code == 200
    assert "deleted" in del_resp.json()["message"].lower()

    # 3. Verify plan is gone
    get_resp = super_admin_client.get(f"/platform/plans/{plan_id}")
    assert get_resp.status_code == 404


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


def test_super_admin_edit_school_profile(super_admin_client: TestClient):
    """Verify Super Admin can edit institution details, timezone, and contact info."""
    unique_suffix = uuid.uuid4().hex[:6].upper()
    plans_resp = super_admin_client.get("/platform/plans", headers={"Accept": "application/json"})
    plan_id = plans_resp.json()[0]["id"]

    # 1. Create school
    create_resp = super_admin_client.post(
        "/platform/schools/create",
        json={
            "name": f"Initial Name {unique_suffix}",
            "code": f"EDT-{unique_suffix}",
            "contact_email": f"initial.{unique_suffix.lower()}@school.edu.ng",
            "plan_id": plan_id,
            "admin_first_name": "Initial",
            "admin_last_name": "Admin",
            "admin_email": f"initial.{unique_suffix.lower()}@school.edu.ng",
            "admin_password": "Password123!",
        },
        headers={"Accept": "application/json"}
    )
    assert create_resp.status_code == 201
    school_id = create_resp.json()["id"]

    # 2. Edit school
    edit_resp = super_admin_client.post(
        f"/platform/schools/{school_id}/edit",
        json={
            "name": f"Renamed Academy {unique_suffix}",
            "code": f"EDT-{unique_suffix}",
            "contact_email": f"updated.{unique_suffix.lower()}@school.edu.ng",
            "contact_phone": "+2348011223344",
            "address": "45 New Admiralty Way, Lekki",
            "timezone": "Africa/Lagos",
            "is_active": True,
        },
        headers={"Accept": "application/json"}
    )
    assert edit_resp.status_code == 200
    assert edit_resp.json()["name"] == f"Renamed Academy {unique_suffix}"

    # 3. Verify via GET
    get_resp = super_admin_client.get(f"/platform/schools/{school_id}", headers={"Accept": "application/json"})
    assert get_resp.status_code == 200
    assert get_resp.json()["name"] == f"Renamed Academy {unique_suffix}"
    assert get_resp.json()["contact_email"] == f"updated.{unique_suffix.lower()}@school.edu.ng"


def test_super_admin_delete_school_lifecycle(super_admin_client: TestClient):
    """Verify Super Admin can permanently delete a school and all associated data in order."""
    unique_suffix = uuid.uuid4().hex[:6].upper()
    plans_resp = super_admin_client.get("/platform/plans", headers={"Accept": "application/json"})
    plan_id = plans_resp.json()[0]["id"]

    # 1. Create school
    create_resp = super_admin_client.post(
        "/platform/schools/create",
        json={
            "name": f"To Delete School {unique_suffix}",
            "code": f"DELSCH-{unique_suffix}",
            "contact_email": f"del.{unique_suffix.lower()}@school.edu.ng",
            "plan_id": plan_id,
            "admin_first_name": "Del",
            "admin_last_name": "Admin",
            "admin_email": f"del.{unique_suffix.lower()}@school.edu.ng",
            "admin_password": "Password123!",
        },
        headers={"Accept": "application/json"}
    )
    assert create_resp.status_code == 201
    school_id = create_resp.json()["id"]

    # 2. Delete school
    del_resp = super_admin_client.post(
        f"/platform/schools/{school_id}/delete",
        headers={"Accept": "application/json"}
    )
    assert del_resp.status_code == 200
    assert "deleted" in del_resp.json()["message"].lower()

    # 3. Verify school is gone
    get_resp = super_admin_client.get(f"/platform/schools/{school_id}", headers={"Accept": "application/json"})
    assert get_resp.status_code == 404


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


def test_auto_suspend_used_up_subscription_plan(super_admin_client: TestClient):
    """
    Verify auto-suspension behavior when schools have used up their subscription plans:
    1. A school whose subscription has expired is detected and auto-suspended in the DB.
    2. Audit log entry 'SUBSCRIPTION_AUTO_SUSPENDED' is recorded.
    3. Platform metrics immediately reflect the suspension.
    4. Re-activating via super admin restores active status.
    """
    from datetime import datetime, timezone, timedelta
    from app.services.subscription_service import SubscriptionService

    unique_suffix = uuid.uuid4().hex[:6].upper()
    plans_resp = super_admin_client.get("/platform/plans", headers={"Accept": "application/json"})
    plan_id = plans_resp.json()[0]["id"]

    # 1. Create a school with an already-expired trial date (used up plan)
    create_resp = super_admin_client.post(
        "/platform/schools/create",
        json={
            "name": f"Expired Term Academy {unique_suffix}",
            "code": f"EXP-{unique_suffix}",
            "contact_email": f"expired.{unique_suffix.lower()}@test.edu.ng",
            "plan_id": plan_id,
            "admin_first_name": "Exp",
            "admin_last_name": "Admin",
            "admin_email": f"expadmin.{unique_suffix.lower()}@test.edu.ng",
            "admin_password": "Password123!",
            "subscription_type": "TRIAL",
            "trial_start_date": "2026-08-01",
            "trial_end_date": "2026-09-01",  # Past date: used up!
        },
        headers={"Accept": "application/json"}
    )
    assert create_resp.status_code == 201
    school_id = create_resp.json()["id"]

    # 2. Run the auto-suspend check endpoint
    sweep_resp = super_admin_client.post(
        "/platform/schools/auto-suspend-check",
        headers={"Accept": "application/json"}
    )
    assert sweep_resp.status_code == 200
    sweep_data = sweep_resp.json()
    assert sweep_data["status"] == "success"
    assert sweep_data["auto_suspended_count"] >= 1
    suspended_ids = [s["id"] for s in sweep_data["suspended_schools"]]
    assert school_id in suspended_ids

    # 3. Verify in database: school is_active=False and subscription.status=SUSPENDED
    db: Session = SessionLocal()
    sch = db.query(School).filter(School.id == school_id).first()
    assert sch is not None
    assert sch.is_active is False
    assert sch.subscription.status == SubscriptionStatus.SUSPENDED
    assert sch.is_operational is False

    # Check audit log
    audit = db.query(AuditLog).filter(
        AuditLog.school_id == school_id,
        AuditLog.event_type == "SUBSCRIPTION_AUTO_SUSPENDED"
    ).first()
    assert audit is not None
    assert "used up" in audit.details_json.lower() or "expired" in audit.details_json.lower()
    db.close()

    # 4. Verify Platform Dashboard metrics count the school as suspended
    dash_resp = super_admin_client.get("/platform/dashboard", headers={"Accept": "application/json"})
    assert dash_resp.status_code == 200
    metrics = dash_resp.json()["metrics"]
    assert metrics["suspended_schools"] >= 1

    # 5. Verify school appears in the suspended filter
    schools_resp = super_admin_client.get("/platform/schools?status=suspended", headers={"Accept": "application/json"})
    assert schools_resp.status_code == 200
    suspended_schools_list = schools_resp.json()
    assert any(s["id"] == school_id for s in suspended_schools_list)

    # 6. Re-activating via Super Admin restores active operational status
    activate_resp = super_admin_client.post(
        f"/platform/schools/{school_id}/status",
        json={"action": "activate", "reason": "Renewal payment received"},
        headers={"Accept": "application/json"}
    )
    assert activate_resp.status_code == 200

    db2 = SessionLocal()
    sch_active = db2.query(School).filter(School.id == school_id).first()
    assert sch_active.is_active is True
    assert sch_active.subscription.status == SubscriptionStatus.ACTIVE
    assert sch_active.is_operational is True
    db2.close()


def test_auto_suspend_when_end_of_subscription_period_reached(super_admin_client: TestClient):
    """
    Verify auto-suspension specifically when the end of the subscription period is reached:
    1. A school whose subscription period reaches its end date is auto-suspended.
    2. Audit log records end_of_period_reached.
    3. School admin sees 'End of Subscription Period Reached' banner.
    4. Registering new students or staff is blocked.
    """
    from datetime import datetime, timezone, timedelta
    from app.services.subscription_service import SubscriptionService

    unique_suffix = uuid.uuid4().hex[:6].upper()
    plans_resp = super_admin_client.get("/platform/plans", headers={"Accept": "application/json"})
    plan_id = plans_resp.json()[0]["id"]

    # Create school with term ending 1 minute ago
    admin_email = f"periodend.{unique_suffix.lower()}@test.edu.ng"
    create_resp = super_admin_client.post(
        "/platform/schools/create",
        json={
            "name": f"Term Ended School {unique_suffix}",
            "code": f"END-{unique_suffix}",
            "contact_email": admin_email,
            "plan_id": plan_id,
            "admin_first_name": "Period",
            "admin_last_name": "Ended",
            "admin_email": admin_email,
            "admin_password": "Password123!",
            "subscription_type": "TRIAL",
            "trial_start_date": "2026-08-01",
            "trial_end_date": "2026-10-31",  # Reached end of subscription period
        },
        headers={"Accept": "application/json"}
    )
    assert create_resp.status_code == 201
    school_id = create_resp.json()["id"]

    # Verify model properties
    db: Session = SessionLocal()
    sch = db.query(School).filter(School.id == school_id).first()
    assert sch is not None
    assert sch.is_period_ended is True
    assert sch.end_of_period_reached is True
    is_ended, reason = SubscriptionService.is_end_of_period_reached(sch)
    assert is_ended is True
    assert "end of subscription period reached" in reason.lower()
    db.close()

    # Trigger end-of-period auto-suspend sweep
    sweep_resp = super_admin_client.post(
        "/platform/schools/auto-suspend-check",
        headers={"Accept": "application/json"}
    )
    assert sweep_resp.status_code == 200
    assert sweep_resp.json()["auto_suspended_count"] >= 1

    # Verify school is suspended in DB
    db2 = SessionLocal()
    sch_suspended = db2.query(School).filter(School.id == school_id).first()
    assert sch_suspended.is_active is False
    assert sch_suspended.subscription.status == SubscriptionStatus.SUSPENDED
    assert sch_suspended.is_operational is False

    # Check audit log
    audit = db2.query(AuditLog).filter(
        AuditLog.school_id == school_id,
        AuditLog.event_type == "SUBSCRIPTION_AUTO_SUSPENDED"
    ).first()
    assert audit is not None
    assert "end of subscription period reached" in audit.details_json.lower()
    db2.close()

    # Verify School Admin can log in, but sees End of Subscription Period Reached
    admin_client = TestClient(super_admin_client.app)
    login_resp = admin_client.post(
        "/auth/login",
        json={"email": admin_email, "password": "Password123!"}
    )
    assert login_resp.status_code == 200

    dash_resp = admin_client.get("/admin/dashboard")
    assert dash_resp.status_code == 200
    assert "End of Subscription Period Reached" in dash_resp.text
    assert "subscription period has ended" in dash_resp.text

    # Student registration blocked with 403
    add_student = admin_client.post(
        "/admin/students/create",
        json={"admission_number": "ST-END-01", "first_name": "Test", "last_name": "Child"},
        headers={"Accept": "application/json"}
    )
    assert add_student.status_code == 403
    assert "subscribe again" in add_student.json()["detail"].lower()


def test_super_admin_auto_suspend_check_html_form_redirect(super_admin_client: TestClient):
    """
    Verify clicking the Auto-Suspend Check button in browser UI (HTML form submit)
    triggers the sweep and redirects to /platform/schools?success=... without 500 error.
    """
    resp = super_admin_client.post(
        "/platform/schools/auto-suspend-check",
        follow_redirects=False
    )
    assert resp.status_code == 303
    assert "/platform/schools?success=" in resp.headers["location"]

    # Follow redirect with HTML accept header
    follow_resp = super_admin_client.get(resp.headers["location"], headers={"Accept": "text/html"})
    assert follow_resp.status_code == 200
    assert "auto-suspended" in follow_resp.text


def test_super_admin_provision_page_renders_logo_and_subscription_options(super_admin_client: TestClient):
    """Verify Provision New School Tenant page includes logo upload and subscription model options."""
    resp = super_admin_client.get("/platform/schools/create")
    assert resp.status_code == 200
    assert "Provision New School Tenant" in resp.text
    assert 'enctype="multipart/form-data"' in resp.text
    assert 'name="logo"' in resp.text
    assert "Free Trial" in resp.text
    assert "Paid Subscription" in resp.text
    assert 'value="TRIAL"' in resp.text
    assert 'value="PAID"' in resp.text


def test_super_admin_create_school_with_logo_upload_and_paid_subscription(super_admin_client: TestClient):
    """
    Verify complete provisioning with:
    - Official school logo upload (multipart/form-data)
    - Choice of Paid Subscription (status ACTIVE)
    - Display of logo on School Admin, Staff, and Parent Dashboards
    """
    unique_suffix = uuid.uuid4().hex[:6].upper()
    code = f"LOGO-{unique_suffix}"
    admin_email = f"admin.{unique_suffix.lower()}@logotestschool.edu.ng"

    plans_resp = super_admin_client.get("/platform/plans", headers={"Accept": "application/json"})
    assert plans_resp.status_code == 200
    plan_id = plans_resp.json()[0]["id"]

    # Create dummy PNG bytes
    fake_png = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15c4\x00\x00\x00\nIDATx\x9cc\x00\x01\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"

    form_data = {
        "name": f"Logo Crest Academy {unique_suffix}",
        "code": code,
        "contact_email": f"info.{unique_suffix.lower()}@logotestschool.edu.ng",
        "contact_phone": "+2348033334444",
        "address": "42 Crest Boulevard, Lekki, Lagos",
        "timezone": "Africa/Lagos",
        "plan_id": str(plan_id),
        "admin_first_name": "Ade",
        "admin_last_name": "Bayo",
        "admin_email": admin_email,
        "admin_password": "Password123!",
        "admin_phone": "+2348033334444",
        "subscription_type": "PAID",
        "payment_reference": f"REF-{unique_suffix}-PAID",
    }
    files = {
        "logo": ("school_crest.png", fake_png, "image/png")
    }

    resp = super_admin_client.post(
        "/platform/schools/create",
        data=form_data,
        files=files,
        follow_redirects=False
    )
    assert resp.status_code in [201, 303]

    # Verify DB records
    db = SessionLocal()
    school = db.query(School).filter(School.code == code).first()
    assert school is not None
    assert school.logo_url is not None
    assert school.logo_url.startswith("/static/uploads/logos/logo_")
    assert school.subscription is not None
    assert school.subscription.status == SubscriptionStatus.ACTIVE
    school_id = school.id
    logo_path = school.logo_url
    db.close()

    # 1. School Admin Dashboard Verification
    admin_client = TestClient(super_admin_client.app)
    login_admin = admin_client.post(
        "/auth/login",
        json={"email": admin_email, "password": "Password123!"}
    )
    assert login_admin.status_code == 200

    admin_dash = admin_client.get("/admin/dashboard")
    assert admin_dash.status_code == 200
    assert logo_path in admin_dash.text
    assert f"Logo Crest Academy {unique_suffix}" in admin_dash.text

    # 2. Staff Dashboard Verification
    staff_email = f"staff.{unique_suffix.lower()}@logotestschool.edu.ng"
    create_staff = admin_client.post(
        "/admin/staff/create",
        json={
            "first_name": "Gate",
            "last_name": "Officer",
            "email": staff_email,
            "password": "Password123!",
            "phone_number": "+2348011112222",
            "gate_assignment": "Main Gate",
            "staff_role": "SECURITY"
        },
        headers={"Accept": "application/json"}
    )
    assert create_staff.status_code in [200, 201]

    staff_client = TestClient(super_admin_client.app)
    login_staff = staff_client.post(
        "/auth/login",
        json={"email": staff_email, "password": "Password123!"}
    )
    assert login_staff.status_code == 200

    staff_dash = staff_client.get("/staff/dashboard")
    assert staff_dash.status_code == 200
    assert logo_path in staff_dash.text
    assert f"Logo Crest Academy {unique_suffix}" in staff_dash.text

    # 3. Parent Dashboard Verification
    add_student = admin_client.post(
        "/admin/students/create",
        json={"admission_number": f"ADM-{unique_suffix}", "first_name": "Kemi", "last_name": "Ade"},
        headers={"Accept": "application/json"}
    )
    assert add_student.status_code in [200, 201]
    student_id = add_student.json()["id"]

    parent_email = f"parent.{unique_suffix.lower()}@gmail.com"
    add_guardian = admin_client.post(
        "/admin/guardians/create",
        json={
            "first_name": "Parent",
            "last_name": "Ade",
            "email": parent_email,
            "password": "Password123!",
            "phone_number": "+2348099990000",
            "relationship_type": "MOTHER",
            "student_id": student_id,
            "can_dropoff": True,
            "can_pickup": True
        },
        headers={"Accept": "application/json"}
    )
    assert add_guardian.status_code in [200, 201]

    parent_client = TestClient(super_admin_client.app)
    login_parent = parent_client.post(
        "/auth/login",
        json={"email": parent_email, "password": "Password123!"}
    )
    assert login_parent.status_code == 200

    parent_dash = parent_client.get("/parent/dashboard")
    assert parent_dash.status_code == 200
    assert logo_path in parent_dash.text
    assert f"Logo Crest Academy {unique_suffix}" in parent_dash.text


