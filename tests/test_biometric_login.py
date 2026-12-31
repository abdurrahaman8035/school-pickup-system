"""Comprehensive tests for WebAuthn Biometric Fingerprint registration, login, and cryptographic verification."""

import hashlib
import json
import secrets
import struct
from fastapi.testclient import TestClient

from app.security.biometric import (
    _P256_GX,
    _P256_GY,
    _P256_N,
    _p256_scalar_mult,
    b64url_encode,
)


def _generate_p256_keypair_and_spki():
    """Generate a valid NIST P-256 private scalar d and 65-byte uncompressed public point (0x04 || X || Y)."""
    d = secrets.randbelow(_P256_N - 2) + 1
    pub_pt = _p256_scalar_mult(d, (_P256_GX, _P256_GY))
    assert pub_pt is not None
    x_bytes = pub_pt[0].to_bytes(32, "big")
    y_bytes = pub_pt[1].to_bytes(32, "big")
    # Standard P-256 SubjectPublicKeyInfo (SPKI) DER prefix (26 bytes) + 0x04 + X + Y = 91 bytes
    spki_prefix = bytes.fromhex("3059301306072a8648ce3d020106082a8648ce3d030107034200")
    spki_der = spki_prefix + b"\x04" + x_bytes + y_bytes
    return d, b64url_encode(spki_der)


def _sign_p256_der(private_d: int, message: bytes) -> str:
    """Create an ASN.1 DER encoded ECDSA P-256 signature over SHA-256(message)."""
    z = int.from_bytes(hashlib.sha256(message).digest(), "big")
    while True:
        k = secrets.randbelow(_P256_N - 2) + 1
        pt = _p256_scalar_mult(k, (_P256_GX, _P256_GY))
        if not pt:
            continue
        r = pt[0] % _P256_N
        if r == 0:
            continue
        s = (pow(k, -1, _P256_N) * (z + r * private_d)) % _P256_N
        if s == 0:
            continue
        break

    def _encode_der_int(val: int) -> bytes:
        raw = val.to_bytes(32, "big").lstrip(b"\x00") or b"\x00"
        if raw[0] & 0x80:
            raw = b"\x00" + raw
        return b"\x02" + bytes([len(raw)]) + raw

    r_der = _encode_der_int(r)
    s_der = _encode_der_int(s)
    seq = r_der + s_der
    der_sig = b"\x30" + bytes([len(seq)]) + seq
    return b64url_encode(der_sig)


def _build_authenticator_data(rp_id: str = "testserver", flags: int = 0x05, sign_count: int = 1) -> bytes:
    """Build a 37-byte WebAuthn authenticatorData buffer (rpIdHash + flags + signCount)."""
    rp_hash = hashlib.sha256(rp_id.encode("utf-8")).digest()
    return rp_hash + bytes([flags]) + struct.pack(">I", sign_count)


def test_login_page_renders_fingerprint_button_and_script(client: TestClient):
    """Verify the login page and biometric script expose fingerprint sign-in and enrollment UI."""
    resp = client.get("/auth/login")
    assert resp.status_code == 200
    assert 'id="btnFingerprintLogin"' in resp.text
    assert "Sign In with Fingerprint" in resp.text
    assert 'id="enrollFingerprintModal"' in resp.text
    assert "/static/js/biometric-auth.js" in resp.text

    js_resp = client.get("/static/js/biometric-auth.js")
    assert js_resp.status_code == 200
    assert "SafePikBiometric" in js_resp.text
    assert "loginWithFingerprint" in js_resp.text
    assert "registerFingerprint" in js_resp.text


def test_biometric_register_from_login_and_cryptographic_fingerprint_login(client: TestClient):
    """
    End-to-end test:
    1. Enroll a fingerprint directly from the login page using email + password.
    2. Log out.
    3. Sign in using only the registered fingerprint (ECDSA P-256 WebAuthn assertion).
    4. Verify session cookie is issued and redirects to Parent Portal.
    5. Verify tampered signature and replay sign_count are rejected.
    """
    client.cookies.clear()
    email = "funke.adeyemi@example.ng"
    password = "Password123!"

    # 1. Request registration options using email + password
    opt_resp = client.post(
        "/auth/biometric/register/options",
        json={"email": email, "password": password}
    )
    assert opt_resp.status_code == 200
    opt_data = opt_resp.json()
    assert opt_data["status"] == "ok"
    challenge_b64 = opt_data["challenge"]
    signed_token = opt_data["signed_challenge_token"]

    # 2. Generate P-256 keypair and complete registration
    priv_d, pub_spki_b64 = _generate_p256_keypair_and_spki()
    cred_id = b64url_encode(secrets.token_bytes(32))
    client_data_create = json.dumps({
        "type": "webauthn.create",
        "challenge": challenge_b64,
        "origin": "http://testserver"
    }).encode("utf-8")
    auth_data_create = _build_authenticator_data(rp_id="testserver", flags=0x05, sign_count=1)

    reg_resp = client.post(
        "/auth/biometric/register/verify",
        json={
            "signed_challenge_token": signed_token,
            "credential_id": cred_id,
            "client_data_json": b64url_encode(client_data_create),
            "authenticator_data": b64url_encode(auth_data_create),
            "public_key": pub_spki_b64,
            "public_key_alg": -7,
            "device_name": "Samsung Galaxy S24 Fingerprint",
            "transports": ["internal"],
        }
    )
    assert reg_resp.status_code == 200
    reg_json = reg_resp.json()
    assert reg_json["status"] == "success"
    assert reg_json["redirect_url"] == "/parent/dashboard"
    assert reg_json["credential"]["credential_id"] == cred_id

    # 3. Clear session cookies to simulate returning to login page later
    client.cookies.clear()

    # 4. Request fingerprint login options
    login_opt_resp = client.post(
        "/auth/biometric/login/options",
        json={"email": email, "credential_ids": [cred_id]}
    )
    assert login_opt_resp.status_code == 200
    login_opt = login_opt_resp.json()
    assert any(c["id"] == cred_id for c in login_opt["allowCredentials"])

    login_challenge = login_opt["challenge"]
    login_signed_token = login_opt["signed_challenge_token"]

    # 5. Build WebAuthn assertion signed with P-256 private key
    raw_client_data = json.dumps({
        "type": "webauthn.get",
        "challenge": login_challenge,
        "origin": "http://testserver"
    }).encode("utf-8")
    raw_auth_data = _build_authenticator_data(rp_id="testserver", flags=0x05, sign_count=2)
    signed_payload = raw_auth_data + hashlib.sha256(raw_client_data).digest()
    valid_sig_b64 = _sign_p256_der(priv_d, signed_payload)

    # First verify that a tampered signature is rejected
    other_d, _ = _generate_p256_keypair_and_spki()
    bad_sig_b64 = _sign_p256_der(other_d, signed_payload)
    bad_resp = client.post(
        "/auth/biometric/login/verify",
        json={
            "signed_challenge_token": login_signed_token,
            "credential_id": cred_id,
            "client_data_json": b64url_encode(raw_client_data),
            "authenticator_data": b64url_encode(raw_auth_data),
            "signature": bad_sig_b64,
        }
    )
    assert bad_resp.status_code == 401

    # Now verify valid fingerprint assertion succeeds and sets session cookie
    good_resp = client.post(
        "/auth/biometric/login/verify",
        json={
            "signed_challenge_token": login_signed_token,
            "credential_id": cred_id,
            "client_data_json": b64url_encode(raw_client_data),
            "authenticator_data": b64url_encode(raw_auth_data),
            "signature": valid_sig_b64,
        }
    )
    assert good_resp.status_code == 200
    good_data = good_resp.json()
    assert good_data["status"] == "success"
    assert good_data["email"] == email
    assert good_data["redirect_url"] == "/parent/dashboard"

    # Verify authenticated session works on /parent/dashboard and /account
    dash_resp = client.get("/parent/dashboard")
    assert dash_resp.status_code == 200
    assert "Samsung Galaxy S24 Fingerprint" in client.get("/account").text

    # 6. Verify replay with stale sign_count (<= 2) is rejected
    replay_auth_data = _build_authenticator_data(rp_id="testserver", flags=0x05, sign_count=2)
    replay_sig = _sign_p256_der(priv_d, replay_auth_data + hashlib.sha256(raw_client_data).digest())
    replay_resp = client.post(
        "/auth/biometric/login/verify",
        json={
            "signed_challenge_token": login_signed_token,
            "credential_id": cred_id,
            "client_data_json": b64url_encode(raw_client_data),
            "authenticator_data": b64url_encode(replay_auth_data),
            "signature": replay_sig,
        }
    )
    assert replay_resp.status_code == 401


def test_account_and_parent_settings_manage_fingerprint_credentials(client: TestClient):
    """Verify authenticated users can list and remove fingerprint devices in Account Settings."""
    client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )

    # Register a fingerprint while already logged in (no password needed in body)
    opt_resp = client.post("/auth/biometric/register/options", json={})
    assert opt_resp.status_code == 200
    opt_data = opt_resp.json()

    _, pub_spki_b64 = _generate_p256_keypair_and_spki()
    cred_id = b64url_encode(secrets.token_bytes(32))
    client_data_create = json.dumps({
        "type": "webauthn.create",
        "challenge": opt_data["challenge"],
        "origin": "http://testserver"
    }).encode("utf-8")

    reg_resp = client.post(
        "/auth/biometric/register/verify",
        json={
            "signed_challenge_token": opt_data["signed_challenge_token"],
            "credential_id": cred_id,
            "client_data_json": b64url_encode(client_data_create),
            "public_key": pub_spki_b64,
            "public_key_alg": -7,
            "device_name": "Admin MacBook Touch ID",
        }
    )
    assert reg_resp.status_code == 200
    cred_db_id = reg_resp.json()["credential"]["id"]

    # List credentials
    list_resp = client.get("/auth/biometric/credentials")
    assert list_resp.status_code == 200
    creds = list_resp.json()["credentials"]
    assert any(c["id"] == cred_db_id and c["device_name"] == "Admin MacBook Touch ID" for c in creds)

    # Delete credential
    del_resp = client.post(
        f"/auth/biometric/credentials/{cred_db_id}/delete",
        headers={"Accept": "application/json"}
    )
    assert del_resp.status_code == 200
    assert del_resp.json()["status"] == "success"

    list_after = client.get("/auth/biometric/credentials").json()["credentials"]
    assert not any(c["id"] == cred_db_id for c in list_after)


def test_ip_address_host_127_0_0_1_does_not_return_invalid_domain_rp_id(client: TestClient):
    """
    Verify that accessing biometric endpoints via an IP address (e.g. 127.0.0.1:8000)
    omits raw IP literals from rp.id / rpId (preventing 'This is an invalid domain.')
    and supports 64-byte WebCrypto IEEE P1363 ECDSA P-256 signatures.
    """
    client.cookies.clear()
    email = "admin@greenwood.edu.ng"
    password = "Password123!"

    opt_resp = client.post(
        "/auth/biometric/register/options",
        json={"email": email, "password": password},
        headers={"Host": "127.0.0.1:8000"}
    )
    assert opt_resp.status_code == 200
    opt_data = opt_resp.json()
    # Must NOT have 'id': '127.0.0.1' which triggers 'This is an invalid domain.' in browsers
    assert "id" not in opt_data["rp"]

    priv_d, pub_spki_b64 = _generate_p256_keypair_and_spki()
    cred_id = b64url_encode(secrets.token_bytes(32))
    client_data_create = json.dumps({
        "type": "webauthn.create",
        "challenge": opt_data["challenge"],
        "origin": "http://127.0.0.1:8000"
    }).encode("utf-8")
    auth_data_create = _build_authenticator_data(rp_id="localhost", flags=0x05, sign_count=1)

    reg_resp = client.post(
        "/auth/biometric/register/verify",
        json={
            "signed_challenge_token": opt_data["signed_challenge_token"],
            "credential_id": cred_id,
            "client_data_json": b64url_encode(client_data_create),
            "authenticator_data": b64url_encode(auth_data_create),
            "public_key": pub_spki_b64,
            "public_key_alg": -7,
            "device_name": "Windows Hello Fingerprint (127.0.0.1)",
        },
        headers={"Host": "127.0.0.1:8000"}
    )
    assert reg_resp.status_code == 200

    client.cookies.clear()
    login_opt_resp = client.post(
        "/auth/biometric/login/options",
        json={"email": email, "credential_ids": [cred_id]},
        headers={"Host": "127.0.0.1:8000"}
    )
    assert login_opt_resp.status_code == 200
    login_opt = login_opt_resp.json()
    assert "rpId" not in login_opt

    # Sign using 64-byte IEEE P1363 raw (r || s) format produced by WebCrypto ECDSA
    raw_client_data = json.dumps({
        "type": "webauthn.get",
        "challenge": login_opt["challenge"],
        "origin": "http://127.0.0.1:8000"
    }).encode("utf-8")
    raw_auth_data = _build_authenticator_data(rp_id="localhost", flags=0x05, sign_count=2)
    signed_payload = raw_auth_data + hashlib.sha256(raw_client_data).digest()
    z = int.from_bytes(hashlib.sha256(signed_payload).digest(), "big")
    k = secrets.randbelow(_P256_N - 2) + 1
    pt = _p256_scalar_mult(k, (_P256_GX, _P256_GY))
    r = pt[0] % _P256_N
    s = (pow(k, -1, _P256_N) * (z + r * priv_d)) % _P256_N
    raw_64_sig = b64url_encode(r.to_bytes(32, "big") + s.to_bytes(32, "big"))

    verify_resp = client.post(
        "/auth/biometric/login/verify",
        json={
            "signed_challenge_token": login_opt["signed_challenge_token"],
            "credential_id": cred_id,
            "client_data_json": b64url_encode(raw_client_data),
            "authenticator_data": b64url_encode(raw_auth_data),
            "signature": raw_64_sig,
        },
        headers={"Host": "127.0.0.1:8000"}
    )
    assert verify_resp.status_code == 200
    assert verify_resp.json()["status"] == "success"

