"""Automated tests for Role-Based Access Control (RBAC) and strict multi-tenant isolation."""

import pytest
from fastapi.testclient import TestClient
from app.main import app


@pytest.fixture
def clean_client():
    """Create a fresh isolated TestClient without retained cookies."""
    with TestClient(app) as client:
        yield client


def test_unauthenticated_access_blocked(clean_client: TestClient):
    """Verify unauthenticated requests to protected dashboards return 401 Unauthorized."""
    assert clean_client.get("/parent/dashboard").status_code == 401
    assert clean_client.get("/staff/dashboard").status_code == 401
    assert clean_client.get("/admin/dashboard").status_code == 401
    assert clean_client.get("/platform/dashboard").status_code == 401


def test_rbac_parent_cannot_access_staff_or_admin_dashboards(clean_client: TestClient):
    """Verify that a Parent role is strictly forbidden from staff or admin portals."""
    # Login as Parent
    login_resp = clean_client.post(
        "/auth/login",
        json={"email": "funke.adeyemi@example.ng", "password": "Password123!"}
    )
    assert login_resp.status_code == 200

    # Authorized: Parent Dashboard
    parent_resp = clean_client.get("/parent/dashboard")
    assert parent_resp.status_code == 200

    # Forbidden: Staff Dashboard
    staff_resp = clean_client.get("/staff/dashboard")
    assert staff_resp.status_code == 403

    # Forbidden: School Admin Dashboard
    admin_resp = clean_client.get("/admin/dashboard")
    assert admin_resp.status_code == 403

    # Forbidden: Platform Dashboard
    platform_resp = clean_client.get("/platform/dashboard")
    assert platform_resp.status_code == 403


def test_rbac_staff_cannot_access_school_admin_or_platform_dashboards(clean_client: TestClient):
    """Verify that a Staff member cannot access Admin or Platform controls."""
    # Login as Staff
    login_resp = clean_client.post(
        "/auth/login",
        json={"email": "teacher.ade@greenwood.edu.ng", "password": "Password123!"}
    )
    assert login_resp.status_code == 200

    # Authorized: Staff Dashboard
    assert clean_client.get("/staff/dashboard").status_code == 200

    # Forbidden: Parent Dashboard
    assert clean_client.get("/parent/dashboard").status_code == 403

    # Forbidden: Admin Dashboard
    assert clean_client.get("/admin/dashboard").status_code == 403

    # Forbidden: Platform Dashboard
    assert clean_client.get("/platform/dashboard").status_code == 403


def test_cross_school_tenant_isolation_strictly_enforced(clean_client: TestClient):
    """
    CRITICAL SECURITY TEST:
    Verify that an authenticated user from School A (Greenwood Academy, school_id=1)
    is BLOCKED with 403 Forbidden when attempting to access School B (Starlight, school_id=2) student records.
    """
    # 1. Login as Greenwood School Admin (school_id = 1)
    login_resp = clean_client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )
    assert login_resp.status_code == 200

    # Can access own school students (school_id = 1)
    own_resp = clean_client.get("/admin/schools/1/students")
    assert own_resp.status_code == 200
    own_students = own_resp.json()
    assert len(own_students) >= 1
    assert all(s["school_id"] == 1 for s in own_students)

    # CANNOT access other school students (school_id = 2) -> MUST return 403 Forbidden!
    foreign_resp = clean_client.get("/admin/schools/2/students")
    assert foreign_resp.status_code == 403
    assert "Cross-school tenant access denied" in foreign_resp.json()["detail"]


def test_starlight_admin_cannot_access_greenwood_data(clean_client: TestClient):
    """Verify reverse cross-school isolation: Starlight Admin (school_id=2) cannot access Greenwood (school_id=1)."""
    # Login as Starlight Admin
    login_resp = clean_client.post(
        "/auth/login",
        json={"email": "admin@starlight.edu.ng", "password": "Password123!"}
    )
    assert login_resp.status_code == 200

    # Can access Starlight students (school_id = 2)
    starlight_resp = clean_client.get("/admin/schools/2/students")
    assert starlight_resp.status_code == 200

    # Forbidden from accessing Greenwood students (school_id = 1)
    greenwood_resp = clean_client.get("/admin/schools/1/students")
    assert greenwood_resp.status_code == 403
    assert "Cross-school tenant access denied" in greenwood_resp.json()["detail"]


def test_super_admin_has_platform_overview(clean_client: TestClient):
    """Verify Platform Super Admin can access platform controls."""
    login_resp = clean_client.post(
        "/auth/login",
        json={"email": "superadmin@schoolpickup.local", "password": "Password123!"}
    )
    assert login_resp.status_code == 200

    # Platform dashboard accessible
    assert clean_client.get("/platform/dashboard").status_code == 200

    # List all schools accessible
    schools_resp = clean_client.get("/platform/schools")
    assert schools_resp.status_code == 200
    schools = schools_resp.json()
    assert len(schools) >= 2
    codes = [s["code"] for s in schools]
    assert "GWA-LAGOS" in codes
    assert "SPS-ABUJA" in codes
