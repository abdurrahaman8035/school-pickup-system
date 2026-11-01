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
from app.models.audit import AuditLog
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

        # Verify audit logs do not contain the raw token
        audits = db.query(AuditLog).filter(AuditLog.target_id == "1").all()
        for a in audits:
            if a.details_json:
                assert raw_token not in a.details_json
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
