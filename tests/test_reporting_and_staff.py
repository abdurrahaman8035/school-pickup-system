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
    """Verify School Admin can view the main dashboard in HTML and JSON with guardian count."""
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

