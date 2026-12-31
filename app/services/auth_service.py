"""Authentication and credential verification service with brute-force and timing protection."""

from collections import defaultdict
import json
import threading
import time
from typing import Dict, List, Optional, Tuple
from sqlalchemy.orm import Session, joinedload

from app.models.audit import AuditLog
from app.models.user import User
from app.models.school import School
from app.models.subscription import SchoolSubscription
from app.security.hashing import hash_password, needs_rehash, verify_dummy_password, verify_password


class AuthService:
    """Handles user authentication, brute-force rate limiting, and security audit logging."""

    MAX_FAILED_ATTEMPTS: int = 8
    LOCKOUT_WINDOW_SECONDS: int = 300  # 5 minutes

    # Thread-safe in-memory sliding window tracker: key = (client_ip, clean_identifier) -> list of failure timestamps
    _failed_attempts: Dict[Tuple[str, str], List[float]] = defaultdict(list)
    _attempts_lock = threading.Lock()

    @classmethod
    def clear_failed_attempts(cls, client_ip: Optional[str] = None, identifier: Optional[str] = None) -> None:
        """Clear recorded failed login attempts (all or for a specific IP/identifier)."""
        with cls._attempts_lock:
            if client_ip is None and identifier is None:
                cls._failed_attempts.clear()
            else:
                key = (client_ip or "127.0.0.1", (identifier or "").strip().lower())
                cls._failed_attempts.pop(key, None)

    @classmethod
    def _is_rate_limited(cls, client_ip: str, clean_identifier: str) -> bool:
        """Check whether (client_ip, clean_identifier) has exceeded MAX_FAILED_ATTEMPTS in window."""
        now = time.monotonic()
        key = (client_ip, clean_identifier)
        cutoff = now - cls.LOCKOUT_WINDOW_SECONDS
        with cls._attempts_lock:
            recent = [ts for ts in cls._failed_attempts.get(key, []) if ts > cutoff]
            if recent:
                cls._failed_attempts[key] = recent
            else:
                cls._failed_attempts.pop(key, None)
            return len(recent) >= cls.MAX_FAILED_ATTEMPTS

    @classmethod
    def _record_failure(cls, client_ip: str, clean_identifier: str) -> None:
        """Record a failed login timestamp for rate-limiting and prune stale entries."""
        now = time.monotonic()
        key = (client_ip, clean_identifier)
        cutoff = now - cls.LOCKOUT_WINDOW_SECONDS
        with cls._attempts_lock:
            recent = [ts for ts in cls._failed_attempts.get(key, []) if ts > cutoff]
            recent.append(now)
            cls._failed_attempts[key] = recent
            if len(cls._failed_attempts) > 500:
                stale_keys = [k for k, vals in cls._failed_attempts.items() if not vals or vals[-1] <= cutoff]
                for k in stale_keys:
                    cls._failed_attempts.pop(k, None)

    @staticmethod
    def _safe_audit_log(
        db: Session,
        event_type: str,
        target_id: Optional[str],
        school_id: Optional[int] = None,
        actor_user_id: Optional[int] = None,
        client_ip: Optional[str] = "127.0.0.1",
        details: Optional[dict] = None
    ) -> None:
        """Persist an immutable security audit event without interrupting main flow on error."""
        try:
            log_entry = AuditLog(
                school_id=school_id,
                actor_user_id=actor_user_id,
                event_type=event_type,
                target_type="User",
                target_id=target_id,
                ip_address=client_ip or "127.0.0.1",
                details_json=json.dumps(details or {})
            )
            db.add(log_entry)
            db.commit()
        except Exception:
            db.rollback()

    @classmethod
    def authenticate(
        cls,
        db: Session,
        email: str,
        password: str,
        client_ip: Optional[str] = "127.0.0.1"
    ) -> Tuple[Optional[User], Optional[str]]:
        """
        Authenticate a user by email or username and password using Argon2id.
        Enforces constant-time verification, brute-force lockout, and security audit logging.
        Returns (user, None) on success, or (None, error_message) on failure.
        """
        ip_str = client_ip or "127.0.0.1"
        clean_identifier = (email or "").strip().lower()

        if not clean_identifier or not password:
            return None, "Invalid email or password."

        # 1. Brute-force lockout check
        if cls._is_rate_limited(ip_str, clean_identifier):
            cls._safe_audit_log(
                db=db,
                event_type="AUTH_LOCKOUT",
                target_id=clean_identifier,
                client_ip=ip_str,
                details={"reason": "Too many failed login attempts", "identifier": clean_identifier}
            )
            return None, "Too many failed login attempts. Please wait a few minutes before trying again."

        user = (
            db.query(User)
            .options(
                joinedload(User.school)
                .joinedload(School.subscription)
                .joinedload(SchoolSubscription.plan)
            )
            .filter(
                (User.email == clean_identifier) | (User.username == clean_identifier)
            )
            .first()
        )

        if not user:
            # Mitigate timing-based user enumeration by performing a dummy Argon2id check
            verify_dummy_password(password)
            cls._record_failure(ip_str, clean_identifier)
            cls._safe_audit_log(
                db=db,
                event_type="AUTH_LOGIN_FAILED",
                target_id=clean_identifier,
                client_ip=ip_str,
                details={"reason": "Account not found", "identifier": clean_identifier}
            )
            return None, "Invalid email or password."

        # 2. Verify password hash
        if not verify_password(password, user.hashed_password):
            cls._record_failure(ip_str, clean_identifier)
            cls._safe_audit_log(
                db=db,
                event_type="AUTH_LOGIN_FAILED",
                target_id=str(user.id),
                school_id=user.school_id,
                actor_user_id=user.id,
                client_ip=ip_str,
                details={"reason": "Invalid password", "email": user.email}
            )
            return None, "Invalid email or password."

        # 3. Check account activation status
        if not user.is_active:
            cls._safe_audit_log(
                db=db,
                event_type="AUTH_LOGIN_FAILED",
                target_id=str(user.id),
                school_id=user.school_id,
                actor_user_id=user.id,
                client_ip=ip_str,
                details={"reason": "Account inactive", "email": user.email}
            )
            return None, "This account is inactive. Please contact school administration."

        # 4. Clear failed login counter on success
        cls.clear_failed_attempts(ip_str, clean_identifier)

        # 5. Transparently upgrade password hash if parameters changed
        if needs_rehash(user.hashed_password):
            try:
                user.hashed_password = hash_password(password)
                db.commit()
            except Exception:
                db.rollback()

        # 6. Auto-suspend school if its subscription plan has been used up / expired
        if user.school:
            from app.services.subscription_service import SubscriptionService
            SubscriptionService.auto_suspend_school_if_used_up(
                db, user.school, actor_user_id=user.id, ip_address=ip_str
            )

        # 7. Record successful authentication in audit log
        cls._safe_audit_log(
            db=db,
            event_type="AUTH_LOGIN_SUCCESS",
            target_id=str(user.id),
            school_id=user.school_id,
            actor_user_id=user.id,
            client_ip=ip_str,
            details={
                "email": user.email,
                "role": user.role.value if hasattr(user.role, "value") else str(user.role)
            }
        )

        return user, None

    @classmethod
    def record_logout(cls, db: Session, user: User, client_ip: Optional[str] = "127.0.0.1") -> None:
        """Record an explicit user logout in the security audit trail."""
        cls._safe_audit_log(
            db=db,
            event_type="AUTH_LOGOUT",
            target_id=str(user.id),
            school_id=user.school_id,
            actor_user_id=user.id,
            client_ip=client_ip or "127.0.0.1",
            details={"email": user.email}
        )
