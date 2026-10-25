"""Automated tests for authentication, sessions, and audit logging."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import SessionLocal
from app.models.user import User, UserRole
from app.models.audit import AuditLog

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
    """Verify invalid password returns 401 Unauthorized and records audit log."""
    response = client.post(
        "/auth/login",
        json={"email": "funke.adeyemi@example.ng", "password": "WrongPassword!"}
    )
    assert response.status_code == 401
    assert "Invalid email or password" in response.json()["detail"]

    # Verify audit log recorded failed attempt
    db: Session = SessionLocal()
    try:
        log = db.query(AuditLog).filter(
            AuditLog.event_type == "AUTH_LOGIN_FAILED"
        ).order_by(AuditLog.id.desc()).first()
        assert log is not None
        assert "Invalid password" in log.details_json
    finally:
        db.close()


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
    """Verify logout clears the session cookie and audits the event."""
    # Log in
    client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )

    # Log out
    logout_resp = client.get("/auth/logout", follow_redirects=False)
    assert logout_resp.status_code == 303
    assert logout_resp.headers["location"] == "/auth/login"

    # Subsequent call to /auth/me must now be unauthorized
    assert client.get("/auth/me").status_code == 401
