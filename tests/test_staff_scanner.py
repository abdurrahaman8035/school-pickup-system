"""Automated tests for Staff QR Scanning interface, access control, and mode switching."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.models.student import Student
from app.services.qr_service import PAYLOAD_PREFIX


def test_staff_dashboard_access_and_metrics(client: TestClient):
    """Verify authenticated staff can view operations dashboard and attendance metrics."""
    # Login as Greenwood Staff (Teacher Ade)
    login_resp = client.post(
        "/auth/login",
        json={"email": "teacher.ade@greenwood.edu.ng", "password": "Password123!"}
    )
    assert login_resp.status_code == 200

    # HTML page renders
    html_resp = client.get("/staff/dashboard")
    assert html_resp.status_code == 200
    assert "Gate Operations Hub" in html_resp.text
    assert "Drop-Off Arrival Scanner" in html_resp.text
    assert "Student Release Scanner" in html_resp.text

    # JSON API response
    json_resp = client.get(
        "/staff/dashboard",
        headers={"Accept": "application/json"}
    )
    assert json_resp.status_code == 200
    data = json_resp.json()
    assert "metrics" in data
    assert data["metrics"]["total_enrolled"] >= 3
    assert "total_arrived" in data["metrics"]


def test_staff_scanner_pages_render(client: TestClient):
    """Verify staff can access both Drop-Off and Pick-Up scanner interfaces."""
    client.post(
        "/auth/login",
        json={"email": "teacher.ade@greenwood.edu.ng", "password": "Password123!"}
    )

    # 1. Drop-Off Scanner
    dropoff_resp = client.get("/staff/scanner/dropoff")
    assert dropoff_resp.status_code == 200
    assert "Gate Arrival Scanner (Drop-Off)" in dropoff_resp.text
    assert "DROP_OFF" in dropoff_resp.text

    # 2. Pick-Up Scanner
    pickup_resp = client.get("/staff/scanner/pickup")
    assert pickup_resp.status_code == 200
    assert "Student Release Scanner (Pick-Up)" in pickup_resp.text
    assert "PICKUP" in pickup_resp.text


def test_parent_cannot_access_staff_scanners(client: TestClient):
    """RBAC security test: Parents must NOT access staff scanner views."""
    client.post(
        "/auth/login",
        json={"email": "funke.adeyemi@example.ng", "password": "Password123!"}
    )

    resp1 = client.get("/staff/scanner/dropoff")
    assert resp1.status_code == 403

    resp2 = client.get("/staff/scanner/pickup")
    assert resp2.status_code == 403


def test_scanner_mode_mismatch_rejected(client: TestClient):
    """Verify scanner rejects a valid pass if presented to the wrong scanner mode."""
    # 1. Parent generates DROP_OFF pass
    client.post(
        "/auth/login",
        json={"email": "funke.adeyemi@example.ng", "password": "Password123!"}
    )
    db: Session = SessionLocal()
    chioma = db.query(Student).filter(Student.admission_number == "GWA/2026/001").first()
    chioma_id = chioma.id
    db.close()

    gen_resp = client.post(
        "/parent/qr/generate",
        json={"student_id": chioma_id, "purpose": "DROP_OFF"}
    )
    raw_token = gen_resp.json()["raw_token"]

    # 2. Staff attempts to validate DROP_OFF pass on PICKUP scanner
    client.get("/auth/logout")
    client.post(
        "/auth/login",
        json={"email": "teacher.ade@greenwood.edu.ng", "password": "Password123!"}
    )

    val_resp = client.post(
        "/api/scanner/validate",
        json={"payload": f"{PAYLOAD_PREFIX}:DROP_OFF:{raw_token}", "expected_purpose": "PICKUP"}
    )
    assert val_resp.status_code == 400
    assert "Wrong scanner mode" in val_resp.json()["detail"]
