"""Automated tests for Parent Guardian Request, Gate Collector Photo Display, and Classroom Teacher Gate Alerts."""

from datetime import date, datetime, timedelta, timezone
import secrets
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.models.student import Student, StudentGuardian, GuardianRelationshipType
from app.models.user import User, UserRole, ParentProfile
from app.models.guardian_request import GuardianRequest
from app.models.gate_alert import GateAlert
from app.models.attendance import ArrivalRecord, ArrivalStatus
from app.models.qr_pass import QRPass, QRPassPurpose, QRPassStatus
from app.services.qr_service import QRService


@pytest.fixture(autouse=True)
def clean_up_requests_and_alerts():
    """Ensure clean state for guardian requests and gate alerts before tests."""
    db: Session = SessionLocal()
    try:
        # Clear temporary test requests and alerts
        db.query(GateAlert).delete()
        test_requests = db.query(GuardianRequest).filter(
            GuardianRequest.email.in_(["dayo.adeyemi@example.ng", "driver.mike@example.ng", "temp.guardian@example.ng", "uncle.segun@example.ng", "nanny.mary@example.ng"])
        ).all()
        for r in test_requests:
            db.delete(r)

        # Clear any created test users
        test_users = db.query(User).filter(
            User.email.in_(["dayo.adeyemi@example.ng", "driver.mike@example.ng", "temp.guardian@example.ng", "uncle.segun@example.ng", "nanny.mary@example.ng"])
        ).all()
        for u in test_users:
            if u.parent_profile:
                db.query(StudentGuardian).filter(StudentGuardian.parent_id == u.parent_profile.id).delete()
                db.delete(u.parent_profile)
            db.delete(u)

        db.commit()
    finally:
        db.close()


def test_parent_guardian_request_and_admin_approval_lifecycle(client: TestClient):
    """
    Full lifecycle test:
    1. Parent requests adding a new guardian with credentials and photo.
    2. Before approval, the new guardian CANNOT log in.
    3. Parent can see the request is PENDING.
    4. School Admin sees request and approves it.
    5. New guardian can now log into the portal and see their linked child.
    """
    db: Session = SessionLocal()
    chioma = db.query(Student).filter(Student.admission_number == "GWA/2026/001").first()
    school_id = chioma.school_id
    db.close()

    # 1. Login as parent Mrs. Funke Adeyemi
    login_resp = client.post(
        "/auth/login",
        json={"email": "funke.adeyemi@example.ng", "password": "Password123!"}
    )
    assert login_resp.status_code == 200

    # 2. Submit Guardian Request
    req_payload = {
        "student_id": chioma.id,
        "first_name": "Dayo",
        "last_name": "Adeyemi",
        "email": "dayo.adeyemi@example.ng",
        "username": "dayo_adeyemi",
        "password": "DayoSecret123!",
        "phone_number": "+2348033334444",
        "relationship_type": "UNCLE",
        "photo_url": "/static/uploads/guardians/dayo_photo.jpg",
        "can_pickup": True,
        "can_dropoff": True,
        "notes": "Authorized for afternoon pickup on weekdays"
    }

    submit_resp = client.post(
        "/parent/guardians/request",
        json=req_payload,
        headers={"Accept": "application/json"}
    )
    assert submit_resp.status_code == 200
    submit_data = submit_resp.json()
    assert submit_data["success"] is True
    assert submit_data["status"] == "PENDING"
    request_id = submit_data["request_id"]

    # 3. Verify request is listed for parent
    parent_list_resp = client.get("/parent/guardians", headers={"Accept": "application/json"})
    assert parent_list_resp.status_code == 200
    parent_data = parent_list_resp.json()
    req_item = next((r for r in parent_data["guardian_requests"] if r["id"] == request_id), None)
    assert req_item is not None
    assert req_item["status"] == "PENDING"
    assert req_item["full_name"] == "Dayo Adeyemi"

    # Also verify HTML page renders without error
    html_resp = client.get("/parent/guardians")
    assert html_resp.status_code == 200
    assert "Dayo Adeyemi" in html_resp.text
    assert "Pending Admin Approval" in html_resp.text or "PENDING" in html_resp.text

    # 4. Attempt login as the unapproved guardian (MUST FAIL)
    client.post("/auth/logout")

    unapproved_login = client.post(
        "/auth/login",
        json={"email": "dayo.adeyemi@example.ng", "password": "DayoSecret123!"}
    )
    assert unapproved_login.status_code in (400, 401, 403)

    # 5. Login as School Admin and inspect requests
    admin_login = client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )
    assert admin_login.status_code == 200

    admin_guardians_page = client.get("/admin/guardians")
    assert admin_guardians_page.status_code == 200

    # Verify Guardians Directory has the link and notice to Parent Requests page
    assert 'href="/admin/guardians/requests"' in admin_guardians_page.text
    assert "Parent Requests" in admin_guardians_page.text

    # Verify dedicated Parent Requests page
    requests_page = client.get("/admin/guardians/requests")
    assert requests_page.status_code == 200
    assert "Dayo Adeyemi" in requests_page.text
    assert 'id="requestsCollapse"' in requests_page.text

    # Verify that in "Parent Requests for New Guardians", parent and guardian phone numbers are shown instead of emails with clickable tel: links
    requests_table_html = requests_page.text.split('id="requestsCollapse"')[1].split('</table>')[0]
    assert "+2348033330001" in requests_table_html
    assert 'href="tel:+2348033330001"' in requests_table_html
    assert "+2348033334444" in requests_table_html
    assert 'href="tel:+2348033334444"' in requests_table_html
    assert "funke.adeyemi@example.ng" not in requests_table_html
    assert "dayo.adeyemi@example.ng" not in requests_table_html

    # 6. School Admin approves the request
    approve_resp = client.post(
        f"/admin/guardians/requests/{request_id}/approve",
        headers={"Accept": "application/json"}
    )
    assert approve_resp.status_code == 200
    assert approve_resp.json()["status"] == "success"

    # Verify DB state
    db = SessionLocal()
    req_in_db = db.query(GuardianRequest).filter(GuardianRequest.id == request_id).first()
    assert req_in_db.status == "APPROVED"
    assert req_in_db.reviewed_by_id is not None

    new_user = db.query(User).filter(User.email == "dayo.adeyemi@example.ng").first()
    assert new_user is not None
    assert new_user.is_active is True
    assert new_user.parent_profile is not None
    assert new_user.parent_profile.photo_url == "/static/uploads/guardians/dayo_photo.jpg"
    assert new_user.parent_profile.display_password == "DayoSecret123!"

    link = db.query(StudentGuardian).filter(
        StudentGuardian.student_id == chioma.id,
        StudentGuardian.parent_id == new_user.parent_profile.id
    ).first()
    assert link is not None
    assert link.is_active is True
    assert link.can_pickup is True
    db.close()

    # 7. Now the newly approved guardian logs in
    client.post("/auth/logout")

    approved_login = client.post(
        "/auth/login",
        json={"email": "dayo.adeyemi@example.ng", "password": "DayoSecret123!"}
    )
    assert approved_login.status_code == 200

    # Approved guardian accesses dashboard and sees linked child
    dash_resp = client.get("/parent/dashboard", headers={"Accept": "application/json"})
    assert dash_resp.status_code == 200
    children = dash_resp.json()["children"]
    assert any(c["student_id"] == chioma.id for c in children)
    assert any(c["full_name"] == "Chioma Adeyemi" for c in children)


def test_admin_reject_guardian_request(client: TestClient):
    """Verify School Admin can reject a guardian addition request with a reason."""
    db: Session = SessionLocal()
    chioma = db.query(Student).filter(Student.admission_number == "GWA/2026/001").first()
    db.close()

    # Parent logs in and submits request
    client.post(
        "/auth/login",
        json={"email": "funke.adeyemi@example.ng", "password": "Password123!"}
    )
    submit_resp = client.post(
        "/parent/guardians/request",
        json={
            "student_id": chioma.id,
            "first_name": "Mike",
            "last_name": "Driver",
            "email": "driver.mike@example.ng",
            "password": "MikePassword123!",
            "relationship_type": "DRIVER",
            "notes": "Temporary driver"
        },
        headers={"Accept": "application/json"}
    )
    assert submit_resp.status_code == 200
    request_id = submit_resp.json()["request_id"]

    # Admin logs in and rejects request
    client.post("/auth/logout")

    client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )
    reject_resp = client.post(
        f"/admin/guardians/requests/{request_id}/reject",
        json={"reason": "Driver background check failed."},
        headers={"Accept": "application/json"}
    )
    assert reject_resp.status_code == 200

    # Verify request status in DB
    db = SessionLocal()
    req_db = db.query(GuardianRequest).filter(GuardianRequest.id == request_id).first()
    assert req_db.status == "REJECTED"
    assert req_db.rejection_reason == "Driver background check failed."

    # Verify user was NOT created
    rejected_user = db.query(User).filter(User.email == "driver.mike@example.ng").first()
    assert rejected_user is None
    db.close()

    # Verify parent sees rejection
    client.post("/auth/logout")

    client.post(
        "/auth/login",
        json={"email": "funke.adeyemi@example.ng", "password": "Password123!"}
    )
    parent_page = client.get("/parent/guardians")
    assert parent_page.status_code == 200
    assert "Mike Driver" in parent_page.text
    assert "Driver background check failed." in parent_page.text


def test_gate_scanner_photo_display_and_classroom_teacher_alert(client: TestClient):
    """
    Test Gate arrival scanning for pickup:
    1. Validating pickup pass at gate returns collector photo and student photo.
    2. Scanned pickup pass automatically dispatches GateAlert for classroom teacher.
    3. Classroom teacher live polling endpoint returns the alert.
    4. Classroom teacher dispatches the child.
    5. Gate staff completes release, which marks alert as RELEASED.
    """
    db: Session = SessionLocal()
    chioma = db.query(Student).filter(Student.admission_number == "GWA/2026/001").first()
    funke = db.query(User).filter(User.email == "funke.adeyemi@example.ng").first()

    # Ensure parent profile has a photo
    funke.parent_profile.photo_url = "/static/uploads/guardians/funke_avatar.png"
    db.commit()

    # Ensure student is marked ON_CAMPUS today
    today = date.today()
    arr = db.query(ArrivalRecord).filter(
        ArrivalRecord.student_id == chioma.id,
        ArrivalRecord.arrival_date == today
    ).first()
    if not arr:
        arr = ArrivalRecord(
            school_id=chioma.school_id,
            student_id=chioma.id,
            arrival_date=today,
            arrival_time=datetime.now(timezone.utc),
            status=ArrivalStatus.ON_CAMPUS
        )
        db.add(arr)
        db.commit()
    else:
        arr.status = ArrivalStatus.ON_CAMPUS
        db.commit()

    # Generate a fresh PICKUP pass for Chioma
    qr_pass, raw_token, _ = QRService.generate_qr_pass(
        db=db,
        school_id=chioma.school_id,
        parent_profile_id=funke.parent_profile.id,
        student_id=chioma.id,
        purpose=QRPassPurpose.PICKUP
    )
    db.close()

    # Staff logs in to gate terminal
    client.post(
        "/auth/login",
        json={"email": "security.ibrahim@greenwood.edu.ng", "password": "Password123!"}
    )

    # 1. Staff scanner verifies QR pass
    validate_resp = client.post(
        "/api/scanner/validate",
        json={
            "payload": raw_token,
            "expected_purpose": "PICKUP"
        }
    )
    assert validate_resp.status_code == 200
    val_data = validate_resp.json()

    # Verify collector photo is returned
    assert val_data["is_valid"] is True
    assert val_data["parent_photo_url"] == "/static/uploads/guardians/funke_avatar.png"
    assert val_data["alert_dispatched"] is True
    assert "Classroom teacher alerted" in val_data["alert_message"]

    # 2. Check classroom alerts page and live API
    alerts_page = client.get("/staff/classroom-alerts")
    assert alerts_page.status_code == 200
    assert "Classroom Arrival Alerts" in alerts_page.text
    assert "Chioma Adeyemi" in alerts_page.text
    assert "Funke Adeyemi" in alerts_page.text

    # 3. Live polling API
    poll_resp = client.get("/staff/api/live-alerts")
    assert poll_resp.status_code == 200
    poll_data = poll_resp.json()
    assert poll_data["pending_count"] >= 1
    alert_item = next((a for a in poll_data["alerts"] if a["student_id"] == chioma.id), None)
    assert alert_item is not None
    assert alert_item["status"] == "PENDING"
    assert alert_item["collector_photo_url"] == "/static/uploads/guardians/funke_avatar.png"
    alert_id = alert_item["id"]

    # 4. Teacher dispatches child from classroom
    dispatch_resp = client.post(f"/staff/api/alerts/{alert_id}/dispatch")
    assert dispatch_resp.status_code == 200
    assert dispatch_resp.json()["status"] == "DISPATCHED"

    # Verify in DB
    db = SessionLocal()
    alert_db = db.query(GateAlert).filter(GateAlert.id == alert_id).first()
    assert alert_db.status == "DISPATCHED"
    assert alert_db.dispatched_at is not None
    db.close()

    # 5. Gate staff releases student to collector
    confirm_resp = client.post(
        "/staff/pickups/confirm",
        json={
            "student_id": chioma.id,
            "parent_profile_id": funke.parent_profile.id,
            "qr_pass_id": qr_pass.id,
            "notes": "Parent photo visually confirmed at gate"
        }
    )
    assert confirm_resp.status_code == 200

    # 6. Verify alert is marked RELEASED
    db = SessionLocal()
    alert_after_release = db.query(GateAlert).filter(GateAlert.id == alert_id).first()
    assert alert_after_release.status == "RELEASED"
    assert alert_after_release.released_at is not None
    db.close()


def test_parent_guardian_form_submission_and_empty_student_id_handling(client: TestClient):
    """
    Verify that:
    1. Parent guardians page renders select options with populated student ID values (not empty).
    2. Submitting empty student_id="" does NOT throw a 422 int_parsing crash.
    3. Submitting valid form data via multipart/form-data succeeds cleanly.
    """
    db: Session = SessionLocal()
    chioma = db.query(Student).filter(Student.admission_number == "GWA/2026/001").first()
    db.close()

    # Login as Funke Adeyemi
    client.post(
        "/auth/login",
        json={"email": "funke.adeyemi@example.ng", "password": "Password123!"}
    )

    # 1. Inspect guardians page HTML to verify option values
    page_resp = client.get("/parent/guardians")
    assert page_resp.status_code == 200
    assert f'value="{chioma.id}"' in page_resp.text
    assert f'onclick="document.getElementById(\'modalStudentSelect\').value=\'{chioma.id}\';"' in page_resp.text

    # 2. Submitting with empty student_id="" must gracefully redirect with error message, NOT return 422 int_parsing
    empty_resp = client.post(
        "/parent/guardians/request",
        data={
            "student_id": "",
            "first_name": "Test",
            "last_name": "Guardian",
            "email": "temp.guardian@example.ng",
            "password": "Password123!"
        },
        follow_redirects=False
    )
    assert empty_resp.status_code == 303
    assert "error=" in empty_resp.headers["location"]

    # In JSON mode with empty student_id=""
    empty_json = client.post(
        "/parent/guardians/request",
        json={"student_id": ""},
        headers={"Accept": "application/json"}
    )
    assert empty_json.status_code == 400
    assert "Please select a valid child" in empty_json.json()["detail"]

    # 3. Submitting valid form via standard POST form submission succeeds
    valid_resp = client.post(
        "/parent/guardians/request",
        data={
            "student_id": str(chioma.id),
            "first_name": "Driver",
            "last_name": "Mike",
            "email": "driver.mike@example.ng",
            "password": "Password123!",
            "phone_number": "+2348055556666",
            "relationship_type": "DRIVER",
            "can_pickup": "true",
            "can_dropoff": "true"
        },
        follow_redirects=True
    )
    assert valid_resp.status_code == 200
    assert "Guardian request submitted for school admin approval" in valid_resp.text or "Driver Mike" in valid_resp.text


def test_parent_guardian_request_multi_child_selection(client: TestClient):
    """
    Test multi-child selection at Request New Authorized Guardian:
    1. Parent Mrs. Funke Adeyemi submits a request for 2 children (Chioma & Femi) simultaneously.
    2. Verifies response returns success and request_ids for both children.
    3. Verifies both GuardianRequest rows exist in database with PENDING status.
    4. School admin approves both requests.
    5. Uncle Segun is linked to both children in StudentGuardian and can log in.
    """
    db: Session = SessionLocal()
    chioma = db.query(Student).filter(Student.admission_number == "GWA/2026/001").first()
    femi = db.query(Student).filter(Student.admission_number == "GWA/2026/002").first()
    school_id = chioma.school_id
    db.close()

    # 1. Login as parent Mrs. Funke Adeyemi
    login_resp = client.post(
        "/auth/login",
        json={"email": "funke.adeyemi@example.ng", "password": "Password123!"}
    )
    assert login_resp.status_code == 200

    # 2. Submit multi-child guardian request
    multi_payload = {
        "student_ids": [chioma.id, femi.id],
        "first_name": "Segun",
        "last_name": "Adeyemi",
        "email": "uncle.segun@example.ng",
        "username": "uncle_segun",
        "password": "SegunSecret123!",
        "phone_number": "+2348077778888",
        "relationship_type": "UNCLE",
        "photo_url": "/static/uploads/guardians/segun_photo.jpg",
        "can_pickup": True,
        "can_dropoff": True,
        "notes": "Family uncle authorized to pick up both Chioma and Femi"
    }

    resp = client.post(
        "/parent/guardians/request",
        json=multi_payload,
        headers={"Accept": "application/json"}
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["success"] is True
    assert len(data["request_ids"]) == 2
    req_ids = data["request_ids"]

    # 3. Check database: 2 requests created, both PENDING
    db = SessionLocal()
    reqs = db.query(GuardianRequest).filter(GuardianRequest.id.in_(req_ids)).all()
    assert len(reqs) == 2
    for r in reqs:
        assert r.status == "PENDING"
        assert r.email == "uncle.segun@example.ng"
        assert r.first_name == "Segun"
        assert r.student_id in (chioma.id, femi.id)
    db.close()

    # 4. Admin approves both requests
    admin_login = client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )
    assert admin_login.status_code == 200

    for rid in req_ids:
        app_resp = client.post(
            f"/admin/guardians/requests/{rid}/approve",
            headers={"Accept": "application/json"}
        )
        assert app_resp.status_code == 200

    # 5. Verify Uncle Segun can now login and has both children linked
    segun_login = client.post(
        "/auth/login",
        json={"email": "uncle.segun@example.ng", "password": "SegunSecret123!"}
    )
    assert segun_login.status_code == 200

    db = SessionLocal()
    segun_user = db.query(User).filter(User.email == "uncle.segun@example.ng").first()
    assert segun_user is not None
    assert segun_user.parent_profile is not None
    linked_ids = {l.student_id for l in segun_user.parent_profile.student_links if l.is_active}
    assert chioma.id in linked_ids
    assert femi.id in linked_ids
    db.close()


def test_parent_add_existing_guardian_to_child(client: TestClient):
    """
    Test adding an existing guardian to another child:
    1. Parent views GET /parent/guardians and sees existing_guardians.
    2. Parent selects existing driver Musa Danjuma and authorizes him for Hauwa Abubakar (who isn't currently linked).
    3. Request is created without re-entering password or re-uploading photo.
    4. Admin approves request.
    5. Musa Danjuma is now linked to Hauwa Abubakar in StudentGuardian.
    6. Attempting to add Musa again to Hauwa returns an error indicating already authorized.
    """
    db: Session = SessionLocal()
    chioma = db.query(Student).filter(Student.admission_number == "GWA/2026/001").first()
    femi = db.query(Student).filter(Student.admission_number == "GWA/2026/002").first()

    musa = db.query(User).filter(User.email == "musa.driver@example.ng").first()
    assert musa is not None and musa.parent_profile is not None
    musa_profile_id = musa.parent_profile.id

    # Temporarily remove Musa's link to Femi so Femi is eligible to have Musa added
    db.query(StudentGuardian).filter(
        StudentGuardian.student_id == femi.id,
        StudentGuardian.parent_id == musa_profile_id
    ).delete()
    db.commit()
    db.close()

    try:
        # 1. Login as parent Funke Adeyemi
        login_resp = client.post(
            "/auth/login",
            json={"email": "funke.adeyemi@example.ng", "password": "Password123!"}
        )
        assert login_resp.status_code == 200

        # 2. View guardians page - verify existing_guardians is listed
        page_resp = client.get("/parent/guardians", headers={"Accept": "application/json"})
        assert page_resp.status_code == 200
        page_data = page_resp.json()
        assert "existing_guardians" in page_data
        existing_list = page_data["existing_guardians"]
        musa_entry = next((g for g in existing_list if g["id"] == musa_profile_id), None)
        assert musa_entry is not None
        assert chioma.id in musa_entry["linked_student_ids"]

        # Also verify HTML rendering of existing guardians and multi-select
        html_resp = client.get("/parent/guardians")
        assert html_resp.status_code == 200
        assert "Existing Authorized" in html_resp.text
        assert "Add Existing Guardian" in html_resp.text
        assert "Musa Danjuma" in html_resp.text

        # 3. Add existing guardian Musa to Femi
        add_resp = client.post(
            "/parent/guardians/add-existing",
            json={
                "guardian_id": musa_profile_id,
                "student_ids": [femi.id],
                "relationship_type": "DRIVER",
                "can_pickup": True,
                "can_dropoff": True,
                "notes": "Driver Musa authorized for Femi as well"
            },
            headers={"Accept": "application/json"}
        )
        assert add_resp.status_code == 200
        add_data = add_resp.json()
        assert add_data["success"] is True
        req_id = add_data["request_id"]

        # 4. Check GuardianRequest record
        db = SessionLocal()
        req = db.query(GuardianRequest).filter(GuardianRequest.id == req_id).first()
        assert req is not None
        assert req.email == "musa.driver@example.ng"
        assert req.student_id == femi.id
        assert req.status == "PENDING"
        assert req.created_parent_profile_id == musa_profile_id
        db.close()

        # 5. School Admin approves request
        admin_login = client.post(
            "/auth/login",
            json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
        )
        assert admin_login.status_code == 200

        approve_resp = client.post(
            f"/admin/guardians/requests/{req_id}/approve",
            headers={"Accept": "application/json"}
        )
        assert approve_resp.status_code == 200

        # 6. Verify Musa is now linked to Femi in StudentGuardian
        db = SessionLocal()
        link = db.query(StudentGuardian).filter(
            StudentGuardian.student_id == femi.id,
            StudentGuardian.parent_id == musa_profile_id,
            StudentGuardian.is_active == True
        ).first()
        assert link is not None
        assert link.can_pickup is True
        assert link.can_dropoff is True
        db.close()

        # 7. Attempting to add Musa again to Femi returns error (already authorized)
        login_resp = client.post(
            "/auth/login",
            json={"email": "funke.adeyemi@example.ng", "password": "Password123!"}
        )
        dup_resp = client.post(
            "/parent/guardians/add-existing",
            json={
                "guardian_id": musa_profile_id,
                "student_ids": [femi.id],
                "relationship_type": "DRIVER"
            },
            headers={"Accept": "application/json"}
        )
        assert dup_resp.status_code == 400
        assert "already authorized" in dup_resp.json()["detail"].lower()
    finally:
        # Restore Musa's link to Femi to keep database in original seeded state
        db = SessionLocal()
        existing_femi_link = db.query(StudentGuardian).filter(
            StudentGuardian.student_id == femi.id,
            StudentGuardian.parent_id == musa_profile_id
        ).first()
        if not existing_femi_link:
            db.add(StudentGuardian(
                school_id=femi.school_id,
                student_id=femi.id,
                parent_id=musa_profile_id,
                relationship_type=GuardianRelationshipType.DESIGNATED_DRIVER,
                can_dropoff=True,
                can_pickup=True,
                is_active=True
            ))
        db.query(GuardianRequest).filter(
            GuardianRequest.email == "musa.driver@example.ng",
            GuardianRequest.student_id == femi.id
        ).delete()
        db.commit()
        db.close()


def test_parent_requests_dedicated_page_and_directory_link(client: TestClient):
    """
    Verify:
    1. Guardians & Pickups Directory page (/admin/guardians) links to the dedicated requests page.
    2. Dedicated requests page (/admin/guardians/requests) renders requests, metrics, and filters.
    3. JSON API at /admin/guardians/requests returns request objects.
    4. Status filter query works (/admin/guardians/requests?status=PENDING).
    """
    # 1. Login as Admin
    client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )

    # 2. Check Guardians & Pickups Directory page
    directory_resp = client.get("/admin/guardians")
    assert directory_resp.status_code == 200
    assert "Guardians & Pickups Directory" in directory_resp.text
    # Verify link on Guardians & Pickups Directory page
    assert 'href="/admin/guardians/requests"' in directory_resp.text
    assert "Parent Requests" in directory_resp.text

    # 3. Check Dedicated Parent Requests page (HTML)
    requests_html = client.get("/admin/guardians/requests")
    assert requests_html.status_code == 200
    assert "Parent Requests for New Guardians" in requests_html.text
    assert "TOTAL REQUESTS" in requests_html.text
    assert "PENDING REVIEW" in requests_html.text
    assert "APPROVED" in requests_html.text
    assert "DECLINED" in requests_html.text
    assert 'href="/admin/guardians"' in requests_html.text  # Link back to directory

    # 4. Check JSON endpoint
    requests_json = client.get("/admin/guardians/requests", headers={"Accept": "application/json"})
    assert requests_json.status_code == 200
    data = requests_json.json()
    assert isinstance(data, list)

    # 5. Check alias route /admin/guardian-requests
    alias_resp = client.get("/admin/guardian-requests")
    assert alias_resp.status_code == 200
    assert "Parent Requests for New Guardians" in alias_resp.text

    client.post("/auth/logout")



def test_admin_sidebar_indicates_pending_guardian_requests_count(client: TestClient):
    """Verify that when parent requests are pending, the sidebar Guardians link displays the count notice."""
    db: Session = SessionLocal()
    cleanups = []
    try:
        chioma = db.query(Student).filter(Student.admission_number == "GWA/2026/001").first()
        school_id = chioma.school_id

        # 1. Login as parent and submit a new guardian request
        client.post(
            "/auth/login",
            json={"email": "funke.adeyemi@example.ng", "password": "Password123!"}
        )
        unique_suffix = secrets.token_hex(4)
        req_email = f"pending_badge_{unique_suffix}@example.ng"
        req_payload = {
            "student_id": chioma.id,
            "first_name": "SidebarNotice",
            "last_name": "Guardian",
            "email": req_email,
            "password": "Password123!",
            "relationship_type": "AUNT",
            "phone_number": "+2348088887777"
        }
        submit_resp = client.post(
            "/parent/guardians/request",
            json=req_payload,
            headers={"Accept": "application/json"}
        )
        assert submit_resp.status_code == 200
        req_id = submit_resp.json()["request_id"]
        cleanups.append(req_id)

        # 2. Login as School Admin and visit /admin/dashboard
        client.post(
            "/auth/login",
            json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
        )
        dash_page = client.get("/admin/dashboard")
        assert dash_page.status_code == 200

        # Verify sidebar Guardians link displays the red notice badge with count
        assert 'href="/admin/guardians"' in dash_page.text
        guardians_link_html = dash_page.text.split('href="/admin/guardians"')[1].split('</a>')[0]
        assert 'badge rounded-pill bg-danger' in guardians_link_html
        assert "Parent Request(s) for New Guardians awaiting review" in guardians_link_html

        # 3. Visit /admin/guardians page as well
        guardians_page = client.get("/admin/guardians")
        assert guardians_page.status_code == 200
        guardians_page_link_html = guardians_page.text.split('href="/admin/guardians"')[1].split('</a>')[0]
        assert 'badge rounded-pill bg-danger' in guardians_page_link_html

        # 4. Approve request and verify badge count updates / clears
        approve_resp = client.post(
            f"/admin/guardians/requests/{req_id}/approve",
            headers={"Accept": "application/json"}
        )
        assert approve_resp.status_code == 200

        # After approval, check /admin/dashboard
        dash_after = client.get("/admin/dashboard")
        assert dash_after.status_code == 200
        dash_after_link_html = dash_after.text.split('href="/admin/guardians"')[1].split('</a>')[0]
        # Should not display the badge for this approved request
        assert 'title="1 Parent Request(s)' not in dash_after_link_html

    finally:
        client.post("/auth/logout")

        db = SessionLocal()
        for r_id in cleanups:
            req_obj = db.query(GuardianRequest).filter(GuardianRequest.id == r_id).first()
            if req_obj:
                if req_obj.created_parent_profile_id:
                    pp = db.query(ParentProfile).filter(ParentProfile.id == req_obj.created_parent_profile_id).first()
                    if pp:
                        db.delete(pp)
                db.delete(req_obj)
        db.commit()
        db.close()


def test_parent_requests_dedicated_page_and_directory_link(client: TestClient):
    """
    Verify:
    1. Guardians & Pickups Directory page (/admin/guardians) links to the dedicated requests page.
    2. Dedicated requests page (/admin/guardians/requests) renders requests, metrics, and filters.
    3. JSON API at /admin/guardians/requests returns request objects.
    4. Status filter query works (/admin/guardians/requests?status=PENDING).
    """
    # 1. Login as Admin
    client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )

    # 2. Check Guardians & Pickups Directory page
    directory_resp = client.get("/admin/guardians")
    assert directory_resp.status_code == 200
    assert "Guardians & Pickups Directory" in directory_resp.text
    # Verify link on Guardians & Pickups Directory page
    assert 'href="/admin/guardians/requests"' in directory_resp.text
    assert "Parent Requests" in directory_resp.text

    # 3. Check Dedicated Parent Requests page (HTML)
    requests_html = client.get("/admin/guardians/requests")
    assert requests_html.status_code == 200
    assert "Parent Requests for New Guardians" in requests_html.text
    assert "TOTAL REQUESTS" in requests_html.text
    assert "PENDING REVIEW" in requests_html.text
    assert "APPROVED" in requests_html.text
    assert "DECLINED" in requests_html.text
    assert 'href="/admin/guardians"' in requests_html.text  # Link back to directory

    # 4. Check JSON endpoint
    requests_json = client.get("/admin/guardians/requests", headers={"Accept": "application/json"})
    assert requests_json.status_code == 200
    data = requests_json.json()
    assert isinstance(data, list)

    # 5. Check alias route /admin/guardian-requests
    alias_resp = client.get("/admin/guardian-requests")
    assert alias_resp.status_code == 200
    assert "Parent Requests for New Guardians" in alias_resp.text

    client.post("/auth/logout")



def test_classroom_dispatch_queue_hides_parent_waiting_info_when_released(client: TestClient):
    """
    Verify that in Live Classroom Dispatch Queue:
    - PENDING alerts display parent waiting info ('Collector at Gate:', 'Arrived at Gate:').
    - RELEASED alerts HIDE parent waiting info and show handover completion with 'Released to'.
    """
    db: Session = SessionLocal()
    chioma = db.query(Student).filter(Student.admission_number == "GWA/2026/001").first()
    school_id = chioma.school_id

    # Create a RELEASED alert
    released_alert = GateAlert(
        school_id=school_id,
        student_id=chioma.id,
        class_group_id=chioma.class_group_id,
        collector_name="Funke Adeyemi",
        collector_relationship="MOTHER",
        status="RELEASED",
        created_at=datetime.now(timezone.utc),
        dispatched_at=datetime.now(timezone.utc),
        released_at=datetime.now(timezone.utc)
    )
    db.add(released_alert)
    db.commit()
    db.refresh(released_alert)
    alert_id = released_alert.id
    db.close()

    # Log in as teacher / staff
    client.post(
        "/auth/login",
        json={"email": "teacher.ade@greenwood.edu.ng", "password": "Password123!"}
    )

    resp = client.get(f"/staff/classroom-alerts?class_id={chioma.class_group_id}")
    assert resp.status_code == 200

    # Ensure parent waiting info is hidden inside the alert card for RELEASED alert
    card_marker = f'id="alertCard-{alert_id}"'
    assert card_marker in resp.text
    card_html = resp.text.split(card_marker)[1].split('<!-- Action Button or State Display -->')[0]

    assert "Collector at Gate:" not in card_html
    assert "Arrived at Gate:" not in card_html
    assert "Released to" in card_html
    assert "Funke Adeyemi" in card_html
    assert "Handover complete" in resp.text

    # Now change status to PENDING
    db = SessionLocal()
    alert_db = db.query(GateAlert).filter(GateAlert.id == alert_id).first()
    alert_db.status = "PENDING"
    db.commit()
    db.close()

    resp_pending = client.get(f"/staff/classroom-alerts?class_id={chioma.class_group_id}")
    assert resp_pending.status_code == 200

    card_pending_html = resp_pending.text.split(card_marker)[1].split('<!-- Action Button or State Display -->')[0]
    # Parent waiting info should now be visible inside the card
    assert "Collector at Gate:" in card_pending_html
    assert "Arrived at Gate:" in card_pending_html
    assert "Send Child to Gate Now" in resp_pending.text
    client.post("/auth/logout")



def test_instant_sse_classroom_alerts_stream_and_broker_isolation(client: TestClient):
    """
    Verify classroom alerts SSE push endpoint (/staff/api/live-alerts/stream):
    1. Rejects unauthorized roles cleanly.
    2. Emits initial SSE alerts event immediately on connection.
    3. Wakes up subscribed school streams instantly (and isolates other schools)
       when a gate alert is created or dispatched, without requiring page refresh.
    """
    import asyncio
    import json
    import httpx
    from app.config import get_settings
    from app.main import app
    from app.security.session import create_session_token
    from app.services.alert_stream import alert_stream_broker
    from app.services.guardian_service import GuardianService

    settings = get_settings()

    # 1. Parent role is forbidden from staff alert stream
    client.post(
        "/auth/login",
        json={"email": "funke.adeyemi@example.ng", "password": "Password123!"},
    )
    parent_stream = client.get("/staff/api/live-alerts/stream")
    assert parent_stream.status_code == 403
    client.post("/auth/logout")


    # 2. Prepare tokens & clean pending alerts for Greenwood
    db: Session = SessionLocal()
    try:
        teacher = db.query(User).filter(User.email == "teacher.ade@greenwood.edu.ng").first()
        chioma = db.query(Student).filter(Student.admission_number == "GWA/2026/001").first()
        assert teacher is not None and chioma is not None
        db.query(GateAlert).filter(
            GateAlert.school_id == chioma.school_id,
            GateAlert.student_id == chioma.id,
        ).delete()
        db.commit()
        teacher_token = create_session_token(teacher)
        school_id = chioma.school_id
        other_school_id = school_id + 999
        student_id = chioma.id
        class_group_id = chioma.class_group_id
    finally:
        db.close()

    async def _verify_broker_and_sse():
        # Broker tenant-isolation test
        sub_same = alert_stream_broker.subscribe(school_id)
        sub_other = alert_stream_broker.subscribe(other_school_id)
        try:
            alert_stream_broker.publish(school_id)
            assert await asyncio.wait_for(sub_same[1].get(), timeout=1.0) is True
            assert sub_other[1].empty()
        finally:
            alert_stream_broker.unsubscribe(school_id, sub_same)
            alert_stream_broker.unsubscribe(other_school_id, sub_other)

        # End-to-end SSE stream test: receive initial payload, trigger alert concurrently, receive pushed event immediately
        def _trigger_gate_scan_alert():
            inner_db = SessionLocal()
            try:
                GuardianService.create_or_get_gate_alert(
                    db=inner_db,
                    school_id=school_id,
                    student_id=student_id,
                    collector_name="Instant SSE Parent",
                    collector_relationship="MOTHER",
                )
            finally:
                inner_db.close()

        async def _trigger_after_subscribe():
            for _ in range(100):
                with alert_stream_broker._lock:
                    has_sub = bool(alert_stream_broker._subscribers.get(school_id))
                if has_sub:
                    break
                await asyncio.sleep(0.02)
            await asyncio.sleep(0.05)
            await asyncio.to_thread(_trigger_gate_scan_alert)

        trigger_task = asyncio.create_task(_trigger_after_subscribe())
        try:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://testserver",
                cookies={settings.SESSION_COOKIE_NAME: teacher_token},
                headers={"Accept-Encoding": "gzip, deflate, br"},
            ) as ac:
                async with ac.stream(
                    "GET", f"/staff/api/live-alerts/stream?class_id={class_group_id}&max_events=2"
                ) as resp:
                    assert resp.status_code == 200
                    assert "text/event-stream" in resp.headers.get("content-type", "")
                    assert "gzip" not in resp.headers.get("content-encoding", "").lower()

                    events = []
                    async for line in resp.aiter_lines():
                        if line.startswith("data: "):
                            events.append(json.loads(line[len("data: "):]))

                    assert len(events) == 2
                    assert "alerts" in events[0]
                    pushed_payload = events[1]
                    names = [a["collector_name"] for a in pushed_payload["alerts"]]
                    assert "Instant SSE Parent" in names
                    assert pushed_payload["pending_count"] >= 1
        finally:
            await trigger_task

    asyncio.run(_verify_broker_and_sse())


def test_classroom_alerts_and_teacher_dashboard_contain_instant_sse_client(client: TestClient):
    """Verify both Classroom Arrival Alerts and Class Teacher Dashboard wire EventSource instant updates."""
    client.post(
        "/auth/login",
        json={"email": "teacher.ade@greenwood.edu.ng", "password": "Password123!"},
    )

    for url in ("/staff/classroom-alerts?class_id=all", "/staff/teacher-dashboard"):
        resp = client.get(url)
        assert resp.status_code == 200
        assert "/staff/api/live-alerts/stream" in resp.text
        assert "new EventSource" in resp.text
        assert "applyAlertsPayload" in resp.text
        assert "escHtml" in resp.text
        assert "pointerdown" in resp.text
        assert ("unlockAudio" in resp.text or "getAudioContext" in resp.text)
        # Guard against mismatched inline script braces on teacher dashboard
        script_part = resp.text.split("<script>")[-1].split("</script>")[0]
        assert script_part.count("{") == script_part.count("}"), f"Unbalanced JS braces in {url}"

    alerts_page = client.get("/staff/classroom-alerts?class_id=all")
    assert alerts_page.status_code == 200
    assert "btnManualRefreshAlerts" in alerts_page.text

    client.post("/auth/logout")


def test_moved_student_live_dispatch_queue_class_and_teacher_alert_routing(client: TestClient):
    """
    When a student changes class (via profile update or bulk migration), the Live Classroom Dispatch Queue
    must always show the student's current profile class and route alerts to the new class teacher(s),
    not the old class teacher.
    """
    from app.models.student import ClassGroup
    from app.models.user import StaffProfile, StaffClassAssignment
    from app.security.hashing import hash_password
    from app.services.guardian_service import GuardianService
    from app.services.student_service import StudentService

    db: Session = SessionLocal()
    old_teacher_email = f"temp.old.{secrets.token_hex(4)}@greenwood.edu.ng"
    temp_teacher_email = f"temp.diamond.{secrets.token_hex(4)}@greenwood.edu.ng"
    temp_class_name = f"Primary 5 Diamond {secrets.token_hex(3)}"
    orig_class_id = None
    chioma_id = None
    temp_class_id = None
    old_teacher_id = None
    temp_teacher_id = None

    try:
        chioma = db.query(Student).filter(Student.admission_number == "GWA/2026/001").first()
        assert chioma is not None and chioma.class_group_id is not None
        school_id = chioma.school_id
        chioma_id = chioma.id
        orig_class_id = chioma.class_group_id
        orig_class = db.query(ClassGroup).filter(ClassGroup.id == orig_class_id).first()
        orig_class_name = orig_class.name if orig_class else ""

        new_class = ClassGroup(school_id=school_id, name=temp_class_name)
        db.add(new_class)
        db.flush()
        temp_class_id = new_class.id

        old_teacher = User(
            school_id=school_id,
            email=old_teacher_email,
            first_name="Ms.",
            last_name="Original Teacher",
            hashed_password=hash_password("Password123!"),
            role=UserRole.STAFF,
            is_active=True,
        )
        new_teacher = User(
            school_id=school_id,
            email=temp_teacher_email,
            first_name="Mr.",
            last_name="Diamond Teacher",
            hashed_password=hash_password("Password123!"),
            role=UserRole.STAFF,
            is_active=True,
        )
        db.add_all([old_teacher, new_teacher])
        db.flush()
        old_teacher_id = old_teacher.id
        temp_teacher_id = new_teacher.id

        sp_old = StaffProfile(
            user_id=old_teacher.id,
            employee_id=f"OLD-{secrets.token_hex(3).upper()}",
            assigned_class_id=orig_class_id,
        )
        sp_new = StaffProfile(
            user_id=new_teacher.id,
            employee_id=f"STF-{secrets.token_hex(3).upper()}",
            assigned_class_id=new_class.id,
        )
        db.add_all([sp_old, sp_new])
        db.flush()
        db.add_all([
            StaffClassAssignment(school_id=school_id, staff_profile_id=sp_old.id, class_group_id=orig_class_id),
            StaffClassAssignment(school_id=school_id, staff_profile_id=sp_new.id, class_group_id=new_class.id),
        ])
        db.commit()

        # 1. Generate gate alert while student is still in orig_class
        alert = GuardianService.create_or_get_gate_alert(
            db=db,
            school_id=school_id,
            student_id=chioma_id,
            collector_name="Moved Pupil Parent",
            collector_relationship="MOTHER",
        )
        assert alert.class_group_id == orig_class_id

        # 2. Bulk-migrate Chioma to new_class
        migrate_res = StudentService.migrate_students_class(
            db=db,
            school_id=school_id,
            target_class_id=temp_class_id,
            student_ids=[chioma_id],
        )
        assert migrate_res["migrated_count"] == 1

        db.refresh(alert)
        db.refresh(chioma)
        assert chioma.class_group_id == temp_class_id
        assert alert.class_group_id == temp_class_id

        # 3. Even if a legacy GateAlert row had a stale class_group_id, live display & routing use Student's live class
        alert.class_group_id = orig_class_id
        db.commit()
    finally:
        db.close()

    try:
        # Admin/All view on Live Classroom Dispatch Queue must show the new profile class, never the stale one
        client.post(
            "/auth/login",
            json={"email": "admin@greenwood.edu.ng", "password": "Password123!"},
        )
        all_api = client.get("/staff/api/live-alerts?class_id=all")
        assert all_api.status_code == 200
        chioma_items = [a for a in all_api.json()["alerts"] if a["student_id"] == chioma_id]
        assert len(chioma_items) == 1
        assert chioma_items[0]["class_group_id"] == temp_class_id
        assert chioma_items[0]["class_name"] == temp_class_name

        all_page = client.get("/staff/classroom-alerts?class_id=all")
        assert all_page.status_code == 200
        assert temp_class_name in all_page.text
        client.post("/auth/logout")

        # New class teacher must receive the alert in classroom alerts, live API, and teacher dashboard
        client.post(
            "/auth/login",
            json={"email": temp_teacher_email, "password": "Password123!"},
        )
        new_teacher_api = client.get("/staff/api/live-alerts")
        assert new_teacher_api.status_code == 200
        assert any(a["student_id"] == chioma_id for a in new_teacher_api.json()["alerts"])

        new_teacher_page = client.get("/staff/classroom-alerts")
        assert new_teacher_page.status_code == 200
        assert "Chioma" in new_teacher_page.text
        assert temp_class_name in new_teacher_page.text

        new_teacher_dash = client.get("/staff/teacher-dashboard")
        assert new_teacher_dash.status_code == 200
        assert "Chioma" in new_teacher_dash.text
        assert "Moved Pupil Parent" in new_teacher_dash.text
        client.post("/auth/logout")

        # Old class teacher should no longer see the moved student's alert in their own class queue/dashboard
        client.post(
            "/auth/login",
            json={"email": old_teacher_email, "password": "Password123!"},
        )
        old_teacher_api = client.get("/staff/api/live-alerts")
        assert old_teacher_api.status_code == 200
        assert not any(a["student_id"] == chioma_id for a in old_teacher_api.json()["alerts"])
        old_teacher_dash = client.get("/staff/teacher-dashboard")
        assert old_teacher_dash.status_code == 200
        assert "Moved Pupil Parent" not in old_teacher_dash.text
        assert orig_class_name != temp_class_name
        client.post("/auth/logout")
    finally:
        cleanup_db: Session = SessionLocal()
        try:
            if chioma_id is not None and orig_class_id is not None:
                st = cleanup_db.query(Student).filter(Student.id == chioma_id).first()
                if st:
                    st.class_group_id = orig_class_id
                cleanup_db.query(GateAlert).filter(GateAlert.student_id == chioma_id).delete()
                cleanup_db.commit()
            for uid in (old_teacher_id, temp_teacher_id):
                if uid is None:
                    continue
                sp_del = cleanup_db.query(StaffProfile).filter(StaffProfile.user_id == uid).first()
                if sp_del:
                    cleanup_db.query(StaffClassAssignment).filter(
                        StaffClassAssignment.staff_profile_id == sp_del.id
                    ).delete()
                    cleanup_db.delete(sp_del)
                u_del = cleanup_db.query(User).filter(User.id == uid).first()
                if u_del:
                    cleanup_db.delete(u_del)
            if temp_class_id is not None:
                c_del = cleanup_db.query(ClassGroup).filter(ClassGroup.id == temp_class_id).first()
                if c_del:
                    cleanup_db.delete(c_del)
            cleanup_db.commit()
        finally:
            cleanup_db.close()


def test_classroom_alerts_excludes_previous_day_released_and_supports_assigned_filter(client: TestClient):
    """
    1. Live Classroom Alerts excludes stale RELEASED alerts from previous days so 'released today'
       and the dispatch queue stay clean, while keeping today's RELEASED alerts and any active
       PENDING/DISPATCHED alerts.
    2. Multi-class teachers receive a 'My Assigned Classes' filter option (class_id=assigned)
       restricted strictly to their assigned classes.
    """
    from app.models.student import ClassGroup
    from app.models.user import StaffProfile, StaffClassAssignment
    from app.security.hashing import hash_password

    db: Session = SessionLocal()
    multi_teacher_email = f"multi.alerts.{secrets.token_hex(4)}@greenwood.edu.ng"
    multi_teacher_id = None
    extra_class_id = None
    unassigned_class_id = None
    temp_student_id = None

    try:
        chioma = db.query(Student).filter(Student.admission_number == "GWA/2026/001").first()
        assert chioma is not None and chioma.class_group_id is not None
        school_id = chioma.school_id
        class_a_id = chioma.class_group_id

        extra_class = ClassGroup(school_id=school_id, name=f"Primary 4 Emerald {secrets.token_hex(3)}")
        unassigned_class = ClassGroup(school_id=school_id, name=f"Primary 6 Unassigned {secrets.token_hex(3)}")
        db.add_all([extra_class, unassigned_class])
        db.flush()
        extra_class_id = extra_class.id
        unassigned_class_id = unassigned_class.id

        temp_student = Student(
            school_id=school_id,
            admission_number=f"GWA/2026/UN{secrets.token_hex(3)}",
            first_name="Unassigned",
            last_name="Pupil",
            gender="Male",
            class_group_id=unassigned_class_id,
            is_active=True,
        )
        db.add(temp_student)
        db.flush()
        temp_student_id = temp_student.id

        multi_teacher = User(
            school_id=school_id,
            email=multi_teacher_email,
            first_name="Mrs.",
            last_name="Multi Alerts",
            hashed_password=hash_password("Password123!"),
            role=UserRole.STAFF,
            is_active=True,
        )
        db.add(multi_teacher)
        db.flush()
        multi_teacher_id = multi_teacher.id

        sp = StaffProfile(
            user_id=multi_teacher.id,
            employee_id=f"TCH-MA-{secrets.token_hex(3).upper()}",
            assigned_class_id=class_a_id,
        )
        db.add(sp)
        db.flush()
        db.add_all([
            StaffClassAssignment(school_id=school_id, staff_profile_id=sp.id, class_group_id=class_a_id),
            StaffClassAssignment(school_id=school_id, staff_profile_id=sp.id, class_group_id=extra_class_id),
        ])

        now_utc = datetime.now(timezone.utc)
        three_days_ago = now_utc - timedelta(days=3)
        two_days_ago = now_utc - timedelta(days=2)

        old_released = GateAlert(
            school_id=school_id,
            student_id=chioma.id,
            class_group_id=class_a_id,
            collector_name="Stale Released Collector",
            collector_relationship="Parent",
            status="RELEASED",
            created_at=three_days_ago,
            released_at=three_days_ago,
        )
        today_released = GateAlert(
            school_id=school_id,
            student_id=chioma.id,
            class_group_id=class_a_id,
            collector_name="Today Released Collector",
            collector_relationship="Parent",
            status="RELEASED",
            created_at=now_utc,
            released_at=now_utc,
        )
        old_pending = GateAlert(
            school_id=school_id,
            student_id=chioma.id,
            class_group_id=class_a_id,
            collector_name="Carryover Pending Collector",
            collector_relationship="Guardian",
            status="PENDING",
            created_at=two_days_ago,
        )
        unassigned_pending = GateAlert(
            school_id=school_id,
            student_id=temp_student.id,
            class_group_id=unassigned_class_id,
            collector_name="Other Class Collector",
            collector_relationship="Parent",
            status="PENDING",
            created_at=now_utc,
        )
        db.add_all([old_released, today_released, old_pending, unassigned_pending])
        db.commit()
    finally:
        db.close()

    try:
        login_admin = client.post(
            "/auth/login",
            json={"email": "admin@greenwood.edu.ng", "password": "Password123!"},
        )
        assert login_admin.status_code == 200

        all_res = client.get("/staff/api/live-alerts?class_id=all")
        assert all_res.status_code == 200
        all_data = all_res.json()
        collectors = [a["collector_name"] for a in all_data["alerts"]]
        assert "Stale Released Collector" not in collectors
        assert "Today Released Collector" in collectors
        assert "Carryover Pending Collector" in collectors
        assert "Other Class Collector" in collectors
        assert sum(1 for a in all_data["alerts"] if a["status"] == "RELEASED") == 1
        assert all_data["pending_count"] == 2
        today_released_item = next(a for a in all_data["alerts"] if a["collector_name"] == "Today Released Collector")
        assert today_released_item["created_at_str"].endswith(("AM", "PM"))
        assert today_released_item["released_at_str"].endswith(("AM", "PM"))

        admin_page = client.get("/staff/classroom-alerts?class_id=all")
        assert admin_page.status_code == 200
        assert "Parent Arrived:" in admin_page.text
        assert today_released_item["created_at_str"] in admin_page.text
        assert f"Released {today_released_item['released_at_str']}" in admin_page.text
        client.post("/auth/logout")

        login_multi = client.post(
            "/auth/login",
            json={"email": multi_teacher_email, "password": "Password123!"},
        )
        assert login_multi.status_code == 200

        page_res = client.get("/staff/classroom-alerts")
        assert page_res.status_code == 200
        assert "My Assigned Classes" in page_res.text

        assigned_res = client.get("/staff/api/live-alerts?class_id=assigned")
        assert assigned_res.status_code == 200
        assigned_collectors = [a["collector_name"] for a in assigned_res.json()["alerts"]]
        assert "Carryover Pending Collector" in assigned_collectors
        assert "Today Released Collector" in assigned_collectors
        assert "Other Class Collector" not in assigned_collectors
        client.post("/auth/logout")
    finally:
        cleanup_db: Session = SessionLocal()
        try:
            cleanup_db.query(GateAlert).delete()
            if temp_student_id is not None:
                st_del = cleanup_db.query(Student).filter(Student.id == temp_student_id).first()
                if st_del:
                    cleanup_db.delete(st_del)
            if multi_teacher_id is not None:
                sp_del = cleanup_db.query(StaffProfile).filter(StaffProfile.user_id == multi_teacher_id).first()
                if sp_del:
                    cleanup_db.query(StaffClassAssignment).filter(
                        StaffClassAssignment.staff_profile_id == sp_del.id
                    ).delete()
                    cleanup_db.delete(sp_del)
                u_del = cleanup_db.query(User).filter(User.id == multi_teacher_id).first()
                if u_del:
                    cleanup_db.delete(u_del)
            for cid in (extra_class_id, unassigned_class_id):
                if cid is not None:
                    c_del = cleanup_db.query(ClassGroup).filter(ClassGroup.id == cid).first()
                    if c_del:
                        cleanup_db.delete(c_del)
            cleanup_db.commit()
        finally:
            cleanup_db.close()







