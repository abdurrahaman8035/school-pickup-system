"""Automated tests for Class Teacher Dashboard (Pupils list, Daily Attendance, and Pickup Alerts)."""

from datetime import date, datetime, timezone
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.models.school import School
from app.models.student import Student, ClassGroup, StudentGuardian, GuardianRelationshipType
from app.models.user import User, UserRole, StaffProfile, ParentProfile
from app.models.attendance import ArrivalRecord, ArrivalStatus, PickupRecord, PickupVerificationOutcome
from app.models.gate_alert import GateAlert
from app.security.hashing import hash_password
from app.services.guardian_service import GuardianService


@pytest.fixture(autouse=True)
def clean_test_data():
    """Ensure clean state for test teacher, student, and alerts before each test."""
    db: Session = SessionLocal()
    try:
        db.query(GateAlert).delete()
        test_emails = [
            "teacher.dashboard@greenwood.sch.ng",
            "parent.testchild@greenwood.sch.ng"
        ]
        users = db.query(User).filter(User.email.in_(test_emails)).all()
        for u in users:
            if u.staff_profile:
                db.delete(u.staff_profile)
            if u.parent_profile:
                db.delete(u.parent_profile)
            db.delete(u)
        db.commit()
    finally:
        db.close()


def test_unauthenticated_access_redirects(client: TestClient):
    """Unauthenticated access to teacher dashboard redirects to login."""
    resp = client.get("/staff/teacher-dashboard", follow_redirects=False)
    assert resp.status_code in (302, 303, 401)


def test_teacher_dashboard_with_assigned_class(client: TestClient):
    """Staff member assigned to a classroom sees their pupils and attendance metrics."""
    db: Session = SessionLocal()
    school = db.query(School).first()
    classes = db.query(ClassGroup).filter(ClassGroup.school_id == school.id).all()
    assigned_class = classes[0]

    # Create teacher user
    teacher = User(
        school_id=school.id,
        email="teacher.dashboard@greenwood.sch.ng",
        first_name="Chidi",
        last_name="Okafor",
        hashed_password=hash_password("Password123!"),
        role=UserRole.STAFF,
        is_active=True
    )
    db.add(teacher)
    db.commit()
    db.refresh(teacher)

    staff_prof = StaffProfile(
        user_id=teacher.id,
        can_scan_qr=True,
        can_manual_release=True,
        assigned_class_id=assigned_class.id
    )
    db.add(staff_prof)
    db.commit()

    # Query pupils in assigned class
    class_students = db.query(Student).filter(
        Student.school_id == school.id,
        Student.class_group_id == assigned_class.id,
        Student.is_active == True
    ).all()
    db.close()

    # 1. Login as teacher
    login_resp = client.post(
        "/auth/login",
        json={"email": "teacher.dashboard@greenwood.sch.ng", "password": "Password123!"}
    )
    assert login_resp.status_code == 200

    # 2. Access dashboard as JSON API
    json_resp = client.get(
        "/staff/teacher-dashboard",
        headers={"Accept": "application/json"}
    )
    assert json_resp.status_code == 200
    data = json_resp.json()
    assert data["class_id"] == assigned_class.id
    assert data["class_name"] == assigned_class.name
    assert "metrics" in data
    assert "pupils" in data
    assert data["metrics"]["total_pupils"] == len(class_students)

    # 3. Access HTML view
    html_resp = client.get("/staff/teacher-dashboard")
    assert html_resp.status_code == 200
    assert "Class Teacher Dashboard" in html_resp.text
    assert assigned_class.name in html_resp.text
    assert "Pupils &amp; Attendance Roster" in html_resp.text or "Pupils & Attendance Roster" in html_resp.text


def test_teacher_dashboard_pupil_attendance_and_pickup_status(client: TestClient):
    """Pupil roster reflects accurate attendance (On-Campus vs Picked Up vs Not Arrived)."""
    db: Session = SessionLocal()
    school = db.query(School).first()
    admin_user = db.query(User).filter(User.role == UserRole.SCHOOL_ADMIN, User.school_id == school.id).first()
    classes = db.query(ClassGroup).filter(ClassGroup.school_id == school.id).all()
    target_class = classes[0]

    # Get students in target class
    students = db.query(Student).filter(
        Student.school_id == school.id,
        Student.class_group_id == target_class.id
    ).all()
    assert len(students) >= 1
    s1 = students[0]

    # Clean existing today's arrivals for this student
    today = date.today()
    existing_arr = db.query(ArrivalRecord).filter(
        ArrivalRecord.school_id == school.id,
        ArrivalRecord.student_id == s1.id,
        ArrivalRecord.arrival_date == today
    ).first()
    if existing_arr:
        if existing_arr.pickup_record:
            db.delete(existing_arr.pickup_record)
        db.delete(existing_arr)
        db.commit()

    # Create an arrival for s1 (ON_CAMPUS)
    arr = ArrivalRecord(
        school_id=school.id,
        student_id=s1.id,
        arrival_date=today,
        arrival_time=datetime.now(timezone.utc),
        staff_id=admin_user.id,
        status=ArrivalStatus.ON_CAMPUS
    )
    db.add(arr)
    db.commit()
    db.close()

    # Login as admin
    client.post(
        "/auth/login",
        json={"email": admin_user.email, "password": "Password123!"}
    )

    # Fetch dashboard data
    resp = client.get(
        f"/staff/teacher-dashboard?class_id={target_class.id}",
        headers={"Accept": "application/json"}
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["metrics"]["present_count"] >= 1
    assert data["metrics"]["on_campus_count"] >= 1

    # Check student entry
    p1 = next((p for p in data["pupils"] if p["id"] == s1.id), None)
    assert p1 is not None
    assert p1["attendance_status"] == "ON_CAMPUS"
    assert p1["arrival_info"] is not None
    assert p1["arrival_info"]["arrival_time_str"] is not None


def test_pickup_alerts_display_and_teacher_dispatch_workflow(client: TestClient):
    """
    Live pickup alerts generated at the gate:
    - Appear in the teacher dashboard with collector photo and relationship
    - Teacher dispatches student to the gate
    - Status updates to DISPATCHED
    """
    db: Session = SessionLocal()
    school = db.query(School).first()
    admin_user = db.query(User).filter(User.role == UserRole.SCHOOL_ADMIN, User.school_id == school.id).first()
    classes = db.query(ClassGroup).filter(ClassGroup.school_id == school.id).all()
    target_class = classes[0]
    students = db.query(Student).filter(
        Student.school_id == school.id,
        Student.class_group_id == target_class.id
    ).all()
    target_student = students[0]

    # Create active gate alert directly
    alert = GateAlert(
        school_id=school.id,
        student_id=target_student.id,
        class_group_id=target_class.id,
        collector_name="Mrs. Ngozi Eze",
        collector_relationship="MOTHER",
        collector_photo_url="/static/test_collector.jpg",
        status="PENDING"
    )
    db.add(alert)
    db.commit()
    db.refresh(alert)
    alert_id = alert.id
    db.close()

    # Login as Admin / Teacher
    client.post(
        "/auth/login",
        json={"email": admin_user.email, "password": "Password123!"}
    )

    # 1. Verify alert appears on the teacher dashboard
    dash_resp = client.get(
        f"/staff/teacher-dashboard?class_id={target_class.id}",
        headers={"Accept": "application/json"}
    )
    assert dash_resp.status_code == 200
    data = dash_resp.json()
    assert data["metrics"]["pending_alerts_count"] >= 1
    found_alert = next((a for a in data["alerts"] if a["id"] == alert_id), None)
    assert found_alert is not None
    assert found_alert["collector_name"] == "Mrs. Ngozi Eze"
    assert found_alert["collector_relationship"] == "MOTHER"
    assert found_alert["collector_photo_url"] == "/static/test_collector.jpg"
    assert found_alert["status"] == "PENDING"

    # Also verify student row has active_alert
    p_row = next((p for p in data["pupils"] if p["id"] == target_student.id), None)
    assert p_row is not None
    assert p_row["active_alert"] is not None
    assert p_row["active_alert"]["id"] == alert_id

    # 2. Teacher dispatches student to gate via AJAX API
    dispatch_resp = client.post(
        f"/staff/api/alerts/{alert_id}/dispatch",
        headers={"Accept": "application/json"}
    )
    assert dispatch_resp.status_code == 200
    disp_data = dispatch_resp.json()
    assert disp_data["success"] is True
    assert disp_data["status"] == "DISPATCHED"

    # 3. Verify alert status is updated to DISPATCHED
    dash_resp_2 = client.get(
        f"/staff/teacher-dashboard?class_id={target_class.id}",
        headers={"Accept": "application/json"}
    )
    data_2 = dash_resp_2.json()
    disp_alert = next((a for a in data_2["alerts"] if a["id"] == alert_id), None)
    assert disp_alert is not None
    assert disp_alert["status"] == "DISPATCHED"


def test_export_class_attendance_csv(client: TestClient):
    """Class teacher can export class attendance roll as CSV."""
    db: Session = SessionLocal()
    school = db.query(School).first()
    admin_user = db.query(User).filter(User.role == UserRole.SCHOOL_ADMIN, User.school_id == school.id).first()
    classes = db.query(ClassGroup).filter(ClassGroup.school_id == school.id).all()
    target_class = classes[0]
    db.close()

    # Login
    client.post(
        "/auth/login",
        json={"email": admin_user.email, "password": "Password123!"}
    )

    export_resp = client.get(
        f"/staff/teacher-dashboard/export?class_id={target_class.id}"
    )
    assert export_resp.status_code == 200
    assert export_resp.headers["content-type"].startswith("text/csv")
    assert "attachment" in export_resp.headers.get("content-disposition", "")
    csv_text = export_resp.text
    assert "Admission Number" in csv_text
    assert "Student Name" in csv_text
    assert "Attendance Status" in csv_text
    assert "Arrival Time" in csv_text
    assert "Picked Up By" in csv_text


def test_dashboard_route_aliases_and_admin_redirects(client: TestClient):
    """Aliases like /staff/class-dashboard, /staff/my-class, and /admin/teacher-dashboard route correctly."""
    db: Session = SessionLocal()
    admin_user = db.query(User).filter(User.role == UserRole.SCHOOL_ADMIN).first()
    classes = db.query(ClassGroup).filter(ClassGroup.school_id == admin_user.school_id).all()
    target_class = classes[0]
    db.close()

    client.post(
        "/auth/login",
        json={"email": admin_user.email, "password": "Password123!"}
    )

    # 1. /staff/class-dashboard
    r1 = client.get(f"/staff/class-dashboard?class_id={target_class.id}", follow_redirects=False)
    assert r1.status_code == 303
    assert "/staff/teacher-dashboard" in r1.headers["location"]

    # 2. /staff/my-class
    r2 = client.get("/staff/my-class", follow_redirects=False)
    assert r2.status_code == 303
    assert "/staff/teacher-dashboard" in r2.headers["location"]

    # 3. /admin/teacher-dashboard
    r3 = client.get(f"/admin/teacher-dashboard?class_id={target_class.id}", follow_redirects=False)
    assert r3.status_code == 303
    assert "/staff/teacher-dashboard" in r3.headers["location"]


def test_teacher_dashboard_mobile_responsiveness(client: TestClient):
    """Verify Class Teacher Dashboard contains mobile-first responsiveness, touch targets, and table-to-card transformations."""
    db: Session = SessionLocal()
    admin_user = db.query(User).filter(User.role == UserRole.SCHOOL_ADMIN).first()
    classes = db.query(ClassGroup).filter(ClassGroup.school_id == admin_user.school_id).all()
    target_class = classes[0]
    db.close()

    client.post(
        "/auth/login",
        json={"email": admin_user.email, "password": "Password123!"}
    )

    resp = client.get(f"/staff/teacher-dashboard?class_id={target_class.id}")
    assert resp.status_code == 200
    html = resp.text

    # 1. Viewport tag present
    assert 'name="viewport"' in html
    assert "width=device-width" in html

    # 2. Touch-friendly target classes (>= 42px)
    assert "btn-touch" in html
    assert "btn-dispatch-touch" in html

    # 3. Responsive controls bar
    assert "teacher-controls-bar" in html
    assert "teacher-controls-row" in html
    assert "teacher-actions-row" in html

    # 4. Mobile horizontal scrollable filter pills
    assert "filter-pills-scroll" in html
    assert "filter-pill" in html

    # 5. Table-to-card mobile responsive transformation
    assert "responsive-pupil-table" in html
    assert "table-responsive-wrapper" in html
    assert "mobile-card-row" in html
    assert "mobile-field-label" in html
    assert "mobile-divider" in html

    # 6. Responsive stat card typography & labels
    assert "stat-label" in html
    assert "stat-value" in html
    assert "stat-footer" in html

    # 7. Media queries defined in CSS
    assert "@media screen and (max-width: 767.98px)" in html
    assert "@media (max-width: 575.98px)" in html
    assert "@media (max-width: 767.98px)" in html
