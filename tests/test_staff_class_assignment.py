"""Automated tests for School Admin Staff-to-Class Assignment for Child Release Alerts."""

from datetime import datetime, timezone, date
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.models.school import School
from app.models.student import Student, ClassGroup
from app.models.user import User, UserRole, StaffProfile, StaffClassAssignment
from app.models.attendance import ArrivalRecord, PickupRecord
from app.models.gate_alert import GateAlert
from app.security.hashing import hash_password


@pytest.fixture(autouse=True)
def clean_test_staff_and_alerts():
    """Ensure clean state for test staff users and gate alerts before each test."""
    db: Session = SessionLocal()
    try:
        db.query(GateAlert).delete()
        test_emails = [
            "teacher.ada@greenwood.sch.ng",
            "operator.kemi@greenwood.sch.ng",
            "teacher.bayo@greenwood.sch.ng",
            "teacher.multi@greenwood.sch.ng",
            "staff.delete@greenwood.sch.ng",
            "staff.audit@greenwood.sch.ng",
            "staff.edit@greenwood.sch.ng"
        ]
        users = db.query(User).filter(User.email.in_(test_emails)).all()
        user_ids = [u.id for u in users]
        if user_ids:
            db.query(ArrivalRecord).filter(ArrivalRecord.staff_id.in_(user_ids)).delete(synchronize_session=False)
            db.query(PickupRecord).filter(PickupRecord.staff_id.in_(user_ids)).delete(synchronize_session=False)
        for u in users:
            if u.staff_profile:
                db.delete(u.staff_profile)
            db.delete(u)
        db.commit()
    finally:
        db.close()


def test_admin_creates_staff_with_optional_assigned_class(client: TestClient):
    """Admin can create new staff with or without an assigned classroom."""
    db: Session = SessionLocal()
    admin_user = db.query(User).filter(User.role == UserRole.SCHOOL_ADMIN).first()
    school_id = admin_user.school_id
    classes = db.query(ClassGroup).filter(ClassGroup.school_id == school_id).all()
    target_class = classes[0]
    db.close()

    # 1. Login as School Admin
    login_resp = client.post(
        "/auth/login",
        json={"email": admin_user.email, "password": "Password123!"}
    )
    assert login_resp.status_code == 200

    # 2. Create staff WITH assigned class
    create_assigned_resp = client.post(
        "/admin/staff/create",
        data={
            "first_name": "Ada",
            "last_name": "Teacher",
            "email": "teacher.ada@greenwood.sch.ng",
            "password": "Password123!",
            "phone_number": "+2348011112222",
            "role": "STAFF",
            "assigned_class_id": str(target_class.id)
        },
        follow_redirects=True
    )
    assert create_assigned_resp.status_code == 200

    # Verify in DB
    db = SessionLocal()
    ada = db.query(User).filter(User.email == "teacher.ada@greenwood.sch.ng").first()
    assert ada is not None
    assert ada.staff_profile is not None
    assert ada.staff_profile.assigned_class_id == target_class.id
    assert ada.staff_profile.assigned_class.name == target_class.name

    # 3. Create staff WITHOUT assigned class (Optional)
    create_general_resp = client.post(
        "/admin/staff/create",
        data={
            "first_name": "Kemi",
            "last_name": "Operator",
            "email": "operator.kemi@greenwood.sch.ng",
            "password": "Password123!",
            "phone_number": "+2348033334444",
            "role": "STAFF",
            "assigned_class_id": ""  # omitted/blank
        },
        follow_redirects=True
    )
    assert create_general_resp.status_code == 200

    kemi = db.query(User).filter(User.email == "operator.kemi@greenwood.sch.ng").first()
    assert kemi is not None
    assert kemi.staff_profile is not None
    assert kemi.staff_profile.assigned_class_id is None
    db.close()


def test_admin_assign_and_unassign_existing_staff_to_class(client: TestClient):
    """Admin can update an existing staff member's assigned class or clear the assignment."""
    db: Session = SessionLocal()
    admin_user = db.query(User).filter(User.role == UserRole.SCHOOL_ADMIN).first()
    school_id = admin_user.school_id
    classes = db.query(ClassGroup).filter(ClassGroup.school_id == school_id).all()
    class_1 = classes[0]
    class_2 = classes[1] if len(classes) > 1 else classes[0]

    # Create unassigned staff directly
    bayo = User(
        school_id=school_id,
        email="teacher.bayo@greenwood.sch.ng",
        first_name="Bayo",
        last_name="Ogundipe",
        hashed_password=hash_password("Password123!"),
        role=UserRole.STAFF,
        is_active=True
    )
    db.add(bayo)
    db.commit()
    db.refresh(bayo)

    staff_prof = StaffProfile(
        user_id=bayo.id,
        can_scan_qr=True,
        can_manual_release=True,
        assigned_class_id=None
    )
    db.add(staff_prof)
    db.commit()
    bayo_id = bayo.id
    db.close()

    # Login as School Admin
    client.post(
        "/auth/login",
        json={"email": admin_user.email, "password": "Password123!"}
    )

    # 1. Assign Bayo to Class 1
    assign_resp = client.post(
        f"/admin/staff/{bayo_id}/assign-class",
        data={"assigned_class_id": str(class_1.id)},
        follow_redirects=True
    )
    assert assign_resp.status_code == 200

    db = SessionLocal()
    bayo_updated = db.query(User).filter(User.id == bayo_id).first()
    assert bayo_updated.staff_profile.assigned_class_id == class_1.id
    db.close()

    # 2. Reassign Bayo to Class 2 via JSON
    reassign_resp = client.post(
        f"/admin/staff/{bayo_id}/assign-class",
        json={"assigned_class_id": class_2.id},
        headers={"Accept": "application/json"}
    )
    assert reassign_resp.status_code == 200
    json_data = reassign_resp.json()
    assert json_data["status"] == "success"
    assert json_data["assigned_class_id"] == class_2.id

    db = SessionLocal()
    bayo_updated = db.query(User).filter(User.id == bayo_id).first()
    assert bayo_updated.staff_profile.assigned_class_id == class_2.id
    db.close()

    # 3. Unassign Bayo (set back to General / All Classes)
    unassign_resp = client.post(
        f"/admin/staff/{bayo_id}/assign-class",
        data={"assigned_class_id": ""},
        follow_redirects=True
    )
    assert unassign_resp.status_code == 200

    db = SessionLocal()
    bayo_updated = db.query(User).filter(User.id == bayo_id).first()
    assert bayo_updated.staff_profile.assigned_class_id is None
    db.close()


def test_tenant_isolation_cannot_assign_other_school_class(client: TestClient):
    """Admin cannot assign a class belonging to another school."""
    db: Session = SessionLocal()
    admin_user = db.query(User).filter(User.role == UserRole.SCHOOL_ADMIN).first()
    
    # Create or find another school and a class for that school
    other_school = db.query(School).filter(School.id != admin_user.school_id).first()
    if not other_school:
        other_school = School(
            name="Other Academy",
            code="OTHER01",
            subscription_tier="standard"
        )
        db.add(other_school)
        db.commit()
        db.refresh(other_school)

    foreign_class = ClassGroup(
        school_id=other_school.id,
        name="Foreign Grade 1"
    )
    db.add(foreign_class)

    # Local staff member
    bayo = User(
        school_id=admin_user.school_id,
        email="teacher.bayo@greenwood.sch.ng",
        first_name="Bayo",
        last_name="Ogundipe",
        hashed_password=hash_password("Password123!"),
        role=UserRole.STAFF,
        is_active=True
    )
    db.add(bayo)
    db.commit()
    db.refresh(bayo)
    staff_prof = StaffProfile(
        user_id=bayo.id,
        can_scan_qr=True,
        can_manual_release=True
    )
    db.add(staff_prof)
    db.commit()
    bayo_id = bayo.id
    foreign_class_id = foreign_class.id
    db.close()

    # Login as admin of Greenwood
    client.post(
        "/auth/login",
        json={"email": admin_user.email, "password": "Password123!"}
    )

    # Attempt to assign foreign class to local staff
    bad_resp = client.post(
        f"/admin/staff/{bayo_id}/assign-class",
        json={"assigned_class_id": foreign_class_id},
        headers={"Accept": "application/json"}
    )
    assert bad_resp.status_code == 400
    assert "Assigned class group not found in this school." in bad_resp.json()["detail"]


def test_assigned_staff_classroom_alerts_filtering_and_fallback(client: TestClient):
    """
    Assigned staff visiting /staff/classroom-alerts:
    - Defaults to their assigned class when no class_id is passed.
    - Can override with ?class_id=all to see all classes.
    - Can override with ?class_id=X to view specific class.
    """
    db: Session = SessionLocal()
    admin_user = db.query(User).filter(User.role == UserRole.SCHOOL_ADMIN).first()
    school_id = admin_user.school_id

    classes = db.query(ClassGroup).filter(ClassGroup.school_id == school_id).all()
    class_1 = classes[0]
    class_2 = classes[1]

    # Find or create students in class 1 and class 2
    student_1 = db.query(Student).filter(Student.school_id == school_id, Student.class_group_id == class_1.id).first()
    student_2 = db.query(Student).filter(Student.school_id == school_id, Student.class_group_id == class_2.id).first()

    # Create teacher Ada assigned to class_1
    ada = User(
        school_id=school_id,
        email="teacher.ada@greenwood.sch.ng",
        first_name="Ada",
        last_name="Obi",
        hashed_password=hash_password("Password123!"),
        role=UserRole.STAFF,
        is_active=True
    )
    db.add(ada)
    db.commit()
    db.refresh(ada)
    db.add(StaffProfile(
        user_id=ada.id,
        assigned_class_id=class_1.id,
        can_scan_qr=True,
        can_manual_release=True
    ))

    # Create Gate Alerts: one for student_1 (class_1) and one for student_2 (class_2)
    alert_1 = GateAlert(
        school_id=school_id,
        student_id=student_1.id,
        class_group_id=class_1.id,
        collector_name="Mother Adaobi",
        collector_relationship="Mother",
        status="PENDING",
        created_at=datetime.now(timezone.utc)
    )
    alert_2 = GateAlert(
        school_id=school_id,
        student_id=student_2.id,
        class_group_id=class_2.id,
        collector_name="Uncle Emeka",
        collector_relationship="Uncle",
        status="PENDING",
        created_at=datetime.now(timezone.utc)
    )
    db.add_all([alert_1, alert_2])
    db.commit()
    alert_1_id = alert_1.id
    alert_2_id = alert_2.id
    db.close()

    # Login as Ada (assigned to class_1)
    login_resp = client.post(
        "/auth/login",
        json={"email": "teacher.ada@greenwood.sch.ng", "password": "Password123!"}
    )
    assert login_resp.status_code == 200

    # 1. GET /staff/classroom-alerts with NO query param -> Should default to class_1!
    page_resp = client.get("/staff/classroom-alerts")
    assert page_resp.status_code == 200
    # Check that Your Classroom badge is displayed
    assert f"Your Classroom: {class_1.name}" in page_resp.text
    assert student_1.full_name in page_resp.text
    assert student_2.full_name not in page_resp.text

    # JSON response with no param
    json_resp = client.get("/staff/classroom-alerts", headers={"Accept": "application/json"})
    assert json_resp.status_code == 200
    alert_ids = [a["id"] for a in json_resp.json()]
    assert alert_1_id in alert_ids
    assert alert_2_id not in alert_ids

    # 2. GET /staff/api/live-alerts with NO query param -> Should default to class_1!
    live_resp = client.get("/staff/api/live-alerts")
    assert live_resp.status_code == 200
    live_ids = [a["id"] for a in live_resp.json()["alerts"]]
    assert alert_1_id in live_ids
    assert alert_2_id not in live_ids

    # 3. GET /staff/classroom-alerts?class_id=all -> Explicit All Classes
    all_resp = client.get("/staff/classroom-alerts?class_id=all", headers={"Accept": "application/json"})
    assert all_resp.status_code == 200
    all_alert_ids = [a["id"] for a in all_resp.json()]
    assert alert_1_id in all_alert_ids
    assert alert_2_id in all_alert_ids

    # Live polling with class_id=all
    all_live = client.get("/staff/api/live-alerts?class_id=all")
    assert all_live.status_code == 200
    all_live_ids = [a["id"] for a in all_live.json()["alerts"]]
    assert alert_1_id in all_live_ids
    assert alert_2_id in all_live_ids

    # 4. GET /staff/classroom-alerts?class_id={class_2.id} -> Explicitly filter to class_2
    class2_resp = client.get(f"/staff/classroom-alerts?class_id={class_2.id}", headers={"Accept": "application/json"})
    assert class2_resp.status_code == 200
    c2_ids = [a["id"] for a in class2_resp.json()]
    assert alert_1_id not in c2_ids
    assert alert_2_id in c2_ids

    # 5. Check Staff Dashboard personalization
    dash_resp = client.get("/staff/dashboard")
    assert dash_resp.status_code == 200
    assert f"Classroom: {class_1.name}" in dash_resp.text
    assert f"your assigned class ({class_1.name})" in dash_resp.text


def test_admin_staff_list_page_renders_assigned_class_and_assign_modal(client: TestClient):
    """Admin staff list displays Assigned Class column, class badges, and assign modal."""
    db: Session = SessionLocal()
    admin_user = db.query(User).filter(User.role == UserRole.SCHOOL_ADMIN).first()
    school_id = admin_user.school_id
    classes = db.query(ClassGroup).filter(ClassGroup.school_id == school_id).all()
    class_1 = classes[0]

    # Create teacher Ada assigned to class_1
    ada = User(
        school_id=school_id,
        email="teacher.ada@greenwood.sch.ng",
        first_name="Ada",
        last_name="Obi",
        hashed_password=hash_password("Password123!"),
        role=UserRole.STAFF,
        is_active=True
    )
    db.add(ada)
    db.commit()
    db.refresh(ada)
    db.add(StaffProfile(
        user_id=ada.id,
        assigned_class_id=class_1.id,
        can_scan_qr=True,
        can_manual_release=True
    ))
    db.commit()
    db.close()

    # Login as admin
    client.post(
        "/auth/login",
        json={"email": admin_user.email, "password": "Password123!"}
    )

    resp = client.get("/admin/staff")
    assert resp.status_code == 200
    assert "Assigned Class" in resp.text
    assert class_1.name in resp.text
    assert "Release alerts target" in resp.text
    assert f"#assignClassModal-{ada.id}" in resp.text
    assert "Assigned Class for Release Alerts (Optional)" in resp.text


def test_school_admin_menu_has_classroom_alert_terminal_link(client: TestClient):
    """School Admin menu and dashboard include direct links to Classroom Alert Terminal."""
    # Login as Greenwood Admin
    client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )

    # 1. Admin dashboard contains Classroom Alert Terminal in sidebar and Quick Actions
    dash_resp = client.get("/admin/dashboard")
    assert dash_resp.status_code == 200
    assert 'href="/staff/classroom-alerts"' in dash_resp.text
    assert "Classroom Alert Terminal" in dash_resp.text

    # 2. Direct alias /admin/classroom-alerts redirects to /staff/classroom-alerts
    alias_resp = client.get("/admin/classroom-alerts", follow_redirects=False)
    assert alias_resp.status_code == 303
    assert alias_resp.headers["location"] == "/staff/classroom-alerts"

    # 3. Following redirect loads the Classroom Dispatch Terminal for admin
    terminal_resp = client.get("/staff/classroom-alerts")
    assert terminal_resp.status_code == 200
    assert "Classroom Arrival Alerts" in terminal_resp.text
    assert "Live Dispatch Terminal" in terminal_resp.text


def test_admin_creates_staff_with_multiple_assigned_classes(client: TestClient):
    """Admin can create new staff with multiple assigned classes."""
    db: Session = SessionLocal()
    admin_user = db.query(User).filter(User.role == UserRole.SCHOOL_ADMIN).first()
    school_id = admin_user.school_id
    classes = db.query(ClassGroup).filter(ClassGroup.school_id == school_id).all()
    assert len(classes) >= 2, "Test requires at least 2 classes"
    c1, c2 = classes[0], classes[1]
    db.close()

    # Login
    client.post(
        "/auth/login",
        json={"email": admin_user.email, "password": "Password123!"}
    )

    # Create staff with JSON payload containing multiple class IDs
    resp = client.post(
        "/admin/staff/create",
        json={
            "first_name": "Multi",
            "last_name": "Teacher",
            "email": "teacher.multi@greenwood.sch.ng",
            "password": "Password123!",
            "phone_number": "+2348055556666",
            "role": "STAFF",
            "assigned_class_ids": [c1.id, c2.id]
        },
        headers={"Accept": "application/json"}
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "success"
    assert data["assigned_class_id"] == c1.id
    assert set(data["assigned_class_ids"]) == {c1.id, c2.id}

    db = SessionLocal()
    teacher = db.query(User).filter(User.email == "teacher.multi@greenwood.sch.ng").first()
    assert teacher is not None
    assert teacher.staff_profile is not None
    assert teacher.staff_profile.assigned_class_id == c1.id
    assert set(teacher.staff_profile.assigned_class_ids) == {c1.id, c2.id}
    assert len(teacher.staff_profile.assigned_classes_list) == 2
    assert c1.name in teacher.staff_profile.assigned_classes_names
    assert c2.name in teacher.staff_profile.assigned_classes_names
    db.close()


def test_admin_updates_staff_with_multiple_classes(client: TestClient):
    """Admin can update an existing staff member's multiple assigned classes."""
    db: Session = SessionLocal()
    admin_user = db.query(User).filter(User.role == UserRole.SCHOOL_ADMIN).first()
    school_id = admin_user.school_id
    classes = db.query(ClassGroup).filter(ClassGroup.school_id == school_id).all()
    c1, c2 = classes[0], classes[1]

    bayo = User(
        school_id=school_id,
        email="teacher.bayo@greenwood.sch.ng",
        first_name="Bayo",
        last_name="Ogundipe",
        hashed_password=hash_password("Password123!"),
        role=UserRole.STAFF,
        is_active=True
    )
    db.add(bayo)
    db.commit()
    db.refresh(bayo)
    db.add(StaffProfile(user_id=bayo.id))
    db.commit()
    bayo_id = bayo.id
    db.close()

    client.post(
        "/auth/login",
        json={"email": admin_user.email, "password": "Password123!"}
    )

    # 1. Assign 2 classes
    resp = client.post(
        f"/admin/staff/{bayo_id}/assign-class",
        json={"assigned_class_ids": [c1.id, c2.id]},
        headers={"Accept": "application/json"}
    )
    assert resp.status_code == 200
    assert set(resp.json()["assigned_class_ids"]) == {c1.id, c2.id}

    db = SessionLocal()
    bayo_db = db.query(User).filter(User.id == bayo_id).first()
    assert set(bayo_db.staff_profile.assigned_class_ids) == {c1.id, c2.id}
    db.close()

    # 2. Clear assignments with empty list
    resp_clear = client.post(
        f"/admin/staff/{bayo_id}/assign-class",
        json={"assigned_class_ids": []},
        headers={"Accept": "application/json"}
    )
    assert resp_clear.status_code == 200
    assert resp_clear.json()["assigned_class_ids"] == []

    db = SessionLocal()
    bayo_db = db.query(User).filter(User.id == bayo_id).first()
    assert bayo_db.staff_profile.assigned_class_ids == []
    assert bayo_db.staff_profile.assigned_class_id is None
    db.close()


def test_staff_detail_page_renders_profile_classes_and_stats(client: TestClient):
    """Staff detail page (/admin/staff/{user_id}) renders profile, classes, and operational stats."""
    db: Session = SessionLocal()
    admin_user = db.query(User).filter(User.role == UserRole.SCHOOL_ADMIN).first()
    school_id = admin_user.school_id
    classes = db.query(ClassGroup).filter(ClassGroup.school_id == school_id).all()
    c1 = classes[0]

    bayo = User(
        school_id=school_id,
        email="teacher.bayo@greenwood.sch.ng",
        first_name="Bayo",
        last_name="Ogundipe",
        phone_number="+2348012345678",
        hashed_password=hash_password("Password123!"),
        role=UserRole.STAFF,
        is_active=True
    )
    db.add(bayo)
    db.commit()
    db.refresh(bayo)
    sp = StaffProfile(
        user_id=bayo.id,
        employee_id="EMP-BAYO-01",
        department="Sciences",
        assigned_class_id=c1.id,
        can_scan_qr=True,
        can_manual_release=True,
        can_approve_emergency=True
    )
    db.add(sp)
    db.commit()
    bayo_id = bayo.id
    db.close()

    client.post(
        "/auth/login",
        json={"email": admin_user.email, "password": "Password123!"}
    )

    # 1. HTML view
    resp = client.get(f"/admin/staff/{bayo_id}")
    assert resp.status_code == 200
    html = resp.text
    assert "Bayo Ogundipe" in html
    assert "teacher.bayo@greenwood.sch.ng" in html
    assert "EMP-BAYO-01" in html
    assert "Sciences" in html
    assert c1.name in html
    assert "Staff Profile" in html
    assert "Edit Staff" in html
    assert "Assign Classes" in html
    assert "Delete Staff" in html
    assert "Operational Activity Stats" in html
    assert "Arrivals Verified" in html

    # 2. JSON view
    json_resp = client.get(f"/admin/staff/{bayo_id}", headers={"Accept": "application/json"})
    assert json_resp.status_code == 200
    data = json_resp.json()
    assert data["id"] == bayo_id
    assert data["full_name"] == "Bayo Ogundipe"
    assert data["employee_id"] == "EMP-BAYO-01"
    assert data["department"] == "Sciences"
    assert data["can_approve_emergency"] is True
    assert c1.id in data["assigned_class_ids"]
    assert "stats" in data


def test_staff_list_name_links_to_staff_detail(client: TestClient):
    """Staff names in the admin staff list link directly to their profile details page."""
    db: Session = SessionLocal()
    admin_user = db.query(User).filter(User.role == UserRole.SCHOOL_ADMIN).first()
    school_id = admin_user.school_id

    bayo = User(
        school_id=school_id,
        email="teacher.bayo@greenwood.sch.ng",
        first_name="Bayo",
        last_name="Ogundipe",
        hashed_password=hash_password("Password123!"),
        role=UserRole.STAFF,
        is_active=True
    )
    db.add(bayo)
    db.commit()
    db.refresh(bayo)
    db.add(StaffProfile(user_id=bayo.id))
    db.commit()
    bayo_id = bayo.id
    db.close()

    client.post(
        "/auth/login",
        json={"email": admin_user.email, "password": "Password123!"}
    )

    resp = client.get("/admin/staff")
    assert resp.status_code == 200
    html = resp.text
    assert f'href="/admin/staff/{bayo_id}"' in html
    assert "Bayo Ogundipe" in html


def test_admin_edits_staff_profile_and_permissions(client: TestClient):
    """Admin can edit staff personal info, permissions, and assigned classes via POST /admin/staff/{id}/edit."""
    db: Session = SessionLocal()
    admin_user = db.query(User).filter(User.role == UserRole.SCHOOL_ADMIN).first()
    school_id = admin_user.school_id
    classes = db.query(ClassGroup).filter(ClassGroup.school_id == school_id).all()
    c1, c2 = classes[0], classes[1]

    staff_user = User(
        school_id=school_id,
        email="staff.edit@greenwood.sch.ng",
        first_name="Initial",
        last_name="Name",
        phone_number="+2348011110000",
        hashed_password=hash_password("Password123!"),
        role=UserRole.STAFF,
        is_active=True
    )
    db.add(staff_user)
    db.commit()
    db.refresh(staff_user)
    db.add(StaffProfile(user_id=staff_user.id, department="Old Dept", employee_id="OLD-01"))
    db.commit()
    staff_id = staff_user.id
    db.close()

    client.post(
        "/auth/login",
        json={"email": admin_user.email, "password": "Password123!"}
    )

    # Edit via JSON
    edit_resp = client.post(
        f"/admin/staff/{staff_id}/edit",
        json={
            "first_name": "UpdatedFirst",
            "last_name": "UpdatedLast",
            "phone_number": "+2348099998888",
            "role": "STAFF",
            "department": "Mathematics",
            "employee_id": "MTH-007",
            "can_scan_qr": True,
            "can_manual_release": False,
            "can_approve_emergency": True,
            "assigned_class_ids": [c1.id, c2.id]
        },
        headers={"Accept": "application/json"}
    )
    assert edit_resp.status_code == 200
    assert edit_resp.json()["status"] == "success"

    db = SessionLocal()
    updated = db.query(User).filter(User.id == staff_id).first()
    assert updated.first_name == "UpdatedFirst"
    assert updated.last_name == "UpdatedLast"
    assert updated.phone_number == "+2348099998888"
    assert updated.staff_profile.department == "Mathematics"
    assert updated.staff_profile.employee_id == "MTH-007"
    assert updated.staff_profile.can_manual_release is False
    assert updated.staff_profile.can_approve_emergency is True
    assert set(updated.staff_profile.assigned_class_ids) == {c1.id, c2.id}
    db.close()


def test_admin_deletes_staff_member(client: TestClient):
    """Admin cannot delete self; can delete staff without records, and safely deactivates staff with records."""
    db: Session = SessionLocal()
    admin_user = db.query(User).filter(User.role == UserRole.SCHOOL_ADMIN).first()
    school_id = admin_user.school_id
    admin_id = admin_user.id

    # Create deletable staff (no records)
    to_delete = User(
        school_id=school_id,
        email="staff.delete@greenwood.sch.ng",
        first_name="Delete",
        last_name="Me",
        hashed_password=hash_password("Password123!"),
        role=UserRole.STAFF,
        is_active=True
    )
    db.add(to_delete)
    db.commit()
    db.refresh(to_delete)
    db.add(StaffProfile(user_id=to_delete.id))
    db.commit()
    delete_id = to_delete.id

    # Create staff with audit records (has arrival record)
    audit_staff = User(
        school_id=school_id,
        email="staff.audit@greenwood.sch.ng",
        first_name="Audit",
        last_name="Staff",
        hashed_password=hash_password("Password123!"),
        role=UserRole.STAFF,
        is_active=True
    )
    db.add(audit_staff)
    db.commit()
    db.refresh(audit_staff)
    sp_audit = StaffProfile(user_id=audit_staff.id, can_scan_qr=True)
    db.add(sp_audit)
    db.commit()
    audit_id = audit_staff.id

    # Add an ArrivalRecord for audit_staff with unique past date
    student = db.query(Student).filter(Student.school_id == school_id).first()
    arr = ArrivalRecord(
        school_id=school_id,
        student_id=student.id,
        arrival_date=date(2025, 5, 20),
        arrival_time=datetime(2025, 5, 20, 8, 0, 0, tzinfo=timezone.utc),
        staff_id=audit_id,
        status="ON_CAMPUS"
    )
    db.add(arr)
    db.commit()
    db.close()

    client.post(
        "/auth/login",
        json={"email": admin_user.email, "password": "Password123!"}
    )

    # 1. Self deletion blocked
    self_resp = client.post(
        f"/admin/staff/{admin_id}/delete",
        headers={"Accept": "application/json"}
    )
    assert self_resp.status_code == 400
    assert "You cannot delete your own logged-in administrator account" in self_resp.json()["detail"]

    # 2. Delete staff without audit records -> completely removed
    del_resp = client.post(
        f"/admin/staff/{delete_id}/delete",
        headers={"Accept": "application/json"}
    )
    assert del_resp.status_code == 200
    assert del_resp.json()["status"] == "success"

    db = SessionLocal()
    assert db.query(User).filter(User.id == delete_id).first() is None

    # 3. Delete staff WITH audit records -> safely deactivated, assignments cleared, audit preserved
    del_audit_resp = client.post(
        f"/admin/staff/{audit_id}/delete",
        headers={"Accept": "application/json"}
    )
    assert del_audit_resp.status_code == 200
    assert "deactivated" in del_audit_resp.json()["message"]

    audit_staff_db = db.query(User).filter(User.id == audit_id).first()
    assert audit_staff_db is not None
    assert audit_staff_db.is_active is False
    assert audit_staff_db.staff_profile.assigned_class_id is None
    assert audit_staff_db.staff_profile.can_scan_qr is False
    db.close()


def test_multi_class_assigned_teacher_receives_alerts_across_classes(client: TestClient):
    """Teacher assigned to multiple classes receives release alerts for all of their assigned classes."""
    db: Session = SessionLocal()
    admin_user = db.query(User).filter(User.role == UserRole.SCHOOL_ADMIN).first()
    school_id = admin_user.school_id

    classes = db.query(ClassGroup).filter(ClassGroup.school_id == school_id).all()
    assert len(classes) >= 3, "Need at least 3 classes for multi-class alert test"
    c1, c2, c3 = classes[0], classes[1], classes[2]

    # Find students
    s1 = db.query(Student).filter(Student.school_id == school_id, Student.class_group_id == c1.id).first()
    s2 = db.query(Student).filter(Student.school_id == school_id, Student.class_group_id == c2.id).first()
    s3 = db.query(Student).filter(Student.school_id == school_id, Student.class_group_id == c3.id).first()

    teacher = User(
        school_id=school_id,
        email="teacher.multi@greenwood.sch.ng",
        first_name="Multi",
        last_name="Teacher",
        hashed_password=hash_password("Password123!"),
        role=UserRole.STAFF,
        is_active=True
    )
    db.add(teacher)
    db.commit()
    db.refresh(teacher)

    sp = StaffProfile(
        user_id=teacher.id,
        assigned_class_id=c1.id,
        can_scan_qr=True,
        can_manual_release=True
    )
    db.add(sp)
    db.commit()
    db.refresh(sp)

    # Assign c1 and c2
    db.add(StaffClassAssignment(school_id=school_id, staff_profile_id=sp.id, class_group_id=c1.id))
    db.add(StaffClassAssignment(school_id=school_id, staff_profile_id=sp.id, class_group_id=c2.id))

    # Create alerts: a1 for c1, a2 for c2, a3 for c3
    a1 = GateAlert(
        school_id=school_id,
        student_id=s1.id,
        class_group_id=c1.id,
        collector_name="Parent One",
        collector_relationship="Mother",
        status="PENDING",
        created_at=datetime.now(timezone.utc)
    )
    a2 = GateAlert(
        school_id=school_id,
        student_id=s2.id,
        class_group_id=c2.id,
        collector_name="Parent Two",
        collector_relationship="Father",
        status="PENDING",
        created_at=datetime.now(timezone.utc)
    )
    a3 = GateAlert(
        school_id=school_id,
        student_id=s3.id,
        class_group_id=c3.id,
        collector_name="Parent Three",
        collector_relationship="Guardian",
        status="PENDING",
        created_at=datetime.now(timezone.utc)
    )
    db.add_all([a1, a2, a3])
    db.commit()
    a1_id, a2_id, a3_id = a1.id, a2.id, a3.id
    db.close()

    # Login as multi-class teacher
    client.post(
        "/auth/login",
        json={"email": "teacher.multi@greenwood.sch.ng", "password": "Password123!"}
    )

    # 1. GET /staff/classroom-alerts with no param -> returns alerts for BOTH c1 and c2, but NOT c3!
    json_resp = client.get("/staff/classroom-alerts", headers={"Accept": "application/json"})
    assert json_resp.status_code == 200
    alert_ids = [a["id"] for a in json_resp.json()]
    assert a1_id in alert_ids
    assert a2_id in alert_ids
    assert a3_id not in alert_ids

    # 2. GET /staff/api/live-alerts with no param -> returns alerts for BOTH c1 and c2, but NOT c3!
    live_resp = client.get("/staff/api/live-alerts")
    assert live_resp.status_code == 200
    live_ids = [a["id"] for a in live_resp.json()["alerts"]]
    assert a1_id in live_ids
    assert a2_id in live_ids
    assert a3_id not in live_ids

    # 3. Filter specifically to c1 -> only a1
    c1_resp = client.get(f"/staff/classroom-alerts?class_id={c1.id}", headers={"Accept": "application/json"})
    assert c1_resp.status_code == 200
    c1_alert_ids = [a["id"] for a in c1_resp.json()]
    assert a1_id in c1_alert_ids
    assert a2_id not in c1_alert_ids
    assert a3_id not in c1_alert_ids


def test_add_new_class_teacher_options_strict_school_and_active_isolation(client: TestClient):
    """
    Verify Add New Class / Edit Class 'Assign Class Teacher' dropdowns only list ACTIVE staff
    from the current school (never cross-school or inactive users), and reject cross-school or
    inactive teacher IDs on class creation/update while syncing StaffClassAssignment.
    """
    import secrets
    db: Session = SessionLocal()
    inactive_email = f"inactive.staff.{secrets.token_hex(4)}@greenwood.edu.ng"
    other_school_email = f"other.school.{secrets.token_hex(4)}@starlight.edu.ng"
    valid_teacher_email = f"valid.teacher.{secrets.token_hex(4)}@greenwood.edu.ng"
    new_class_name = f"Primary 3 Gold {secrets.token_hex(3)}"
    created_class_id = None
    inactive_uid = None
    other_uid = None
    valid_uid = None

    try:
        greenwood_admin = db.query(User).filter(User.email == "admin@greenwood.edu.ng").first()
        other_school_admin = db.query(User).filter(
            User.school_id != greenwood_admin.school_id,
            User.role == UserRole.SCHOOL_ADMIN
        ).first()
        assert greenwood_admin is not None and other_school_admin is not None

        u_inactive = User(
            school_id=greenwood_admin.school_id,
            email=inactive_email,
            first_name="Inactive",
            last_name="Teacher",
            hashed_password=hash_password("Password123!"),
            role=UserRole.STAFF,
            is_active=False,
        )
        u_other = User(
            school_id=other_school_admin.school_id,
            email=other_school_email,
            first_name="OtherSchool",
            last_name="Educator",
            hashed_password=hash_password("Password123!"),
            role=UserRole.STAFF,
            is_active=True,
        )
        u_valid = User(
            school_id=greenwood_admin.school_id,
            email=valid_teacher_email,
            first_name="Valid",
            last_name="HomeTeacher",
            hashed_password=hash_password("Password123!"),
            role=UserRole.STAFF,
            is_active=True,
        )
        db.add_all([u_inactive, u_other, u_valid])
        db.flush()
        inactive_uid, other_uid, valid_uid = u_inactive.id, u_other.id, u_valid.id

        db.add_all([
            StaffProfile(user_id=u_inactive.id, employee_id=f"INACT-{secrets.token_hex(3)}"),
            StaffProfile(user_id=u_other.id, employee_id=f"OTH-{secrets.token_hex(3)}"),
            StaffProfile(user_id=u_valid.id, employee_id=f"VAL-{secrets.token_hex(3)}"),
        ])
        db.commit()
    finally:
        db.close()

    try:
        login = client.post(
            "/auth/login",
            json={"email": "admin@greenwood.edu.ng", "password": "Password123!"},
        )
        assert login.status_code == 200

        classes_page = client.get("/admin/classes")
        assert classes_page.status_code == 200
        idx = classes_page.text.find("addClassModal")
        assert idx != -1
        modal_html = classes_page.text[idx:classes_page.text.find("Save Class", idx)]

        assert valid_teacher_email in modal_html
        assert inactive_email not in modal_html
        assert other_school_email not in modal_html
        assert other_school_admin.email not in modal_html

        # Cross-school and inactive teacher IDs must be rejected cleanly with HTTP 400
        for bad_tid in (other_uid, inactive_uid):
            bad_res = client.post(
                "/admin/classes/create",
                json={"name": f"Bad {secrets.token_hex(2)}", "assigned_teacher_id": bad_tid},
            )
            assert bad_res.status_code == 400

        # Valid active teacher from the current school succeeds and syncs StaffClassAssignment
        ok_res = client.post(
            "/admin/classes/create",
            json={"name": new_class_name, "grade_level": "Primary 3", "assigned_teacher_id": valid_uid},
        )
        assert ok_res.status_code == 200
        created_class_id = ok_res.json()["class_id"]

        verify_db: Session = SessionLocal()
        try:
            sp = verify_db.query(StaffProfile).filter(StaffProfile.user_id == valid_uid).first()
            assert sp is not None and sp.assigned_class_id == created_class_id
            link = verify_db.query(StaffClassAssignment).filter(
                StaffClassAssignment.staff_profile_id == sp.id,
                StaffClassAssignment.class_group_id == created_class_id,
            ).first()
            assert link is not None
        finally:
            verify_db.close()

        client.post("/auth/logout")
    finally:
        cleanup_db: Session = SessionLocal()
        try:
            for uid in (inactive_uid, other_uid, valid_uid):
                if uid is None:
                    continue
                sp_del = cleanup_db.query(StaffProfile).filter(StaffProfile.user_id == uid).first()
                if sp_del:
                    cleanup_db.query(StaffClassAssignment).filter(
                        StaffClassAssignment.staff_profile_id == sp_del.id
                    ).delete()
                    cleanup_db.delete(sp_del)
                u_del = cleanup_db.query(User).filter(User.id == uid).first()
                if u_del:
                    cleanup_db.delete(u_del)
            if created_class_id is not None:
                c_del = cleanup_db.query(ClassGroup).filter(ClassGroup.id == created_class_id).first()
                if c_del:
                    cleanup_db.delete(c_del)
            cleanup_db.commit()
        finally:
            cleanup_db.close()



