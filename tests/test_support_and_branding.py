"""Automated tests for SafePik branding, Help & Support section, and floating WhatsApp customer care button."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.config import settings
from app.database import SessionLocal
from app.models.school import School
from app.models.user import User, UserRole


def test_app_name_and_tagline_configuration():
    """Verify application brand name is SafePik with the new tagline."""
    assert settings.APP_NAME == "SafePik"
    assert settings.APP_TAGLINE == "Every Child. Safely Accounted For."
    assert settings.SUPPORT_WHATSAPP == "+2348140237801"
    assert "2348140237801" in settings.SUPPORT_WHATSAPP_LINK


def test_school_admin_account_has_help_and_support_section(client: TestClient):
    """
    Verify Help & Support card is located on School Admin account page below profile info:
    - Provides WhatsApp Customer Care contact (+2348140237801)
    - Provides direct phone contact (+2348140237801)
    - Contains direct WhatsApp chat link with pre-filled school context
    - Verified moved away from dashboard
    """
    db: Session = SessionLocal()
    admin = db.query(User).filter(User.role == UserRole.SCHOOL_ADMIN).first()
    db.close()

    # Login as school admin
    client.post(
        "/auth/login",
        json={"email": admin.email, "password": "Password123!"}
    )

    # 1. School Admin Account page -> MUST have Help & Support customer care card
    resp = client.get("/account")
    assert resp.status_code == 200
    html = resp.text

    assert "Help &amp; Support" in html or "Help & Support" in html
    assert "Customer Care" in html
    assert "2348140237801" in html
    assert "https://wa.me/2348140237801" in html
    assert "tel:+2348140237801" in html
    assert "SafePik" in html

    # 2. School Admin Dashboard -> Card is moved away to account page
    dash_resp = client.get("/admin/dashboard")
    assert dash_resp.status_code == 200
    assert "Need help with your" not in dash_resp.text


def test_floating_whatsapp_button_only_shown_to_school_admins(client: TestClient):
    """
    Verify floating WhatsApp customer care button is ONLY shown to school admins:
    - Present on school admin dashboard
    - NOT present on parent dashboard
    - NOT present on staff dashboard / scanner
    - NOT present on unauthenticated login page
    """
    db: Session = SessionLocal()
    admin = db.query(User).filter(User.role == UserRole.SCHOOL_ADMIN).first()
    db.close()

    # 1. School Admin Dashboard -> MUST show floating WhatsApp button
    client.post(
        "/auth/login",
        json={"email": admin.email, "password": "Password123!"}
    )
    admin_resp = client.get("/admin/dashboard")
    assert admin_resp.status_code == 200
    assert 'id="floatingWhatsappBtn"' in admin_resp.text
    assert 'class="floating-whatsapp-btn' in admin_resp.text
    assert 'https://wa.me/2348140237801' in admin_resp.text

    # 2. Staff Dashboard -> MUST NOT show floating WhatsApp button
    client.get("/auth/logout")
    client.post(
        "/auth/login",
        json={"email": "teacher.ade@greenwood.edu.ng", "password": "Password123!"}
    )
    staff_resp = client.get("/staff/dashboard")
    assert staff_resp.status_code == 200
    assert 'id="floatingWhatsappBtn"' not in staff_resp.text

    # 3. Parent Dashboard -> MUST NOT show floating WhatsApp button
    client.get("/auth/logout")
    client.post(
        "/auth/login",
        json={"email": "funke.adeyemi@example.ng", "password": "Password123!"}
    )
    parent_resp = client.get("/parent/dashboard")
    assert parent_resp.status_code == 200
    assert 'id="floatingWhatsappBtn"' not in parent_resp.text

    # 4. Unauthenticated Login Page -> MUST NOT show floating WhatsApp button
    client.get("/auth/logout")
    login_resp = client.get("/auth/login")
    assert login_resp.status_code == 200
    assert 'id="floatingWhatsappBtn"' not in login_resp.text


def test_safepik_branding_and_tagline_in_templates(client: TestClient):
    """
    Verify SafePik brand and tagline are rendered:
    - Navbar / footer display SafePik
    - Tagline 'Every Child. Safely Accounted For.' is displayed
    """
    resp = client.get("/auth/login")
    assert resp.status_code == 200
    assert "SafePik" in resp.text
    assert "Every Child. Safely Accounted For." in resp.text
    assert "SchoolPass" not in resp.text
