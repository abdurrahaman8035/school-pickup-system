"""Automated tests for Student Arrival Management, duplicate prevention, and gate check-in."""

from datetime import date
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.models.student import Student
from app.models.attendance import ArrivalRecord, ArrivalStatus, PickupRecord
from app.models.qr_pass import QRPass, QRPassStatus
from app.models.audit import AuditLog


def test_qr_arrival_recording_success(client: TestClient):
    """Verify staff can confirm a student arrival using a valid DROP_OFF QR pass."""
    # 1. Parent generates DROP_OFF pass for Chioma
    client.post(
        "/auth/login",
        json={"email": "funke.adeyemi@example.ng", "password": "Password123!"}
    )
    db: Session = SessionLocal()
    chioma = db.query(Student).filter(Student.admission_number == "GWA/2026/001").first()
    chioma_id = chioma.id

    # Clean any pre-existing arrival and pickup for today to ensure clean test state
    existing_chioma = db.query(ArrivalRecord).filter(
        ArrivalRecord.student_id == chioma_id,
        ArrivalRecord.arrival_date == date.today()
    ).all()
    for arr in existing_chioma:
        db.query(PickupRecord).filter(PickupRecord.arrival_id == arr.id).delete()
        db.delete(arr)
    db.commit()
    db.close()

    gen_resp = client.post(
        "/parent/qr/generate",
        json={"student_id": chioma_id, "purpose": "DROP_OFF"}
    )
    assert gen_resp.status_code == 200
    pass_id = gen_resp.json()["id"]

    # 2. Staff logs in and confirms arrival
    client.get("/auth/logout")
    client.post(
        "/auth/login",
        json={"email": "teacher.ade@greenwood.edu.ng", "password": "Password123!"}
    )

    confirm_resp = client.post(
        "/staff/arrivals/confirm",
        json={
            "student_id": chioma_id,
            "qr_pass_id": pass_id,
            "notes": "Gate arrival scanned via mobile camera"
        }
    )
    assert confirm_resp.status_code == 200
    arr_data = confirm_resp.json()
    assert arr_data["student_name"] == "Chioma Adeyemi"
    assert arr_data["status"] == "ON_CAMPUS"

    # 3. Verify QR pass was consumed (marked USED)
    db = SessionLocal()
    try:
        consumed_pass = db.query(QRPass).filter(QRPass.id == pass_id).first()
        assert consumed_pass.status == QRPassStatus.USED or consumed_pass.status.value == "USED"
        assert consumed_pass.used_at is not None

        # Verify audit log entry
        audit = db.query(AuditLog).filter(
            AuditLog.event_type == "ARRIVAL_QR_CONFIRMED",
            AuditLog.target_id == str(chioma_id)
        ).order_by(AuditLog.id.desc()).first()
        assert audit is not None
    finally:
        db.close()


def test_duplicate_arrival_prevention(client: TestClient):
    """
    CRITICAL ATTENDANCE RULE:
    A student already marked ON_CAMPUS today CANNOT be checked in again on the same date.
    """
    client.post(
        "/auth/login",
        json={"email": "teacher.ade@greenwood.edu.ng", "password": "Password123!"}
    )

    db: Session = SessionLocal()
    chioma = db.query(Student).filter(Student.admission_number == "GWA/2026/001").first()
    chioma_id = chioma.id
    db.close()

    # Attempt second check-in for Chioma on the same day
    duplicate_resp = client.post(
        "/staff/arrivals/confirm",
        json={
            "student_id": chioma_id,
            "notes": "Second check-in attempt"
        }
    )
    assert duplicate_resp.status_code == 400
    assert "already checked in on campus today" in duplicate_resp.json()["detail"]


def test_manual_arrival_recording_and_audit(client: TestClient):
    """Verify staff can manually check in a student without a QR pass and audit log is created."""
    client.post(
        "/auth/login",
        json={"email": "teacher.ade@greenwood.edu.ng", "password": "Password123!"}
    )

    db: Session = SessionLocal()
    femi = db.query(Student).filter(Student.admission_number == "GWA/2026/002").first()
    femi_id = femi.id

    # Clean existing arrival for Femi today
    existing_femi = db.query(ArrivalRecord).filter(
        ArrivalRecord.student_id == femi_id,
        ArrivalRecord.arrival_date == date.today()
    ).all()
    for arr in existing_femi:
        db.query(PickupRecord).filter(PickupRecord.arrival_id == arr.id).delete()
        db.delete(arr)
    db.commit()
    db.close()

    manual_resp = client.post(
        "/staff/arrivals/confirm",
        json={
            "student_id": femi_id,
            "notes": "Parent phone battery dead; manual check-in verified by staff"
        }
    )
    assert manual_resp.status_code == 200
    assert manual_resp.json()["status"] == "ON_CAMPUS"

    # Verify audit log
    db = SessionLocal()
    try:
        audit = db.query(AuditLog).filter(
            AuditLog.event_type == "ARRIVAL_MANUAL_CONFIRMED",
            AuditLog.target_id == str(femi_id)
        ).order_by(AuditLog.id.desc()).first()
        assert audit is not None
        assert "manual check-in" in audit.details_json.lower()
    finally:
        db.close()


def test_cross_school_arrival_rejected(client: TestClient):
    """Cross-school security check: Greenwood staff cannot record arrival for Starlight student."""
    client.post(
        "/auth/login",
        json={"email": "teacher.ade@greenwood.edu.ng", "password": "Password123!"}
    )

    db: Session = SessionLocal()
    starlight_student = db.query(Student).filter(Student.admission_number == "SPS/2026/001").first()
    starlight_student_id = starlight_student.id
    db.close()

    resp = client.post(
        "/staff/arrivals/confirm",
        json={
            "student_id": starlight_student_id,
            "notes": "Cross-school illegal arrival"
        }
    )
    assert resp.status_code == 404
    assert "Student not found in your school" in resp.json()["detail"]
