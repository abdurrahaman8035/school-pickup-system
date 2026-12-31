"""Automated tests for Parent Portal, child selection, and status tracking."""

from datetime import date, datetime, timezone
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.models.student import Student
from app.models.user import User, UserRole, ParentProfile
from app.models.attendance import ArrivalRecord, ArrivalStatus, PickupRecord, PickupVerificationOutcome


@pytest.fixture(autouse=True)
def setup_today_attendance():
    """Ensure sample arrival/pickup records exist for the current date."""
    db: Session = SessionLocal()
    try:
        today = date.today()
        chioma = db.query(Student).filter(Student.admission_number == "GWA/2026/001").first()
        femi = db.query(Student).filter(Student.admission_number == "GWA/2026/002").first()
        if not chioma or not femi:
            return

        staff = db.query(User).filter(User.school_id == chioma.school_id, User.role == UserRole.STAFF).first()
        parent = db.query(ParentProfile).first()

        # Ensure Chioma is strictly ON_CAMPUS with no pickup record
        arr_chioma = db.query(ArrivalRecord).filter_by(student_id=chioma.id, arrival_date=today).first()
        if not arr_chioma:
            arr_chioma = ArrivalRecord(
                school_id=chioma.school_id,
                student_id=chioma.id,
                arrival_date=today,
                arrival_time=datetime.now(timezone.utc),
                staff_id=staff.id,
                status=ArrivalStatus.ON_CAMPUS
            )
            db.add(arr_chioma)
        else:
            arr_chioma.status = ArrivalStatus.ON_CAMPUS
            db.query(PickupRecord).filter(PickupRecord.arrival_id == arr_chioma.id).delete()

        # Ensure Femi is strictly PICKED_UP with a valid pickup record
        arr_femi = db.query(ArrivalRecord).filter_by(student_id=femi.id, arrival_date=today).first()
        if not arr_femi:
            arr_femi = ArrivalRecord(
                school_id=femi.school_id,
                student_id=femi.id,
                arrival_date=today,
                arrival_time=datetime.now(timezone.utc),
                staff_id=staff.id,
                status=ArrivalStatus.PICKED_UP
            )
            db.add(arr_femi)
            db.flush()
        else:
            arr_femi.status = ArrivalStatus.PICKED_UP

        existing_pick_femi = db.query(PickupRecord).filter_by(arrival_id=arr_femi.id).first()
        if not existing_pick_femi:
            pick_femi = PickupRecord(
                school_id=femi.school_id,
                student_id=femi.id,
                arrival_id=arr_femi.id,
                collector_parent_id=parent.id,
                pickup_time=datetime.now(timezone.utc),
                staff_id=staff.id,
                verification_outcome=PickupVerificationOutcome.VERIFIED_GUARDIAN
            )
            db.add(pick_femi)

        db.commit()
    finally:
        db.close()


def test_parent_dashboard_multi_child(client: TestClient):
    """
    Verify Mrs. Funke Adeyemi sees both of her linked children (Chioma & Femi),
    with accurate real-time attendance states.
    """
    client.post(
        "/auth/login",
        json={"email": "funke.adeyemi@example.ng", "password": "Password123!"}
    )

    resp = client.get("/parent/dashboard", headers={"Accept": "application/json"})
    assert resp.status_code == 200
    data = resp.json()
    assert "children" in data
    children = data["children"]

    assert len(children) == 2
    names = [c["full_name"] for c in children]
    assert "Chioma Adeyemi" in names
    assert "Femi Adeyemi" in names

    # Verify Chioma is recorded as ON_CAMPUS
    chioma = next(c for c in children if c["full_name"] == "Chioma Adeyemi")
    assert chioma["attendance"]["status"] == "ON_CAMPUS"
    assert chioma["can_pickup"] is True

    # Verify Femi is recorded as PICKED_UP
    femi = next(c for c in children if c["full_name"] == "Femi Adeyemi")
    assert femi["attendance"]["status"] == "PICKED_UP"


def test_parent_dashboard_single_child(client: TestClient):
    """
    Verify Mr. Babatunde Bakare sees ONLY his own child (Tunde),
    and CANNOT see unrelated children (Chioma or Femi).
    """
    client.post(
        "/auth/login",
        json={"email": "babatunde.bakare@example.ng", "password": "Password123!"}
    )

    resp = client.get("/parent/dashboard", headers={"Accept": "application/json"})
    assert resp.status_code == 200
    children = resp.json()["children"]

    assert len(children) == 1
    assert children[0]["full_name"] == "Tunde Bakare"
    assert children[0]["admission_number"] == "GWA/2026/003"


def test_cross_school_parent_isolation(client: TestClient):
    """
    Verify Dr. Aisha Bello at Starlight Abuja sees ONLY Amina Bello (School 2),
    and no Greenwood Lagos students.
    """
    client.post(
        "/auth/login",
        json={"email": "aisha.bello@example.ng", "password": "Password123!"}
    )

    resp = client.get("/parent/dashboard", headers={"Accept": "application/json"})
    assert resp.status_code == 200
    children = resp.json()["children"]

    assert len(children) == 1
    assert children[0]["full_name"] == "Amina Bello"
    assert children[0]["school_name"] == "Starlight Preparatory School, Abuja"


def test_parent_cannot_view_unrelated_child_detail(client: TestClient):
    """
    Verify that an authenticated parent cannot inspect child details or attendance
    of an unrelated student (raises 404 Not Found).
    """
    # Login as Funke Adeyemi
    client.post(
        "/auth/login",
        json={"email": "funke.adeyemi@example.ng", "password": "Password123!"}
    )

    db: Session = SessionLocal()
    tunde_id = None
    try:
        tunde = db.query(Student).filter(Student.admission_number == "GWA/2026/003").first()
        assert tunde is not None
        tunde_id = tunde.id
    finally:
        db.close()

    # Attempt to view Tunde Bakare (not linked to Funke)
    resp = client.get(
        f"/parent/children/{tunde_id}",
        headers={"Accept": "application/json"}
    )
    assert resp.status_code == 404
    assert "Student not linked to your parent account" in resp.json()["detail"]


def test_parent_can_view_linked_child_detail(client: TestClient):
    """Verify parent can view attendance history of their own linked child."""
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

    resp = client.get(
        f"/parent/children/{chioma_id}",
        headers={"Accept": "application/json"}
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["full_name"] == "Chioma Adeyemi"
    assert data["attendance"]["status"] == "ON_CAMPUS"
    assert "history" in data
    assert len(data["history"]) >= 1


def test_parent_history_endpoint(client: TestClient):
    """Verify parent history feed returns transactions for linked children."""
    client.post(
        "/auth/login",
        json={"email": "funke.adeyemi@example.ng", "password": "Password123!"}
    )

    resp = client.get("/parent/history", headers={"Accept": "application/json"})
    assert resp.status_code == 200
    feed = resp.json()
    assert isinstance(feed, list)
    assert len(feed) >= 1
    titles = [item["title"] for item in feed]
    assert any("Chioma Adeyemi" in t or "Femi Adeyemi" in t for t in titles)


def test_parent_settings_update(client: TestClient):
    """Verify parent can update emergency phone and address."""
    client.post(
        "/auth/login",
        json={"email": "funke.adeyemi@example.ng", "password": "Password123!"}
    )

    resp = client.post(
        "/parent/settings",
        data={
            "phone_number": "+2348033339999",
            "emergency_contact_phone": "+2348033338888",
            "address": "Updated Residential Address, Lagos"
        },
        follow_redirects=False
    )
    assert resp.status_code == 303
    assert "settings" in resp.headers["location"]


def test_parent_qr_buttons_disabled_based_on_campus_status(client: TestClient):
    """
    Verify:
    1. If a child is ON_CAMPUS (Chioma):
       - Drop-off QR button is DISABLED ("On Campus").
       - Pick-up QR button is ENABLED.
    2. If a child is NOT_ARRIVED (Tunde):
       - Drop-off QR button is ENABLED.
       - Pick-up QR button is DISABLED ("Not on Campus").
    3. If a child is PICKED_UP (Femi):
       - Both buttons are DISABLED ("Picked Up").
    """
    # 1. Login as Funke Adeyemi (has Chioma: ON_CAMPUS, and Femi: PICKED_UP)
    client.post(
        "/auth/login",
        json={"email": "funke.adeyemi@example.ng", "password": "Password123!"}
    )

    resp = client.get("/parent/dashboard")
    assert resp.status_code == 200
    html = resp.text

    db: Session = SessionLocal()
    chioma = db.query(Student).filter(Student.admission_number == "GWA/2026/001").first()
    femi = db.query(Student).filter(Student.admission_number == "GWA/2026/002").first()
    tunde = db.query(Student).filter(Student.admission_number == "GWA/2026/003").first()
    chioma_id = chioma.id
    femi_id = femi.id
    tunde_id = tunde.id
    db.close()

    # Chioma is ON_CAMPUS:
    # Drop-off QR must be disabled
    assert 'title="Child is already on campus; drop-off pass disabled"' in html
    # Pick-up QR must be active for Chioma
    assert f"/parent/qr/generate?student_id={chioma_id}&amp;purpose=PICKUP" in html or f"/parent/qr/generate?student_id={chioma_id}&purpose=PICKUP" in html
    assert f"/parent/qr/generate?student_id={chioma_id}&amp;purpose=DROP_OFF" not in html
    assert f"/parent/qr/generate?student_id={chioma_id}&purpose=DROP_OFF" not in html

    # Femi is PICKED_UP:
    # Neither dropoff nor pickup should be active
    assert f"/parent/qr/generate?student_id={femi_id}&amp;purpose=DROP_OFF" not in html
    assert f"/parent/qr/generate?student_id={femi_id}&purpose=DROP_OFF" not in html
    assert f"/parent/qr/generate?student_id={femi_id}&amp;purpose=PICKUP" not in html
    assert f"/parent/qr/generate?student_id={femi_id}&purpose=PICKUP" not in html

    # Also test Child Detail view for Chioma
    detail_resp = client.get(f"/parent/children/{chioma_id}")
    assert detail_resp.status_code == 200
    detail_html = detail_resp.text
    assert 'title="Child is already on campus; drop-off pass disabled"' in detail_html
    assert f"/parent/qr/generate?student_id={chioma_id}&amp;purpose=PICKUP" in detail_html or f"/parent/qr/generate?student_id={chioma_id}&purpose=PICKUP" in detail_html
    assert f"/parent/qr/generate?student_id={chioma_id}&amp;purpose=DROP_OFF" not in detail_html
    assert f"/parent/qr/generate?student_id={chioma_id}&purpose=DROP_OFF" not in detail_html

    # 2. Login as Babatunde Bakare (has Tunde: NOT_ARRIVED)
    client.get("/auth/logout")
    client.post(
        "/auth/login",
        json={"email": "babatunde.bakare@example.ng", "password": "Password123!"}
    )

    # Ensure Tunde has no arrival record today
    db = SessionLocal()
    from app.models.attendance import ArrivalRecord, PickupRecord
    db.query(PickupRecord).filter(PickupRecord.student_id == tunde_id).delete()
    db.query(ArrivalRecord).filter(ArrivalRecord.student_id == tunde_id, ArrivalRecord.arrival_date == date.today()).delete()
    db.commit()
    db.close()

    tunde_resp = client.get("/parent/dashboard")
    assert tunde_resp.status_code == 200
    tunde_html = tunde_resp.text

    # Tunde is NOT_ARRIVED:
    # Drop-off QR must be active
    assert (f"/parent/qr/generate?student_id={tunde_id}&amp;purpose=DROP_OFF" in tunde_html or 
            f"/parent/qr/generate?student_id={tunde_id}&purpose=DROP_OFF" in tunde_html)
    # Pick-up QR must be disabled
    assert f"/parent/qr/generate?student_id={tunde_id}&amp;purpose=PICKUP" not in tunde_html
    assert f"/parent/qr/generate?student_id={tunde_id}&purpose=PICKUP" not in tunde_html
    assert 'title="Child has not arrived on campus yet; pick-up pass disabled"' in tunde_html

    # Also test Child Detail view for Tunde
    tunde_detail = client.get(f"/parent/children/{tunde_id}")
    assert tunde_detail.status_code == 200
    tunde_detail_html = tunde_detail.text
    assert (f"/parent/qr/generate?student_id={tunde_id}&amp;purpose=DROP_OFF" in tunde_detail_html or
            f"/parent/qr/generate?student_id={tunde_id}&purpose=DROP_OFF" in tunde_detail_html)
    assert f"/parent/qr/generate?student_id={tunde_id}&amp;purpose=PICKUP" not in tunde_detail_html
    assert f"/parent/qr/generate?student_id={tunde_id}&purpose=PICKUP" not in tunde_detail_html
    assert 'title="Child has not arrived on campus yet; pick-up pass disabled"' in tunde_detail_html


def test_collector_name_displayed_in_child_attendance_history_and_dashboard(client: TestClient):
    """Verify the verified collector name displays in child attendance history, parent dashboard, and history feed."""
    client.post(
        "/auth/login",
        json={"email": "funke.adeyemi@example.ng", "password": "Password123!"}
    )

    from app.models.attendance import PickupRecord
    db: Session = SessionLocal()
    try:
        femi = db.query(Student).filter(Student.admission_number == "GWA/2026/002").first()
        chioma = db.query(Student).filter(Student.admission_number == "GWA/2026/001").first()
        assert femi is not None and chioma is not None
        femi_id = femi.id
        chioma_id = chioma.id
        pickup_rec = db.query(PickupRecord).filter(PickupRecord.student_id == femi_id).first()
        assert pickup_rec is not None and pickup_rec.collector and pickup_rec.collector.user
        expected_collector = pickup_rec.collector.user.full_name
    finally:
        db.close()

    # 1. Parent dashboard shows collector name for picked-up child
    dash_resp = client.get("/parent/dashboard")
    assert dash_resp.status_code == 200
    assert f"by <strong>{expected_collector}</strong>" in dash_resp.text

    # 2. Child attendance history JSON & HTML show pickup_collector cleanly
    detail_json = client.get(f"/parent/children/{femi_id}", headers={"Accept": "application/json"}).json()
    picked_rows = [r for r in detail_json["history"] if r["status"] == "PICKED_UP"]
    assert len(picked_rows) >= 1
    assert picked_rows[0]["pickup_collector"] == expected_collector

    detail_html = client.get(f"/parent/children/{femi_id}")
    assert detail_html.status_code == 200
    assert expected_collector in detail_html.text

    # On-campus child without pickup must NOT render empty "Collector:" label
    chioma_detail_html = client.get(f"/parent/children/{chioma_id}")
    assert chioma_detail_html.status_code == 200
    assert "Collector:" not in chioma_detail_html.text

    # 3. Transaction history page & JSON include collector name on PICKUP entries
    hist_json = client.get("/parent/history", headers={"Accept": "application/json"}).json()
    pickup_feed = [item for item in hist_json if item["type"] == "PICKUP"]
    assert len(pickup_feed) >= 1
    assert pickup_feed[0]["collector_name"] == expected_collector

    hist_html = client.get("/parent/history")
    assert hist_html.status_code == 200
    assert expected_collector in hist_html.text


