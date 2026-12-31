"""Cryptographically signed session cookie management using itsdangerous."""

from datetime import datetime, timezone
from typing import Any, Dict, Optional
from itsdangerous import URLSafeTimedSerializer, BadSignature, SignatureExpired

from app.config import get_settings
from app.models.user import User
from app.security.hashing import get_password_fingerprint

settings = get_settings()

# Create serializer with application secret key
_serializer = URLSafeTimedSerializer(
    secret_key=settings.SECRET_KEY,
    salt="school-pickup-session-salt"
)


def create_session_token(user: User) -> str:
    """Generate a tamper-proof cryptographically signed session token bound to user's password state."""
    payload = {
        "user_id": user.id,
        "email": user.email,
        "role": user.role.value if hasattr(user.role, "value") else str(user.role),
        "school_id": user.school_id,
        "pwd_sig": get_password_fingerprint(user.hashed_password or ""),
        "created_at": datetime.now(timezone.utc).isoformat()
    }
    return _serializer.dumps(payload)


def verify_session_token(token: str, max_age: Optional[int] = None) -> Optional[Dict[str, Any]]:
    """
    Verify signature and expiration of a session token.
    Returns the decoded session payload if valid, None otherwise.
    """
    if not token:
        return None
    age = max_age if max_age is not None else settings.SESSION_MAX_AGE_SECONDS
    try:
        data = _serializer.loads(token, max_age=age)
        return data
    except (BadSignature, SignatureExpired):
        return None
