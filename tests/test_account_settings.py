"""Automated tests for unified Account Settings side menu section, profile update, and password change."""

import io
import os
import secrets
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.models.user import User, UserRole, ParentProfile, StaffProfile
from app.security.hashing import hash_password, verify_password


def test_account_side_menu_rendered_for_all_roles(client: TestClient):
    """Verify the Account section in the side menu is present for Super Admin, School Admin, Staff, and Parent."""
    roles_and_logins = [
        ("Platform Super Admin", "superadmin@schoolpickup.local", "Password123!"),
        ("School Admin", "admin@greenwood.edu.ng", "Password123!"),
        ("Staff / Teacher", "teacher.ade@greenwood.edu.ng", "Password123!"),
        ("Parent", "funke.adeyemi@example.ng", "Password123!")
    ]

    for role_name, email, password in roles_and_logins:
        login_resp = client.post("/auth/login", json={"email": email, "password": password})
        assert login_resp.status_code == 200, f"Login failed for {role_name} ({email})"

        # Check an authenticated page renders the Account section in the sidebar
        account_page = client.get("/account")
        assert account_page.status_code == 200, f"/account page failed for {role_name}"
        assert "Account Settings" in account_page.text
        assert 'href="/account"' in account_page.text
        assert "ACCOUNT" in account_page.text

        client.post("/auth/logout")


def test_account_page_requires_auth(client: TestClient):
    """Verify unauthorized access to /account redirects to login."""
    client.post("/auth/logout")
    resp = client.get("/account", follow_redirects=False)
    assert resp.status_code == 303
    assert "/auth/login" in resp.headers["location"]


def test_user_update_profile_information(client: TestClient):
    """Verify any user can update their personal information."""
    db: Session = SessionLocal()
    unique_suffix = secrets.token_hex(4)
    test_email = f"staff_profile_test_{unique_suffix}@greenwood.edu.ng"

    try:
        # Create a dedicated staff user
        user = User(
            school_id=1,
            email=test_email,
            username=f"staff_{unique_suffix}",
            hashed_password=hash_password("StaffPass123!"),
            first_name="OriginalFirst",
            last_name="OriginalLast",
            phone_number="+2348011110000",
            role=UserRole.STAFF,
            is_active=True,
            is_verified=True
        )
        db.add(user)
        db.commit()
        db.refresh(user)

        # Login
        login_resp = client.post("/auth/login", json={"email": test_email, "password": "StaffPass123!"})
        assert login_resp.status_code == 200

        # Update profile details
        form_data = {
            "first_name": "UpdatedFirst",
            "last_name": "UpdatedLast",
            "username": f"staff_upd_{unique_suffix}",
            "email": test_email,
            "phone_number": "+2348099998888"
        }
        update_resp = client.post("/account/profile", data=form_data, follow_redirects=False)
        assert update_resp.status_code == 303
        assert "success" in update_resp.headers["location"]

        # Verify DB
        db.refresh(user)
        assert user.first_name == "UpdatedFirst"
        assert user.last_name == "UpdatedLast"
        assert user.username == f"staff_upd_{unique_suffix}"
        assert user.phone_number == "+2348099998888"

        # Verify HTML display
        account_html = client.get("/account")
        assert account_html.status_code == 200
        assert "UpdatedFirst UpdatedLast" in account_html.text
        assert "+2348099998888" in account_html.text

    finally:
        client.post("/auth/logout")
        u = db.query(User).filter(User.email == test_email).first()
        if u:
            db.delete(u)
            db.commit()
        db.close()


def test_user_change_password_full_validation_and_login(client: TestClient):
    """Verify password change enforces current password, validation, and allows login with new password."""
    db: Session = SessionLocal()
    unique_suffix = secrets.token_hex(4)
    test_email = f"pwd_test_{unique_suffix}@example.ng"
    initial_pwd = "OldSecretPassword123!"
    new_pwd = "NewSecurePassword456!"

    try:
        user = User(
            school_id=1,
            email=test_email,
            username=f"pwduser_{unique_suffix}",
            hashed_password=hash_password(initial_pwd),
            first_name="Secure",
            last_name="User",
            role=UserRole.SCHOOL_ADMIN,
            is_active=True,
            is_verified=True
        )
        db.add(user)
        db.commit()

        # Login with initial password
        login_resp = client.post("/auth/login", json={"email": test_email, "password": initial_pwd})
        assert login_resp.status_code == 200

        # 1. Attempt password change with wrong current password
        bad_cur_resp = client.post(
            "/account/password",
            data={
                "current_password": "WrongPassword999!",
                "new_password": new_pwd,
                "confirm_password": new_pwd
            },
            follow_redirects=False
        )
        assert bad_cur_resp.status_code == 303
        assert "error=" in bad_cur_resp.headers["location"]

        # 2. Attempt password change with short new password (<8 chars)
        short_resp = client.post(
            "/account/password",
            data={
                "current_password": initial_pwd,
                "new_password": "short",
                "confirm_password": "short"
            },
            follow_redirects=False
        )
        assert short_resp.status_code == 303
        assert "error=" in short_resp.headers["location"]

        # 3. Attempt password change with mismatched passwords
        mismatch_resp = client.post(
            "/account/password",
            data={
                "current_password": initial_pwd,
                "new_password": new_pwd,
                "confirm_password": "DifferentPassword789!"
            },
            follow_redirects=False
        )
        assert mismatch_resp.status_code == 303
        assert "error=" in mismatch_resp.headers["location"]

        # 4. Valid password change
        good_resp = client.post(
            "/account/password",
            data={
                "current_password": initial_pwd,
                "new_password": new_pwd,
                "confirm_password": new_pwd
            },
            follow_redirects=False
        )
        assert good_resp.status_code == 303
        assert "success=" in good_resp.headers["location"]

        # 5. Log out
        client.post("/auth/logout")

        # 6. Attempt login with old password (MUST FAIL)
        old_login_resp = client.post("/auth/login", json={"email": test_email, "password": initial_pwd})
        assert old_login_resp.status_code == 401

        # 7. Login with new password (MUST SUCCEED)
        new_login_resp = client.post("/auth/login", json={"email": test_email, "password": new_pwd})
        assert new_login_resp.status_code == 200

    finally:
        client.post("/auth/logout")
        u = db.query(User).filter(User.email == test_email).first()
        if u:
            db.delete(u)
            db.commit()
        db.close()


def test_parent_account_profile_and_photo_upload(client: TestClient):
    """Verify parent/guardian can update residential address, emergency contact, and profile photo."""
    db: Session = SessionLocal()
    unique_suffix = secrets.token_hex(4)
    test_email = f"parent_photo_acc_{unique_suffix}@example.ng"
    pwd = "ParentPass123!"
    cleanups = []

    try:
        user = User(
            school_id=1,
            email=test_email,
            username=f"parent_{unique_suffix}",
            hashed_password=hash_password(pwd),
            first_name="ParentPhoto",
            last_name="Test",
            role=UserRole.PARENT,
            is_active=True,
            is_verified=True
        )
        db.add(user)
        db.flush()

        profile = ParentProfile(
            user_id=user.id,
            address="Initial Address, Lekki",
            emergency_contact_phone="+2348011223344",
            display_password=pwd
        )
        db.add(profile)
        db.commit()

        # Login
        client.post("/auth/login", json={"email": test_email, "password": pwd})

        # Submit update with photo
        dummy_png = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15c4\x00\x00\x00\nIDATx\x9cc\x00\x01\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
        files = {
            "photo": ("parent_avatar.png", io.BytesIO(dummy_png), "image/png")
        }
        form_data = {
            "first_name": "ParentPhoto",
            "last_name": "TestUpdated",
            "username": f"parent_{unique_suffix}",
            "email": test_email,
            "phone_number": "+2348099881122",
            "emergency_contact_phone": "+2348099883344",
            "address": "42 Banana Island Road, Ikoyi, Lagos",
            "identification_number": "NIN-99228811"
        }

        resp = client.post("/account/profile", data=form_data, files=files, follow_redirects=False)
        assert resp.status_code == 303
        assert "success=" in resp.headers["location"]

        db.refresh(profile)
        assert profile.address == "42 Banana Island Road, Ikoyi, Lagos"
        assert profile.emergency_contact_phone == "+2348099883344"
        assert profile.identification_number == "NIN-99228811"
        assert profile.photo_url is not None
        assert profile.photo_url.startswith("/static/uploads/guardians/photo_")

        rel_path = profile.photo_url.lstrip("/")
        app_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        fpath = os.path.join(app_dir, "app", rel_path.replace("static/", "static" + os.sep))
        cleanups.append(fpath)
        assert os.path.exists(fpath)

    finally:
        client.post("/auth/logout")
        for p in cleanups:
            if os.path.exists(p):
                try:
                    os.remove(p)
                except Exception:
                    pass
        u = db.query(User).filter(User.email == test_email).first()
        if u:
            db.delete(u)
            db.commit()
        db.close()
