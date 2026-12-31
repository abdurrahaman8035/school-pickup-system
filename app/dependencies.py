"""FastAPI dependencies for authentication, role verification, and multi-tenant isolation."""

from typing import Callable, List, Optional
import secrets
from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.orm import Session, joinedload

from app.config import get_settings
from app.database import get_db
from app.models.school import School
from app.models.subscription import SchoolSubscription, SubscriptionStatus
from app.models.user import User, UserRole
from app.security.hashing import get_password_fingerprint
from app.security.session import verify_session_token

settings = get_settings()


def get_current_user_optional(
    request: Request,
    db: Session = Depends(get_db)
) -> Optional[User]:
    """Retrieve current user from session cookie or Authorization header if present."""
    token = request.cookies.get(settings.SESSION_COOKIE_NAME) or request.cookies.get("spds_session")
    if not token:
        # Check Authorization header (Bearer token)
        auth_header = request.headers.get("Authorization")
        if auth_header and auth_header.startswith("Bearer "):
            token = auth_header.split(" ", 1)[1]

    if not token:
        return None

    payload = verify_session_token(token)
    if not payload or "user_id" not in payload:
        return None

    user = (
        db.query(User)
        .options(
            joinedload(User.school)
            .joinedload(School.subscription)
            .joinedload(SchoolSubscription.plan)
        )
        .filter(User.id == payload["user_id"])
        .first()
    )
    if not user or not user.is_active:
        return None

    # Verify password fingerprint binding (revokes old sessions after password change/reset)
    if "pwd_sig" in payload and payload["pwd_sig"]:
        current_fp = get_password_fingerprint(user.hashed_password or "")
        if not secrets.compare_digest(str(payload["pwd_sig"]), current_fp):
            return None

    # Verify role and tenant consistency against live database state
    if "role" in payload and payload["role"]:
        current_role = user.role.value if hasattr(user.role, "value") else str(user.role)
        if str(payload["role"]) != current_role:
            return None

    if "school_id" in payload and payload["school_id"] is not None:
        if user.school_id != payload["school_id"]:
            return None

    # Auto-suspend school on request if subscription period ended or status expired
    # Note: check_capacity=False avoids 2 extra COUNT(*) queries on every HTTP/polling request;
    # capacity quotas are still strictly enforced on login, student/staff creation, and sweeps.
    if user.school:
        sub = user.school.subscription
        already_suspended = (not user.school.is_active) and (
            sub is not None and sub.status == SubscriptionStatus.SUSPENDED
        )
        if not already_suspended:
            from app.services.subscription_service import SubscriptionService
            client_ip = request.client.host if request.client else "127.0.0.1"
            SubscriptionService.auto_suspend_school_if_used_up(
                db, user.school, actor_user_id=user.id, ip_address=client_ip, check_capacity=False
            )

    return user


def get_current_user(
    request: Request,
    db: Session = Depends(get_db)
) -> User:
    """
    Enforce active user authentication.
    Raises 401 Unauthorized if session is missing, expired, or invalid.
    """
    user = get_current_user_optional(request, db)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required. Please sign in to proceed.",
            headers={"WWW-Authenticate": "Bearer"}
        )
    return user


def require_role(*allowed_roles: UserRole) -> Callable[[User], User]:
    """
    Role-Based Access Control (RBAC) dependency factory.
    Enforces that the authenticated user possesses one of the allowed roles.
    """
    def role_checker(current_user: User = Depends(get_current_user)) -> User:
        user_role = current_user.role
        if isinstance(user_role, str):
            user_role = UserRole(user_role)

        if user_role not in allowed_roles:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Access forbidden: requires one of {[r.value for r in allowed_roles]} roles."
            )
        return current_user

    return role_checker


def verify_school_access(school_id: int, current_user: User) -> None:
    """
    Strict server-side multi-tenant boundary check.
    Prevents cross-school access through URL params, queries, or form posts.
    """
    if current_user.role == UserRole.SUPER_ADMIN:
        # Platform Super Admin has cross-tenant oversight
        return

    if current_user.school_id is None or current_user.school_id != school_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Cross-school tenant access denied: you cannot access data from another school."
        )
