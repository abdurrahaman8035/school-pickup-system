"""Automated tests for QR Pass generation, token hashing, expiration, and server validation."""

from datetime import datetime, timedelta, timezone
import hashlib
import secrets
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.models.student import Student, StudentGuardian
from app.models.qr_pass import QRPass, QRPassPurpose, QRPassStatus
from app.services.qr_service import QRService, PAYLOAD_PREFIX


def test_generate_valid_drop_off_pass(client: TestClient):
    """Verify authenticated parent can generate a short-lived DROP_OFF pass for a linked child."""
    # Login as Funke Adeyemi
    client.post(
        "/auth/login",
        json={"email": "funke.adeyemi@example.ng", "password": "Password123!"}
    )

    db: Session = SessionLocal()
    chioma_id = None
    try:
        chioma = db.query(Student).filter(Student.admission_number == "GWA/2026/001").first()
        assert chioma is not None
        chioma_id = chioma.id
    finally:
        db.close()

    resp = client.post(
        "/parent/qr/generate",
        json={"student_id": chioma_id, "purpose": "DROP_OFF"}
    )
    assert resp.status_code == 200
    data = resp.json()

    assert data["purpose"] == "DROP_OFF"
    assert data["status"] == "ACTIVE"
    assert data["student_admission"] == "GWA/2026/001"
    assert "qr_data_uri" in data
    assert data["qr_data_uri"].startswith("data:image/svg+xml;base64,")
    assert "raw_token" in data

    # Verify that the raw token is NOT stored in plain text in the database
    db = SessionLocal()
    try:
        qr_in_db = db.query(QRPass).filter(QRPass.id == data["id"]).first()
        assert qr_in_db is not None
        assert qr_in_db.token_hash == hashlib.sha256(data["raw_token"].encode("utf-8")).hexdigest()
        assert data["raw_token"] != qr_in_db.token_hash
    finally:
        db.close()


def test_single_active_pass_rule(client: TestClient):
    """Verify that generating a new pass for the same child revokes the previous active pass."""
    client.post(
        "/auth/login",
        json={"email": "funke.adeyemi@example.ng", "password": "Password123!"}
    )

    db: Session = SessionLocal()
    chioma_id = None
    try:
        chioma = db.query(Student).filter(Student.admission_number == "GWA/2026/001").first()
        chioma_id = chioma.id
    finally:
        db.close()

    # Pass 1
    resp1 = client.post(
        "/parent/qr/generate",
        json={"student_id": chioma_id, "purpose": "PICKUP"}
    )
    pass1_id = resp1.json()["id"]

    # Pass 2 for same student and purpose
    resp2 = client.post(
        "/parent/qr/generate",
        json={"student_id": chioma_id, "purpose": "PICKUP"}
    )
    pass2_id = resp2.json()["id"]
    assert pass1_id != pass2_id

    # Verify pass 1 is now REVOKED
    db = SessionLocal()
    try:
        p1 = db.query(QRPass).filter(QRPass.id == pass1_id).first()
        p2 = db.query(QRPass).filter(QRPass.id == pass2_id).first()
        assert p1.status == QRPassStatus.REVOKED
        assert p2.status == QRPassStatus.ACTIVE
    finally:
        db.close()


def test_unrelated_child_pass_generation_rejected(client: TestClient):
    """Verify parent cannot generate a QR pass for a child not linked to their account."""
    client.post(
        "/auth/login",
        json={"email": "funke.adeyemi@example.ng", "password": "Password123!"}
    )

    db: Session = SessionLocal()
    tunde_id = None
    try:
        # Tunde Bakare is Babatunde's son, not Funke's
        tunde = db.query(Student).filter(Student.admission_number == "GWA/2026/003").first()
        tunde_id = tunde.id
    finally:
        db.close()

    resp = client.post(
        "/parent/qr/generate",
        json={"student_id": tunde_id, "purpose": "PICKUP"}
    )
    assert resp.status_code == 403
    assert "approved guardian link" in resp.json()["detail"]


def test_validate_qr_pass_success(client: TestClient):
    """Verify staff can scan and validate an active QR pass payload."""
    # 1. Generate pass as parent
    client.post(
        "/auth/login",
        json={"email": "funke.adeyemi@example.ng", "password": "Password123!"}
    )
    db: Session = SessionLocal()
    chioma_id = None
    try:
        chioma = db.query(Student).filter(Student.admission_number == "GWA/2026/001").first()
        chioma_id = chioma.id
    finally:
        db.close()

    gen_resp = client.post(
        "/parent/qr/generate",
        json={"student_id": chioma_id, "purpose": "PICKUP"}
    )
    raw_token = gen_resp.json()["raw_token"]

    # 2. Logout and login as Greenwood Staff (Scanner)
    client.get("/auth/logout")
    client.post(
        "/auth/login",
        json={"email": "teacher.ade@greenwood.edu.ng", "password": "Password123!"}
    )

    # 3. Staff scans QR code payload
    scan_payload = f"{PAYLOAD_PREFIX}:PICKUP:{raw_token}"
    val_resp = client.post(
        "/api/scanner/validate",
        json={"payload": scan_payload, "expected_purpose": "PICKUP"}
    )
    assert val_resp.status_code == 200
    result = val_resp.json()
    assert result["is_valid"] is True
    assert result["student_admission"] == "GWA/2026/001"
    assert result["parent_name"] == "Funke Adeyemi"
    assert result["can_pickup"] is True


def test_validate_expired_pass_rejected(client: TestClient):
    """Verify expired QR pass is rejected during staff scanning."""
    client.post(
        "/auth/login",
        json={"email": "funke.adeyemi@example.ng", "password": "Password123!"}
    )
    db: Session = SessionLocal()
    chioma_id = None
    try:
        chioma = db.query(Student).filter(Student.admission_number == "GWA/2026/001").first()
        chioma_id = chioma.id
    finally:
        db.close()

    gen_resp = client.post(
        "/parent/qr/generate",
        json={"student_id": chioma_id, "purpose": "DROP_OFF"}
    )
    raw_token = gen_resp.json()["raw_token"]
    pass_id = gen_resp.json()["id"]

    # Manually backdate expiration in database
    db = SessionLocal()
    try:
        p = db.query(QRPass).filter(QRPass.id == pass_id).first()
        p.expires_at = datetime.now(timezone.utc) - timedelta(seconds=10)
        db.commit()
    finally:
        db.close()

    # Login as Staff and validate
    client.get("/auth/logout")
    client.post(
        "/auth/login",
        json={"email": "teacher.ade@greenwood.edu.ng", "password": "Password123!"}
    )

    val_resp = client.post(
        "/api/scanner/validate",
        json={"payload": f"{PAYLOAD_PREFIX}:DROP_OFF:{raw_token}", "expected_purpose": "DROP_OFF"}
    )
    assert val_resp.status_code == 400
    assert "expired" in val_resp.json()["detail"].lower()


def test_validate_wrong_purpose_rejected(client: TestClient):
    """Verify presenting a DROP_OFF pass to a PICKUP scanner is rejected with a clear error."""
    client.post(
        "/auth/login",
        json={"email": "funke.adeyemi@example.ng", "password": "Password123!"}
    )
    db: Session = SessionLocal()
    chioma_id = None
    try:
        chioma = db.query(Student).filter(Student.admission_number == "GWA/2026/001").first()
        chioma_id = chioma.id
    finally:
        db.close()

    gen_resp = client.post(
        "/parent/qr/generate",
        json={"student_id": chioma_id, "purpose": "DROP_OFF"}
    )
    raw_token = gen_resp.json()["raw_token"]

    # Login as Staff
    client.get("/auth/logout")
    client.post(
        "/auth/login",
        json={"email": "teacher.ade@greenwood.edu.ng", "password": "Password123!"}
    )

    # Validate against PICKUP scanner mode
    val_resp = client.post(
        "/api/scanner/validate",
        json={"payload": f"{PAYLOAD_PREFIX}:DROP_OFF:{raw_token}", "expected_purpose": "PICKUP"}
    )
    assert val_resp.status_code == 400
    assert "Wrong scanner mode" in val_resp.json()["detail"]


def test_cross_school_pass_validation_strictly_blocked(client: TestClient):
    """
    CRITICAL MULTI-TENANT ISOLATION TEST:
    A Greenwood Academy pass (School 1) presented at Starlight Preparatory (School 2)
    must be REJECTED with 403 Forbidden.
    """
    # 1. Greenwood parent generates pass
    client.post(
        "/auth/login",
        json={"email": "funke.adeyemi@example.ng", "password": "Password123!"}
    )
    db: Session = SessionLocal()
    chioma_id = None
    try:
        chioma = db.query(Student).filter(Student.admission_number == "GWA/2026/001").first()
        chioma_id = chioma.id
    finally:
        db.close()

    gen_resp = client.post(
        "/parent/qr/generate",
        json={"student_id": chioma_id, "purpose": "PICKUP"}
    )
    raw_token = gen_resp.json()["raw_token"]

    # 2. Login as Starlight Preparatory Staff (School 2)
    client.get("/auth/logout")
    client.post(
        "/auth/login",
        json={"email": "staff.chinedu@starlight.edu.ng", "password": "Password123!"}
    )

    # 3. Attempt to validate Greenwood pass at Starlight gate
    val_resp = client.post(
        "/api/scanner/validate",
        json={"payload": f"{PAYLOAD_PREFIX}:PICKUP:{raw_token}", "expected_purpose": "PICKUP"}
    )
    assert val_resp.status_code == 403
    assert "Cross-school QR pass rejected" in val_resp.json()["detail"]


def test_qr_pass_live_status_polling(client: TestClient):
    """Verify parent can poll real-time status of their generated QR pass."""
    client.post(
        "/auth/login",
        json={"email": "funke.adeyemi@example.ng", "password": "Password123!"}
    )

    db: Session = SessionLocal()
    chioma_id = None
    try:
        chioma = db.query(Student).filter(Student.admission_number == "GWA/2026/001").first()
        chioma_id = chioma.id
    finally:
        db.close()

    gen_resp = client.post(
        "/parent/qr/generate",
        json={"student_id": chioma_id, "purpose": "DROP_OFF"}
    )
    pass_id = gen_resp.json()["id"]

    # Poll status as owner parent
    status_resp = client.get(f"/parent/qr/{pass_id}/status")
    assert status_resp.status_code == 200
    status_data = status_resp.json()
    assert status_data["pass_id"] == pass_id
    assert status_data["status"] == "ACTIVE"
    assert status_data["seconds_remaining"] > 0

    # Starlight parent cannot query Greenwood parent's pass
    client.get("/auth/logout")
    login_aisha = client.post(
        "/auth/login",
        json={"email": "aisha.bello@example.ng", "password": "Password123!"}
    )
    assert login_aisha.status_code == 200
    unauth_resp = client.get(f"/parent/qr/{pass_id}/status")
    assert unauth_resp.status_code == 404


