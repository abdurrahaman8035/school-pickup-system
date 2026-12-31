"""Automated tests for School Admin Staff Import, Export, and Demo Template features."""

import csv
import io
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.models.student import ClassGroup
from app.models.user import User, UserRole


@pytest.fixture(autouse=True)
def clean_test_imported_staff():
    """Ensure clean state for test-imported staff before and after tests."""
    db: Session = SessionLocal()
    try:
        test_emails = [
            "imported.teacher1@greenwood.sch.ng",
            "imported.teacher2@greenwood.sch.ng",
            "imported.admin@greenwood.sch.ng",
            "demo.musa@sample-school.sch.ng",
            "demo.ngozi@sample-school.sch.ng",
            "demo.babatunde@sample-school.sch.ng",
            "demo.folake@sample-school.sch.ng"
        ]
        users = db.query(User).filter(
            (User.email.in_(test_emails)) | (User.email.like("%@demo.sch.ng"))
        ).all()
        for u in users:
            if u.staff_profile:
                db.delete(u.staff_profile)
            db.delete(u)
        db.commit()
    finally:
        db.close()


def test_download_staff_csv_template(client: TestClient):
    """Admin can download the demo/sample CSV template for staff import."""
    # Login as Greenwood Admin
    client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )

    resp = client.get("/admin/staff/import/template")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/csv")
    assert 'filename="demo_staff_import.csv"' in resp.headers.get("content-disposition", "")

    # Parse and inspect CSV content
    reader = csv.reader(io.StringIO(resp.text))
    rows = list(reader)
    assert len(rows) >= 4  # Header + at least 3 demo rows
    header = rows[0]
    assert "first_name" in header
    assert "last_name" in header
    assert "email" in header
    assert "role" in header
    assert "assigned_class" in header
    assert "initial_password" in header


def test_export_staff_csv(client: TestClient):
    """Admin can export all authorized staff and gate operators to sanitized CSV."""
    # Login as Greenwood Admin
    client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )

    resp = client.get("/admin/staff/export/csv")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/csv")
    assert "Content-Disposition" in resp.headers

    reader = csv.reader(io.StringIO(resp.text))
    rows = list(reader)
    assert len(rows) >= 2  # Header + existing staff
    header = rows[0]
    assert header == ["Staff ID", "First Name", "Last Name", "Email", "Phone Number", "Role", "Assigned Class", "Status"]

    emails_in_csv = [r[3] for r in rows[1:]]
    assert "admin@greenwood.edu.ng" in emails_in_csv
    assert "security.ibrahim@greenwood.edu.ng" in emails_in_csv


def test_import_staff_csv_success(client: TestClient):
    """Admin can bulk import staff members with roles, classrooms, and passwords via CSV."""
    client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )

    csv_content = (
        "first_name,last_name,email,phone_number,role,assigned_class,initial_password\n"
        "Chinedu,Okafor,imported.teacher1@greenwood.sch.ng,+2348011112233,STAFF,Primary 1 Gold,Password123!\n"
        "Amina,Bello,imported.teacher2@greenwood.sch.ng,+2348022223344,STAFF,Primary 3 Silver,SecretPass123!\n"
        "Emeka,Nnamdi,imported.admin@greenwood.sch.ng,+2348033334455,SCHOOL_ADMIN,,AdminPass123!\n"
    )

    files = {"file": ("staff_roster.csv", csv_content.encode("utf-8"), "text/csv")}
    resp = client.post(
        "/admin/staff/import/csv",
        files=files,
        data={"auto_create_classes": "true"},
        headers={"Accept": "application/json"}
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "success"
    assert data["imported_count"] == 3

    # Verify users exist in database
    db = SessionLocal()
    chinedu = db.query(User).filter(User.email == "imported.teacher1@greenwood.sch.ng").first()
    assert chinedu is not None
    assert chinedu.role == UserRole.STAFF
    assert chinedu.staff_profile is not None
    assert chinedu.staff_profile.assigned_class is not None
    assert chinedu.staff_profile.assigned_class.name == "Primary 1 Gold"

    # Verify auto-created class
    amina = db.query(User).filter(User.email == "imported.teacher2@greenwood.sch.ng").first()
    assert amina is not None
    assert amina.staff_profile.assigned_class is not None
    assert amina.staff_profile.assigned_class.name == "Primary 3 Silver"

    # Verify admin role
    emeka = db.query(User).filter(User.email == "imported.admin@greenwood.sch.ng").first()
    assert emeka is not None
    assert emeka.role == UserRole.SCHOOL_ADMIN
    assert emeka.staff_profile.assigned_class_id is None
    db.close()


def test_import_staff_csv_validation_errors(client: TestClient):
    """Admin receives clear validation errors for missing columns, short passwords, or duplicate emails."""
    client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )

    # 1. Missing required column 'email'
    bad_header_csv = "first_name,last_name,phone_number\nJohn,Doe,+2348011223344\n"
    resp = client.post(
        "/admin/staff/import/csv",
        files={"file": ("bad_header.csv", bad_header_csv.encode("utf-8"), "text/csv")},
        headers={"Accept": "application/json"}
    )
    assert resp.status_code == 400
    assert "missing required column 'email'" in resp.json()["detail"]

    # 2. Duplicate email within the file
    dup_csv = (
        "first_name,last_name,email\n"
        "Ali,Baba,imported.dup@greenwood.sch.ng\n"
        "Sani,Abba,imported.dup@greenwood.sch.ng\n"
    )
    resp_dup = client.post(
        "/admin/staff/import/csv",
        files={"file": ("dup.csv", dup_csv.encode("utf-8"), "text/csv")},
        headers={"Accept": "application/json"}
    )
    assert resp_dup.status_code == 400
    assert "Duplicate email" in resp_dup.json()["detail"]

    # 3. Existing system email
    exist_csv = (
        "first_name,last_name,email\n"
        "Security,Officer,security.ibrahim@greenwood.edu.ng\n"
    )
    resp_exist = client.post(
        "/admin/staff/import/csv",
        files={"file": ("exist.csv", exist_csv.encode("utf-8"), "text/csv")},
        headers={"Accept": "application/json"}
    )
    assert resp_exist.status_code == 400
    assert "already registered" in resp_exist.json()["detail"]

    # 4. Password under 8 characters
    short_pwd_csv = (
        "first_name,last_name,email,initial_password\n"
        "Tola,Adebayo,imported.short@greenwood.sch.ng,12345\n"
    )
    resp_pwd = client.post(
        "/admin/staff/import/csv",
        files={"file": ("short.csv", short_pwd_csv.encode("utf-8"), "text/csv")},
        headers={"Accept": "application/json"}
    )
    assert resp_pwd.status_code == 400
    assert "at least 8 characters" in resp_pwd.json()["detail"]


def test_import_demo_staff(client: TestClient):
    """Admin can use one-click demo staff import to instantly populate sample staff."""
    client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )

    # Trigger one-click demo import
    demo_resp = client.post(
        "/admin/staff/import/demo",
        headers={"Accept": "application/json"}
    )
    assert demo_resp.status_code == 200
    data = demo_resp.json()
    assert data["status"] == "success"
    assert data["imported_count"] >= 3

    # Verify demo staff in HTML staff list view
    page_resp = client.get("/admin/staff")
    assert page_resp.status_code == 200
    assert "Bulk Staff Import via CSV" in page_resp.text
    assert "Export CSV" in page_resp.text
    assert "Download Demo CSV" in page_resp.text
    assert "Load Demo Staff Data" in page_resp.text


def test_rbac_only_school_admin_can_import_and_export_staff(client: TestClient):
    """Only SCHOOL_ADMIN role can access staff import and export endpoints."""
    # Login as Staff (Gate operator)
    client.post(
        "/auth/login",
        json={"email": "security.ibrahim@greenwood.edu.ng", "password": "Password123!"}
    )

    export_resp = client.get("/admin/staff/export/csv")
    assert export_resp.status_code in (401, 403)

    template_resp = client.get("/admin/staff/import/template")
    assert template_resp.status_code in (401, 403)

    import_resp = client.post("/admin/staff/import/csv")
    assert import_resp.status_code in (401, 403)

    demo_resp = client.post("/admin/staff/import/demo")
    assert demo_resp.status_code in (401, 403)
