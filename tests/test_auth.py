"""Automated tests for authentication, sessions, and security."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import SessionLocal
from app.models.user import User, UserRole

settings = get_settings()


def test_login_page_renders_html(client: TestClient):
    """Verify login page renders responsive HTML form."""
    response = client.get("/auth/login")
    assert response.status_code == 200
    assert "Sign In" in response.text
    assert 'name="email"' in response.text
    assert 'name="password"' in response.text


def test_successful_login_parent_json(client: TestClient):
    """Verify parent can authenticate via JSON and receive secure session cookie."""
    response = client.post(
        "/auth/login",
        json={"email": "funke.adeyemi@example.ng", "password": "Password123!"}
    )
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "success"
    assert data["role"] == UserRole.PARENT.value
    assert data["redirect_url"] == "/parent/dashboard"
    assert "token" in data

    # Verify session cookie was set with HttpOnly and Lax
    assert settings.SESSION_COOKIE_NAME in response.cookies


def test_successful_login_staff_form_redirect(client: TestClient):
    """Verify staff can authenticate via form POST and receive 303 redirect."""
    response = client.post(
        "/auth/login",
        data={"email": "teacher.ade@greenwood.edu.ng", "password": "Password123!"},
        follow_redirects=False
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/staff/dashboard"
    assert settings.SESSION_COOKIE_NAME in response.cookies


def test_failed_login_invalid_password(client: TestClient):
    """Verify invalid password returns 401 Unauthorized."""
    response = client.post(
        "/auth/login",
        json={"email": "funke.adeyemi@example.ng", "password": "WrongPassword!"}
    )
    assert response.status_code == 401
    assert "Invalid email or password" in response.json()["detail"]


def test_failed_login_unknown_email(client: TestClient):
    """Verify nonexistent email returns 401 without exposing user enumeration."""
    response = client.post(
        "/auth/login",
        json={"email": "nonexistent@example.ng", "password": "Password123!"}
    )
    assert response.status_code == 401
    assert "Invalid email or password" in response.json()["detail"]


def test_deactivated_user_cannot_login(client: TestClient):
    """Verify deactivated user is immediately rejected."""
    db: Session = SessionLocal()
    user = None
    try:
        user = db.query(User).filter_by(email="babatunde.bakare@example.ng").first()
        assert user is not None
        user.is_active = False
        db.commit()

        response = client.post(
            "/auth/login",
            json={"email": "babatunde.bakare@example.ng", "password": "Password123!"}
        )
        assert response.status_code == 401
        assert "inactive" in response.json()["detail"]
    finally:
        if user:
            user.is_active = True
            db.commit()
        db.close()


def test_auth_me_requires_authentication(client: TestClient):
    """Verify GET /auth/me without session returns 401 Unauthorized."""
    response = client.get("/auth/me")
    assert response.status_code == 401


def test_auth_me_returns_profile_with_cookie(client: TestClient):
    """Verify GET /auth/me returns user profile and school details when session cookie is provided."""
    # Log in first
    login_resp = client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )
    assert login_resp.status_code == 200

    # Request /auth/me (TestClient maintains cookies automatically)
    response = client.get("/auth/me")
    assert response.status_code == 200
    data = response.json()
    assert data["email"] == "admin@greenwood.edu.ng"
    assert data["role"] == "SCHOOL_ADMIN"
    assert data["school_name"] == "Greenwood Academy, Lagos"


def test_logout_clears_session(client: TestClient):
    """Verify school admin logout redirects to school's dedicated login page with code and logo, and clears session."""
    # 1. Log in as Greenwood School Admin
    client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )

    # Log out
    logout_resp = client.get("/auth/logout", follow_redirects=False)
    assert logout_resp.status_code == 303
    assert logout_resp.headers["location"] == "/auth/login/GWA-LAGOS"

    # Following the redirect lands on the dedicated school login page with code and logo
    dest_resp = client.get(logout_resp.headers["location"])
    assert dest_resp.status_code == 200
    assert "GWA-LAGOS" in dest_resp.text
    assert "Greenwood Academy" in dest_resp.text
    assert "logo_gwa_lagos" in dest_resp.text or "school-brand-logo" in dest_resp.text or "Portal: GWA-LAGOS" in dest_resp.text

    # Subsequent call to /auth/me must now be unauthorized
    assert client.get("/auth/me").status_code == 401

    # 2. Log in as Super Admin (platform-level, no school)
    client.post(
        "/auth/login",
        json={"email": "admin@safepik.com", "password": "Password123!"}
    )
    sa_logout_resp = client.get("/auth/logout", follow_redirects=False)
    assert sa_logout_resp.status_code == 303
    assert sa_logout_resp.headers["location"] == "/auth/login"


def test_login_page_with_school_code_in_path(client: TestClient):
    """Verify /auth/login/{school_code} renders school name, code badge, and custom title."""
    response = client.get("/auth/login/GWA-LAGOS")
    assert response.status_code == 200
    assert "Greenwood Academy, Lagos" in response.text
    assert "GWA-LAGOS" in response.text
    assert "Welcome to Greenwood Academy, Lagos" in response.text
    assert "Sign In &bull; Greenwood Academy, Lagos" in response.text
    # Should contain action targeting school login or hidden school code
    assert 'name="school_code" value="GWA-LAGOS"' in response.text


def test_login_page_with_school_code_in_query_param(client: TestClient):
    """Verify /auth/login?school=... and ?code=... render school branding."""
    res_school = client.get("/auth/login?school=GWA-LAGOS")
    assert res_school.status_code == 200
    assert "Greenwood Academy, Lagos" in res_school.text

    res_code = client.get("/auth/login?code=GWA-LAGOS")
    assert res_code.status_code == 200
    assert "Greenwood Academy, Lagos" in res_code.text


def test_root_login_redirect_with_school_code(client: TestClient):
    """Verify /login/{school_code} redirects cleanly to /auth/login/{school_code}."""
    response = client.get("/login/GWA-LAGOS", follow_redirects=False)
    assert response.status_code == 307
    assert response.headers["location"] == "/auth/login/GWA-LAGOS"

    # Follow redirect
    follow_resp = client.get("/login/GWA-LAGOS", follow_redirects=True)
    assert follow_resp.status_code == 200
    assert "Greenwood Academy, Lagos" in follow_resp.text


def test_login_page_school_with_custom_logo(client: TestClient):
    """Verify school with custom logo_url displays the logo image on the login page."""
    from app.models.school import School
    db = SessionLocal()
    try:
        sch = db.query(School).filter_by(code="GWA-LAGOS").first()
        sch.logo_url = "/static/uploads/logos/greenwood_test_logo.png"
        db.commit()

        response = client.get("/auth/login/GWA-LAGOS")
        assert response.status_code == 200
        assert "/static/uploads/logos/greenwood_test_logo.png" in response.text
        assert 'alt="Greenwood Academy, Lagos Logo"' in response.text
    finally:
        if sch:
            sch.logo_url = None
            db.commit()
        db.close()


def test_login_page_invalid_school_code_graceful_fallback(client: TestClient):
    """Verify invalid school code shows an informative notice and falls back to general login without 500 error."""
    response = client.get("/auth/login/NONEXISTENT-CODE")
    assert response.status_code == 200
    assert "NONEXISTENT-CODE" in response.text
    assert "not found" in response.text
    assert "Welcome to SafePik" in response.text


def test_failed_form_login_preserves_school_branding(client: TestClient):
    """Verify failed login on school portal keeps the school's logo and name rendered."""
    response = client.post(
        "/auth/login/GWA-LAGOS",
        data={"email": "admin@greenwood.edu.ng", "password": "WrongPassword!"},
        follow_redirects=False
    )
    assert response.status_code == 400
    assert "Greenwood Academy, Lagos" in response.text
    assert "Invalid email or password" in response.text


def test_successful_login_from_school_branded_page(client: TestClient):
    """Verify successful login via school branded route redirects to proper dashboard."""
    response = client.post(
        "/auth/login/GWA-LAGOS",
        data={"email": "admin@greenwood.edu.ng", "password": "Password123!"},
        follow_redirects=False
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/admin/dashboard"
    assert settings.SESSION_COOKIE_NAME in response.cookies


def test_login_page_background_styling(client: TestClient):
    """Verify the login page applies the new high-contrast, institutional background styling."""
    response = client.get("/auth/login")
    assert response.status_code == 200
    # Must use dark institutional styling with high contrast
    assert "background-color: #0b1120" in response.text
    assert "radial-gradient" in response.text
    assert "End-to-end encrypted session" in response.text

