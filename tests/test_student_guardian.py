"""Automated tests for Student and Guardian authorization management."""

from datetime import datetime, timedelta, timezone
import secrets
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.models.audit import AuditLog
from app.models.student import ClassGroup, Student, StudentGuardian, GuardianRelationshipType
from app.models.qr_pass import QRPass, QRPassPurpose, QRPassStatus
from app.services.student_service import sanitize_csv_field


def test_csv_sanitizer_escapes_formulas():
    """Verify that dangerous CSV formula characters are safely escaped."""
    assert sanitize_csv_field("=SUM(A1:B1)") == "'=SUM(A1:B1)"
    assert sanitize_csv_field("+12345") == "'+12345"
    assert sanitize_csv_field("-DANGEROUS") == "'-DANGEROUS"
    assert sanitize_csv_field("@EVAL(1)") == "'@EVAL(1)"
    assert sanitize_csv_field("Normal Student Name") == "Normal Student Name"
    assert sanitize_csv_field(None) == ""


def test_admin_create_student_success(client: TestClient):
    """Verify school admin can register a student successfully."""
    # Login as Greenwood Admin
    login_resp = client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )
    assert login_resp.status_code == 200

    unique_adm = f"GWA/TEST/{secrets.token_hex(3).upper()}"
    create_resp = client.post(
        "/admin/students/create",
        json={
            "admission_number": unique_adm,
            "first_name": "Zubair",
            "last_name": "Aliyu",
            "gender": "Male"
        }
    )
    assert create_resp.status_code == 200
    student_data = create_resp.json()
    assert student_data["admission_number"] == unique_adm
    assert student_data["first_name"] == "Zubair"
    assert student_data["school_id"] == 1

    # Cleanup created student
    db: Session = SessionLocal()
    try:
        db.query(Student).filter(Student.id == student_data["id"]).delete()
        db.commit()
    finally:
        db.close()


def test_duplicate_admission_number_rejected_in_same_school(client: TestClient):
    """Verify registering a duplicate admission number in the same school returns 400 Bad Request."""
    client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )

    # Chioma Adeyemi already has admission number 'GWA/2026/001'
    resp = client.post(
        "/admin/students/create",
        json={
            "admission_number": "GWA/2026/001",
            "first_name": "Imposter",
            "last_name": "Student"
        }
    )
    assert resp.status_code == 400
    assert "already exists in your school" in resp.json()["detail"]


def test_cross_school_student_access_rejected(client: TestClient):
    """
    Verify that an admin from Greenwood (school_id=1) CANNOT view
    or modify a student from Starlight Preparatory (school_id=2).
    """
    client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )

    db: Session = SessionLocal()
    starlight_student_id = None
    try:
        # Student 4 (Amina Bello) belongs to Starlight (school_id=2)
        starlight_student = db.query(Student).filter(Student.school_id == 2).first()
        assert starlight_student is not None
        starlight_student_id = starlight_student.id
    finally:
        db.close()

    # Attempting to access Starlight student must return 404 Not Found (tenant isolated)
    resp = client.get(
        f"/admin/students/{starlight_student_id}",
        headers={"Accept": "application/json"}
    )
    assert resp.status_code == 404
    assert "Student not found in your school" in resp.json()["detail"]


def test_link_guardian_and_revoke_pickup_invalidates_qr_passes(client: TestClient):
    """
    CRITICAL CHILD SAFETY TEST:
    1. Admin links a guardian to a student with pickup rights.
    2. An active PICKUP QR pass is generated.
    3. Admin revokes pickup rights for that guardian.
    4. Verify the active QR pass is IMMEDIATELY updated to status REVOKED.
    """
    # 1. Login as Greenwood Admin
    client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )

    db: Session = SessionLocal()
    try:
        # Tunde Bakare (student_id=3) in Greenwood (school_id=1)
        student = db.query(Student).filter(
            Student.admission_number == "GWA/2026/003"
        ).first()
        assert student is not None

        # Babatunde Bakare's link
        guardian_link = db.query(StudentGuardian).filter(
            StudentGuardian.student_id == student.id
        ).first()
        assert guardian_link is not None

        # 2. Simulate an active PICKUP pass in the database
        now = datetime.now(timezone.utc)
        test_qr = QRPass(
            school_id=student.school_id,
            student_id=student.id,
            parent_id=guardian_link.parent_id,
            purpose=QRPassPurpose.PICKUP,
            token_hash=f"mock_hash_{secrets.token_hex(16)}",
            status=QRPassStatus.ACTIVE,
            expires_at=now + timedelta(minutes=5)
        )
        db.add(test_qr)
        db.commit()
        db.refresh(test_qr)
        assert test_qr.status == QRPassStatus.ACTIVE

        # 3. Admin revokes pickup authorization via toggle
        revoke_resp = client.post(
            f"/admin/guardians/{guardian_link.id}/toggle-pickup",
            follow_redirects=False
        )
        assert revoke_resp.status_code == 303

        # 4. Refresh database objects
        db.refresh(guardian_link)
        db.refresh(test_qr)

        # Guardian must now be revoked
        assert guardian_link.can_pickup is False

        # Active QR pass MUST be REVOKED!
        assert test_qr.status == QRPassStatus.REVOKED
        assert test_qr.revoked_at is not None
        assert "revoked" in test_qr.revocation_reason.lower()

    finally:
        # Restore can_pickup for seed state
        if guardian_link:
            guardian_link.can_pickup = True
            db.commit()
        db.close()


def test_export_students_csv(client: TestClient):
    """Verify CSV export endpoint returns valid CSV with headers."""
    client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )

    resp = client.get("/admin/students/export/csv")
    assert resp.status_code == 200
    assert "text/csv" in resp.headers["content-type"]
    assert "Admission Number" in resp.text
    assert "Chioma" in resp.text


def test_download_student_csv_template(client: TestClient):
    """Verify downloading the sample demo CSV template."""
    client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )

    resp = client.get("/admin/students/import/template")
    assert resp.status_code == 200
    assert "text/csv" in resp.headers["content-type"]
    assert 'attachment; filename="demo_students_import.csv"' in resp.headers.get("content-disposition", "")
    assert "admission_number,first_name,last_name,gender,class_name" in resp.text
    assert "Zainab" in resp.text


def test_bulk_import_students_csv_success(client: TestClient):
    """Verify school admin can successfully import a bulk student batch via CSV."""
    client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )

    suffix = secrets.token_hex(3).upper()
    adm1 = f"BULK-{suffix}-01"
    adm2 = f"BULK-{suffix}-02"
    class_name = f"Class {suffix}"

    csv_data = (
        f"admission_number,first_name,last_name,gender,class_name\n"
        f"{adm1},Maryam,Usman,Female,{class_name}\n"
        f"{adm2},Ibrahim,Sadiq,Male,{class_name}\n"
    ).encode("utf-8")

    files = {"file": ("bulk_students.csv", csv_data, "text/csv")}
    resp = client.post(
        "/admin/students/import/csv",
        files=files,
        data={"auto_create_classes": "true"},
        headers={"Accept": "application/json"}
    )
    assert resp.status_code == 200, f"Import failed: {resp.text}"
    data = resp.json()
    assert data["status"] == "success"
    assert data["imported_count"] == 2
    assert data["classes_created_count"] >= 1

    # Verify students in DB
    db: Session = SessionLocal()
    st1 = db.query(Student).filter(Student.admission_number == adm1).first()
    st2 = db.query(Student).filter(Student.admission_number == adm2).first()
    assert st1 is not None
    assert st1.school_id == 1
    assert st1.first_name == "Maryam"
    assert st1.gender == "Female"
    assert st1.class_group.name == class_name

    assert st2 is not None
    assert st2.first_name == "Ibrahim"
    db.close()


def test_bulk_import_students_csv_missing_columns_rejected(client: TestClient):
    """Verify rejection when required columns (e.g. last_name) are missing."""
    client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )

    bad_csv = "admission_number,first_name\nBAD-01,Fatima\n".encode("utf-8")
    files = {"file": ("missing_col.csv", bad_csv, "text/csv")}

    resp = client.post(
        "/admin/students/import/csv",
        files=files,
        headers={"Accept": "application/json"}
    )
    assert resp.status_code == 400
    assert "missing required column 'last_name'" in resp.json()["detail"].lower()


def test_bulk_import_students_csv_duplicate_within_file_rejected(client: TestClient):
    """Verify duplicate admission numbers within the same file are detected and rejected."""
    client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )

    suffix = secrets.token_hex(3).upper()
    dup_adm = f"DUP-{suffix}"
    dup_csv = (
        f"admission_number,first_name,last_name,gender\n"
        f"{dup_adm},Ali,Musa,Male\n"
        f"{dup_adm},Zainab,Musa,Female\n"
    ).encode("utf-8")

    files = {"file": ("dup.csv", dup_csv, "text/csv")}
    resp = client.post(
        "/admin/students/import/csv",
        files=files,
        headers={"Accept": "application/json"}
    )
    assert resp.status_code == 400
    assert "duplicate admission number" in resp.json()["detail"].lower()


def test_bulk_import_students_csv_existing_admission_rejected(client: TestClient):
    """Verify admission number already registered in school is rejected."""
    client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )

    # GWA/2026/001 already exists in Greenwood
    exist_csv = (
        "admission_number,first_name,last_name,gender\n"
        "GWA/2026/001,New,Student,Female\n"
    ).encode("utf-8")

    files = {"file": ("exist.csv", exist_csv, "text/csv")}
    resp = client.post(
        "/admin/students/import/csv",
        files=files,
        headers={"Accept": "application/json"}
    )
    assert resp.status_code == 400
    assert "already exists in your school" in resp.json()["detail"].lower()


def test_bulk_import_students_csv_html_form_redirect(client: TestClient):
    """Verify browser form submission redirects back with success message."""
    client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )

    suffix = secrets.token_hex(3).upper()
    adm = f"HTML-{suffix}"
    csv_data = f"admission_number,first_name,last_name,gender\n{adm},Khadija,Ahmed,Female\n".encode("utf-8")

    files = {"file": ("browser.csv", csv_data, "text/csv")}
    resp = client.post(
        "/admin/students/import/csv",
        files=files,
        data={"auto_create_classes": "true"},
        follow_redirects=False
    )
    assert resp.status_code == 303
    assert "/admin/students?message=" in resp.headers["location"]


def test_guardians_page_renders_html_and_json(client: TestClient):
    """Verify School Admin can view the Guardians directory in both HTML and JSON."""
    client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )

    # 1. HTML View
    resp_html = client.get("/admin/guardians")
    assert resp_html.status_code == 200
    assert "Guardians &amp; Pickups Directory" in resp_html.text or "Guardians & Pickups Directory" in resp_html.text
    assert "guardianSearchInput" in resp_html.text
    assert "createGuardianModal" in resp_html.text

    # 2. JSON View
    resp_json = client.get("/admin/guardians", headers={"Accept": "application/json"})
    assert resp_json.status_code == 200
    guardians = resp_json.json()
    assert isinstance(guardians, list)
    assert len(guardians) >= 1
    # Check structure
    first = guardians[0]
    assert "full_name" in first
    assert "email" in first
    assert "linked_children" in first


def test_guardian_crud_and_child_linking_lifecycle(client: TestClient):
    """
    Test full lifecycle of Guardians management:
    Create -> View -> Edit -> Link Child -> Unlink Child -> Delete.
    """
    client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )

    db: Session = SessionLocal()
    # Pick a student from Greenwood
    student = db.query(Student).filter(Student.school_id == 1, Student.is_active == True).first()
    student2 = db.query(Student).filter(Student.school_id == 1, Student.id != student.id).first()
    db.close()

    unique_email = f"guardian_{secrets.token_hex(4)}@example.com"

    # 1. Create Guardian with child linked immediately
    create_resp = client.post(
        "/admin/guardians/create",
        json={
            "first_name": "Amina",
            "last_name": "Bello",
            "email": unique_email,
            "password": "Password123!",
            "phone_number": "+2348011223344",
            "address": "42 Crescent Road, Abuja",
            "emergency_contact_phone": "+2348099887766",
            "identification_number": "NIN-99887766",
            "student_id": student.id,
            "relationship_type": "MOTHER",
            "can_pickup": True,
            "can_dropoff": True
        },
        headers={"Accept": "application/json"}
    )
    assert create_resp.status_code == 200
    created_data = create_resp.json()
    guardian_id = created_data["guardian_id"]
    assert guardian_id is not None

    # 2. View Guardian Detail
    detail_resp = client.get(f"/admin/guardians/{guardian_id}")
    assert detail_resp.status_code == 200
    detail = detail_resp.json()
    assert detail["first_name"] == "Amina"
    assert detail["email"] == unique_email
    assert "username" in detail
    assert detail["display_password"] == "Password123!"
    assert detail["children_count"] == 1
    assert detail["linked_children"][0]["student_id"] == student.id

    # 3. Edit Guardian Details including Username and Password
    new_username = f"amina_user_{secrets.token_hex(3)}"
    new_password = "UpdatedPassword2026!"
    edit_resp = client.post(
        f"/admin/guardians/{guardian_id}/edit",
        json={
            "first_name": "Amina",
            "last_name": "Bello-Sani",
            "email": unique_email,
            "username": new_username,
            "password": new_password,
            "phone_number": "+2348099990000",
            "address": "99 Updated Avenue, Abuja",
            "emergency_contact_phone": "+2348099887766",
            "identification_number": "NIN-99887766",
            "is_active": True
        },
        headers={"Accept": "application/json"}
    )
    assert edit_resp.status_code == 200

    # Verify updated info and display of new credentials
    detail2 = client.get(f"/admin/guardians/{guardian_id}").json()
    assert detail2["last_name"] == "Bello-Sani"
    assert detail2["phone_number"] == "+2348099990000"
    assert detail2["username"] == new_username
    assert detail2["display_password"] == new_password

    # Test that the parent can authenticate using their new username and password
    login_as_parent = client.post(
        "/auth/login",
        json={"email": new_username, "password": new_password}
    )
    assert login_as_parent.status_code == 200
    assert login_as_parent.json()["role"] == "PARENT"

    # Re-login as Admin for remaining steps
    client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )

    # 4. Link a second child
    if student2:
        link_resp = client.post(
            f"/admin/guardians/{guardian_id}/link-child",
            json={
                "student_id": student2.id,
                "relationship_type": "AUTHORIZED_RELATIVE",
                "can_pickup": True,
                "can_dropoff": False,
                "restrictions_note": "Pickup on Fridays only"
            },
            headers={"Accept": "application/json"}
        )
        assert link_resp.status_code == 200
        detail3 = client.get(f"/admin/guardians/{guardian_id}").json()
        assert detail3["children_count"] == 2

        # 5. Unlink the second child
        link_to_remove = next(l for l in detail3["linked_children"] if l["student_id"] == student2.id)
        unlink_resp = client.post(
            f"/admin/guardians/{guardian_id}/unlink-child/{link_to_remove['link_id']}",
            headers={"Accept": "application/json"}
        )
        assert unlink_resp.status_code == 200
        detail4 = client.get(f"/admin/guardians/{guardian_id}").json()
        assert detail4["children_count"] == 1

    # 6. Delete Guardian
    del_resp = client.post(
        f"/admin/guardians/{guardian_id}/delete",
        headers={"Accept": "application/json"}
    )
    assert del_resp.status_code == 200
    assert del_resp.json()["status"] == "success"

    # Verify guardian is no longer found
    check_del = client.get(f"/admin/guardians/{guardian_id}")
    assert check_del.status_code == 404


def test_deleting_or_deactivating_guardian_revokes_active_qr_pass(client: TestClient):
    """Verify that deactivating a guardian automatically revokes active QR passes."""
    client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )

    db: Session = SessionLocal()
    student = db.query(Student).filter(Student.school_id == 1).first()
    db.close()

    unique_email = f"qr_guard_{secrets.token_hex(4)}@example.com"
    create_resp = client.post(
        "/admin/guardians/create",
        json={
            "first_name": "Tunde",
            "last_name": "Bakare",
            "email": unique_email,
            "password": "Password123!",
            "student_id": student.id,
            "relationship_type": "FATHER",
            "can_pickup": True
        },
        headers={"Accept": "application/json"}
    )
    guardian_id = create_resp.json()["guardian_id"]

    # Issue an active QR pass directly in DB for this guardian
    db = SessionLocal()
    qr_pass = QRPass(
        school_id=1,
        student_id=student.id,
        parent_id=guardian_id,
        token_hash=secrets.token_hex(32),
        purpose=QRPassPurpose.PICKUP,
        status=QRPassStatus.ACTIVE,
        expires_at=datetime.now(timezone.utc) + timedelta(hours=4)
    )
    db.add(qr_pass)
    db.commit()
    pass_id = qr_pass.id
    db.close()

    # Deactivating the guardian
    edit_resp = client.post(
        f"/admin/guardians/{guardian_id}/edit",
        json={
            "first_name": "Tunde",
            "last_name": "Bakare",
            "email": unique_email,
            "is_active": False
        },
        headers={"Accept": "application/json"}
    )
    assert edit_resp.status_code == 200

    # Verify QR pass status changed to REVOKED
    db = SessionLocal()
    refreshed_pass = db.query(QRPass).filter(QRPass.id == pass_id).first()
    assert refreshed_pass is not None
    assert refreshed_pass.status == QRPassStatus.REVOKED
    assert "deactivated" in (refreshed_pass.revocation_reason or "").lower()

    # Now delete guardian cleanly
    del_resp = client.post(
        f"/admin/guardians/{guardian_id}/delete",
        headers={"Accept": "application/json"}
    )
    assert del_resp.status_code == 200
    db.close()


def test_link_multiple_students_to_guardian_at_a_time(client: TestClient):
    """
    Verify linking multiple students to a guardian at once:
    - Admin can link multiple students simultaneously via POST /admin/guardians/{parent_id}/link-child
    - All selected students get active StudentGuardian links
    - Re-linking already linked students is handled gracefully
    - Linking multiple students upon guardian creation works as expected
    """
    client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )

    db: Session = SessionLocal()
    students = db.query(Student).filter(Student.school_id == 1, Student.is_active == True).limit(3).all()
    assert len(students) >= 2
    student1, student2 = students[0], students[1]
    student3 = students[2] if len(students) >= 3 else None
    db.close()

    # 1. Create a fresh test guardian without linked students
    unique_email = f"multilink_{secrets.token_hex(4)}@example.com"
    create_resp = client.post(
        "/admin/guardians/create",
        json={
            "first_name": "Ngozi",
            "last_name": "Okonkwo",
            "email": unique_email,
            "password": "Password123!",
            "phone_number": "+2348055667788",
            "relationship_type": "AUNT",
            "photo_url": "/static/uploads/guardians/test_photo.jpg"
        },
        headers={"Accept": "application/json"}
    )
    assert create_resp.status_code == 200
    guardian_id = create_resp.json()["guardian_id"]

    # 2. Link multiple students simultaneously (student1 and student2)
    multi_link_resp = client.post(
        f"/admin/guardians/{guardian_id}/link-child",
        json={
            "student_ids": [student1.id, student2.id],
            "relationship_type": "AUNT",
            "can_pickup": True,
            "can_dropoff": True,
            "restrictions_note": "Authorized for after-school pickup"
        },
        headers={"Accept": "application/json"}
    )
    assert multi_link_resp.status_code == 200
    multi_data = multi_link_resp.json()
    assert multi_data["status"] == "success"
    assert "2 students" in multi_data["message"]
    assert set(multi_data["linked_student_ids"]) == {student1.id, student2.id}

    # Verify both students are now linked in guardian detail
    detail = client.get(f"/admin/guardians/{guardian_id}").json()
    assert detail["children_count"] >= 2
    linked_sids = [l["student_id"] for l in detail["linked_children"]]
    assert student1.id in linked_sids
    assert student2.id in linked_sids

    # 3. Test HTML form submission linking another student
    if student3:
        form_resp = client.post(
            f"/admin/guardians/{guardian_id}/link-child",
            data={
                "student_ids": [str(student3.id)],
                "relationship_type": "AUNT",
                "can_pickup": "true",
                "can_dropoff": "true"
            },
            follow_redirects=False
        )
        assert form_resp.status_code in (302, 303)
        detail_after_form = client.get(f"/admin/guardians/{guardian_id}").json()
        assert student3.id in [l["student_id"] for l in detail_after_form["linked_children"]]

    # 4. Clean up test guardian
    del_resp = client.post(
        f"/admin/guardians/{guardian_id}/delete",
        headers={"Accept": "application/json"}
    )
    assert del_resp.status_code == 200


def test_create_guardian_with_multiple_students_linked(client: TestClient):
    """Verify that multiple students can be linked simultaneously when creating a guardian."""
    client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )

    db: Session = SessionLocal()
    students = db.query(Student).filter(Student.school_id == 1, Student.is_active == True).limit(2).all()
    assert len(students) >= 2
    sid1, sid2 = students[0].id, students[1].id
    db.close()

    unique_email = f"create_multi_{secrets.token_hex(4)}@example.com"
    create_resp = client.post(
        "/admin/guardians/create",
        json={
            "first_name": "Chidi",
            "last_name": "Eze",
            "email": unique_email,
            "password": "Password123!",
            "phone_number": "+2348077889900",
            "student_ids": [sid1, sid2],
            "relationship_type": "FATHER",
            "photo_url": "/static/uploads/guardians/test_photo.jpg"
        },
        headers={"Accept": "application/json"}
    )
    assert create_resp.status_code == 200
    guardian_id = create_resp.json()["guardian_id"]

    # Verify both children are linked
    detail = client.get(f"/admin/guardians/{guardian_id}").json()
    linked_sids = [l["student_id"] for l in detail["linked_children"]]
    assert sid1 in linked_sids
    assert sid2 in linked_sids

    # Clean up
    client.post(f"/admin/guardians/{guardian_id}/delete", headers={"Accept": "application/json"})


def test_bulk_migrate_students_between_classes(client: TestClient):
    """Verify School Admin can migrate selected students or whole classes to another class."""
    client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )

    with SessionLocal() as db:
        src_class = ClassGroup(school_id=1, name=f"MigSource-{secrets.token_hex(3)}", grade_level="Primary 1")
        dst_class = ClassGroup(school_id=1, name=f"MigDest-{secrets.token_hex(3)}", grade_level="Primary 2")
        other_school_class = ClassGroup(school_id=2, name=f"OtherSchool-{secrets.token_hex(3)}", grade_level="JSS 1")
        db.add_all([src_class, dst_class, other_school_class])
        db.flush()

        s1 = Student(
            school_id=1,
            admission_number=f"MIG-{secrets.token_hex(4)}",
            first_name="Amina",
            last_name="Bello",
            gender="Female",
            class_group_id=src_class.id,
            is_active=True,
        )
        s2 = Student(
            school_id=1,
            admission_number=f"MIG-{secrets.token_hex(4)}",
            first_name="Tunde",
            last_name="Bakare",
            gender="Male",
            class_group_id=src_class.id,
            is_active=True,
        )
        s3 = Student(
            school_id=1,
            admission_number=f"MIG-{secrets.token_hex(4)}",
            first_name="Ngozi",
            last_name="Okafor",
            gender="Female",
            class_group_id=src_class.id,
            is_active=True,
        )
        db.add_all([s1, s2, s3])
        db.commit()

        src_id, dst_id, foreign_id = src_class.id, dst_class.id, other_school_class.id
        s1_id, s2_id, s3_id = s1.id, s2.id, s3.id
        dst_name = dst_class.name

    # 1. Admin pages render bulk migration UI controls
    students_page = client.get("/admin/students")
    assert students_page.status_code == 200
    assert 'id="bulkMigrateForm"' in students_page.text
    assert 'id="migrateClassModal"' in students_page.text
    assert 'class="form-check-input student-select-checkbox"' in students_page.text

    classes_page = client.get("/admin/classes")
    assert classes_page.status_code == 200
    assert 'id="classesBulkMigrateModal"' in classes_page.text

    class_detail_page = client.get(f"/admin/classes/{src_id}")
    assert class_detail_page.status_code == 200
    assert 'id="classDetailMigrateForm"' in class_detail_page.text
    assert 'id="migrateFromClassModal"' in class_detail_page.text

    # 2. Migrate 2 selected students via HTML form submission
    move_selected = client.post(
        "/admin/students/migrate-class",
        data={
            "student_ids": [str(s1_id), str(s2_id)],
            "target_class_id": str(dst_id),
            "next_url": "/admin/students",
        },
        follow_redirects=False,
    )
    assert move_selected.status_code == 303
    assert move_selected.headers["location"].startswith("/admin/students?message=")

    with SessionLocal() as db:
        assert db.query(Student).filter(Student.id == s1_id).first().class_group_id == dst_id
        assert db.query(Student).filter(Student.id == s2_id).first().class_group_id == dst_id
        assert db.query(Student).filter(Student.id == s3_id).first().class_group_id == src_id
        audit = db.query(AuditLog).filter(
            AuditLog.school_id == 1,
            AuditLog.event_type == "STUDENTS_BULK_CLASS_MIGRATED",
            AuditLog.target_id == str(dst_id),
        ).first()
        assert audit is not None

    # 3. Migrate remaining student in whole source class via JSON
    move_whole_class = client.post(
        "/admin/students/migrate-class",
        json={"source_class_id": src_id, "target_class_id": dst_id},
        headers={"Accept": "application/json"},
    )
    assert move_whole_class.status_code == 200
    payload = move_whole_class.json()
    assert payload["success"] is True
    assert payload["migrated_count"] == 1
    assert payload["target_class_name"] == dst_name
    assert payload["student_ids"] == [s3_id]

    with SessionLocal() as db:
        assert db.query(Student).filter(Student.id == s3_id).first().class_group_id == dst_id

    # 4. Edge validations: same source & target class and cross-tenant class rejection
    same_resp = client.post(
        "/admin/students/migrate-class",
        json={"source_class_id": dst_id, "target_class_id": dst_id},
        headers={"Accept": "application/json"},
    )
    assert same_resp.status_code == 400

    foreign_resp = client.post(
        "/admin/students/migrate-class",
        json={"student_ids": [s1_id], "target_class_id": foreign_id},
        headers={"Accept": "application/json"},
    )
    assert foreign_resp.status_code == 404



