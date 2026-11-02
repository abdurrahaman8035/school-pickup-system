"""FastAPI dependencies for authentication, role verification, and multi-tenant isolation."""

from typing import Callable, List, Optional
from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_db
from app.models.user import User, UserRole
from app.security.session import verify_session_token

settings = get_settings()


def get_current_user_optional(
    request: Request,
    db: Session = Depends(get_db)
) -> Optional[User]:
    """Retrieve current user from session cookie or Authorization header if present."""
    token = request.cookies.get(settings.SESSION_COOKIE_NAME)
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

    user = db.query(User).filter(User.id == payload["user_id"]).first()
    if not user or not user.is_active:
        return None

    # Auto-suspend school on request if subscription plan has expired / been used up
    if user.school:
        from app.services.subscription_service import SubscriptionService
        client_ip = request.client.host if request.client else "127.0.0.1"
        SubscriptionService.auto_suspend_school_if_used_up(
            db, user.school, actor_user_id=user.id, ip_address=client_ip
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
