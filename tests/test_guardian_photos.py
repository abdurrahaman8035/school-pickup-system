"""Automated tests for guardian photograph requirement during registration and universal display beside names."""

import io
import os
import secrets
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.models.student import Student, ClassGroup, StudentGuardian, GuardianRelationshipType
from app.models.user import User, ParentProfile, UserRole


def test_admin_register_guardian_requires_photo(client: TestClient):
    """Verify Register New Guardian web form rejects submission if photo is missing."""
    # 1. Login as School Admin
    login_resp = client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )
    assert login_resp.status_code == 200

    unique_email = f"guardian_nophoto_{secrets.token_hex(3)}@example.ng"
    form_data = {
        "first_name": "Ngozi",
        "last_name": "Eze",
        "email": unique_email,
        "password": "Password123!",
        "phone_number": "+2348039999001"
    }

    # Submit without photo
    resp = client.post(
        "/admin/guardians/create",
        data=form_data,
        follow_redirects=False
    )
    assert resp.status_code == 303
    assert "error=" in resp.headers["location"]
    assert "Guardian+photograph+is+required" in resp.headers["location"] or "Guardian photograph is required" in resp.headers["location"]


def test_admin_register_guardian_with_photo_upload_success(client: TestClient):
    """Verify school admin can register a guardian with photo upload and file persists."""
    login_resp = client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )
    assert login_resp.status_code == 200

    dummy_png = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15c4\x00\x00\x00\nIDATx\x9cc\x00\x01\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
    unique_suffix = secrets.token_hex(3)
    unique_email = f"guardian_photo_{unique_suffix}@example.ng"

    form_data = {
        "first_name": "Amina",
        "last_name": f"Danjuma_{unique_suffix}",
        "email": unique_email,
        "username": f"amina_{unique_suffix}",
        "password": "Password123!",
        "phone_number": "+2348031112233",
        "address": "15 Victoria Island, Lagos"
    }
    files = {
        "photo": ("amina_portrait.png", io.BytesIO(dummy_png), "image/png")
    }

    create_resp = client.post(
        "/admin/guardians/create",
        data=form_data,
        files=files,
        follow_redirects=False
    )
    assert create_resp.status_code == 303
    assert "message=Guardian+registered+successfully" in create_resp.headers["location"]

    # Verify in DB
    db: Session = SessionLocal()
    uploaded_disk_path = None
    try:
        user = db.query(User).filter(User.email == unique_email).first()
        assert user is not None
        assert user.parent_profile is not None
        assert user.parent_profile.photo_url is not None
        assert user.parent_profile.photo_url.startswith("/static/uploads/guardians/photo_")
        assert user.parent_profile.photo_url.endswith(".png")

        # Verify on filesystem
        rel_path = user.parent_profile.photo_url.lstrip("/")
        app_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        uploaded_disk_path = os.path.join(app_dir, "app", rel_path.replace("static/", "static" + os.sep))
        assert os.path.exists(uploaded_disk_path)

        # Verify photo appears in /admin/guardians list
        guardians_page = client.get("/admin/guardians")
        assert guardians_page.status_code == 200
        assert user.parent_profile.photo_url in guardians_page.text
        assert f"Amina Danjuma_{unique_suffix}" in guardians_page.text
    finally:
        if uploaded_disk_path and os.path.exists(uploaded_disk_path):
            try:
                os.remove(uploaded_disk_path)
            except Exception:
                pass
        db.close()


def test_admin_edit_guardian_photo(client: TestClient):
    """Verify school admin can update a guardian's photo."""
    login_resp = client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )
    assert login_resp.status_code == 200

    from app.services.guardian_service import GuardianService

    db: Session = SessionLocal()
    cleanups = []
    try:
        # Create a dedicated test guardian to avoid mutating existing seeded profiles
        dummy_png = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15c4\x00\x00\x00\nIDATx\x9cc\x00\x01\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
        unique_suffix = secrets.token_hex(4)
        parent, err = GuardianService.create_guardian(
            db=db,
            school_id=1,
            actor_user_id=1,
            first_name="EditTest",
            last_name="Guardian",
            email=f"edit_test_{unique_suffix}@example.ng",
            password="Password123!",
            phone_number="+2348099887766"
        )
        assert parent is not None
        parent_id = parent.id

        files = {
            "photo": ("updated_guardian.png", io.BytesIO(dummy_png), "image/png")
        }
        form_data = {
            "first_name": "EditTest",
            "last_name": "GuardianUpdated",
            "email": f"edit_test_{unique_suffix}@example.ng",
            "username": f"edittest_{unique_suffix}",
            "password": "Password123!",
            "phone_number": "+2348099887766",
            "is_active": "true"
        }

        edit_resp = client.post(
            f"/admin/guardians/{parent_id}/edit",
            data=form_data,
            files=files,
            follow_redirects=False
        )
        assert edit_resp.status_code == 303

        db.refresh(parent)
        assert parent.photo_url is not None
        assert parent.photo_url.startswith("/static/uploads/guardians/photo_")

        rel_path = parent.photo_url.lstrip("/")
        app_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        fpath = os.path.join(app_dir, "app", rel_path.replace("static/", "static" + os.sep))
        cleanups.append(fpath)
        assert os.path.exists(fpath)
    finally:
        for p in cleanups:
            if os.path.exists(p):
                try:
                    os.remove(p)
                except Exception:
                    pass
        db.close()


def test_guardian_picture_display_beside_names_across_views(client: TestClient):
    """Verify guardian picture is displayed beside their name across views."""
    # 1. Login as School Admin
    login_resp = client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )
    assert login_resp.status_code == 200

    db: Session = SessionLocal()
    original_photo_url = None
    parent = None
    try:
        # Give a test parent a dedicated photo_url (and restore in finally)
        parent = db.query(ParentProfile).filter(ParentProfile.user_id != None).first()
        assert parent is not None
        original_photo_url = parent.photo_url
        test_photo_url = "/static/uploads/guardians/test_verified_guardian.png"
        parent.photo_url = test_photo_url
        db.commit()

        # Find a student linked to this parent
        link = db.query(StudentGuardian).filter(StudentGuardian.parent_id == parent.id).first()
        student_id = link.student_id if link else None

        # 2. Check /admin/guardians list
        guardians_page = client.get("/admin/guardians")
        assert guardians_page.status_code == 200
        assert test_photo_url in guardians_page.text
        # Verify required attribute in Register New Guardian modal
        assert 'name="photo"' in guardians_page.text
        assert 'required' in guardians_page.text
        assert 'Guardian Photograph (Required)' in guardians_page.text

        # 3. Check /admin/students/{student_id} (Student Profile Authorized Guardians table)
        if student_id:
            student_detail = client.get(f"/admin/students/{student_id}")
            assert student_detail.status_code == 200
            assert test_photo_url in student_detail.text

        # 4. Check /admin/reports/pickups (Collector Column)
        reports_page = client.get("/admin/reports/pickups")
        assert reports_page.status_code == 200

        # 5. Check staff pages
        # Login as staff
        client.post(
            "/auth/login",
            json={"email": "teacher.ade@greenwood.edu.ng", "password": "Password123!"}
        )
        staff_pickups = client.get("/staff/pickups")
        assert staff_pickups.status_code == 200

        staff_dash = client.get("/staff/dashboard")
        assert staff_dash.status_code == 200

    finally:
        if parent:
            parent.photo_url = original_photo_url
            db.commit()
        db.close()
