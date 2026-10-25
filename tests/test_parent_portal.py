"""Automated tests for Parent Portal, child selection, and status tracking."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.models.student import Student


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
