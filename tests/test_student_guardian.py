"""Automated tests for Student and Guardian authorization management."""

from datetime import datetime, timedelta, timezone
import secrets
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.models.student import Student, StudentGuardian, GuardianRelationshipType
from app.models.qr_pass import QRPass, QRPassPurpose, QRPassStatus
from app.models.audit import AuditLog
from app.services.student_service import sanitize_csv_field


def test_csv_sanitizer_escapes_formulas():
    """Verify that dangerous CSV formula characters are safely escaped."""
    assert sanitize_csv_field("=SUM(A1:B1)") == "'=SUM(A1:B1)"
    assert sanitize_csv_field("+12345") == "'+12345"
    assert sanitize_csv_field("-DANGEROUS") == "'-DANGEROUS"
    assert sanitize_csv_field("@EVAL(1)") == "'@EVAL(1)"
    assert sanitize_csv_field("Normal Student Name") == "Normal Student Name"
    assert sanitize_csv_field(None) == ""


def test_admin_create_student_and_audit(client: TestClient):
    """Verify school admin can register a student and audit log is recorded."""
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

    # Verify audit log
    db: Session = SessionLocal()
    try:
        audit = db.query(AuditLog).filter(
            AuditLog.event_type == "STUDENT_CREATED",
            AuditLog.target_id == str(student_data["id"])
        ).order_by(AuditLog.id.desc()).first()
        assert audit is not None
        assert unique_adm in audit.details_json
    finally:
        db.query(AuditLog).filter(
            AuditLog.event_type == "STUDENT_CREATED",
            AuditLog.target_id == str(student_data["id"])
        ).delete()
        db.query(Student).filter(Student.id == student_data["id"]).delete()
        db.commit()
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
