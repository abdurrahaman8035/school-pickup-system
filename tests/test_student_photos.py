"""Automated tests for student photograph uploads during registration and universal display across dashboards."""

import io
import os
import secrets
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.models.student import Student, ClassGroup
from app.models.user import User


def test_admin_register_student_with_photo_upload(client: TestClient):
    """Verify school admin can register a new student with a photo upload."""
    # 1. Login as School Admin
    login_resp = client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )
    assert login_resp.status_code == 200

    # 2. Prepare dummy photo file (1x1 PNG or small bytes)
    dummy_png = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15c4\x00\x00\x00\nIDATx\x9cc\x00\x01\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
    unique_adm = f"GWA/PHOTO/{secrets.token_hex(3).upper()}"

    # 3. Submit multipart form to /admin/students/create
    form_data = {
        "admission_number": unique_adm,
        "first_name": "Tariq",
        "last_name": "Bello",
        "gender": "Male"
    }
    files = {
        "photo": ("tariq_portrait.png", io.BytesIO(dummy_png), "image/png")
    }

    create_resp = client.post(
        "/admin/students/create",
        data=form_data,
        files=files,
        follow_redirects=False
    )
    assert create_resp.status_code == 303
    redirect_url = create_resp.headers["location"]
    student_id = int(redirect_url.split("/")[-1])

    # 4. Verify in DB
    db: Session = SessionLocal()
    uploaded_file_path = None
    try:
        student = db.query(Student).filter(Student.id == student_id).first()
        assert student is not None
        assert student.admission_number == unique_adm
        assert student.first_name == "Tariq"
        assert student.photo_url is not None
        assert student.photo_url.startswith("/static/uploads/students/photo_")
        assert student.photo_url.endswith(".png")

        # Verify file exists on disk
        relative_path = student.photo_url.lstrip("/")
        base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        disk_path = os.path.join(base_dir, "app", relative_path)
        assert os.path.isfile(disk_path)
        uploaded_file_path = disk_path

        # 5. Verify Student Directory displays photo
        dir_resp = client.get("/admin/students", headers={"Accept": "text/html"})
        assert dir_resp.status_code == 200
        assert student.photo_url in dir_resp.text
        assert "Tariq Bello" in dir_resp.text

        # 6. Verify Student Profile displays photo
        detail_resp = client.get(f"/admin/students/{student_id}", headers={"Accept": "text/html"})
        assert detail_resp.status_code == 200
        assert student.photo_url in detail_resp.text

    finally:
        if student_id:
            db.query(Student).filter(Student.id == student_id).delete()
            db.commit()
        db.close()
        if uploaded_file_path and os.path.isfile(uploaded_file_path):
            try:
                os.remove(uploaded_file_path)
            except OSError:
                pass


def test_admin_register_student_invalid_photo_format(client: TestClient):
    """Verify that unsupported file extensions are rejected with a clear error."""
    login_resp = client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )
    assert login_resp.status_code == 200

    form_data = {
        "admission_number": f"GWA/INV/{secrets.token_hex(3).upper()}",
        "first_name": "Invalid",
        "last_name": "PhotoTest",
        "gender": "Female"
    }
    files = {
        "photo": ("malicious.exe", io.BytesIO(b"MZ\x90\x00"), "application/octet-stream")
    }

    resp = client.post(
        "/admin/students/create",
        data=form_data,
        files=files
    )
    assert resp.status_code == 400
    assert "Unsupported image format" in resp.text


def test_admin_edit_student_update_photo(client: TestClient):
    """Verify school admin can update an existing student's photo."""
    login_resp = client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )
    assert login_resp.status_code == 200

    # Retrieve existing student Chioma Adeyemi (id=1)
    db: Session = SessionLocal()
    original_photo = None
    created_new_path = None
    try:
        chioma = db.query(Student).filter(Student.id == 1).first()
        assert chioma is not None
        original_photo = chioma.photo_url

        # Upload a new JPEG photo for Chioma
        dummy_jpg = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x01\x00`\x00`\x00\x00\xff\xdb\x00C\x00\x08\x06\x06\x07\x06\x05\x08\x07\x07\x07\t\t\x08\n\x0c\x14\r\x0c\x0b\x0b\x0c\x19\x12\x13\x0f\x14\x1d\x1a\x1f\x1e\x1d\x1a\x1c\x1c $.' \",#\x1c\x1c(7),01444\x1f'9=82<.342\xff\xc0\x00\x0b\x08\x00\x01\x00\x01\x01\x01\x11\x00\xff\xc4\x00\x1f\x00\x00\x01\x05\x01\x01\x01\x01\x01\x01\x00\x00\x00\x00\x00\x00\x00\x00\x01\x02\x03\x04\x05\x06\x07\x08\t\n\x0b\xff\xda\x00\x08\x01\x01\x00\x00?\x00\xbf\x00\xff\xd9"
        files = {
            "photo": ("chioma_updated.jpg", io.BytesIO(dummy_jpg), "image/jpeg")
        }
        edit_data = {
            "first_name": "Chioma",
            "last_name": "Adeyemi",
            "gender": "Female",
            "is_active": "on"
        }

        edit_resp = client.post(
            f"/admin/students/1/edit",
            data=edit_data,
            files=files,
            follow_redirects=False
        )
        assert edit_resp.status_code == 303

        db.refresh(chioma)
        assert chioma.photo_url is not None
        assert chioma.photo_url.startswith("/static/uploads/students/photo_")
        assert chioma.photo_url.endswith(".jpg")

        base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        created_new_path = os.path.join(base_dir, "app", chioma.photo_url.lstrip("/"))
        assert os.path.isfile(created_new_path)

    finally:
        # Restore Chioma's original photo
        chioma = db.query(Student).filter(Student.id == 1).first()
        if chioma:
            chioma.photo_url = original_photo
            db.commit()
        db.close()
        if created_new_path and os.path.isfile(created_new_path):
            try:
                os.remove(created_new_path)
            except OSError:
                pass


def test_universal_student_photo_display_and_qr_negative_constraint(client: TestClient):
    """
    Verify:
    1. Student photos display beside their names across dashboards, logs, and rosters.
    2. Student photos are STRICTLY EXCLUDED from drop-off and pickup pass displays (qr_display.html).
    """
    db: Session = SessionLocal()
    test_photo_url = "/static/uploads/students/photo_test_chioma_123.jpg"
    try:
        chioma = db.query(Student).filter(Student.id == 1).first()
        assert chioma is not None
        old_photo = chioma.photo_url
        chioma.photo_url = test_photo_url
        db.commit()

        # --- A. Check Admin Dashboard ---
        client.post(
            "/auth/login",
            json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
        )
        admin_dash = client.get("/admin/dashboard", headers={"Accept": "text/html"})
        assert admin_dash.status_code == 200
        assert test_photo_url in admin_dash.text
        assert "Chioma Adeyemi" in admin_dash.text

        # --- B. Check Guardians Directory (Linked Children modal and pills) ---
        guardians_page = client.get("/admin/guardians", headers={"Accept": "text/html"})
        assert guardians_page.status_code == 200
        assert test_photo_url in guardians_page.text

        # --- C. Check Attendance Report ---
        att_report = client.get("/admin/reports/attendance", headers={"Accept": "text/html"})
        assert att_report.status_code == 200
        # If Chioma has attendance records, photo should render
        if "Chioma Adeyemi" in att_report.text:
            assert test_photo_url in att_report.text

        # --- D. Check Staff Manual Entry ---
        client.post(
            "/auth/login",
            json={"email": "teacher.ade@greenwood.edu.ng", "password": "Password123!"}
        )
        manual_page = client.get("/staff/manual-entry", headers={"Accept": "text/html"})
        assert manual_page.status_code == 200
        assert test_photo_url in manual_page.text
        assert "Chioma Adeyemi" in manual_page.text

        # --- E. Check Parent Dashboard & Child Detail ---
        client.post(
            "/auth/login",
            json={"email": "funke.adeyemi@example.ng", "password": "Password123!"}
        )
        parent_dash = client.get("/parent/dashboard", headers={"Accept": "text/html"})
        assert parent_dash.status_code == 200
        assert test_photo_url in parent_dash.text
        assert "Chioma Adeyemi" in parent_dash.text

        child_detail = client.get("/parent/children/1", headers={"Accept": "text/html"})
        assert child_detail.status_code == 200
        assert test_photo_url in child_detail.text

        # --- F. Check Parent History Activity Feed ---
        parent_history = client.get("/parent/history", headers={"Accept": "text/html"})
        assert parent_history.status_code == 200
        if "Chioma Adeyemi" in parent_history.text:
            assert test_photo_url in parent_history.text

        # --- G. Check Classroom Alerts & Teacher Dashboard ---
        client.post(
            "/auth/login",
            json={"email": "teacher.ade@greenwood.edu.ng", "password": "Password123!"}
        )
        alerts_page = client.get("/staff/classroom-alerts", headers={"Accept": "text/html"})
        assert alerts_page.status_code == 200
        teacher_page = client.get("/staff/teacher-dashboard", headers={"Accept": "text/html"})
        assert teacher_page.status_code == 200
        if "Chioma Adeyemi" in teacher_page.text:
            assert test_photo_url in teacher_page.text

        # --- H. NEGATIVE CONSTRAINT: Drop-Off and Pick-Up Pass MUST NOT Display Student Photo ---
        client.post(
            "/auth/login",
            json={"email": "funke.adeyemi@example.ng", "password": "Password123!"}
        )
        qr_resp = client.get("/parent/qr/display?student_id=1&purpose=DROP_OFF", headers={"Accept": "text/html"})
        if qr_resp.status_code == 200:
            # Chioma's name and class must be present
            assert "Chioma Adeyemi" in qr_resp.text
            # But the student photo URL MUST NOT be rendered on the pass screen
            assert test_photo_url not in qr_resp.text
            # Specifically ensure passChildrenInfo has no student img
            assert 'id="passChildrenInfo"' in qr_resp.text
            # No img tag inside passChildrenInfo
            pass_info_snippet = qr_resp.text.split('id="passChildrenInfo"')[1].split('id="qrContainer"')[0]
            assert "<img" not in pass_info_snippet

    finally:
        chioma = db.query(Student).filter(Student.id == 1).first()
        if chioma:
            chioma.photo_url = old_photo
            db.commit()
        db.close()


def test_student_json_api_photo_url_support(client: TestClient):
    """Verify JSON endpoints properly accept, persist, and serialize photo_url."""
    login_resp = client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )
    assert login_resp.status_code == 200

    unique_adm = f"GWA/JSON/{secrets.token_hex(3).upper()}"
    sample_url = "/static/uploads/students/sample_remote_photo.jpg"

    create_resp = client.post(
        "/admin/students/create",
        json={
            "admission_number": unique_adm,
            "first_name": "Khadijah",
            "last_name": "Danjuma",
            "gender": "Female",
            "photo_url": sample_url
        }
    )
    assert create_resp.status_code == 200
    st_json = create_resp.json()
    assert st_json["photo_url"] == sample_url
    new_id = st_json["id"]

    try:
        # Check detail JSON endpoint
        detail_resp = client.get(
            f"/admin/students/{new_id}",
            headers={"Accept": "application/json"}
        )
        assert detail_resp.status_code == 200
        assert detail_resp.json()["photo_url"] == sample_url
    finally:
        db: Session = SessionLocal()
        db.query(Student).filter(Student.id == new_id).delete()
        db.commit()
        db.close()
