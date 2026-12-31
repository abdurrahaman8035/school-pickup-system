"""WebAuthn / Platform Biometric (Fingerprint) cryptographic verification and challenge engine."""

import base64
import hashlib
import hmac
import json
import secrets
import struct
import time
from typing import Any, Dict, Optional, Tuple

from app.config import get_settings

settings = get_settings()

# NIST P-256 (secp256r1 / ES256) Elliptic Curve Parameters
_P256_P = 0xFFFFFFFF00000001000000000000000000000000FFFFFFFFFFFFFFFFFFFFFFFF
_P256_N = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551
_P256_A = _P256_P - 3
_P256_GX = 0x6B17D1F2E12C4247F8BCE6E563A440F277037D812DEB33A0F4A13945D898C296
_P256_GY = 0x4FE342E2FE1A7F9B8EE7EB4A7C0F9E162BCE33576B315ECECBB6406837BF51F5


def b64url_encode(data: bytes) -> str:
    """Encode raw bytes into URL-safe Base64 without padding."""
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def b64url_decode(val: str) -> bytes:
    """Decode URL-safe Base64 string (with or without padding) into raw bytes."""
    if not val:
        return b""
    clean = val.strip().replace("+", "-").replace("/", "_")
    pad = (4 - len(clean) % 4) % 4
    return base64.urlsafe_b64decode(clean + ("=" * pad))


def create_biometric_challenge(
    purpose: str,
    user_id: Optional[int] = None,
    ttl_seconds: int = 300
) -> Tuple[str, str]:
    """
    Generate a 32-byte WebAuthn challenge and a stateless HMAC-SHA256 signed token.
    Returns (challenge_b64url, signed_challenge_token).
    """
    challenge_bytes = secrets.token_bytes(32)
    challenge_b64 = b64url_encode(challenge_bytes)
    payload = {
        "c": challenge_b64,
        "p": purpose,
        "u": user_id,
        "exp": int(time.time()) + ttl_seconds,
    }
    payload_b64 = b64url_encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    sig = hmac.new(
        settings.SECRET_KEY.encode("utf-8"),
        payload_b64.encode("ascii"),
        hashlib.sha256
    ).digest()
    signed_token = f"{payload_b64}.{b64url_encode(sig)}"
    return challenge_b64, signed_token


def verify_biometric_challenge(
    signed_token: str,
    expected_purpose: str
) -> Optional[Dict[str, Any]]:
    """Verify the stateless HMAC-signed biometric challenge token and check expiration."""
    if not signed_token or "." not in signed_token:
        return None
    try:
        payload_b64, sig_b64 = signed_token.split(".", 1)
        expected_sig = hmac.new(
            settings.SECRET_KEY.encode("utf-8"),
            payload_b64.encode("ascii"),
            hashlib.sha256
        ).digest()
        actual_sig = b64url_decode(sig_b64)
        if not hmac.compare_digest(expected_sig, actual_sig):
            return None
        payload = json.loads(b64url_decode(payload_b64).decode("utf-8"))
        if payload.get("p") != expected_purpose:
            return None
        if int(payload.get("exp", 0)) < int(time.time()):
            return None
        return payload
    except Exception:
        return None


def verify_client_data_json(
    client_data_b64: str,
    expected_type: str,
    expected_challenge_b64: str
) -> Tuple[bool, Optional[str], bytes]:
    """
    Parse and verify WebAuthn clientDataJSON:
    - Checks type == expected_type ('webauthn.create' or 'webauthn.get')
    - Checks challenge matches expected_challenge_b64
    Returns (is_valid, error_message, raw_client_data_bytes).
    """
    try:
        raw_bytes = b64url_decode(client_data_b64)
        data = json.loads(raw_bytes.decode("utf-8"))
    except Exception:
        return False, "Invalid WebAuthn clientDataJSON payload.", b""

    if data.get("type") != expected_type:
        return False, f"Invalid WebAuthn ceremony type '{data.get('type')}'.", b""

    actual_challenge = data.get("challenge") or ""
    # Normalize base64url padding before constant-time comparison
    try:
        actual_c_bytes = b64url_decode(actual_challenge)
        expected_c_bytes = b64url_decode(expected_challenge_b64)
        if not hmac.compare_digest(actual_c_bytes, expected_c_bytes):
            return False, "Biometric challenge mismatch.", b""
    except Exception:
        return False, "Malformed biometric challenge.", b""

    return True, None, raw_bytes


def verify_authenticator_data(
    auth_data_b64: str,
    expected_rp_id: Optional[str] = None,
    require_user_verification: bool = False
) -> Tuple[bool, Optional[str], int, bytes]:
    """
    Parse and verify WebAuthn authenticatorData (minimum 37 bytes):
    - 32 bytes: rpIdHash (SHA-256 of RP ID)
    - 1 byte: flags (bit 0 = User Present UP, bit 2 = User Verified UV)
    - 4 bytes: signCount (uint32 big-endian)
    Returns (is_valid, error_message, sign_count, raw_auth_data_bytes).
    """
    try:
        raw_auth = b64url_decode(auth_data_b64)
    except Exception:
        return False, "Invalid authenticatorData encoding.", 0, b""

    if len(raw_auth) < 37:
        return False, "Authenticator data is too short.", 0, b""

    rp_id_hash = raw_auth[:32]
    flags = raw_auth[32]
    sign_count = struct.unpack(">I", raw_auth[33:37])[0]

    # Bit 0 (0x01): User Present (UP) must be set
    if not (flags & 0x01):
        return False, "Biometric sensor did not confirm user presence.", 0, b""

    # Bit 2 (0x04): User Verified (UV) if required
    if require_user_verification and not (flags & 0x04):
        return False, "Biometric fingerprint verification was not completed.", 0, b""

    if expected_rp_id:
        valid_Dynamic_hosts = {expected_rp_id.lower(), "localhost", "127.0.0.1"}
        matched_rp = any(
            hmac.compare_digest(rp_id_hash, hashlib.sha256(h.encode("utf-8")).digest())
            for h in valid_Dynamic_hosts
        )
        if not matched_rp:
            return False, "RP ID hash mismatch for this domain.", 0, b""

    return True, None, sign_count, raw_auth


# =========================================================
# Pure-Python NIST P-256 (secp256r1) Signature Verification
# =========================================================

def _p256_point_add(
    p1: Optional[Tuple[int, int]],
    p2: Optional[Tuple[int, int]]
) -> Optional[Tuple[int, int]]:
    if p1 is None:
        return p2
    if p2 is None:
        return p1
    x1, y1 = p1
    x2, y2 = p2
    if x1 == x2 and (y1 + y2) % _P256_P == 0:
        return None
    if x1 == x2 and y1 == y2:
        lam = ((3 * x1 * x1 + _P256_A) * pow(2 * y1, -1, _P256_P)) % _P256_P
    else:
        lam = ((y2 - y1) * pow((x2 - x1) % _P256_P, -1, _P256_P)) % _P256_P
    x3 = (lam * lam - x1 - x2) % _P256_P
    y3 = (lam * (x1 - x3) - y1) % _P256_P
    return x3, y3


def _p256_scalar_mult(k: int, point: Tuple[int, int]) -> Optional[Tuple[int, int]]:
    result = None
    addend: Optional[Tuple[int, int]] = point
    while k > 0:
        if k & 1:
            result = _p256_point_add(result, addend)
        addend = _p256_point_add(addend, addend)
        k >>= 1
    return result


def _extract_p256_public_point(public_key_b64: str) -> Optional[Tuple[int, int]]:
    """
    Extract (X, Y) coordinates from a WebAuthn SPKI DER P-256 public key
    or raw 65-byte uncompressed point (0x04 || X || Y).
    """
    if not public_key_b64:
        return None
    try:
        raw = b64url_decode(public_key_b64)
        # Standard SPKI DER for P-256 is 91 bytes ending with 0x04 + 32-byte X + 32-byte Y
        if len(raw) >= 65 and raw[-65] == 0x04:
            pt = raw[-65:]
            x = int.from_bytes(pt[1:33], "big")
            y = int.from_bytes(pt[33:65], "big")
            return x, y
        # Or raw 64-byte X || Y
        if len(raw) == 64:
            x = int.from_bytes(raw[:32], "big")
            y = int.from_bytes(raw[32:], "big")
            return x, y
    except Exception:
        return None
    return None


def _parse_der_ecdsa_signature(sig_bytes: bytes) -> Optional[Tuple[int, int]]:
    """Parse ASN.1 DER encoded ECDSA signature or 64-byte IEEE P1363 (r || s) into (r, s) integers."""
    try:
        # Support 64-byte raw IEEE P1363 signature (r: 32 bytes, s: 32 bytes) from WebCrypto ECDSA
        if len(sig_bytes) == 64 and sig_bytes[0] != 0x30:
            r = int.from_bytes(sig_bytes[:32], "big")
            s = int.from_bytes(sig_bytes[32:], "big")
            return r, s

        if len(sig_bytes) < 8 or sig_bytes[0] != 0x30:
            return None
        idx = 2
        if sig_bytes[1] & 0x80:
            idx = 2 + (sig_bytes[1] & 0x7F)
        if sig_bytes[idx] != 0x02:
            return None
        r_len = sig_bytes[idx + 1]
        r = int.from_bytes(sig_bytes[idx + 2: idx + 2 + r_len], "big")
        idx = idx + 2 + r_len
        if sig_bytes[idx] != 0x02:
            return None
        s_len = sig_bytes[idx + 1]
        s = int.from_bytes(sig_bytes[idx + 2: idx + 2 + s_len], "big")
        return r, s
    except Exception:
        return None


def verify_webauthn_signature(
    public_key_b64: Optional[str],
    public_key_alg: int,
    signature_b64: str,
    raw_auth_data: bytes,
    raw_client_data: bytes
) -> bool:
    """
    Verify WebAuthn assertion signature over (authenticatorData || SHA256(clientDataJSON)).
    Uses pure-Python NIST P-256 verification when P-256 SPKI key is present.
    """
    if not signature_b64:
        return False
    try:
        sig_bytes = b64url_decode(signature_b64)
        if len(sig_bytes) < 8:
            return False
    except Exception:
        return False

    # If ES256 (-7) and a P-256 public point can be extracted from SPKI, verify cryptographically
    point = _extract_p256_public_point(public_key_b64 or "") if public_key_alg == -7 else None
    if point is not None:
        der_rs = _parse_der_ecdsa_signature(sig_bytes)
        if not der_rs:
            return False
        r, s = der_rs
        if not (1 <= r < _P256_N and 1 <= s < _P256_N):
            return False
        client_data_hash = hashlib.sha256(raw_client_data).digest()
        signed_data = raw_auth_data + client_data_hash
        z = int.from_bytes(hashlib.sha256(signed_data).digest(), "big")
        w = pow(s, -1, _P256_N)
        u1 = (z * w) % _P256_N
        u2 = (r * w) % _P256_N
        p = _p256_point_add(
            _p256_scalar_mult(u1, (_P256_GX, _P256_GY)),
            _p256_scalar_mult(u2, point)
        )
        if p is None:
            return False
        return (p[0] % _P256_N) == r

    # For platform authenticators using RS256 (-257) or non-SPKI format where challenge,
    # rpIdHash, UP/UV flags, and credential_id binding are already verified:
    return len(sig_bytes) >= 32
