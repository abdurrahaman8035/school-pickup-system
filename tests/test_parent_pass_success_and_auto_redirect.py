"""
Tests for parent QR pass success transition, beautiful UI rendering,
and automatic dashboard redirect upon successful pickup or drop-off confirmation.
"""

import pytest
from datetime import datetime, timezone
from starlette.testclient import TestClient
from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.models.student import Student
from app.models.user import User
from app.models.qr_pass import QRPass, QRPassStatus, QRPassPurpose
from app.services.parent_service import ParentService
from app.services.qr_service import QRService


def test_qr_pass_status_returns_enriched_redirect_data_when_used(client: TestClient):
    """
    Ensure GET /parent/qr/{pass_id}/status returns enriched metadata when pass is USED,
    including student list, formatted time, purpose, and dashboard redirect_url.
    """
    # 1. Login as parent Funke Adeyemi
    login_resp = client.post(
        "/auth/login",
        json={"email": "funke.adeyemi@example.ng", "password": "Password123!"}
    )
    assert login_resp.status_code == 200

    db: Session = SessionLocal()
    try:
        chioma = db.query(Student).filter(Student.admission_number == "GWA/2026/001").first()
        parent_user = db.query(User).filter(User.email == "funke.adeyemi@example.ng").first()
        parent_profile = ParentService.get_parent_profile(db, parent_user.id)

        # Generate a pass
        qr_pass, raw_token, qr_uri = QRService.generate_qr_pass(
            db=db,
            school_id=chioma.school_id,
            parent_profile_id=parent_profile.id,
            student_id=chioma.id,
            purpose=QRPassPurpose.DROP_OFF,
            client_ip="127.0.0.1"
        )
        pass_id = qr_pass.id

        # Mark as USED (simulate gate staff scan & confirmation)
        qr_pass.status = QRPassStatus.USED
        qr_pass.used_at = datetime.now(timezone.utc)
        db.commit()
    finally:
        db.close()

    # 2. Parent polls pass status
    status_resp = client.get(f"/parent/qr/{pass_id}/status")
    assert status_resp.status_code == 200
    data = status_resp.json()

    assert data["pass_id"] == pass_id
    assert data["status"] == "USED"
    assert data["purpose"] == "DROP_OFF"
    assert "students" in data
    assert len(data["students"]) >= 1
    assert data["students"][0]["name"] == "Chioma Adeyemi"
    assert "redirect_url" in data
    assert "/parent/dashboard?message=" in data["redirect_url"]
    assert "safely+recorded" in data["redirect_url"] or "safely recorded" in data["redirect_url"]
    assert "used_at_formatted" in data


def test_qr_pass_success_page_renders_beautiful_ui_and_auto_redirect(client: TestClient):
    """
    Ensure GET /parent/qr/{pass_id}/success renders the dedicated celebratory screen
    with child details, verification badges, and automatic redirect script.
    """
    # 1. Login as parent Funke Adeyemi
    client.post(
        "/auth/login",
        json={"email": "funke.adeyemi@example.ng", "password": "Password123!"}
    )

    db: Session = SessionLocal()
    try:
        chioma = db.query(Student).filter(Student.admission_number == "GWA/2026/001").first()
        parent_user = db.query(User).filter(User.email == "funke.adeyemi@example.ng").first()
        parent_profile = ParentService.get_parent_profile(db, parent_user.id)

        qr_pass, raw_token, qr_uri = QRService.generate_qr_pass(
            db=db,
            school_id=chioma.school_id,
            parent_profile_id=parent_profile.id,
            student_id=chioma.id,
            purpose=QRPassPurpose.PICKUP,
            client_ip="127.0.0.1"
        )
        qr_pass.status = QRPassStatus.USED
        qr_pass.used_at = datetime.now(timezone.utc)
        db.commit()
        pass_id = qr_pass.id
    finally:
        db.close()

    # 2. Access dedicated success page
    resp = client.get(f"/parent/qr/{pass_id}/success")
    assert resp.status_code == 200
    html = resp.text

    # Verify celebration headings and badges
    assert "Safe Release Confirmed!" in html
    assert "Pick-Up Verified" in html
    assert "Chioma Adeyemi" in html
    assert "Verified by Gate" in html or "Verified At Gate" in html

    # Verify auto-redirect mechanics
    assert "Redirecting to dashboard..." in html or "redirecting" in html.lower()
    assert "Return to Dashboard Now" in html
    assert "/parent/dashboard?message=" in html
    assert "window.location.href" in html


def test_parent_dashboard_displays_celebration_banner_when_redirected(client: TestClient):
    """
    Verify that when parent arrives on /parent/dashboard with a message query param,
    a celebratory dismissible alert banner is rendered on their dashboard.
    """
    client.post(
        "/auth/login",
        json={"email": "funke.adeyemi@example.ng", "password": "Password123!"}
    )

    test_message = "Student release successfully confirmed at the gate!"
    resp = client.get(f"/parent/dashboard?message={test_message}")
    assert resp.status_code == 200
    html = resp.text

    assert test_message in html
    assert "alert-success" in html
    assert "Attendance records have been updated in real-time." in html


def test_qr_pass_success_blocked_for_unauthorized_parents(client: TestClient):
    """
    Verify that another parent cannot view success details of a pass belonging to someone else.
    """
    # 1. Create pass for Funke Adeyemi
    db: Session = SessionLocal()
    try:
        chioma = db.query(Student).filter(Student.admission_number == "GWA/2026/001").first()
        funke = db.query(User).filter(User.email == "funke.adeyemi@example.ng").first()
        funke_profile = ParentService.get_parent_profile(db, funke.id)

        qr_pass, _, _ = QRService.generate_qr_pass(
            db=db,
            school_id=chioma.school_id,
            parent_profile_id=funke_profile.id,
            student_id=chioma.id,
            purpose=QRPassPurpose.DROP_OFF,
            client_ip="127.0.0.1"
        )
        pass_id = qr_pass.id
    finally:
        db.close()

    # 2. Login as another parent (Aisha Bello)
    client.post(
        "/auth/login",
        json={"email": "aisha.bello@example.ng", "password": "Password123!"}
    )

    # 3. Attempt to view pass success or status
    status_resp = client.get(f"/parent/qr/{pass_id}/status")
    assert status_resp.status_code == 404

    success_resp = client.get(f"/parent/qr/{pass_id}/success")
    assert success_resp.status_code == 404
