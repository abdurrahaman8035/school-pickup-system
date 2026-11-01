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


def test_staff_manual_entry_page_and_filter_structure(client: TestClient):
    """Verify manual entry page loads with high-performance search filter and correct DOM attributes."""
    client.post(
        "/auth/login",
        json={"email": "teacher.ade@greenwood.edu.ng", "password": "Password123!"}
    )

    resp = client.get("/staff/manual-entry")
    assert resp.status_code == 200
    html = resp.text

    # Search filter and status tabs present
    assert 'id="studentSearch"' in html
    assert 'id="clearSearchBtn"' in html
    assert 'filter-tab' in html
    assert 'data-filter="NOT_ARRIVED"' in html
    assert 'data-filter="ON_CAMPUS"' in html
    assert 'data-filter="PICKED_UP"' in html

    # Modals for check-in and release present
    assert 'id="arrivalModal"' in html
    assert 'id="releaseModal"' in html

    # Reason preset dropdowns and quick chips present
    assert 'id="arrivalReasonPreset"' in html
    assert 'arrival-chip' in html
    assert 'id="releaseNotesPreset"' in html
    assert 'release-chip' in html
    assert 'id="overrideReasonPreset"' in html
    assert 'override-chip' in html

    # Students listed with searchable data attributes
    assert 'data-name=' in html
    assert 'data-admission=' in html
    assert 'data-class=' in html
    assert 'data-status=' in html

    # Critical CSS check: student-item root element must NOT contain d-flex class
    # which would override display: none due to Bootstrap's !important specificity
    import re
    student_item_classes = re.findall(r'class="([^"]*student-item[^"]*)"', html)
    assert len(student_item_classes) > 0
    for cls_str in student_item_classes:
        classes = cls_str.split()
        assert "d-flex" not in classes, f"student-item root element has 'd-flex' which breaks filtering: {cls_str}"


def test_manual_arrival_and_pickup_endpoints(client: TestClient):
    """Verify manual arrival check-in and manual release endpoints work directly."""
    # 1. Login as staff
    client.post(
        "/auth/login",
        json={"email": "teacher.ade@greenwood.edu.ng", "password": "Password123!"}
    )

    db: Session = SessionLocal()
    from app.models.attendance import ArrivalRecord, PickupRecord
    from datetime import date
    student = db.query(Student).filter(Student.admission_number == "GWA/2026/003").first()
    student_id = student.id

    # Clean existing today records for clean test run
    existing_arr = db.query(ArrivalRecord).filter(
        ArrivalRecord.student_id == student_id,
        ArrivalRecord.arrival_date == date.today()
    ).first()
    if existing_arr:
        db.query(PickupRecord).filter(PickupRecord.arrival_id == existing_arr.id).delete()
        db.delete(existing_arr)
        db.commit()
    db.close()

    # 2. Test manual arrival
    arr_resp = client.post(
        "/staff/arrivals/manual",
        json={
            "student_id": student_id,
            "notes": "Parent phone battery dead; manual check-in recorded by staff"
        }
    )
    assert arr_resp.status_code == 200
    assert arr_resp.json()["status"] == "ON_CAMPUS"

    # 3. Test manual release
    db = SessionLocal()
    from app.models.user import ParentProfile
    guardian_link = db.query(Student).filter(Student.id == student_id).first().guardian_links[0]
    parent_profile_id = guardian_link.parent_id
    db.close()

    pickup_resp = client.post(
        "/staff/pickups/manual",
        json={
            "student_id": student_id,
            "parent_profile_id": parent_profile_id,
            "notes": "Manual verified pickup release"
        }
    )
    assert pickup_resp.status_code == 200
    assert pickup_resp.json()["verification_outcome"] == "VERIFIED_GUARDIAN"


def test_manual_checkin_and_release_with_admission_number(client: TestClient):
    """Verify manual entry handles admission numbers (strings) as identifiers without 404."""
    client.post(
        "/auth/login",
        json={"email": "teacher.ade@greenwood.edu.ng", "password": "Password123!"}
    )

    db: Session = SessionLocal()
    from app.models.attendance import ArrivalRecord, PickupRecord
    from datetime import date
    student = db.query(Student).filter(Student.admission_number == "GWA/2026/001").first()
    student_adm = student.admission_number
    parent_profile_id = student.guardian_links[0].parent_id

    # Reset any existing today records
    existing_arr = db.query(ArrivalRecord).filter(
        ArrivalRecord.student_id == student.id,
        ArrivalRecord.arrival_date == date.today()
    ).first()
    if existing_arr:
        db.query(PickupRecord).filter(PickupRecord.student_id == student.id).delete()
        db.delete(existing_arr)
        db.commit()
    db.close()

    # Check-in using admission_number in payload (no integer student_id)
    arr_resp = client.post(
        "/staff/arrivals/confirm",
        json={
            "admission_number": student_adm,
            "notes": "Manual gate check-in via admission number identifier"
        }
    )
    assert arr_resp.status_code == 200, arr_resp.text
    assert arr_resp.json()["admission_number"] == student_adm
    assert arr_resp.json()["status"] == "ON_CAMPUS"

    # Release using admission_number in payload (no integer student_id)
    pickup_resp = client.post(
        "/staff/pickups/confirm",
        json={
            "admission_number": student_adm,
            "parent_profile_id": parent_profile_id,
            "notes": "Manual gate release via admission number identifier"
        }
    )
    assert pickup_resp.status_code == 200, pickup_resp.text
    assert pickup_resp.json()["admission_number"] == student_adm
    assert pickup_resp.json()["verification_outcome"] == "VERIFIED_GUARDIAN"


