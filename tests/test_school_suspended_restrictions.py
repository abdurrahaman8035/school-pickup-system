"""
Comprehensive test suite verifying that when a school is suspended or inactive,
all restricted operations and registration buttons are strictly disabled:
- Add Student (Single + CSV)
- Add Staff (Single + CSV + Demo)
- Add Class & Add Section
- Add Parent / Guardian (Registration, Linking, Approval)
- Drop-Off Operations (Scanner, Arrivals Confirm)
- Pick-Up Operations (Scanner, Pickups Confirm, QR Generation)
- UI buttons have 'disabled' attribute across all portal pages
"""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.models.school import School
from app.models.subscription import SchoolSubscription, SubscriptionStatus
from app.models.student import Student
from app.models.user import User, ParentProfile
from app.models.guardian_request import GuardianRequest


@pytest.fixture
def suspended_greenwood():
    """Temporarily suspend Greenwood Academy (school_id=1) for test duration."""
    db: Session = SessionLocal()
    sub = db.query(SchoolSubscription).filter(SchoolSubscription.school_id == 1).first()
    school = db.query(School).filter(School.id == 1).first()
    orig_status = sub.status if sub else SubscriptionStatus.ACTIVE
    orig_active = school.is_active if school else True

    # Set subscription to SUSPENDED
    if sub:
        sub.status = SubscriptionStatus.SUSPENDED
    if school:
        school.is_active = True
    db.commit()
    db.close()

    yield

    # Restore
    db = SessionLocal()
    sub = db.query(SchoolSubscription).filter(SchoolSubscription.school_id == 1).first()
    school = db.query(School).filter(School.id == 1).first()
    if sub:
        sub.status = orig_status
    if school:
        school.is_active = orig_active
    db.commit()
    db.close()


def test_student_registration_blocked_when_school_suspended(client: TestClient, suspended_greenwood):
    """Verify pupil registration and CSV import are rejected when school is suspended."""
    login_resp = client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )
    assert login_resp.status_code == 200

    # 1. GET /admin/students/create redirects to /admin/students with error
    get_resp = client.get("/admin/students/create", follow_redirects=False)
    assert get_resp.status_code == 303
    assert "/admin/students?error=" in get_resp.headers["location"]

    # 2. POST /admin/students/create (JSON) returns 403 Forbidden
    post_json = client.post(
        "/admin/students/create",
        json={
            "admission_number": "GWA/TEST/999",
            "first_name": "Test",
            "last_name": "Student",
            "gender": "MALE"
        },
        headers={"Accept": "application/json"}
    )
    assert post_json.status_code == 403
    assert "expired" in post_json.json()["detail"].lower() or "suspended" in post_json.json()["detail"].lower()

    # 3. POST /admin/students/import/csv returns 403
    csv_resp = client.post(
        "/admin/students/import/csv",
        files={"file": ("test.csv", b"First Name,Last Name,Admission Number\nJohn,Doe,GWA/TEST/001", "text/csv")},
        headers={"Accept": "application/json"}
    )
    assert csv_resp.status_code == 403


def test_staff_registration_blocked_when_school_suspended(client: TestClient, suspended_greenwood):
    """Verify staff account creation and bulk import are rejected when school is suspended."""
    client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )

    # 1. POST /admin/staff/create returns 403
    staff_resp = client.post(
        "/admin/staff/create",
        json={
            "first_name": "Test",
            "last_name": "Teacher",
            "email": "test.teacher.suspended@example.ng",
            "password": "Password123!",
            "role": "STAFF"
        },
        headers={"Accept": "application/json"}
    )
    assert staff_resp.status_code == 403

    # 2. POST /admin/staff/import/demo returns 403
    demo_resp = client.post(
        "/admin/staff/import/demo",
        headers={"Accept": "application/json"}
    )
    assert demo_resp.status_code == 403


def test_class_and_section_creation_blocked_when_school_suspended(client: TestClient, suspended_greenwood):
    """Verify class and section creation endpoints return 403 Forbidden when school is suspended."""
    client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )

    # 1. POST /admin/classes/create returns 403
    cls_resp = client.post(
        "/admin/classes/create",
        json={"name": "Suspended Test Class", "grade_level": "Grade 1"},
        headers={"Accept": "application/json"}
    )
    assert cls_resp.status_code == 403

    # 2. POST /admin/sections/create returns 403
    sec_resp = client.post(
        "/admin/sections/create",
        json={"name": "Suspended Test Section"},
        headers={"Accept": "application/json"}
    )
    assert sec_resp.status_code == 403


def test_guardian_operations_blocked_when_school_suspended(client: TestClient, suspended_greenwood):
    """Verify guardian registration, linking, and approval return 403 when school is suspended."""
    client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )

    db: Session = SessionLocal()
    try:
        chioma = db.query(Student).filter(Student.admission_number == "GWA/2026/001").first()
        babatunde_p = db.query(ParentProfile).join(User).filter(User.email == "babatunde.bakare@example.ng").first()
        assert chioma and babatunde_p
        chioma_id = chioma.id
        babatunde_id = babatunde_p.id

        # Create a pending guardian request in Greenwood
        pending_req = GuardianRequest(
            school_id=1,
            student_id=chioma_id,
            parent_user_id=babatunde_p.user_id,
            first_name="Pending",
            last_name="Collector",
            email="pending.collector@example.ng",
            display_password="Password123!",
            relationship_type="UNCLE",
            can_pickup=True,
            can_dropoff=True,
            status="PENDING"
        )
        db.add(pending_req)
        db.commit()
        db.refresh(pending_req)
        req_id = pending_req.id
    finally:
        db.close()

    try:
        # 1. POST /admin/guardians/create returns 403
        g_resp = client.post(
            "/admin/guardians/create",
            json={
                "first_name": "Suspended",
                "last_name": "Guardian",
                "email": "suspended.guardian@example.ng",
                "password": "Password123!",
                "relationship_type": "AUNT",
                "student_ids": [chioma_id]
            },
            headers={"Accept": "application/json"}
        )
        assert g_resp.status_code == 403

        # 2. POST /admin/students/{id}/guardians returns 403
        link_resp = client.post(
            f"/admin/students/{chioma_id}/guardians",
            json={
                "parent_id": babatunde_id,
                "relationship_type": "FATHER",
                "can_pickup": True,
                "can_dropoff": True
            },
            headers={"Accept": "application/json"}
        )
        assert link_resp.status_code == 403

        # 3. POST /admin/guardians/{parent_id}/link-child returns 403
        link_child_resp = client.post(
            f"/admin/guardians/{babatunde_id}/link-child",
            json={"student_ids": [chioma_id], "relationship_type": "FATHER"},
            headers={"Accept": "application/json"}
        )
        assert link_child_resp.status_code == 403

        # 4. POST /admin/guardians/requests/{id}/approve returns 403
        appr_resp = client.post(
            f"/admin/guardians/requests/{req_id}/approve",
            headers={"Accept": "application/json"}
        )
        assert appr_resp.status_code == 403
    finally:
        # Clean up temporary request
        db = SessionLocal()
        r = db.query(GuardianRequest).filter(GuardianRequest.id == req_id).first()
        if r:
            db.delete(r)
            db.commit()
        db.close()


def test_dropoff_and_pickup_gate_operations_blocked_when_suspended(client: TestClient, suspended_greenwood):
    """Verify drop-off and pickup gate operations are blocked when school is suspended."""
    # Login as Greenwood Staff (Gate Operator)
    login_resp = client.post(
        "/auth/login",
        json={"email": "security.ibrahim@greenwood.edu.ng", "password": "Password123!"}
    )
    assert login_resp.status_code == 200

    # 1. GET /staff/scanner/dropoff redirects or returns 403
    get_drop = client.get("/staff/scanner/dropoff", follow_redirects=False)
    assert get_drop.status_code in (303, 403)

    # 2. GET /staff/scanner/pickup redirects or returns 403
    get_pick = client.get("/staff/scanner/pickup", follow_redirects=False)
    assert get_pick.status_code in (303, 403)

    # 3. POST /staff/arrivals/confirm returns 403
    arr_resp = client.post(
        "/staff/arrivals/confirm",
        json={"student_id": 1, "temperature": 36.5},
        headers={"Accept": "application/json"}
    )
    assert arr_resp.status_code == 403

    # 4. POST /staff/pickups/confirm returns 403
    pick_resp = client.post(
        "/staff/pickups/confirm",
        json={"student_id": 1, "parent_profile_id": 1},
        headers={"Accept": "application/json"}
    )
    assert pick_resp.status_code == 403


def test_parent_pass_and_guardian_request_blocked_when_suspended(client: TestClient, suspended_greenwood):
    """Verify parent cannot generate drop-off/pickup pass or submit guardian request when school is suspended."""
    db: Session = SessionLocal()
    try:
        chioma = db.query(Student).filter(Student.admission_number == "GWA/2026/001").first()
        chioma_id = chioma.id
    finally:
        db.close()

    # Login as Funke Adeyemi (Parent of Chioma in Greenwood)
    client.post(
        "/auth/login",
        json={"email": "funke.adeyemi@example.ng", "password": "Password123!"}
    )

    # 1. GET /parent/qr/generate returns redirect to dashboard or 403
    qr_get = client.get(
        f"/parent/qr/generate?student_id={chioma_id}&purpose=PICKUP",
        follow_redirects=False
    )
    assert qr_get.status_code in (303, 403)

    # 2. POST /parent/qr/generate returns 403
    qr_post = client.post(
        "/parent/qr/generate",
        json={"student_id": chioma_id, "purpose": "PICKUP"},
        headers={"Accept": "application/json"}
    )
    assert qr_post.status_code == 403

    # 3. POST /parent/guardians/request returns 403
    req_post = client.post(
        "/parent/guardians/request",
        json={
            "student_ids": [chioma_id],
            "first_name": "New",
            "last_name": "Caregiver",
            "email": "new.caregiver.suspended@example.ng",
            "relationship_type": "NANNY"
        },
        headers={"Accept": "application/json"}
    )
    assert req_post.status_code == 403


def test_ui_action_buttons_disabled_when_school_suspended(client: TestClient, suspended_greenwood):
    """Verify that all registration and operational action buttons have 'disabled' attribute in rendered HTML."""
    # 1. Admin Portal
    client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )

    # Students list page
    students_html = client.get("/admin/students").text
    assert "disabled" in students_html
    assert "Register Student" in students_html

    # Staff list page
    staff_html = client.get("/admin/staff").text
    assert "disabled" in staff_html
    assert "Add Staff Account" in staff_html

    # Guardians list page
    guardians_html = client.get("/admin/guardians").text
    assert "disabled" in guardians_html
    assert "Register Guardian" in guardians_html

    # Classes list page
    classes_html = client.get("/admin/classes").text
    assert "disabled" in classes_html
    assert "Add Section" in classes_html
    assert "Add Class" in classes_html

    # Student detail page
    detail_html = client.get("/admin/students/1").text
    assert "disabled" in detail_html
    assert "Link New Guardian" in detail_html or "Authorize" in detail_html

    # 2. Parent Portal
    client.post(
        "/auth/login",
        json={"email": "funke.adeyemi@example.ng", "password": "Password123!"}
    )

    # Parent guardians page
    parent_g_html = client.get("/parent/guardians").text
    assert "disabled" in parent_g_html
    assert "Add Existing Guardian" in parent_g_html
    assert "Request New Guardian" in parent_g_html

    # Parent dashboard
    dash_html = client.get("/parent/dashboard").text
    assert "Drop-off and pickup passes are currently unavailable" in dash_html


def test_school_account_inactive_message_only_on_school_admin_dashboard(client: TestClient, suspended_greenwood):
    """
    Verify that the 'School Account Inactive / Suspended' alert message appears
    ONLY on the School Admin Dashboard, and is strictly omitted from all other pages
    (students roster, staff directory, classes, guardians, staff dashboard, and parent portal).
    """
    # 1. School Admin Dashboard - MUST contain "School Account Inactive / Suspended"
    client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )
    admin_dash_html = client.get("/admin/dashboard").text
    assert "School Account Inactive / Suspended" in admin_dash_html

    # 2. Other Admin Pages - MUST NOT contain "School Account Inactive / Suspended"
    for path in ["/admin/students", "/admin/staff", "/admin/guardians", "/admin/classes", "/admin/students/1"]:
        page_html = client.get(path).text
        assert "School Account Inactive / Suspended" not in page_html, f"Found message unexpectedly on {path}"

    # 3. Staff Portal - MUST NOT contain "School Account Inactive / Suspended"
    client.post(
        "/auth/login",
        json={"email": "security.ibrahim@greenwood.edu.ng", "password": "Password123!"}
    )
    staff_dash_html = client.get("/staff/dashboard").text
    assert "School Account Inactive / Suspended" not in staff_dash_html

    # 4. Parent Portal - MUST NOT contain "School Account Inactive / Suspended"
    client.post(
        "/auth/login",
        json={"email": "funke.adeyemi@example.ng", "password": "Password123!"}
    )
    for ppath in ["/parent/dashboard", "/parent/guardians", "/parent/children/1"]:
        parent_html = client.get(ppath).text
        assert "School Account Inactive / Suspended" not in parent_html, f"Found message unexpectedly on {ppath}"

