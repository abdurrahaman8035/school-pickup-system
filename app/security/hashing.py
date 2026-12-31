"""Argon2id password hashing and verification services."""

import hashlib
import logging
import os
import threading
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError, InvalidHashError

logger = logging.getLogger("school_pickup.security")

# Initialize Argon2 PasswordHasher with secure defaults
_hasher = PasswordHasher()

# Limit simultaneous Argon2id memory-hard hashes (~64MB each) to prevent OOM/CPU thrashing under multi-school login bursts
_ARGON2_SEMAPHORE = threading.BoundedSemaphore(max(4, min(16, (os.cpu_count() or 4) * 2)))

# Pre-computed dummy hash to equalize response timing when an account does not exist
_DUMMY_PASSWORD_HASH = _hasher.hash("safepik-constant-time-dummy-password-mitigation")


def hash_password(plain_password: str) -> str:
    """Hash a plaintext password using Argon2id."""
    with _ARGON2_SEMAPHORE:
        return _hasher.hash(plain_password)


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verify a plaintext password against an Argon2id hash."""
    try:
        with _ARGON2_SEMAPHORE:
            return _hasher.verify(hashed_password, plain_password)
    except (VerifyMismatchError, InvalidHashError):
        return False
    except Exception as e:
        logger.error("Unexpected error during password verification: %s", e)
        return False


def verify_dummy_password(plain_password: str) -> None:
    """Perform a dummy Argon2id verification to prevent timing-based user enumeration."""
    verify_password(plain_password or "", _DUMMY_PASSWORD_HASH)


def get_password_fingerprint(hashed_password: str) -> str:
    """Return a short cryptographic fingerprint of the password hash for session binding."""
    if not hashed_password:
        return ""
    return hashlib.sha256(hashed_password.encode("utf-8")).hexdigest()[:16]


def needs_rehash(hashed_password: str) -> bool:
    """Check if the hash requires updating to newer parameters."""
    try:
        return _hasher.check_needs_rehash(hashed_password)
    except Exception:
        return True
