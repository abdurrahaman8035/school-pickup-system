"""Authentication and credential verification service with audit tracking."""

import json
from typing import Optional, Tuple
from sqlalchemy.orm import Session

from app.models.user import User
from app.models.audit import AuditLog
from app.security.hashing import verify_password


class AuthService:
    """Handles user authentication, security verification, and audit logging."""

    @staticmethod
    def authenticate(
        db: Session,
        email: str,
        password: str,
        client_ip: Optional[str] = "127.0.0.1"
    ) -> Tuple[Optional[User], Optional[str]]:
        """
        Authenticate a user by email and password using Argon2id.
        Returns (user, None) on success, or (None, error_message) on failure.
        """
        clean_identifier = email.strip().lower()
        user = db.query(User).filter(
            (User.email == clean_identifier) | (User.username == clean_identifier)
        ).first()

        if not user:
            # Record failed login attempt for unmapped email
            audit = AuditLog(
                school_id=None,
                actor_user_id=None,
                event_type="AUTH_LOGIN_FAILED",
                target_type="User",
                target_id=clean_identifier,
                ip_address=client_ip,
                details_json=json.dumps({"reason": "User not found", "attempted_email": clean_identifier})
            )
            db.add(audit)
            db.commit()
            return None, "Invalid email or password."

        # Verify password hash
        if not verify_password(password, user.hashed_password):
            audit = AuditLog(
                school_id=user.school_id,
                actor_user_id=user.id,
                event_type="AUTH_LOGIN_FAILED",
                target_type="User",
                target_id=str(user.id),
                ip_address=client_ip,
                details_json=json.dumps({"reason": "Invalid password"})
            )
            db.add(audit)
            db.commit()
            return None, "Invalid email or password."

        # Check account activation status
        if not user.is_active:
            audit = AuditLog(
                school_id=user.school_id,
                actor_user_id=user.id,
                event_type="AUTH_LOGIN_DEACTIVATED",
                target_type="User",
                target_id=str(user.id),
                ip_address=client_ip,
                details_json=json.dumps({"reason": "Account deactivated"})
            )
            db.add(audit)
            db.commit()
            return None, "This account is inactive. Please contact school administration."

        # Auto-suspend school if its subscription plan has been used up / expired
        if user.school:
            from app.services.subscription_service import SubscriptionService
            SubscriptionService.auto_suspend_school_if_used_up(
                db, user.school, actor_user_id=user.id, ip_address=client_ip
            )

        # Record successful login
        audit = AuditLog(
            school_id=user.school_id,
            actor_user_id=user.id,
            event_type="AUTH_LOGIN_SUCCESS",
            target_type="User",
            target_id=str(user.id),
            ip_address=client_ip,
            details_json=json.dumps({"role": user.role.value if hasattr(user.role, "value") else str(user.role)})
        )
        db.add(audit)
        db.commit()

        return user, None

    @staticmethod
    def record_logout(db: Session, user: User, client_ip: Optional[str] = "127.0.0.1") -> None:
        """Record an explicit user logout in the audit trail."""
        audit = AuditLog(
            school_id=user.school_id,
            actor_user_id=user.id,
            event_type="AUTH_LOGOUT",
            target_type="User",
            target_id=str(user.id),
            ip_address=client_ip,
            details_json=json.dumps({"email": user.email})
        )
        db.add(audit)
        db.commit()
