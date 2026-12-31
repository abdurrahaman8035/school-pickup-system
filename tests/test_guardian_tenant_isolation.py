"""Tests for Cross-School Tenant Isolation in Guardian Authorization & Linking."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.models.student import Student, StudentGuardian
from app.models.user import User, ParentProfile


def test_authorize_collector_dropdown_only_shows_current_school_guardians(client: TestClient):
    """
    Verify that in Authorize Collector / Guardian on the Student Profile Details page,
    the 'Select Registered Parent Account' dropdown only displays guardians belonging
    to the current school and strictly excludes guardians from other schools.
    """
    db: Session = SessionLocal()
    try:
        chioma = db.query(Student).filter(Student.admission_number == "GWA/2026/001").first()
        assert chioma is not None, "Chioma Adeyemi must exist in seed data"

        amina = db.query(Student).filter(Student.admission_number == "SPS/2026/001").first()
        assert amina is not None, "Amina Bello must exist in seed data"

        aisha_user = db.query(User).filter(User.email == "aisha.bello@example.ng").first()
        assert aisha_user is not None, "Aisha Bello (Starlight Parent) must exist in seed data"
    finally:
        db.close()

    # 1. Login as Greenwood Admin (School 1)
    login_resp = client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )
    assert login_resp.status_code == 200

    # 2. View Chioma's Student Profile Details page
    detail_resp = client.get(f"/admin/students/{chioma.id}")
    assert detail_resp.status_code == 200
    html = detail_resp.text

    # Verify Greenwood parents are present
    assert "funke.adeyemi@example.ng" in html
    assert "babatunde.bakare@example.ng" in html

    # CRITICAL: Starlight parent Aisha Bello MUST NOT appear in Greenwood's dropdown
    assert "aisha.bello@example.ng" not in html
    assert "Aisha Bello" not in html

    # Verify that Funke Adeyemi (already linked to Chioma) is marked as disabled / already authorized
    assert "Already Authorized" in html or "Already Linked" in html

    # 3. Login as Starlight Admin (School 2)
    login_starlight = client.post(
        "/auth/login",
        json={"email": "admin@starlight.edu.ng", "password": "Password123!"}
    )
    assert login_starlight.status_code == 200

    # 4. View Amina's Student Profile Details page
    amina_resp = client.get(f"/admin/students/{amina.id}")
    assert amina_resp.status_code == 200
    amina_html = amina_resp.text

    # Starlight parent Aisha Bello MUST be present
    assert "aisha.bello@example.ng" in amina_html

    # Greenwood parents MUST NOT appear in Starlight's dropdown
    assert "funke.adeyemi@example.ng" not in amina_html
    assert "babatunde.bakare@example.ng" not in amina_html
    assert "musa.driver@example.ng" not in amina_html


def test_cross_school_guardian_linking_post_rejected(client: TestClient):
    """
    Verify that an administrator from School A cannot link a guardian from School B
    to a student in School A via direct POST /admin/students/{student_id}/guardians.
    """
    db: Session = SessionLocal()
    try:
        chioma = db.query(Student).filter(Student.admission_number == "GWA/2026/001").first()
        aisha_user = db.query(User).filter(User.email == "aisha.bello@example.ng").first()
        assert chioma is not None and aisha_user is not None
        aisha_parent_id = aisha_user.parent_profile.id
    finally:
        db.close()

    # Login as Greenwood Admin
    client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )

    # Attempt to link Aisha Bello (School 2 parent) to Chioma (School 1 student)
    resp = client.post(
        f"/admin/students/{chioma.id}/guardians",
        json={
            "parent_id": aisha_parent_id,
            "relationship_type": "AUTHORIZED_RELATIVE",
            "can_dropoff": True,
            "can_pickup": True
        }
    )
    # Must be rejected because parent does not belong to this school
    assert resp.status_code == 404
    assert "not found in your school" in resp.json()["detail"].lower()


def test_cross_school_link_child_to_guardian_rejected(client: TestClient):
    """
    Verify that Greenwood Admin cannot link students to a Starlight guardian
    via POST /admin/guardians/{parent_id}/link-child.
    """
    db: Session = SessionLocal()
    try:
        chioma = db.query(Student).filter(Student.admission_number == "GWA/2026/001").first()
        aisha_user = db.query(User).filter(User.email == "aisha.bello@example.ng").first()
        aisha_parent_id = aisha_user.parent_profile.id
    finally:
        db.close()

    client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )

    resp = client.post(
        f"/admin/guardians/{aisha_parent_id}/link-child",
        json={
            "student_ids": [chioma.id],
            "relationship_type": "OTHER",
            "can_dropoff": True,
            "can_pickup": True
        }
    )
    assert resp.status_code == 400
    assert "not found in your school" in resp.json()["detail"].lower()


def test_cross_school_guardian_edit_and_delete_rejected(client: TestClient):
    """
    Verify that Greenwood Admin cannot edit or delete a Starlight guardian.
    """
    db: Session = SessionLocal()
    try:
        aisha_user = db.query(User).filter(User.email == "aisha.bello@example.ng").first()
        aisha_parent_id = aisha_user.parent_profile.id
    finally:
        db.close()

    client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )

    # Attempt edit
    edit_resp = client.post(
        f"/admin/guardians/{aisha_parent_id}/edit",
        json={
            "first_name": "Hacked",
            "last_name": "Aisha",
            "email": "hacked.aisha@example.ng"
        }
    )
    assert edit_resp.status_code == 400
    assert "not found in your school" in edit_resp.json()["detail"].lower()

    # Attempt delete
    del_resp = client.post(
        f"/admin/guardians/{aisha_parent_id}/delete",
        headers={"Accept": "application/json"}
    )
    assert del_resp.status_code == 400
    assert "not found in your school" in del_resp.json()["detail"].lower()
