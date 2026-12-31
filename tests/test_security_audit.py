"""Automated tests for Milestone 13: Security hardening, tenant boundaries, and credential safeguards."""

import hashlib
import pytest
from fastapi.testclient import TestClient
from itsdangerous import URLSafeTimedSerializer
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import SessionLocal
from app.models.user import User, UserRole
from app.models.qr_pass import QRPass
from app.security.session import create_session_token


def test_secret_key_configuration():
    """Verify application requires a non-trivial secret key."""
    settings = get_settings()
    assert len(settings.SECRET_KEY) >= 32
    assert settings.SECRET_KEY != "insecure-default"


def test_raw_tokens_never_persisted_in_database(client: TestClient):
    """
    CRITICAL CRYPTOGRAPHIC RULE:
    Raw bearer tokens must NEVER be stored in plain text in the database.
    Only SHA-256 hashes are persisted.
    """
    client.post(
        "/auth/login",
        json={"email": "funke.adeyemi@example.ng", "password": "Password123!"}
    )

    gen_resp = client.post(
        "/parent/qr/generate",
        json={"student_id": 1, "purpose": "DROP_OFF"}
    )
    assert gen_resp.status_code == 200
    raw_token = gen_resp.json()["raw_token"]
    pass_id = gen_resp.json()["id"]

    db: Session = SessionLocal()
    try:
        qr_pass = db.query(QRPass).filter(QRPass.id == pass_id).first()
        assert qr_pass is not None
        # Must NOT equal raw token
        assert qr_pass.token_hash != raw_token
        # Must match SHA-256 hash
        expected_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
        assert qr_pass.token_hash == expected_hash
    finally:
        db.close()


def test_forged_session_cookie_rejected(client: TestClient):
    """Verify forged, tampered, or fabricated session cookies are immediately rejected."""
    # Attempt 1: completely fabricated cookie value
    client.cookies.set("spds_session", "fabricated.session.token.forgery")
    resp = client.get("/auth/me")
    assert resp.status_code == 401

    # Attempt 2: a validly-structured token but signed with a DIFFERENT (wrong) secret key.
    # We use itsdangerous directly here so we can control the signing secret,
    # bypassing create_session_token which always uses the real application secret.
    wrong_serializer = URLSafeTimedSerializer(
        secret_key="totally-wrong-secret-key-that-is-not-the-real-one",
        salt="school-pickup-session-salt",
    )
    mis_signed_token = wrong_serializer.dumps(
        {"user_id": 1, "school_id": 1, "role": "SUPER_ADMIN"}
    )
    client.cookies.set("spds_session", mis_signed_token)
    resp2 = client.get("/auth/me")
    assert resp2.status_code == 401


def test_deactivated_account_session_revoked(client: TestClient):
    """Verify that a deactivated user's session is immediately invalid."""
    db: Session = SessionLocal()
    user = db.query(User).filter(User.email == "teacher.ade@greenwood.edu.ng").first()
    assert user is not None, "Seed data must include teacher.ade@greenwood.edu.ng"
    user_id = user.id

    # Create valid session token using the real function (accepts a User ORM object)
    token = create_session_token(user)

    # Deactivate user in DB
    user.is_active = False
    db.commit()
    db.close()

    try:
        client.cookies.set("spds_session", token)
        resp = client.get("/staff/dashboard")
        assert resp.status_code == 401
    finally:
        # Re-activate user so other tests are unaffected
        db2 = SessionLocal()
        u = db2.query(User).filter(User.id == user_id).first()
        u.is_active = True
        db2.commit()
        db2.close()


def test_http_security_headers_and_cache_control(client: TestClient):
    """Verify defense-in-depth HTTP security headers and Cache-Control are present on responses."""
    resp = client.get("/auth/login")
    assert resp.status_code == 200
    assert resp.headers.get("X-Content-Type-Options") == "nosniff"
    assert resp.headers.get("X-Frame-Options") == "DENY"
    assert resp.headers.get("X-XSS-Protection") == "1; mode=block"
    assert resp.headers.get("Referrer-Policy") == "strict-origin-when-cross-origin"
    assert "camera=(self)" in resp.headers.get("Permissions-Policy", "")
    assert resp.headers.get("Cross-Origin-Opener-Policy") == "same-origin"
    assert resp.headers.get("Cross-Origin-Resource-Policy") == "same-origin"
    assert "frame-ancestors 'none'" in resp.headers.get("Content-Security-Policy", "")
    assert "no-store" in resp.headers.get("Cache-Control", "")


def test_session_revoked_immediately_on_password_change(client: TestClient):
    """Verify that changing a user's password immediately invalidates old session tokens."""
    from app.security.hashing import hash_password
    settings = get_settings()

    db: Session = SessionLocal()
    user = db.query(User).filter(User.email == "teacher.ade@greenwood.edu.ng").first()
    assert user is not None
    user_id = user.id
    original_hash = user.hashed_password

    # Issue a session token bound to the original password hash
    old_token = create_session_token(user)

    # Rotate user's password hash in database
    user.hashed_password = hash_password("RotatedPassword999!")
    db.commit()
    db.close()

    try:
        client.cookies.clear()
        client.cookies.set(settings.SESSION_COOKIE_NAME, old_token)
        resp = client.get("/auth/me")
        assert resp.status_code == 401
    finally:
        db2 = SessionLocal()
        u = db2.query(User).filter(User.id == user_id).first()
        u.hashed_password = original_hash
        db2.commit()
        db2.close()
        client.cookies.clear()


def test_login_brute_force_rate_limiting_and_audit_trail(client: TestClient):
    """Verify repeated failed logins trigger temporary lockout and record audit events."""
    from app.services.auth_service import AuthService
    from app.models.audit import AuditLog

    target_email = "bruteforce.target@example.ng"
    AuthService.clear_failed_attempts()

    try:
        # Exhaust allowed failed attempts
        for _ in range(AuthService.MAX_FAILED_ATTEMPTS):
            r = client.post("/auth/login", json={"email": target_email, "password": "BadPassword!"})
            assert r.status_code == 401

        # Next attempt must be blocked by rate limiter
        locked_resp = client.post("/auth/login", json={"email": target_email, "password": "BadPassword!"})
        assert locked_resp.status_code == 401
        assert "Too many failed login attempts" in locked_resp.json()["detail"]

        # Verify AUTH_LOCKOUT recorded in AuditLog
        db = SessionLocal()
        lockout_log = db.query(AuditLog).filter(
            AuditLog.event_type == "AUTH_LOCKOUT",
            AuditLog.target_id == target_email
        ).first()
        assert lockout_log is not None
        db.close()
    finally:
        AuthService.clear_failed_attempts()


def test_file_upload_magic_signature_and_svg_xss_rejection():
    """Verify file upload validator enforces magic bytes and blocks disguised executables & SVG XSS."""
    from app.security.validators import validate_uploaded_file_bytes

    allowed_imgs = {".png", ".jpg", ".jpeg", ".svg"}

    # 1. Disguised Windows executable renamed to .png
    err_exe = validate_uploaded_file_bytes("avatar.png", b"MZ\x90\x00\x03\x00", allowed_imgs, 5 * 1024 * 1024)
    assert err_exe is not None
    assert "Malicious or executable" in err_exe

    # 2. Invalid PNG magic signature
    err_fake_png = validate_uploaded_file_bytes("avatar.png", b"not-a-valid-png-header", allowed_imgs, 5 * 1024 * 1024)
    assert err_fake_png is not None
    assert "Invalid PNG" in err_fake_png

    # 3. SVG containing XSS <script> tag
    malicious_svg = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
    err_svg = validate_uploaded_file_bytes("logo.svg", malicious_svg, allowed_imgs, 5 * 1024 * 1024)
    assert err_svg is not None
    assert "Unsafe SVG" in err_svg

    # 4. Clean valid SVG passes
    clean_svg = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100"><circle cx="50" cy="50" r="40"/></svg>'
    assert validate_uploaded_file_bytes("logo.svg", clean_svg, allowed_imgs, 5 * 1024 * 1024) is None


def test_logout_open_redirect_protection(client: TestClient):
    """Verify malicious school_code query parameters cannot trigger open redirects on logout."""
    client.cookies.clear()
    resp = client.get("/auth/logout?school_code=//evil.example.com/phish", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/auth/login"

