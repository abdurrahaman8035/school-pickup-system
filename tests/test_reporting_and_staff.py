"""Automated tests for Milestone 11: Reports, CSV exports, staff management, and audit log explorer."""

from datetime import date
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.models.user import User, UserRole


def test_admin_attendance_report_and_csv(client: TestClient):
    """Verify School Admin can view attendance reports and download sanitized CSV."""
    # Login as Greenwood Admin (Folashade Alabi)
    client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )

    # 1. HTML view
    html_resp = client.get("/admin/reports/attendance")
    assert html_resp.status_code == 200
    assert "Gate Attendance Reports" in html_resp.text

    # 2. JSON API
    json_resp = client.get("/admin/reports/attendance", headers={"Accept": "application/json"})
    assert json_resp.status_code == 200
    jdata = json_resp.json()
    assert "total_arrivals" in jdata
    assert "on_campus_count" in jdata

    # 3. CSV export
    csv_resp = client.get("/admin/reports/attendance/export/csv")
    assert csv_resp.status_code == 200
    assert csv_resp.headers["content-type"].startswith("text/csv")
    assert "Arrival Date,Student Name,Admission Number" in csv_resp.text


def test_admin_pickups_report_and_csv(client: TestClient):
    """Verify School Admin can view verified pickup reports and export CSV."""
    client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )

    # 1. HTML view
    html_resp = client.get("/admin/reports/pickups")
    assert html_resp.status_code == 200
    assert "Verified Pickup & Release Audit" in html_resp.text

    # 2. JSON API
    json_resp = client.get("/admin/reports/pickups", headers={"Accept": "application/json"})
    assert json_resp.status_code == 200
    assert "total_pickups" in json_resp.json()

    # 3. CSV export
    csv_resp = client.get("/admin/reports/pickups/export/csv")
    assert csv_resp.status_code == 200
    assert "Student Name,Admission Number,Class,Pickup Time" in csv_resp.text


def test_admin_staff_management_lifecycle(client: TestClient):
    """Verify School Admin can create staff, toggle active status, and self-deactivation is blocked."""
    client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )

    # 1. List staff
    list_resp = client.get("/admin/staff", headers={"Accept": "application/json"})
    assert list_resp.status_code == 200
    initial_count = len(list_resp.json())
    assert initial_count >= 2

    # 2. Create new staff member
    import uuid
    new_email = f"operator.temp.{uuid.uuid4().hex[:8]}@greenwood.edu.ng"
    create_resp = client.post(
        "/admin/staff/create",
        data={
            "first_name": "Samuel",
            "last_name": "Oladipo",
            "email": new_email,
            "password": "Password123!",
            "phone_number": "+2348055554433",
            "role": "STAFF"
        },
        headers={"Accept": "application/json"}
    )
    assert create_resp.status_code == 200
    created_id = create_resp.json()["user_id"]

    # 3. Toggle deactivation
    toggle_resp = client.post(f"/admin/staff/{created_id}/toggle-active", headers={"Accept": "application/json"})
    assert toggle_resp.status_code == 200

    db: Session = SessionLocal()
    try:
        user = db.query(User).filter(User.id == created_id).first()
        assert user.is_active is False
    finally:
        db.close()

    # 4. Toggle reactivation
    reactivate_resp = client.post(f"/admin/staff/{created_id}/toggle-active", headers={"Accept": "application/json"})
    assert reactivate_resp.status_code == 200

    db = SessionLocal()
    try:
        user = db.query(User).filter(User.id == created_id).first()
        assert user.is_active is True
    finally:
        db.close()

    # 5. Prevent self-deactivation
    admin_user = db.query(User).filter(User.email == "admin@greenwood.edu.ng").first()
    self_deact_resp = client.post(f"/admin/staff/{admin_user.id}/toggle-active")
    assert self_deact_resp.status_code == 400
    assert "cannot deactivate their own account" in self_deact_resp.json()["detail"]


def test_admin_audit_logs_explorer_and_csv(client: TestClient):
    """Verify School Admin can browse audit logs, filter by event type, and export CSV."""
    client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )

    # 1. HTML view
    html_resp = client.get("/admin/audit-logs")
    assert html_resp.status_code == 200
    assert "Immutable Security Audit Trail" in html_resp.text

    # 2. JSON API
    json_resp = client.get("/admin/audit-logs", headers={"Accept": "application/json"})
    assert json_resp.status_code == 200
    logs = json_resp.json()
    assert len(logs) > 0
    assert "event_type" in logs[0]

    # 3. Filtered query
    filtered_resp = client.get("/admin/audit-logs?event_type=AUTH_LOGIN_SUCCESS", headers={"Accept": "application/json"})
    assert filtered_resp.status_code == 200
    for l in filtered_resp.json():
        assert l["event_type"] == "AUTH_LOGIN_SUCCESS"

    # 4. CSV export
    csv_resp = client.get("/admin/audit-logs/export/csv")
    assert csv_resp.status_code == 200
    assert "Timestamp (UTC),Event Type,Actor Name,Target Type" in csv_resp.text


def test_cross_school_reporting_isolation(client: TestClient):
    """Verify Starlight Admin (School 2) only sees School 2 records in reports."""
    client.post(
        "/auth/login",
        json={"email": "admin@starlight.edu.ng", "password": "Password123!"}
    )

    # Attendance CSV should only have Starlight students (e.g. Amina Bello)
    csv_resp = client.get("/admin/reports/attendance/export/csv")
    assert csv_resp.status_code == 200
    # Must NOT contain Greenwood students
    assert "Chioma Adeyemi" not in csv_resp.text
    assert "GWA/2026/001" not in csv_resp.text


def test_school_admin_dashboard_metrics_and_html(client: TestClient):
    """Verify School Admin can view the main dashboard in HTML and JSON with guardian count and subscription info."""
    client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )

    # 1. HTML view
    html_resp = client.get("/admin/dashboard")
    assert html_resp.status_code == 200
    assert "School Administrator Portal" in html_resp.text
    assert "Guardians" in html_resp.text
    assert "Enrolled Students" in html_resp.text
    assert "Subscription Plan" in html_resp.text
    assert "Professional" in html_resp.text
    assert "days remaining" in html_resp.text
    assert "Expires:" in html_resp.text

    # 2. JSON API
    json_resp = client.get("/admin/dashboard", headers={"Accept": "application/json"})
    assert json_resp.status_code == 200
    data = json_resp.json()
    assert "total_guardians" in data
    assert "total_students" in data
    assert "total_classes" in data
    assert "total_staff" in data
    assert "on_campus_count" in data
    assert data["total_guardians"] >= 1
    assert "subscription" in data
    assert data["subscription"] is not None
    assert data["subscription"]["plan_type"] == "Professional"
    assert data["subscription"]["days_remaining"] is not None
    assert data["subscription"]["days_remaining"] >= 0
    assert "days remaining" in data["subscription"]["days_remaining_display"]
    assert data["subscription"]["expires_at"] is not None


def test_school_subscription_helper_properties():
    """Verify days remaining and plan display calculations under various subscription conditions."""
    from datetime import datetime, timezone, timedelta
    from app.models.subscription import SchoolSubscription, SubscriptionPlan, SubscriptionStatus

    plan = SubscriptionPlan(
        id=999,
        name="Enterprise Gold",
        code="ENT-GOLD",
        min_students=500,
        max_students=1000,
        max_staff=50,
        price_kobo=5000000,
        billing_interval="term"
    )

    now = datetime.now(timezone.utc)

    # 1. Future subscription (e.g. 45 days)
    sub_future = SchoolSubscription(
        school_id=999,
        plan_id=plan.id,
        status=SubscriptionStatus.ACTIVE,
        expires_at=now + timedelta(days=45, hours=2)
    )
    sub_future.plan = plan
    assert sub_future.plan_type_display == "Enterprise Gold"
    assert sub_future.days_remaining == 45
    assert sub_future.days_remaining_display == "45 days remaining"
    assert sub_future.is_expired is False
    assert sub_future.is_expiring_soon is False
    assert sub_future.banner_border_class == "border-primary"
    assert "bg-success" in sub_future.status_badge_class

    # 2. Expiring in 1 day
    sub_tomorrow = SchoolSubscription(
        school_id=998,
        plan_id=plan.id,
        status=SubscriptionStatus.ACTIVE,
        expires_at=now + timedelta(days=1, hours=1)
    )
    assert sub_tomorrow.days_remaining == 1
    assert sub_tomorrow.days_remaining_display == "1 day remaining"
    assert sub_tomorrow.is_expiring_soon is True
    assert sub_tomorrow.banner_border_class == "border-warning"
    assert "bg-warning" in sub_tomorrow.status_badge_class

    # 3. Expiring today (< 24 hours left)
    sub_today = SchoolSubscription(
        school_id=997,
        plan_id=plan.id,
        status=SubscriptionStatus.ACTIVE,
        expires_at=now + timedelta(hours=5)
    )
    assert sub_today.days_remaining == 0
    assert sub_today.days_remaining_display == "Expires today"
    assert sub_today.is_expiring_soon is True
    assert "bg-warning" in sub_today.status_badge_class

    # 4. Expired subscription
    sub_expired = SchoolSubscription(
        school_id=996,
        plan_id=plan.id,
        status=SubscriptionStatus.ACTIVE,
        expires_at=now - timedelta(days=2)
    )
    assert sub_expired.is_expired is True
    assert sub_expired.days_remaining == 0
    assert sub_expired.days_remaining_display == "Expired"
    assert sub_expired.banner_border_class == "border-danger"
    assert "bg-danger" in sub_expired.status_badge_class
    assert sub_expired.status_display == "EXPIRED"

    # 5. Lifetime / Ongoing (no expires_at)
    sub_unlimited = SchoolSubscription(
        school_id=995,
        plan_id=plan.id,
        status=SubscriptionStatus.ACTIVE,
        expires_at=None
    )
    assert sub_unlimited.days_remaining is None
    assert sub_unlimited.days_remaining_display == "Ongoing / Unlimited"
    assert sub_unlimited.is_expired is False
    assert sub_unlimited.is_expiring_soon is False
    assert sub_unlimited.banner_border_class == "border-primary"


