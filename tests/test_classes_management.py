"""Automated tests for Classes and Sections management, pupil counts, teacher assignments, and navigation."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.models.student import ClassGroup, Student, SchoolSection
from app.models.user import User, StaffProfile


def test_admin_dashboard_active_classes_link_and_add_class_button(client: TestClient):
    """Verify School Admin dashboard has clickable Active Classes stat card and Add Class button beside Add Student."""
    client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )

    resp = client.get("/admin/dashboard")
    assert resp.status_code == 200
    html = resp.text

    # 1. 'Add Class' and 'Add Section' buttons beside 'Add Student' (replaced Export CSV)
    assert "Add Student" in html
    assert "Add Class" in html
    assert "Add Section" in html
    assert 'href="/admin/classes?action=add"' in html or 'href="/admin/classes"' in html
    assert 'href="/admin/classes?action=add_section"' in html

    # 2. 'Active Classes' stat card is a clickable link to /admin/classes
    assert 'href="/admin/classes"' in html
    assert "Active Classes" in html


def test_classes_list_page_and_json_api(client: TestClient):
    """Verify classes and sections page displays class list, pupil counts, and teacher info."""
    client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )

    # 1. HTML View
    html_resp = client.get("/admin/classes")
    assert html_resp.status_code == 200
    html = html_resp.text
    assert "Classes &amp; Sections" in html or "Classes & Sections" in html
    assert "Enrolled Children" in html
    assert "Class Teacher" in html
    assert "Add Class" in html

    # Verify links to class members and teachers
    assert "/admin/students?class_id=" in html
    assert "/admin/classes/" in html

    # 2. JSON API
    json_resp = client.get("/admin/classes", headers={"Accept": "application/json"})
    assert json_resp.status_code == 200
    data = json_resp.json()
    assert "classes" in data
    assert "total_classes" in data
    assert "total_pupils_in_classes" in data
    assert len(data["classes"]) > 0

    first_class = data["classes"][0]
    assert "id" in first_class
    assert "name" in first_class
    assert "student_count" in first_class
    assert isinstance(first_class["student_count"], int)


def test_class_lifecycle_add_edit_delete(client: TestClient):
    """Verify full CRUD lifecycle for classes & sections."""
    client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )

    # Find a Greenwood staff member to assign
    db: Session = SessionLocal()
    staff_user = db.query(User).filter(
        User.email == "teacher.ade@greenwood.edu.ng"
    ).first()
    assert staff_user is not None
    teacher_id = staff_user.id
    db.close()

    # 1. CREATE CLASS
    create_resp = client.post(
        "/admin/classes/create",
        data={
            "name": "Grade 5 Platinum",
            "grade_level": "Grade 5",
            "assigned_teacher_id": str(teacher_id)
        },
        follow_redirects=True
    )
    assert create_resp.status_code == 200
    assert "created successfully" in create_resp.text
    assert "Grade 5 Platinum" in create_resp.text

    # Verify in DB
    db = SessionLocal()
    created_class = db.query(ClassGroup).filter(
        ClassGroup.name == "Grade 5 Platinum"
    ).first()
    assert created_class is not None
    assert created_class.grade_level == "Grade 5"
    class_id = created_class.id

    # Verify teacher was assigned
    staff_profile = db.query(StaffProfile).filter(StaffProfile.user_id == teacher_id).first()
    assert staff_profile is not None
    assert staff_profile.assigned_class_id == class_id
    db.close()

    # 2. DETAIL VIEW
    detail_resp = client.get(f"/admin/classes/{class_id}")
    assert detail_resp.status_code == 200
    assert "Grade 5 Platinum" in detail_resp.text
    assert "Adekunle" in detail_resp.text or "teacher.ade" in detail_resp.text

    # JSON detail view
    json_detail = client.get(f"/admin/classes/{class_id}", headers={"Accept": "application/json"})
    assert json_detail.status_code == 200
    jd = json_detail.json()
    assert jd["name"] == "Grade 5 Platinum"
    assert jd["primary_teacher"]["id"] == teacher_id

    # 3. EDIT CLASS
    edit_resp = client.post(
        f"/admin/classes/{class_id}/edit",
        data={
            "name": "Grade 5 Diamond",
            "grade_level": "Year 5",
            "assigned_teacher_id": "0"  # Unassign teacher
        },
        follow_redirects=True
    )
    assert edit_resp.status_code == 200
    assert "updated successfully" in edit_resp.text

    # Verify edit in DB
    db = SessionLocal()
    updated_class = db.query(ClassGroup).filter(ClassGroup.id == class_id).first()
    assert updated_class.name == "Grade 5 Diamond"
    assert updated_class.grade_level == "Year 5"

    # Teacher should now be unassigned
    staff_profile = db.query(StaffProfile).filter(StaffProfile.user_id == teacher_id).first()
    assert staff_profile.assigned_class_id is None
    db.close()

    # 4. DELETE CLASS (with pupil safety)
    # Temporarily assign a student to this class
    db = SessionLocal()
    student = db.query(Student).filter(Student.school_id == 1).first()
    orig_class_id = student.class_group_id
    student.class_group_id = class_id
    db.commit()
    db.close()

    del_resp = client.post(
        f"/admin/classes/{class_id}/delete",
        follow_redirects=True
    )
    assert del_resp.status_code == 200
    assert "deleted successfully" in del_resp.text

    # Verify class deleted and student was set to Unassigned (None)
    db = SessionLocal()
    assert db.query(ClassGroup).filter(ClassGroup.id == class_id).first() is None
    student_after = db.query(Student).filter(Student.id == student.id).first()
    assert student_after.class_group_id is None

    # Restore original class id for student
    student_after.class_group_id = orig_class_id
    db.commit()
    db.close()


def test_cross_school_class_isolation(client: TestClient):
    """Verify Starlight School Admin cannot view or manipulate Greenwood classes."""
    # Login as Starlight Admin
    client.post(
        "/auth/login",
        json={"email": "admin@starlight.edu.ng", "password": "Password123!"}
    )

    db: Session = SessionLocal()
    greenwood_class = db.query(ClassGroup).filter(ClassGroup.school_id == 1).first()
    assert greenwood_class is not None
    gw_class_id = greenwood_class.id
    db.close()

    # Attempt to view Greenwood class detail
    view_resp = client.get(f"/admin/classes/{gw_class_id}", follow_redirects=False)
    assert view_resp.status_code in [303, 404]

    # Attempt to edit Greenwood class
    edit_resp = client.post(
        f"/admin/classes/{gw_class_id}/edit",
        data={"name": "Hacked Class", "grade_level": "Hacked"},
        follow_redirects=False
    )
    assert edit_resp.status_code in [303, 404]

    # Verify Greenwood class was not modified
    db = SessionLocal()
    gw_class = db.query(ClassGroup).filter(ClassGroup.id == gw_class_id).first()
    assert gw_class.name != "Hacked Class"
    db.close()


def test_section_lifecycle_add_edit_assign_and_delete(client: TestClient):
    """Verify adding sections, assigning classes to sections, filtering, and safe deletion."""
    client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )

    db: Session = SessionLocal()
    # Find two classes belonging to Greenwood (school_id == 1)
    classes = db.query(ClassGroup).filter(ClassGroup.school_id == 1).limit(2).all()
    assert len(classes) >= 2
    c1_id = classes[0].id
    c2_id = classes[1].id
    c1_name = classes[0].name
    c2_name = classes[1].name
    db.close()

    # 1. ADD SECTION (with c1_id initially assigned)
    create_resp = client.post(
        "/admin/sections/create",
        data={
            "name": "Junior Secondary (JSS)",
            "description": "Grades 7 to 9 / Basic 7 to 9",
            "class_ids": [str(c1_id)]
        },
        follow_redirects=True
    )
    assert create_resp.status_code == 200
    assert "Junior Secondary (JSS)" in create_resp.text
    assert "created successfully" in create_resp.text

    # Verify in DB
    db = SessionLocal()
    section = db.query(SchoolSection).filter(
        SchoolSection.school_id == 1,
        SchoolSection.name == "Junior Secondary (JSS)"
    ).first()
    assert section is not None
    sec_id = section.id
    assert section.description == "Grades 7 to 9 / Basic 7 to 9"

    # Verify c1 has section_id set
    c1 = db.query(ClassGroup).filter(ClassGroup.id == c1_id).first()
    assert c1.section_id == sec_id
    db.close()

    # 2. ASSIGN CLASSES TO SECTION (assign both c1 and c2)
    assign_resp = client.post(
        f"/admin/sections/{sec_id}/assign-classes",
        data={
            "class_ids": [str(c1_id), str(c2_id)]
        },
        follow_redirects=True
    )
    assert assign_resp.status_code == 200
    assert "Assigned 2 class(es)" in assign_resp.text or "Junior Secondary" in assign_resp.text

    db = SessionLocal()
    c2 = db.query(ClassGroup).filter(ClassGroup.id == c2_id).first()
    assert c2.section_id == sec_id
    db.close()

    # 3. FILTER CLASSES BY SECTION
    filter_resp = client.get(f"/admin/classes?section_id={sec_id}")
    assert filter_resp.status_code == 200
    filter_html = filter_resp.text
    assert c1_name in filter_html
    assert c2_name in filter_html

    # JSON API test
    json_resp = client.get("/admin/classes", headers={"Accept": "application/json"})
    assert json_resp.status_code == 200
    json_data = json_resp.json()
    assert "sections" in json_data
    matching_sec = next((s for s in json_data["sections"] if s["id"] == sec_id), None)
    assert matching_sec is not None
    assert matching_sec["name"] == "Junior Secondary (JSS)"
    assert c1_id in matching_sec["class_ids"]
    assert c2_id in matching_sec["class_ids"]

    # 4. EDIT SECTION
    edit_resp = client.post(
        f"/admin/sections/{sec_id}/edit",
        data={
            "name": "Middle School / JSS",
            "description": "Updated Middle School section",
            "class_ids": [str(c1_id)]  # Remove c2
        },
        follow_redirects=True
    )
    assert edit_resp.status_code == 200
    assert "Middle School / JSS" in edit_resp.text

    db = SessionLocal()
    section = db.query(SchoolSection).filter(SchoolSection.id == sec_id).first()
    assert section.name == "Middle School / JSS"
    c1 = db.query(ClassGroup).filter(ClassGroup.id == c1_id).first()
    c2 = db.query(ClassGroup).filter(ClassGroup.id == c2_id).first()
    assert c1.section_id == sec_id
    assert c2.section_id is None  # c2 was unassigned
    db.close()

    # 5. DELETE SECTION (classes must remain intact and be unassigned)
    del_resp = client.post(
        f"/admin/sections/{sec_id}/delete",
        follow_redirects=True
    )
    assert del_resp.status_code == 200
    assert "deleted successfully" in del_resp.text

    db = SessionLocal()
    assert db.query(SchoolSection).filter(SchoolSection.id == sec_id).first() is None
    c1 = db.query(ClassGroup).filter(ClassGroup.id == c1_id).first()
    assert c1 is not None  # Class still exists!
    assert c1.section_id is None  # Unassigned!
    db.close()


def test_class_section_assignment_via_class_forms(client: TestClient):
    """Verify assigning section directly during class creation and editing."""
    client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )

    db: Session = SessionLocal()
    # Create a test section
    sec = SchoolSection(school_id=1, name="Primary Division")
    db.add(sec)
    db.commit()
    sec_id = sec.id
    db.close()

    # 1. Create class directly with section_id
    resp = client.post(
        "/admin/classes/create",
        data={
            "name": "Primary 6 Emerald",
            "grade_level": "Primary 6",
            "section_id": str(sec_id)
        },
        follow_redirects=True
    )
    assert resp.status_code == 200
    assert "Primary 6 Emerald" in resp.text

    db = SessionLocal()
    new_class = db.query(ClassGroup).filter(
        ClassGroup.school_id == 1,
        ClassGroup.name == "Primary 6 Emerald"
    ).first()
    assert new_class is not None
    assert new_class.section_id == sec_id
    class_id = new_class.id
    db.close()

    # 2. Edit class to unassign section (section_id = 0)
    edit_resp = client.post(
        f"/admin/classes/{class_id}/edit",
        data={
            "name": "Primary 6 Emerald",
            "grade_level": "Primary 6",
            "section_id": "0"
        },
        follow_redirects=True
    )
    assert edit_resp.status_code == 200

    db = SessionLocal()
    updated_class = db.query(ClassGroup).filter(ClassGroup.id == class_id).first()
    assert updated_class.section_id is None

    # Clean up test class & section
    db.delete(updated_class)
    sec_to_del = db.query(SchoolSection).filter(SchoolSection.id == sec_id).first()
    if sec_to_del:
        db.delete(sec_to_del)
    db.commit()
    db.close()


def test_cross_school_section_isolation(client: TestClient):
    """Verify Starlight School Admin cannot tamper with Greenwood's sections."""
    db: Session = SessionLocal()
    # Create section in Greenwood (school_id=1)
    gw_sec = SchoolSection(school_id=1, name="Greenwood High Section")
    db.add(gw_sec)
    db.commit()
    gw_sec_id = gw_sec.id
    db.close()

    # Login as Starlight Admin (school_id != 1)
    client.post(
        "/auth/login",
        json={"email": "admin@starlight.edu.ng", "password": "Password123!"}
    )

    # Attempt to edit Greenwood section
    edit_resp = client.post(
        f"/admin/sections/{gw_sec_id}/edit",
        data={"name": "Hacked Section"},
        follow_redirects=False
    )
    assert edit_resp.status_code in [303, 400, 404]

    # Attempt to delete Greenwood section
    del_resp = client.post(
        f"/admin/sections/{gw_sec_id}/delete",
        follow_redirects=False
    )
    assert del_resp.status_code in [303, 400, 404]

    # Verify Greenwood section was not changed
    db = SessionLocal()
    check_sec = db.query(SchoolSection).filter(SchoolSection.id == gw_sec_id).first()
    assert check_sec is not None
    assert check_sec.name == "Greenwood High Section"

    # Clean up
    db.delete(check_sec)
    db.commit()
    db.close()


def test_class_detail_icon_text_spacing_design(client: TestClient):
    """Verify /admin/classes/{id} and base design system enforce spacing between icons and text."""
    client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )

    db = SessionLocal()
    cg = db.query(ClassGroup).filter(ClassGroup.school_id == 1).first()
    class_id = cg.id
    # Ensure a staff profile is assigned to this class so teacher details render
    staff_prof = db.query(StaffProfile).join(User).filter(User.school_id == 1).first()
    if staff_prof:
        staff_prof.assigned_class_id = class_id
        db.commit()
    db.close()

    resp = client.get(f"/admin/classes/{class_id}")
    assert resp.status_code == 200
    html = resp.text

    # Global fractional utility definitions and universal icon-text spacing rules must be present
    assert ".me-1\\.5" in html
    assert ".gap-1\\.5" in html
    assert ".gap-2\\.5" in html
    assert "a:not(.btn):not(.navbar-brand) > i.bi:first-child" in html
    assert ".badge > i.bi:first-child" in html

    # Class detail teacher & roster labels must separate icons and text cleanly
    assert "<span>Class Teacher Details</span>" in html
    assert "<span>Enrolled Class Members</span>" in html
    assert "<span>Email:</span>" in html
    assert "<span>Phone:</span>" in html
    assert "<span>Account Status:</span>" in html

    # Enrolled Class Members table must not show the Gender column
    enrolled_section = html.split("<span>Enrolled Class Members</span>")[1].split("</table>")[0]
    assert ">Gender<" not in enrolled_section


