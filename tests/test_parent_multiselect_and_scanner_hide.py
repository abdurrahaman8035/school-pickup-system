"""Automated test suite for Staff Scanner Camera Hide on Verification & Parent Multi-Child / Sibling Selection."""

import pytest
from datetime import datetime, timezone, date
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.models.student import Student
from app.models.user import User, ParentProfile
from app.models.qr_pass import QRPass, QRPassStatus


def test_staff_scanner_viewport_hiding_elements(client: TestClient):
    """Verify that staff scanner HTML template contains #scannerViewportSection and hiding/resuming hooks."""
    # Login as gate staff (teacher Ade)
    client.post(
        "/auth/login",
        json={"email": "teacher.ade@greenwood.edu.ng", "password": "Password123!"}
    )

    # 1. Drop-Off Scanner
    drop_resp = client.get("/staff/scanner/dropoff")
    assert drop_resp.status_code == 200
    assert 'id="scannerViewportSection"' in drop_resp.text
    assert 'scannerViewportSection' in drop_resp.text
    assert 'classList.add(\'d-none\')' in drop_resp.text or 'classList.add("d-none")' in drop_resp.text
    assert 'classList.remove(\'d-none\')' in drop_resp.text or 'classList.remove("d-none")' in drop_resp.text

    # 2. Pick-Up Scanner
    pick_resp = client.get("/staff/scanner/pickup")
    assert pick_resp.status_code == 200
    assert 'id="scannerViewportSection"' in pick_resp.text
    assert 'btnConfirmPickup' in pick_resp.text
    assert 'pickupCollectorPhoto' in pick_resp.text


def test_parent_dashboard_multiselect_toolbar_and_checkboxes(client: TestClient):
    """Verify that parent with multiple children sees multi-select toolbar, select all checkbox, and batch actions."""
    # Login as Mrs. Funke Adeyemi (has Chioma and Femi)
    client.post(
        "/auth/login",
        json={"email": "funke.adeyemi@example.ng", "password": "Password123!"}
    )

    resp = client.get("/parent/dashboard")
    assert resp.status_code == 200
    content = resp.text

    # Check batch selection bar elements
    assert 'id="batchSelectionBar"' in content
    assert 'id="selectAllChildren"' in content
    assert 'id="btnBatchDropoff"' in content
    assert 'id="btnBatchPickup"' in content
    assert 'child-select-checkbox' in content
    assert 'Select All Children' in content


def test_parent_qr_one_qr_code_for_all_selected_children(client: TestClient):
    """
    Verify that parent generates ONE single QR code for all selected children:
    - No 'Tap to Switch' or sibling tabs
    - Displays all selected children's names together on the pass
    - Contains exactly one QR code
    """
    client.post(
        "/auth/login",
        json={"email": "funke.adeyemi@example.ng", "password": "Password123!"}
    )

    db: Session = SessionLocal()
    try:
        from app.models.attendance import ArrivalRecord, ArrivalStatus, PickupRecord
        today = date.today()
        chioma = db.query(Student).filter(Student.admission_number == "GWA/2026/001").first()
        femi = db.query(Student).filter(Student.admission_number == "GWA/2026/002").first()
        assert chioma is not None
        assert femi is not None
        c_id, f_id = chioma.id, femi.id

        # Clean any today's pickups so neither child is marked PICKED_UP
        for sid in [c_id, f_id]:
            arrs = db.query(ArrivalRecord).filter(
                ArrivalRecord.student_id == sid,
                ArrivalRecord.arrival_date == today
            ).all()
            for arr in arrs:
                if arr.status == ArrivalStatus.PICKED_UP:
                    arr.status = ArrivalStatus.ON_CAMPUS
                db.query(PickupRecord).filter(PickupRecord.arrival_id == arr.id).delete()
        db.commit()
    finally:
        db.close()

    # Request pass for both selected children
    resp = client.get(f"/parent/qr/generate?student_ids={c_id},{f_id}&purpose=PICKUP")
    assert resp.status_code == 200
    content = resp.text

    # Both children names should be indicated on the single pass
    assert chioma.full_name in content
    assert femi.full_name in content
    assert "Multi-Child Pass" in content
    assert "Chioma Adeyemi &amp; Femi Adeyemi" in content or "Chioma Adeyemi & Femi Adeyemi" in content

    # NO Sibling Passes (Tap to Switch) tabs
    assert 'sibling-tab-btn' not in content
    assert 'siblingPassTabs' not in content
    assert 'Tap to Switch' not in content

    # Exactly one QR code display container
    assert 'id="qrContainer"' in content
    assert 'id="qrImage"' in content


def test_scanner_verifies_all_selected_children_from_one_qr_code(client: TestClient):
    """Verify that gate staff scanning the one QR code verifies and releases all selected children at once."""
    # 1. Parent generates ONE pass for both children
    client.post(
        "/auth/login",
        json={"email": "funke.adeyemi@example.ng", "password": "Password123!"}
    )

    db: Session = SessionLocal()
    try:
        from datetime import date
        from app.models.attendance import ArrivalRecord, ArrivalStatus
        today = date.today()

        chioma = db.query(Student).filter(Student.admission_number == "GWA/2026/001").first()
        femi = db.query(Student).filter(Student.admission_number == "GWA/2026/002").first()
        c_id, f_id = chioma.id, femi.id

        # Ensure both students are recorded ON_CAMPUS today for pickup eligibility
        for st in [chioma, femi]:
            arr = db.query(ArrivalRecord).filter(
                ArrivalRecord.student_id == st.id,
                ArrivalRecord.arrival_date == today
            ).first()
            if not arr:
                arr = ArrivalRecord(
                    school_id=st.school_id,
                    student_id=st.id,
                    arrival_date=today,
                    arrival_time=datetime.now(timezone.utc),
                    status=ArrivalStatus.ON_CAMPUS
                )
                db.add(arr)
            else:
                arr.status = ArrivalStatus.ON_CAMPUS
                from app.models.attendance import PickupRecord
                db.query(PickupRecord).filter(PickupRecord.arrival_id == arr.id).delete()
        db.commit()
    finally:
        db.close()

    json_resp = client.get(
        f"/parent/qr/generate?student_ids={c_id},{f_id}&purpose=PICKUP",
        headers={"Accept": "application/json"}
    )
    assert json_resp.status_code == 200
    pass_data = json_resp.json()
    raw_token = pass_data["raw_token"]
    qr_pass_id = pass_data["id"]

    # 2. Staff logs in and validates the scanned QR code
    client.get("/auth/logout")
    client.post(
        "/auth/login",
        json={"email": "teacher.ade@greenwood.edu.ng", "password": "Password123!"}
    )

    val_resp = client.post(
        "/api/scanner/validate",
        json={
            "payload": f"SPQR:PICKUP:{raw_token}",
            "expected_purpose": "PICKUP"
        }
    )
    assert val_resp.status_code == 200
    val_data = val_resp.json()
    assert val_data["is_valid"] is True
    assert "Chioma Adeyemi" in val_data["student_name"]
    assert "Femi Adeyemi" in val_data["student_name"]
    assert len(val_data["students"]) == 2

    # 3. Staff confirms release -> releases primary and additional sibling in single action
    conf_resp = client.post(
        "/staff/pickups/confirm",
        json={
            "student_id": c_id,
            "parent_profile_id": val_data["parent_id"],
            "qr_pass_id": qr_pass_id,
            "notes": "Gate departure verified via unified multi-child QR pass"
        }
    )
    assert conf_resp.status_code == 200

    # Verify pass is now marked USED
    db = SessionLocal()
    try:
        qr = db.query(QRPass).filter(QRPass.id == qr_pass_id).first()
        assert qr.status == QRPassStatus.USED
    finally:
        db.close()


def test_parent_cannot_batch_generate_unrelated_child(client: TestClient):
    """Verify parent cannot include unrelated children in batch pass generation."""
    client.post(
        "/auth/login",
        json={"email": "funke.adeyemi@example.ng", "password": "Password123!"}
    )

    db: Session = SessionLocal()
    try:
        chioma = db.query(Student).filter(Student.admission_number == "GWA/2026/001").first()
        tunde = db.query(Student).filter(Student.admission_number == "GWA/2026/003").first()
        c_id, t_id = chioma.id, tunde.id
    finally:
        db.close()

    # Attempt to include Tunde (who is Babatunde Bakare's child)
    resp = client.get(f"/parent/qr/generate?student_ids={c_id},{t_id}&purpose=PICKUP")
    assert resp.status_code == 403
    assert "approved guardian link" in resp.json()["detail"]


def test_multi_child_pass_excludes_already_dropped_or_picked_children(client: TestClient):
    """
    Verify:
    1. For DROP_OFF: a child who is already on campus or picked up is excluded right from selection and backend.
    2. For PICKUP: a child who is already picked up is excluded right from selection and backend.
    3. Selection interface displays badges ('Already Dropped Off', 'Already Picked Up') and data attributes.
    """
    from app.models.attendance import ArrivalRecord, ArrivalStatus, PickupRecord, PickupVerificationOutcome
    today = date.today()

    client.post(
        "/auth/login",
        json={"email": "funke.adeyemi@example.ng", "password": "Password123!"}
    )

    db: Session = SessionLocal()
    try:
        chioma = db.query(Student).filter(Student.admission_number == "GWA/2026/001").first()
        femi = db.query(Student).filter(Student.admission_number == "GWA/2026/002").first()
        c_id, f_id = chioma.id, femi.id

        # Setup 1: Chioma is ON_CAMPUS (already dropped off), Femi is NOT_ARRIVED
        arr_c = db.query(ArrivalRecord).filter(
            ArrivalRecord.student_id == c_id,
            ArrivalRecord.arrival_date == today
        ).first()
        if not arr_c:
            arr_c = ArrivalRecord(
                school_id=chioma.school_id,
                student_id=c_id,
                arrival_date=today,
                arrival_time=datetime.now(timezone.utc),
                status=ArrivalStatus.ON_CAMPUS
            )
            db.add(arr_c)
        else:
            arr_c.status = ArrivalStatus.ON_CAMPUS
            db.query(PickupRecord).filter(PickupRecord.arrival_id == arr_c.id).delete()

        # Femi has no arrival today (NOT_ARRIVED)
        arr_f = db.query(ArrivalRecord).filter(
            ArrivalRecord.student_id == f_id,
            ArrivalRecord.arrival_date == today
        ).first()
        if arr_f:
            db.query(PickupRecord).filter(PickupRecord.arrival_id == arr_f.id).delete()
            db.delete(arr_f)

        db.commit()
    finally:
        db.close()

    # Verify Dashboard Selection Interface reflects Chioma as Already Dropped Off
    dash_resp = client.get("/parent/dashboard")
    assert dash_resp.status_code == 200
    dash_html = dash_resp.text
    assert 'data-can-drop="0"' in dash_html  # Chioma cannot drop
    assert 'data-can-drop="1"' in dash_html  # Femi can drop
    assert "Already Dropped Off" in dash_html

    # Request Drop-Off for both children
    drop_resp = client.get(
        f"/parent/qr/generate?student_ids={c_id},{f_id}&purpose=DROP_OFF",
        headers={"Accept": "application/json"}
    )
    assert drop_resp.status_code == 200
    drop_data = drop_resp.json()
    # Chioma was already dropped off, so she must be EXCLUDED from the drop-off pass
    assert drop_data["student_id"] == f_id
    assert drop_data["student_name"] == femi.full_name
    assert chioma.full_name not in drop_data["student_name"]

    # Setup 2: Chioma is PICKED_UP (already picked up today), Femi is ON_CAMPUS
    db2 = SessionLocal()
    try:
        arr_c2 = db2.query(ArrivalRecord).filter(
            ArrivalRecord.student_id == c_id,
            ArrivalRecord.arrival_date == today
        ).first()
        arr_c2.status = ArrivalStatus.PICKED_UP
        if not arr_c2.pickup_record:
            pk = PickupRecord(
                school_id=chioma.school_id,
                student_id=c_id,
                arrival_id=arr_c2.id,
                collector_parent_id=1,
                pickup_time=datetime.now(timezone.utc),
                staff_id=1,
                verification_outcome=PickupVerificationOutcome.VERIFIED_GUARDIAN
            )
            db2.add(pk)

        arr_f2 = db2.query(ArrivalRecord).filter(
            ArrivalRecord.student_id == f_id,
            ArrivalRecord.arrival_date == today
        ).first()
        if not arr_f2:
            arr_f2 = ArrivalRecord(
                school_id=femi.school_id,
                student_id=f_id,
                arrival_date=today,
                arrival_time=datetime.now(timezone.utc),
                staff_id=1,
                status=ArrivalStatus.ON_CAMPUS
            )
            db2.add(arr_f2)
        else:
            arr_f2.status = ArrivalStatus.ON_CAMPUS
            arr_f2.staff_id = 1
            db2.query(PickupRecord).filter(PickupRecord.arrival_id == arr_f2.id).delete()
        db2.commit()
    finally:
        db2.close()

    # Verify Dashboard Selection Interface reflects Chioma as Already Picked Up
    dash_resp2 = client.get("/parent/dashboard")
    assert dash_resp2.status_code == 200
    assert "Already Picked Up" in dash_resp2.text

    # Request Pick-Up for both children
    pick_resp = client.get(
        f"/parent/qr/generate?student_ids={c_id},{f_id}&purpose=PICKUP",
        headers={"Accept": "application/json"}
    )
    assert pick_resp.status_code == 200
    pick_data = pick_resp.json()
    # Chioma was already picked up, so she must be EXCLUDED from the pick-up pass
    assert pick_data["student_id"] == f_id
    assert pick_data["student_name"] == femi.full_name
    assert chioma.full_name not in pick_data["student_name"]


def test_qr_display_shows_only_children_full_names_and_classes(client: TestClient):
    """Verify QR display shows only children full names and classes to avoid scrolling."""
    today = date.today()
    client.post(
        "/auth/login",
        json={"email": "funke.adeyemi@example.ng", "password": "Password123!"}
    )

    db: Session = SessionLocal()
    try:
        from app.models.attendance import ArrivalRecord, ArrivalStatus, PickupRecord
        chioma = db.query(Student).filter(Student.admission_number == "GWA/2026/001").first()
        femi = db.query(Student).filter(Student.admission_number == "GWA/2026/002").first()
        c_id, f_id = chioma.id, femi.id
        c_name = chioma.full_name
        f_name = femi.full_name
        c_class = chioma.class_group.name if chioma.class_group else "General"
        f_class = femi.class_group.name if femi.class_group else "General"

        # Clean prior pickups for both
        for sid in [c_id, f_id]:
            arrs = db.query(ArrivalRecord).filter(
                ArrivalRecord.student_id == sid,
                ArrivalRecord.arrival_date == today
            ).all()
            for arr in arrs:
                if arr.status == ArrivalStatus.PICKED_UP:
                    arr.status = ArrivalStatus.ON_CAMPUS
                db.query(PickupRecord).filter(PickupRecord.arrival_id == arr.id).delete()
        db.commit()
    finally:
        db.close()

    # 1. Multi-child view
    resp = client.get(f"/parent/qr/generate?student_ids={c_id},{f_id}&purpose=PICKUP")
    assert resp.status_code == 200
    html = resp.text

    assert 'id="passChildrenInfo"' in html
    assert 'id="studentNameHeader"' in html
    assert c_name in html
    assert f_name in html
    assert c_class in html
    assert f_class in html
    # Admission numbers and school names are excluded from the compact children header
    assert 'id="studentAdmissionBadge"' not in html
    assert 'id="studentSchoolName"' not in html
    assert 'id="qrContainer"' in html
    assert 'id="qrImage"' in html

