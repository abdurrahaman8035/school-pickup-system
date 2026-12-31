"""Automated tests verifying Platform Admin per-school dashboard greeting settings and rendering."""

from fastapi.testclient import TestClient

from app.database import SessionLocal
from app.models.school import School
from app.models.user import User, UserRole, ParentProfile, StaffProfile
from app.security.hashing import hash_password


def _login(client: TestClient, email: str, password: str = "Password123!") -> None:
    resp = client.post(
        "/auth/login",
        data={"email": email, "password": password},
        follow_redirects=True,
    )
    assert resp.status_code == 200


def test_platform_admin_per_school_greeting_create_update_and_render(client: TestClient):
    """Verify Platform Admin can set and update custom greetings per school and dashboards render them."""
    _login(client, "superadmin@schoolpickup.local")

    # 1. Provision a new school with an Islamic greeting
    create_resp = client.post(
        "/platform/schools/create",
        json={
            "name": "Al-Noor Academy",
            "code": "ALNOOR-01",
            "contact_email": "info@alnoor.edu.ng",
            "greeting": "Assalamu Alaikum Wa rahmatullah",
            "admin_first_name": "Amina",
            "admin_last_name": "Yusuf",
            "admin_email": "admin@alnoor.edu.ng",
            "admin_password": "Password123!",
            "is_trial": True,
        },
        headers={"Accept": "application/json"},
    )
    assert create_resp.status_code == 201
    created = create_resp.json()
    alnoor_id = created["id"]
    assert created["greeting"] == "Assalamu Alaikum Wa rahmatullah"

    # 2. Seed a staff user and parent user for Al-Noor Academy
    db = SessionLocal()
    try:
        staff_user = User(
            school_id=alnoor_id,
            email="teacher.alnoor@alnoor.edu.ng",
            hashed_password=hash_password("Password123!"),
            first_name="Bilal",
            last_name="Ibrahim",
            role=UserRole.STAFF,
            is_active=True,
            is_verified=True,
        )
        parent_user = User(
            school_id=alnoor_id,
            email="parent.alnoor@alnoor.edu.ng",
            hashed_password=hash_password("Password123!"),
            first_name="Zainab",
            last_name="Musa",
            role=UserRole.PARENT,
            is_active=True,
            is_verified=True,
        )
        db.add_all([staff_user, parent_user])
        db.flush()
        db.add(StaffProfile(user_id=staff_user.id, employee_id="ALN-STF-01"))
        db.add(ParentProfile(user_id=parent_user.id))
        db.commit()
    finally:
        db.close()

    # 3. Verify Platform Admin Dashboard & School Detail display the configured greeting
    plat_dash = client.get("/platform/dashboard")
    assert plat_dash.status_code == 200
    assert "Assalamu Alaikum Wa rahmatullah" in plat_dash.text

    detail_resp = client.get(f"/platform/schools/{alnoor_id}")
    assert detail_resp.status_code == 200
    assert "Assalamu Alaikum Wa rahmatullah" in detail_resp.text

    # 4. Update School 1 (Greenwood) greeting to "Hi" via /platform/schools/1/greeting
    upd_resp = client.post(
        "/platform/schools/1/greeting",
        json={"greeting": "Hi"},
        headers={"Accept": "application/json"},
    )
    assert upd_resp.status_code == 200
    assert upd_resp.json()["greeting"] == "Hi"

    # 5. Verify School A (Al-Noor) Admin, Staff, Teacher, and Parent dashboards show "Assalamu Alaikum Wa rahmatullah"
    client.cookies.clear()
    _login(client, "admin@alnoor.edu.ng")
    alnoor_admin_dash = client.get("/admin/dashboard")
    assert alnoor_admin_dash.status_code == 200
    assert "Assalamu Alaikum Wa rahmatullah, Amina!" in alnoor_admin_dash.text

    client.cookies.clear()
    _login(client, "teacher.alnoor@alnoor.edu.ng")
    alnoor_staff_dash = client.get("/staff/dashboard")
    assert alnoor_staff_dash.status_code == 200
    assert "Assalamu Alaikum Wa rahmatullah, Bilal!" in alnoor_staff_dash.text
    alnoor_teacher_dash = client.get("/staff/teacher-dashboard")
    assert alnoor_teacher_dash.status_code == 200
    assert "Assalamu Alaikum Wa rahmatullah, Bilal!" in alnoor_teacher_dash.text

    client.cookies.clear()
    _login(client, "parent.alnoor@alnoor.edu.ng")
    alnoor_parent_dash = client.get("/parent/dashboard")
    assert alnoor_parent_dash.status_code == 200
    assert "Assalamu Alaikum Wa rahmatullah, Zainab!" in alnoor_parent_dash.text

    # Non-super-admin cannot change school greeting
    forbidden_resp = client.post(
        f"/platform/schools/{alnoor_id}/greeting",
        json={"greeting": "Blocked"},
        headers={"Accept": "application/json"},
    )
    assert forbidden_resp.status_code == 403

    # 6. Verify School 1 (Greenwood) dashboards show "Hi, <FirstName>!" (no hardcoded Hello)
    client.cookies.clear()
    _login(client, "funke.adeyemi@example.ng")
    gw_parent_dash = client.get("/parent/dashboard")
    assert gw_parent_dash.status_code == 200
    assert "Hi, Funke!" in gw_parent_dash.text
    assert "Hello, Funke!" not in gw_parent_dash.text

    client.cookies.clear()
    _login(client, "admin@greenwood.edu.ng")
    gw_admin_dash = client.get("/admin/dashboard")
    assert gw_admin_dash.status_code == 200
    assert "Hi," in gw_admin_dash.text

    # 7. Platform Admin edits greeting back to "Hello" via /edit endpoint
    client.cookies.clear()
    _login(client, "superadmin@schoolpickup.local")
    db = SessionLocal()
    try:
        gw = db.query(School).filter(School.id == 1).first()
        gw_name, gw_code, gw_email = gw.name, gw.code, gw.contact_email
    finally:
        db.close()

    edit_resp = client.post(
        "/platform/schools/1/edit",
        json={
            "name": gw_name,
            "code": gw_code,
            "contact_email": gw_email,
            "greeting": "Hello",
            "is_active": True,
        },
        headers={"Accept": "application/json"},
    )
    assert edit_resp.status_code == 200
    assert edit_resp.json()["greeting"] == "Hello"
