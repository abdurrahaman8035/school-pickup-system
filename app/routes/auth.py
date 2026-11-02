"""Authentication routes for web logins, API sessions, and logout."""

from typing import Optional
from fastapi import APIRouter, Depends, Form, HTTPException, Request, Response, status
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_db
from app.dependencies import get_current_user, get_current_user_optional
from app.models.school import School
from app.models.user import User, UserRole
from app.schemas.auth import LoginRequest, LoginResponse, UserMeResponse
from app.security.session import create_session_token
from app.services.auth_service import AuthService

settings = get_settings()
router = APIRouter(prefix="/auth", tags=["Authentication"])
templates = Jinja2Templates(directory="app/templates")


def get_school_by_code(db: Session, school_code: Optional[str]) -> Optional[School]:
    """Look up a school tenant case-insensitively by its unique school code."""
    if not school_code:
        return None
    clean_code = school_code.strip().upper()
    return db.query(School).filter(func.upper(School.code) == clean_code).first()


def get_role_redirect_url(role: UserRole) -> str:
    """Determine initial dashboard URL based on authenticated role."""
    if role == UserRole.PARENT:
        return "/parent/dashboard"
    elif role == UserRole.STAFF:
        return "/staff/dashboard"
    elif role == UserRole.SCHOOL_ADMIN:
        return "/admin/dashboard"
    elif role == UserRole.SUPER_ADMIN:
        return "/platform/dashboard"
    return "/"


@router.get("/login", response_class=HTMLResponse)
@router.get("/login/{school_code}", response_class=HTMLResponse)
async def login_page(
    request: Request,
    school_code: Optional[str] = None,
    school: Optional[str] = None,
    code: Optional[str] = None,
    error: Optional[str] = None,
    current_user: Optional[User] = Depends(get_current_user_optional),
    db: Session = Depends(get_db)
):
    """
    Render the mobile-first login interface (general or school-branded)
    or redirect to user dashboard if already signed in.
    """
    if current_user:
        return RedirectResponse(url=get_role_redirect_url(current_user.role), status_code=303)

    target_code = school_code or school or code
    school_obj = None
    if target_code:
        school_obj = get_school_by_code(db, target_code)
        if not school_obj and not error:
            error = f"School code '{target_code}' not found. Showing general portal login."

    return templates.TemplateResponse(
        request=request,
        name="auth/login.html",
        context={
            "error": error,
            "current_user": None,
            "school": school_obj,
            "school_code": school_obj.code if school_obj else None,
        }
    )


@router.post("/login")
@router.post("/login/{school_code}")
async def login(
    request: Request,
    response: Response,
    school_code: Optional[str] = None,
    db: Session = Depends(get_db)
):
    """
    Handle user login via either HTML Form submission or JSON payload.
    Supports school-specific branded flows and sets a secure, HTTP-only session cookie.
    """
    client_ip = request.client.host if request.client else "127.0.0.1"
    is_json = request.headers.get("content-type", "").startswith("application/json")
    target_school_code = school_code

    if is_json:
        try:
            body = await request.json()
            email = body.get("email", "")
            password = body.get("password", "")
            if not target_school_code:
                target_school_code = body.get("school_code") or body.get("school") or body.get("code")
        except Exception:
            raise HTTPException(status_code=400, detail="Invalid JSON payload")
    else:
        form = await request.form()
        email = str(form.get("email", ""))
        password = str(form.get("password", ""))
        if not target_school_code:
            target_school_code = form.get("school_code") or form.get("school") or form.get("code")

    user, error_msg = AuthService.authenticate(db, email, password, client_ip)

    if not user:
        if is_json:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=error_msg or "Invalid email or password"
            )
        school_obj = get_school_by_code(db, str(target_school_code)) if target_school_code else None
        return templates.TemplateResponse(
            request=request,
            name="auth/login.html",
            context={
                "error": error_msg,
                "current_user": None,
                "school": school_obj,
                "school_code": school_obj.code if school_obj else None,
            },
            status_code=status.HTTP_400_BAD_REQUEST
        )

    # Authentication succeeded: create session token
    token = create_session_token(user)
    redirect_url = get_role_redirect_url(user.role)

    if is_json:
        json_resp = JSONResponse(
            status_code=status.HTTP_200_OK,
            content=LoginResponse(
                status="success",
                user_id=user.id,
                email=user.email,
                role=user.role.value if hasattr(user.role, "value") else str(user.role),
                school_id=user.school_id,
                redirect_url=redirect_url,
                token=token
            ).model_dump()
        )
        json_resp.set_cookie(
            key=settings.SESSION_COOKIE_NAME,
            value=token,
            max_age=settings.SESSION_MAX_AGE_SECONDS,
            httponly=True,
            samesite="lax",
            secure=settings.SESSION_SECURE_COOKIE
        )
        return json_resp

    # Web browser HTML redirect
    web_resp = RedirectResponse(url=redirect_url, status_code=status.HTTP_303_SEE_OTHER)
    web_resp.set_cookie(
        key=settings.SESSION_COOKIE_NAME,
        value=token,
        max_age=settings.SESSION_MAX_AGE_SECONDS,
        httponly=True,
        samesite="lax",
        secure=settings.SESSION_SECURE_COOKIE
    )
    return web_resp


@router.get("/logout")
@router.post("/logout")
async def logout(
    request: Request,
    db: Session = Depends(get_db),
    current_user: Optional[User] = Depends(get_current_user_optional)
):
    """Log out current user, audit the event, and delete session cookie."""
    client_ip = request.client.host if request.client else "127.0.0.1"
    if current_user:
        AuthService.record_logout(db, current_user, client_ip)

    response = RedirectResponse(url="/auth/login", status_code=status.HTTP_303_SEE_OTHER)
    response.delete_cookie(
        key=settings.SESSION_COOKIE_NAME,
        httponly=True,
        samesite="lax",
        secure=settings.SESSION_SECURE_COOKIE
    )
    return response


@router.get("/me", response_model=UserMeResponse)
async def get_my_profile(
    current_user: User = Depends(get_current_user)
):
    """Inspect currently authenticated user session details and school membership."""
    return UserMeResponse(
        id=current_user.id,
        email=current_user.email,
        first_name=current_user.first_name,
        last_name=current_user.last_name,
        role=current_user.role.value if hasattr(current_user.role, "value") else str(current_user.role),
        school_id=current_user.school_id,
        school_name=current_user.school.name if current_user.school else None,
        phone_number=current_user.phone_number
    )
