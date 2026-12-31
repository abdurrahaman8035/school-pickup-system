"""Automated tests for Staff Picture / Photograph Support in SafePik."""

import io
import os
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.models.user import User, UserRole, StaffProfile
from app.models.student import ClassGroup
from app.security.hashing import hash_password


# Small valid 1x1 PNG bytes for testing
TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15c4\x00\x00\x00\nIDATx\x9cc\x00\x01\x00\x00\x05"
    b"\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)


@pytest.fixture(autouse=True)
def clean_photo_test_users():
    """Clean up photo test staff users before and after each test."""
    db: Session = SessionLocal()
    try:
        test_emails = [
            "photo.staff.upload@greenwood.sch.ng",
            "photo.staff.json@greenwood.sch.ng",
            "photo.staff.edit@greenwood.sch.ng",
            "photo.staff.direct@greenwood.sch.ng",
            "photo.staff.account@greenwood.sch.ng"
        ]
        users = db.query(User).filter(User.email.in_(test_emails)).all()
        for u in users:
            if u.staff_profile:
                db.delete(u.staff_profile)
            db.delete(u)
        db.commit()
    finally:
        db.close()


def test_admin_creates_staff_with_photo_file(client: TestClient):
    """Admin can upload a photograph when creating a new staff account."""
    db: Session = SessionLocal()
    admin_user = db.query(User).filter(User.role == UserRole.SCHOOL_ADMIN).first()
    school_id = admin_user.school_id
    classes = db.query(ClassGroup).filter(ClassGroup.school_id == school_id).all()
    c1 = classes[0]
    db.close()

    # Login as admin
    client.post(
        "/auth/login",
        json={"email": admin_user.email, "password": "Password123!"}
    )

    # Create staff with multipart form including photo file
    resp = client.post(
        "/admin/staff/create",
        data={
            "first_name": "Photo",
            "last_name": "Uploader",
            "email": "photo.staff.upload@greenwood.sch.ng",
            "password": "Password123!",
            "phone_number": "+2348011223344",
            "role": "STAFF",
            "assigned_class_ids": [str(c1.id)]
        },
        files={
            "photo": ("test_avatar.png", io.BytesIO(TINY_PNG), "image/png")
        },
        follow_redirects=True
    )
    assert resp.status_code == 200

    db = SessionLocal()
    staff = db.query(User).filter(User.email == "photo.staff.upload@greenwood.sch.ng").first()
    assert staff is not None
    assert staff.staff_profile is not None
    assert staff.staff_profile.photo_url is not None
    assert staff.staff_profile.photo_url.startswith("/static/uploads/staff/photo_photo_uploader_")
    assert staff.photo_url == staff.staff_profile.photo_url

    # Verify physical file existence
    rel_path = staff.staff_profile.photo_url.lstrip("/")
    abs_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), "app", rel_path)
    assert os.path.isfile(abs_path)
    db.close()


def test_admin_creates_staff_with_photo_url_json(client: TestClient):
    """Admin can provide photo_url in JSON payload when creating staff."""
    db: Session = SessionLocal()
    admin_user = db.query(User).filter(User.role == UserRole.SCHOOL_ADMIN).first()
    school_id = admin_user.school_id
    db.close()

    client.post(
        "/auth/login",
        json={"email": admin_user.email, "password": "Password123!"}
    )

    resp = client.post(
        "/admin/staff/create",
        json={
            "first_name": "JsonPhoto",
            "last_name": "Staff",
            "email": "photo.staff.json@greenwood.sch.ng",
            "password": "Password123!",
            "phone_number": "+2348022334455",
            "role": "STAFF",
            "photo_url": "/static/uploads/staff/sample_avatar.webp"
        },
        headers={"Accept": "application/json"}
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "success"
    assert data["photo_url"] == "/static/uploads/staff/sample_avatar.webp"

    db = SessionLocal()
    staff = db.query(User).filter(User.email == "photo.staff.json@greenwood.sch.ng").first()
    assert staff.staff_profile.photo_url == "/static/uploads/staff/sample_avatar.webp"
    assert staff.photo_url == "/static/uploads/staff/sample_avatar.webp"
    db.close()


def test_admin_updates_and_removes_staff_photo_via_edit(client: TestClient):
    """Admin can update staff photo via file upload and later remove it via edit form."""
    db: Session = SessionLocal()
    admin_user = db.query(User).filter(User.role == UserRole.SCHOOL_ADMIN).first()
    school_id = admin_user.school_id

    staff = User(
        school_id=school_id,
        email="photo.staff.edit@greenwood.sch.ng",
        first_name="EditPhoto",
        last_name="Staff",
        hashed_password=hash_password("Password123!"),
        role=UserRole.STAFF,
        is_active=True
    )
    db.add(staff)
    db.commit()
    db.refresh(staff)
    sp = StaffProfile(user_id=staff.id)
    db.add(sp)
    db.commit()
    staff_id = staff.id
    db.close()

    client.post(
        "/auth/login",
        json={"email": admin_user.email, "password": "Password123!"}
    )

    # 1. Update photo via multipart upload
    upload_resp = client.post(
        f"/admin/staff/{staff_id}/edit",
        data={
            "first_name": "EditPhoto",
            "last_name": "StaffUpdated",
            "has_class_selection": "1"
        },
        files={
            "photo": ("updated_face.png", io.BytesIO(TINY_PNG), "image/png")
        },
        follow_redirects=True
    )
    assert upload_resp.status_code == 200

    db = SessionLocal()
    updated = db.query(User).filter(User.id == staff_id).first()
    assert updated.staff_profile.photo_url is not None
    assert updated.staff_profile.photo_url.startswith("/static/uploads/staff/")
    db.close()

    # 2. Remove photo via edit form checkbox
    remove_resp = client.post(
        f"/admin/staff/{staff_id}/edit",
        data={
            "first_name": "EditPhoto",
            "last_name": "StaffUpdated",
            "remove_photo": "1",
            "has_class_selection": "1"
        },
        follow_redirects=True
    )
    assert remove_resp.status_code == 200

    db = SessionLocal()
    cleared = db.query(User).filter(User.id == staff_id).first()
    assert cleared.staff_profile.photo_url is None
    assert cleared.photo_url is None
    db.close()


def test_admin_direct_photo_endpoint(client: TestClient):
    """Admin can directly upload and remove staff photo using POST /admin/staff/{id}/photo."""
    db: Session = SessionLocal()
    admin_user = db.query(User).filter(User.role == UserRole.SCHOOL_ADMIN).first()
    school_id = admin_user.school_id

    staff = User(
        school_id=school_id,
        email="photo.staff.direct@greenwood.sch.ng",
        first_name="DirectPhoto",
        last_name="Staff",
        hashed_password=hash_password("Password123!"),
        role=UserRole.STAFF,
        is_active=True
    )
    db.add(staff)
    db.commit()
    db.refresh(staff)
    sp = StaffProfile(user_id=staff.id)
    db.add(sp)
    db.commit()
    staff_id = staff.id
    db.close()

    client.post(
        "/auth/login",
        json={"email": admin_user.email, "password": "Password123!"}
    )

    # 1. Upload photo directly via POST /admin/staff/{id}/photo
    upload_resp = client.post(
        f"/admin/staff/{staff_id}/photo",
        files={
            "photo": ("staff_direct.png", io.BytesIO(TINY_PNG), "image/png")
        },
        headers={"Accept": "application/json"}
    )
    assert upload_resp.status_code == 200
    json_data = upload_resp.json()
    assert json_data["status"] == "success"
    assert json_data["photo_url"] is not None
    saved_url = json_data["photo_url"]

    # 2. Remove photo directly via POST /admin/staff/{id}/photo
    del_resp = client.post(
        f"/admin/staff/{staff_id}/photo",
        data={"remove_photo": "true"},
        headers={"Accept": "application/json"}
    )
    assert del_resp.status_code == 200
    assert del_resp.json()["photo_url"] is None

    db = SessionLocal()
    staff_db = db.query(User).filter(User.id == staff_id).first()
    assert staff_db.staff_profile.photo_url is None
    db.close()


def test_photo_validation_rejects_disallowed_extension(client: TestClient):
    """Uploading executable or text files is rejected with 400 error."""
    db: Session = SessionLocal()
    admin_user = db.query(User).filter(User.role == UserRole.SCHOOL_ADMIN).first()
    db.close()

    client.post(
        "/auth/login",
        json={"email": admin_user.email, "password": "Password123!"}
    )

    bad_resp = client.post(
        "/admin/staff/create",
        data={
            "first_name": "Bad",
            "last_name": "Extension",
            "email": "bad.ext@greenwood.sch.ng",
            "password": "Password123!",
            "role": "STAFF"
        },
        files={
            "photo": ("script.sh", io.BytesIO(b"echo hello"), "text/plain")
        },
        headers={"Accept": "application/json"}
    )
    assert bad_resp.status_code == 400
    assert "Unsupported image format" in bad_resp.json()["detail"]


def test_staff_detail_renders_photo_and_initials_fallback(client: TestClient):
    """Staff detail page displays <img> when photo_url is set, and initials when not set."""
    db: Session = SessionLocal()
    admin_user = db.query(User).filter(User.role == UserRole.SCHOOL_ADMIN).first()
    school_id = admin_user.school_id

    # Staff with photo
    staff_with = User(
        school_id=school_id,
        email="photo.staff.direct@greenwood.sch.ng",
        first_name="WithPhoto",
        last_name="Teacher",
        hashed_password=hash_password("Password123!"),
        role=UserRole.STAFF,
        is_active=True
    )
    db.add(staff_with)
    db.commit()
    db.refresh(staff_with)
    sp_with = StaffProfile(
        user_id=staff_with.id,
        photo_url="/static/uploads/staff/test_portrait.jpg"
    )
    db.add(sp_with)

    # Staff without photo
    staff_without = User(
        school_id=school_id,
        email="photo.staff.json@greenwood.sch.ng",
        first_name="NoPhoto",
        last_name="Teacher",
        hashed_password=hash_password("Password123!"),
        role=UserRole.STAFF,
        is_active=True
    )
    db.add(staff_without)
    db.commit()
    db.refresh(staff_without)
    sp_without = StaffProfile(user_id=staff_without.id, photo_url=None)
    db.add(sp_without)
    db.commit()

    with_id = staff_with.id
    without_id = staff_without.id
    db.close()

    client.post(
        "/auth/login",
        json={"email": admin_user.email, "password": "Password123!"}
    )

    # 1. Staff WITH photo
    resp_with = client.get(f"/admin/staff/{with_id}")
    assert resp_with.status_code == 200
    assert '/static/uploads/staff/test_portrait.jpg' in resp_with.text
    assert 'object-fit: cover;' in resp_with.text
    assert 'Change or update staff picture' in resp_with.text

    # 2. Staff WITHOUT photo
    resp_without = client.get(f"/admin/staff/{without_id}")
    assert resp_without.status_code == 200
    assert 'N' in resp_without.text  # Initial of NoPhoto
    assert 'Change or update staff picture' in resp_without.text


def test_staff_member_updates_own_photo_in_account_profile(client: TestClient):
    """Staff member can log in and update their profile picture from /account/profile."""
    db: Session = SessionLocal()
    admin_user = db.query(User).filter(User.role == UserRole.SCHOOL_ADMIN).first()
    school_id = admin_user.school_id

    staff_user = User(
        school_id=school_id,
        email="photo.staff.account@greenwood.sch.ng",
        first_name="SelfPhoto",
        last_name="Staff",
        hashed_password=hash_password("Password123!"),
        role=UserRole.STAFF,
        is_active=True
    )
    db.add(staff_user)
    db.commit()
    db.refresh(staff_user)
    sp = StaffProfile(user_id=staff_user.id)
    db.add(sp)
    db.commit()
    staff_id = staff_user.id
    db.close()

    # Login as this staff member
    login_resp = client.post(
        "/auth/login",
        json={"email": "photo.staff.account@greenwood.sch.ng", "password": "Password123!"}
    )
    assert login_resp.status_code == 200

    # Post to /account/profile with photo
    profile_resp = client.post(
        "/account/profile",
        data={
            "first_name": "SelfPhoto",
            "last_name": "Staff",
            "email": "photo.staff.account@greenwood.sch.ng"
        },
        files={
            "photo": ("my_selfie.png", io.BytesIO(TINY_PNG), "image/png")
        },
        headers={"Accept": "application/json"}
    )
    assert profile_resp.status_code == 200

    db = SessionLocal()
    staff_db = db.query(User).filter(User.id == staff_id).first()
    assert staff_db.staff_profile.photo_url is not None
    assert staff_db.staff_profile.photo_url.startswith("/static/uploads/staff/")
    assert staff_db.photo_url == staff_db.staff_profile.photo_url
    db.close()
