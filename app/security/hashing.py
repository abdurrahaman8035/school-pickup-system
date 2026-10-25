"""Argon2id password hashing and verification services."""

import logging
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError, InvalidHashError

logger = logging.getLogger("school_pickup.security")

# Initialize Argon2 PasswordHasher with secure defaults
_hasher = PasswordHasher()


def hash_password(plain_password: str) -> str:
    """Hash a plaintext password using Argon2id."""
    return _hasher.hash(plain_password)


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verify a plaintext password against an Argon2id hash."""
    try:
        return _hasher.verify(hashed_password, plain_password)
    except (VerifyMismatchError, InvalidHashError):
        return False
    except Exception as e:
        logger.error("Unexpected error during password verification: %s", e)
        return False


def needs_rehash(hashed_password: str) -> bool:
    """Check if the hash requires updating to newer parameters."""
    try:
        return _hasher.check_needs_rehash(hashed_password)
    except Exception:
        return True
