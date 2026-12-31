"""Automated tests for Pickup Management, guardian verification, release confirmation, and emergency overrides."""

from datetime import date
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.models.student import Student, StudentGuardian
from app.models.user import User, ParentProfile
from app.models.attendance import ArrivalRecord, ArrivalStatus, PickupRecord, PickupVerificationOutcome
from app.models.qr_pass import QRPass, QRPassStatus


def test_pickup_requires_student_on_campus(client: TestClient):
    """Pickup cannot proceed if student has not arrived or is not ON_CAMPUS."""
    client.post(
        "/auth/login",
        json={"email": "teacher.ade@greenwood.edu.ng", "password": "Password123!"}
    )

    db: Session = SessionLocal()
    # Tunde Bakare - ensure no arrival record exists today
    tunde = db.query(Student).filter(Student.admission_number == "GWA/2026/003").first()
    tunde_id = tunde.id
    tunde_arrs = db.query(ArrivalRecord).filter(
        ArrivalRecord.student_id == tunde_id,
        ArrivalRecord.arrival_date == date.today()
    ).all()
    for arr in tunde_arrs:
        db.query(PickupRecord).filter(PickupRecord.arrival_id == arr.id).delete()
        db.delete(arr)
    db.commit()

    parent_profile = db.query(ParentProfile).join(User).filter(User.email == "babatunde.bakare@example.ng").first()
    parent_id = parent_profile.id
    db.close()

    resp = client.post(
        "/staff/pickups/confirm",
        json={
            "student_id": tunde_id,
            "parent_profile_id": parent_id,
            "notes": "Attempting departure before arrival"
        }
    )
    assert resp.status_code == 400
    assert "Child must be checked in before departure" in resp.json()["detail"]


def test_authorized_guardian_pickup_success(client: TestClient):
    """
    CRITICAL RELEASE WORKFLOW:
    Staff verifies and releases an ON_CAMPUS student to an authorized guardian.
    Arrival is completed, QR pass is consumed, and Verified Pickup Record is committed.
    """
    db: Session = SessionLocal()
    chioma = db.query(Student).filter(Student.admission_number == "GWA/2026/001").first()
    chioma_id = chioma.id
    funke_profile = db.query(ParentProfile).join(User).filter(User.email == "funke.adeyemi@example.ng").first()
    funke_profile_id = funke_profile.id
    staff_user = db.query(User).filter(User.email == "teacher.ade@greenwood.edu.ng").first()

    # Ensure Chioma is currently ON_CAMPUS today
    today = date.today()
    arrival = db.query(ArrivalRecord).filter(
        ArrivalRecord.student_id == chioma_id,
        ArrivalRecord.arrival_date == today
    ).first()

    if not arrival:
        arrival = ArrivalRecord(
            school_id=chioma.school_id,
            student_id=chioma_id,
            arrival_date=today,
            staff_id=staff_user.id,
            status=ArrivalStatus.ON_CAMPUS
        )
        db.add(arrival)
    else:
        arrival.status = ArrivalStatus.ON_CAMPUS
        # Delete any existing pickup record for clean test state
        if arrival.pickup_record:
            db.delete(arrival.pickup_record)

    db.commit()
    db.close()

    # 1. Funke generates PICKUP pass
    client.post(
        "/auth/login",
        json={"email": "funke.adeyemi@example.ng", "password": "Password123!"}
    )
    gen_resp = client.post(
        "/parent/qr/generate",
        json={"student_id": chioma_id, "purpose": "PICKUP"}
    )
    assert gen_resp.status_code == 200
    pass_id = gen_resp.json()["id"]

    # 2. Staff completes verified release
    client.get("/auth/logout")
    client.post(
        "/auth/login",
        json={"email": "teacher.ade@greenwood.edu.ng", "password": "Password123!"}
    )

    pickup_resp = client.post(
        "/staff/pickups/confirm",
        json={
            "student_id": chioma_id,
            "parent_profile_id": funke_profile_id,
            "qr_pass_id": pass_id,
            "notes": "Verified mother Funke in person with QR pass"
        }
    )
    assert pickup_resp.status_code == 200
    pdata = pickup_resp.json()
    assert pdata["student_name"] == "Chioma Adeyemi"
    assert pdata["verification_outcome"] == "VERIFIED_GUARDIAN"

    # 3. Verify Database State
    db = SessionLocal()
    try:
        # ArrivalRecord status transitioned to PICKED_UP
        upd_arrival = db.query(ArrivalRecord).filter(
            ArrivalRecord.student_id == chioma_id,
            ArrivalRecord.arrival_date == today
        ).first()
        status_val = upd_arrival.status.value if hasattr(upd_arrival.status, "value") else str(upd_arrival.status)
        assert status_val == "PICKED_UP"

        # Pass marked USED
        upd_pass = db.query(QRPass).filter(QRPass.id == pass_id).first()
        pass_status = upd_pass.status.value if hasattr(upd_pass.status, "value") else str(upd_pass.status)
        assert pass_status == "USED"

        # Verified Pickup & Release record committed
        pickup_rec = db.query(PickupRecord).filter(
            PickupRecord.student_id == chioma_id,
        ).order_by(PickupRecord.id.desc()).first()
        assert pickup_rec is not None
        assert pickup_rec.verification_outcome == PickupVerificationOutcome.VERIFIED_GUARDIAN
    finally:
        db.close()


def test_unauthorized_guardian_pickup_rejected(client: TestClient):
    """Pickup is strictly rejected if collector does not have can_pickup authorization."""
    client.post(
        "/auth/login",
        json={"email": "teacher.ade@greenwood.edu.ng", "password": "Password123!"}
    )

    db: Session = SessionLocal()
    chioma = db.query(Student).filter(Student.admission_number == "GWA/2026/001").first()
    chioma_id = chioma.id

    # Babatunde Bakare is NOT authorized for Chioma Adeyemi
    babatunde = db.query(ParentProfile).join(User).filter(User.email == "babatunde.bakare@example.ng").first()
    babatunde_id = babatunde.id
    db.close()

    resp = client.post(
        "/staff/pickups/confirm",
        json={
            "student_id": chioma_id,
            "parent_profile_id": babatunde_id,
            "notes": "Unauthorized pickup attempt"
        }
    )
    assert resp.status_code == 403
    assert "NOT authorized to pick up" in resp.json()["detail"]


def test_emergency_override_pickup_workflow(client: TestClient):
    """
    Emergency override release requires Administrator sign-off and detailed notes.
    """
    db: Session = SessionLocal()
    femi = db.query(Student).filter(Student.admission_number == "GWA/2026/002").first()
    femi_id = femi.id
    admin_user = db.query(User).filter(User.email == "admin@greenwood.edu.ng").first()
    admin_id = admin_user.id
    staff_user = db.query(User).filter(User.email == "teacher.ade@greenwood.edu.ng").first()

    today = date.today()
    # Ensure Femi is ON_CAMPUS
    arr = db.query(ArrivalRecord).filter(
        ArrivalRecord.student_id == femi_id,
        ArrivalRecord.arrival_date == today
    ).first()
    if not arr:
        arr = ArrivalRecord(
            school_id=femi.school_id,
            student_id=femi_id,
            arrival_date=today,
            staff_id=staff_user.id,
            status=ArrivalStatus.ON_CAMPUS
        )
        db.add(arr)
    else:
        arr.status = ArrivalStatus.ON_CAMPUS
        if arr.pickup_record:
            db.delete(arr.pickup_record)
    db.commit()
    db.close()

    # Staff performs emergency release with admin approval
    client.post(
        "/auth/login",
        json={"email": "teacher.ade@greenwood.edu.ng", "password": "Password123!"}
    )

    override_resp = client.post(
        "/staff/pickups/emergency-override",
        json={
            "student_id": femi_id,
            "collector_name": "Pastor Ezekiel Okon",
            "collector_phone": "+2348039998877",
            "reason": "Family emergency verified via direct phone call by School Administrator Folashade Alabi",
            "approver_admin_user_id": admin_id
        }
    )
    assert override_resp.status_code == 200
    odata = override_resp.json()
    assert odata["verification_outcome"] == "EMERGENCY_OVERRIDE"
    assert "Pastor Ezekiel Okon" in odata["collector_name"]

    # Verify PickupRecord (Verified Pickup & Release Audit)
    db = SessionLocal()
    try:
        pickup_rec = db.query(PickupRecord).filter(
            PickupRecord.student_id == femi_id,
        ).order_by(PickupRecord.id.desc()).first()
        assert pickup_rec is not None
        assert pickup_rec.verification_outcome == PickupVerificationOutcome.EMERGENCY_OVERRIDE
        assert "Pastor Ezekiel Okon" in pickup_rec.notes
    finally:
        db.close()
