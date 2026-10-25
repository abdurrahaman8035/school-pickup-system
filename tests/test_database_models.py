"""Automated tests for database models, constraints, and multi-tenant integrity."""

from datetime import date, datetime, timedelta, timezone
import hashlib
import secrets
import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.models import (
    School,
    User,
    UserRole,
    Student,
    ClassGroup,
    ParentProfile,
    StudentGuardian,
    GuardianRelationshipType,
    QRPass,
    QRPassPurpose,
    QRPassStatus,
    ArrivalRecord,
    ArrivalStatus,
    PickupRecord,
    PickupVerificationOutcome,
    AuditLog,
)
from app.security.hashing import hash_password, verify_password


@pytest.fixture
def db_session():
    """Provide a transactional database session for each test that rolls back changes."""
    session: Session = SessionLocal()
    try:
        yield session
    finally:
        session.rollback()
        session.close()


def test_password_hashing_argon2():
    """Verify Argon2id password hashing and verification."""
    password = "SecurePassword123!"
    hashed = hash_password(password)

    assert hashed.startswith("$argon2id$")
    assert verify_password(password, hashed) is True
    assert verify_password("WrongPassword!", hashed) is False


def test_school_creation_and_query(db_session: Session):
    """Verify school entity can be persisted and retrieved."""
    unique_code = f"TEST-SCH-{secrets.token_hex(4).upper()}"
    school = School(
        name="Test Academy",
        code=unique_code,
        contact_email="test@academy.ng",
        timezone="Africa/Lagos",
        is_active=True
    )
    db_session.add(school)
    db_session.commit()

    retrieved = db_session.query(School).filter_by(code=unique_code).first()
    assert retrieved is not None
    assert retrieved.name == "Test Academy"
    assert retrieved.timezone == "Africa/Lagos"


def test_unique_admission_per_school_allows_cross_school_duplicate(db_session: Session):
    """
    Verify multi-tenant isolation on student admission numbers:
    Two DIFFERENT schools CAN have the same admission number (e.g. 'ADM-001'),
    but the SAME school CANNOT have duplicate admission numbers.
    """
    code_a = f"SCH-A-{secrets.token_hex(3).upper()}"
    code_b = f"SCH-B-{secrets.token_hex(3).upper()}"
    school_a = School(name="School A", code=code_a, contact_email="a@sch.ng")
    school_b = School(name="School B", code=code_b, contact_email="b@sch.ng")
    db_session.add_all([school_a, school_b])
    db_session.commit()

    # Same admission number 'ADM-001' across both schools must succeed
    student_a = Student(
        school_id=school_a.id,
        admission_number="ADM-001",
        first_name="Student",
        last_name="A",
        is_active=True
    )
    student_b = Student(
        school_id=school_b.id,
        admission_number="ADM-001",
        first_name="Student",
        last_name="B",
        is_active=True
    )
    db_session.add_all([student_a, student_b])
    db_session.commit()
    assert student_a.id != student_b.id

    # Attempting to add duplicate 'ADM-001' within school_a must fail with IntegrityError
    duplicate_in_a = Student(
        school_id=school_a.id,
        admission_number="ADM-001",
        first_name="Duplicate",
        last_name="A",
        is_active=True
    )
    db_session.add(duplicate_in_a)
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


def test_guardian_authorization_time_checks(db_session: Session):
    """Verify StudentGuardian model correctly evaluates active time windows."""
    school = db_session.query(School).first()
    assert school is not None

    student = db_session.query(Student).filter_by(school_id=school.id).first()
    assert student is not None

    parent_profile = db_session.query(ParentProfile).first()
    assert parent_profile is not None

    now = datetime.now(timezone.utc)

    # 1. Active authorization with no expiry
    link_active = StudentGuardian(
        school_id=school.id,
        student_id=student.id,
        parent_id=parent_profile.id,
        relationship_type=GuardianRelationshipType.MOTHER,
        can_pickup=True,
        is_active=True
    )
    assert link_active.is_currently_authorized_for_pickup(now) is True

    # 2. Deactivated link
    link_active.is_active = False
    assert link_active.is_currently_authorized_for_pickup(now) is False
    link_active.is_active = True

    # 3. can_pickup set to False
    link_active.can_pickup = False
    assert link_active.is_currently_authorized_for_pickup(now) is False
    link_active.can_pickup = True

    # 4. Expired window (valid_until in the past)
    link_active.valid_until = now - timedelta(hours=1)
    assert link_active.is_currently_authorized_for_pickup(now) is False

    # 5. Future window (valid_from in the future)
    link_active.valid_until = None
    link_active.valid_from = now + timedelta(hours=2)
    assert link_active.is_currently_authorized_for_pickup(now) is False


def test_qr_pass_token_hashing_and_lifecycle(db_session: Session):
    """Verify that QRPass records store SHA-256 hashes and validate lifecycle states."""
    school = db_session.query(School).first()
    student = db_session.query(Student).filter_by(school_id=school.id).first()
    parent = db_session.query(ParentProfile).first()

    raw_token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()

    now = datetime.now(timezone.utc)
    qr_pass = QRPass(
        school_id=school.id,
        student_id=student.id,
        parent_id=parent.id,
        purpose=QRPassPurpose.PICKUP,
        token_hash=token_hash,
        status=QRPassStatus.ACTIVE,
        expires_at=now + timedelta(minutes=2)
    )
    db_session.add(qr_pass)
    db_session.commit()

    # Verify pass is valid right now
    assert qr_pass.is_valid_now(now) is True

    # Verify pass is invalid after expiration
    assert qr_pass.is_valid_now(now + timedelta(minutes=3)) is False

    # Verify USED or REVOKED status invalidates pass immediately
    qr_pass.status = QRPassStatus.USED
    assert qr_pass.is_valid_now(now) is False

    qr_pass.status = QRPassStatus.REVOKED
    assert qr_pass.is_valid_now(now) is False


def test_duplicate_arrival_prevention(db_session: Session):
    """
    Verify that a student cannot have more than one ArrivalRecord on the same calendar date,
    enforcing atomic attendance integrity.
    """
    school = db_session.query(School).first()
    student = db_session.query(Student).filter_by(school_id=school.id).first()
    staff = db_session.query(User).filter_by(school_id=school.id, role=UserRole.STAFF).first()

    test_date = date.today() + timedelta(days=secrets.randbelow(10000) + 1000)

    arrival1 = ArrivalRecord(
        school_id=school.id,
        student_id=student.id,
        arrival_date=test_date,
        arrival_time=datetime.now(timezone.utc),
        staff_id=staff.id,
        status=ArrivalStatus.ON_CAMPUS
    )
    db_session.add(arrival1)
    db_session.commit()

    # Attempt second arrival on same date for same student
    arrival2 = ArrivalRecord(
        school_id=school.id,
        student_id=student.id,
        arrival_date=test_date,
        arrival_time=datetime.now(timezone.utc),
        staff_id=staff.id,
        status=ArrivalStatus.ON_CAMPUS
    )
    db_session.add(arrival2)
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    # Cleanup
    db_session.delete(arrival1)
    db_session.commit()


def test_pickup_record_completes_arrival_session(db_session: Session):
    """Verify PickupRecord correctly links to and completes an ArrivalRecord."""
    school = db_session.query(School).first()
    student = db_session.query(Student).filter_by(school_id=school.id).first()
    staff = db_session.query(User).filter_by(school_id=school.id, role=UserRole.STAFF).first()
    parent = db_session.query(ParentProfile).first()

    test_date = date.today() + timedelta(days=secrets.randbelow(10000) + 2000)
    arrival = ArrivalRecord(
        school_id=school.id,
        student_id=student.id,
        arrival_date=test_date,
        arrival_time=datetime.now(timezone.utc),
        staff_id=staff.id,
        status=ArrivalStatus.ON_CAMPUS
    )
    db_session.add(arrival)
    db_session.commit()

    pickup = PickupRecord(
        school_id=school.id,
        student_id=student.id,
        arrival_id=arrival.id,
        collector_parent_id=parent.id,
        pickup_time=datetime.now(timezone.utc),
        staff_id=staff.id,
        verification_outcome=PickupVerificationOutcome.VERIFIED_GUARDIAN
    )
    db_session.add(pickup)
    db_session.commit()

    # Assert relations
    assert arrival.pickup_record is not None
    assert arrival.pickup_record.id == pickup.id
    assert pickup.arrival_record.id == arrival.id

    # Verify that a second pickup cannot be created for the same arrival_id
    duplicate_pickup = PickupRecord(
        school_id=school.id,
        student_id=student.id,
        arrival_id=arrival.id,
        collector_parent_id=parent.id,
        pickup_time=datetime.now(timezone.utc),
        staff_id=staff.id,
        verification_outcome=PickupVerificationOutcome.VERIFIED_GUARDIAN
    )
    db_session.add(duplicate_pickup)
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    # Cleanup
    db_session.delete(pickup)
    db_session.delete(arrival)
    db_session.commit()


def test_audit_log_persists_event(db_session: Session):
    """Verify AuditLog persists actions with UTC timestamp and JSON details."""
    admin = db_session.query(User).filter_by(role=UserRole.SUPER_ADMIN).first()

    audit = AuditLog(
        school_id=None,
        actor_user_id=admin.id if admin else None,
        event_type="SECURITY_TEST_EVENT",
        target_type="System",
        target_id="1",
        ip_address="127.0.0.1",
        details_json='{"test_key": "test_value"}'
    )
    db_session.add(audit)
    db_session.commit()

    retrieved = db_session.query(AuditLog).filter_by(event_type="SECURITY_TEST_EVENT").first()
    assert retrieved is not None
    assert retrieved.target_type == "System"
    assert "test_key" in retrieved.details_json
    assert retrieved.created_at is not None
