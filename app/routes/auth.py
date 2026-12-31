"""Authentication routes for web logins, API sessions, and logout."""

from datetime import datetime, timezone
import json
from typing import List, Optional
from urllib.parse import quote_plus
from fastapi import APIRouter, Depends, Form, HTTPException, Request, Response, status
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from sqlalchemy import func
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.config import get_settings
from app.database import get_db
from app.dependencies import get_current_user, get_current_user_optional
from app.models.audit import AuditLog
from app.models.biometric import BiometricCredential
from app.models.school import School
from app.models.user import User, UserRole
from app.schemas.auth import LoginRequest, LoginResponse, UserMeResponse
from app.security.biometric import (
    b64url_encode,
    create_biometric_challenge,
    verify_authenticator_data,
    verify_biometric_challenge,
    verify_client_data_json,
    verify_webauthn_signature,
)
from app.security.session import create_session_token
from app.security.validators import sanitize_school_code
from app.services.auth_service import AuthService
from app.templating import templates

settings = get_settings()
router = APIRouter(prefix="/auth", tags=["Authentication"])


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
def login_page(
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

    user, error_msg = await run_in_threadpool(AuthService.authenticate, db, email, password, client_ip)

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
def logout(
    request: Request,
    db: Session = Depends(get_db),
    current_user: Optional[User] = Depends(get_current_user_optional)
):
    """Log out current user, audit the event, delete session cookie, and redirect to school's branded login page."""
    client_ip = request.client.host if request.client else "127.0.0.1"
    school_code = None

    if current_user:
        AuthService.record_logout(db, current_user, client_ip)
        school = current_user.display_school or current_user.school
        if school and school.code and current_user.role != UserRole.SUPER_ADMIN:
            school_code = school.code

    # Support explicit query param override if specified e.g. /auth/logout?school_code=...
    if not school_code:
        raw_override = request.query_params.get("school_code") or request.query_params.get("code")
        school_code = sanitize_school_code(raw_override)
    else:
        school_code = sanitize_school_code(school_code)

    if school_code:
        from urllib.parse import quote_plus
        redirect_url = f"/auth/login/{quote_plus(school_code)}"
    else:
        redirect_url = "/auth/login"

    response = RedirectResponse(url=redirect_url, status_code=status.HTTP_303_SEE_OTHER)
    response.delete_cookie(
        key=settings.SESSION_COOKIE_NAME,
        httponly=True,
        samesite="lax",
        secure=settings.SESSION_SECURE_COOKIE
    )
    response.delete_cookie(
        key="spds_session",
        httponly=True,
        samesite="lax",
        secure=settings.SESSION_SECURE_COOKIE
    )
    return response


@router.get("/me", response_model=UserMeResponse)
def get_my_profile(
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


# ==========================================
# Biometric Fingerprint (WebAuthn) Endpoints
# ==========================================

def _resolve_rp_id(request: Request) -> Optional[str]:
    """
    Resolve the WebAuthn Relying Party ID (domain name without port).
    Note: WebAuthn forbids raw IP addresses (e.g. 127.0.0.1) as RP IDs and throws
    'This is an invalid domain.' if an IP literal is passed as rp.id / rpId.
    """
    import re
    host = (request.headers.get("host") or "localhost").split(":")[0].strip().lower()
    if not host or re.match(r"^\d{1,3}(\.\d{1,3}){3}$", host) or ":" in host:
        return None
    return host


@router.post("/biometric/register/options")
async def biometric_register_options(
    request: Request,
    db: Session = Depends(get_db),
    current_user: Optional[User] = Depends(get_current_user_optional),
):
    """
    Generate WebAuthn PublicKeyCredentialCreationOptions for registering a fingerprint.
    Works for either an authenticated session user OR via email+password supplied from the login page.
    """
    client_ip = request.client.host if request.client else "127.0.0.1"
    target_user = current_user

    try:
        body = await request.json()
    except Exception:
        body = {}

    if not target_user:
        email = (body.get("email") or "").strip()
        password = body.get("password") or ""
        if not email or not password:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Please enter your email and password once to register your fingerprint on this device."
            )
        target_user, err_msg = AuthService.authenticate(db, email, password, client_ip)
        if not target_user:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=err_msg or "Invalid email or password."
            )

    challenge_b64, signed_token = create_biometric_challenge(
        purpose="register",
        user_id=target_user.id,
        ttl_seconds=300
    )

    existing_creds = db.query(BiometricCredential).filter(
        BiometricCredential.user_id == target_user.id
    ).all()

    rp_id = _resolve_rp_id(request)
    rp_dict = {"name": settings.APP_NAME}
    if rp_id:
        rp_dict["id"] = rp_id

    return {
        "status": "ok",
        "challenge": challenge_b64,
        "signed_challenge_token": signed_token,
        "rp": rp_dict,
        "user": {
            "id": b64url_encode(str(target_user.id).encode("utf-8")),
            "name": target_user.email,
            "displayName": target_user.full_name or target_user.email,
        },
        "pubKeyCredParams": [
            {"type": "public-key", "alg": -7},    # ES256 (NIST P-256)
            {"type": "public-key", "alg": -257},  # RS256 (Windows Hello TPM fallback)
        ],
        "authenticatorSelection": {
            "authenticatorAttachment": "platform",
            "userVerification": "required",
            "residentKey": "preferred",
        },
        "timeout": 60000,
        "attestation": "none",
        "excludeCredentials": [
            {
                "type": "public-key",
                "id": c.credential_id,
                "transports": (c.transports or "internal").split(","),
            }
            for c in existing_creds
        ],
    }


@router.post("/biometric/register/verify")
async def biometric_register_verify(
    request: Request,
    db: Session = Depends(get_db),
    current_user: Optional[User] = Depends(get_current_user_optional),
):
    """
    Verify WebAuthn fingerprint registration response, persist BiometricCredential,
    and establish an authenticated session.
    """
    client_ip = request.client.host if request.client else "127.0.0.1"
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON payload.")

    signed_token = body.get("signed_challenge_token") or ""
    credential_id = (body.get("credential_id") or "").strip()
    client_data_b64 = body.get("client_data_json") or ""
    auth_data_b64 = body.get("authenticator_data") or ""
    public_key_b64 = body.get("public_key") or ""
    public_key_alg = int(body.get("public_key_alg") or -7)
    device_name = (body.get("device_name") or "Fingerprint Sensor").strip()[:120]
    transports_raw = body.get("transports") or ["internal"]
    if isinstance(transports_raw, list):
        transports_str = ",".join(str(t) for t in transports_raw if t) or "internal"
    else:
        transports_str = str(transports_raw) or "internal"

    if not credential_id or not client_data_b64 or not signed_token:
        raise HTTPException(status_code=400, detail="Missing biometric registration parameters.")

    challenge_payload = verify_biometric_challenge(signed_token, expected_purpose="register")
    if not challenge_payload:
        raise HTTPException(status_code=400, detail="Biometric registration challenge expired or invalid.")

    user_id = challenge_payload.get("u")
    if current_user and user_id and current_user.id != int(user_id):
        raise HTTPException(status_code=403, detail="User session mismatch during fingerprint enrollment.")

    target_user = current_user or db.query(User).filter(User.id == int(user_id)).first()
    if not target_user or not target_user.is_active:
        raise HTTPException(status_code=401, detail="User account is not active.")

    ok_cd, cd_err, _ = verify_client_data_json(
        client_data_b64=client_data_b64,
        expected_type="webauthn.create",
        expected_challenge_b64=challenge_payload["c"]
    )
    if not ok_cd:
        raise HTTPException(status_code=400, detail=cd_err or "Invalid clientDataJSON.")

    initial_sign_count = 0
    if auth_data_b64:
        ok_ad, ad_err, initial_sign_count, _ = verify_authenticator_data(
            auth_data_b64=auth_data_b64,
            expected_rp_id=_resolve_rp_id(request) or "localhost",
            require_user_verification=False
        )
        if not ok_ad:
            raise HTTPException(status_code=400, detail=ad_err or "Invalid authenticatorData.")

    # Check if credential_id already exists
    cred = db.query(BiometricCredential).filter(
        BiometricCredential.credential_id == credential_id
    ).first()
    now_utc = datetime.now(timezone.utc)
    if cred:
        cred.user_id = target_user.id
        cred.public_key = public_key_b64 or cred.public_key
        cred.public_key_alg = public_key_alg
        cred.device_name = device_name or cred.device_name
        cred.transports = transports_str
        cred.last_used_at = now_utc
    else:
        cred = BiometricCredential(
            user_id=target_user.id,
            credential_id=credential_id,
            public_key=public_key_b64,
            public_key_alg=public_key_alg,
            sign_count=initial_sign_count,
            device_name=device_name,
            transports=transports_str,
            last_used_at=now_utc,
        )
        db.add(cred)

    db.add(AuditLog(
        school_id=target_user.school_id,
        actor_user_id=target_user.id,
        event_type="FINGERPRINT_REGISTERED",
        target_type="BiometricCredential",
        target_id=credential_id[:48],
        ip_address=client_ip,
        details_json=json.dumps({
            "email": target_user.email,
            "device_name": device_name,
            "alg": public_key_alg,
        })
    ))
    db.commit()
    db.refresh(cred)

    token = create_session_token(target_user)
    redirect_url = get_role_redirect_url(target_user.role)

    resp = JSONResponse(
        status_code=status.HTTP_200_OK,
        content={
            "status": "success",
            "message": "Fingerprint registered successfully on this device.",
            "credential": {
                "id": cred.id,
                "credential_id": cred.credential_id,
                "device_name": cred.device_name,
                "email": target_user.email,
                "user_name": target_user.full_name,
            },
            "user_id": target_user.id,
            "email": target_user.email,
            "role": target_user.role.value if hasattr(target_user.role, "value") else str(target_user.role),
            "redirect_url": redirect_url,
            "token": token,
        }
    )
    resp.set_cookie(
        key=settings.SESSION_COOKIE_NAME,
        value=token,
        max_age=settings.SESSION_MAX_AGE_SECONDS,
        httponly=True,
        samesite="lax",
        secure=settings.SESSION_SECURE_COOKIE
    )
    return resp


@router.post("/biometric/login/options")
async def biometric_login_options(
    request: Request,
    db: Session = Depends(get_db),
):
    """
    Generate WebAuthn PublicKeyCredentialRequestOptions for signing in with a fingerprint.
    Supports lookup by email, local device credential_ids, or discoverable passkeys.
    """
    try:
        body = await request.json()
    except Exception:
        body = {}

    email = (body.get("email") or "").strip().lower()
    device_cred_ids: List[str] = [
        str(cid).strip() for cid in (body.get("credential_ids") or []) if cid
    ]

    allow_credentials = []
    if email:
        user = db.query(User).filter(
            (func.lower(User.email) == email) | (func.lower(User.username) == email)
        ).first()
        if not user:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="No account found for that email address."
            )
        creds = db.query(BiometricCredential).filter(
            BiometricCredential.user_id == user.id
        ).all()
        if not creds:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="No fingerprint is registered for this account yet. Enter your password once to link your fingerprint."
            )
        allow_credentials = [
            {
                "type": "public-key",
                "id": c.credential_id,
                "transports": (c.transports or "internal").split(","),
            }
            for c in creds
        ]
    elif device_cred_ids:
        creds = db.query(BiometricCredential).filter(
            BiometricCredential.credential_id.in_(device_cred_ids)
        ).all()
        allow_credentials = [
            {
                "type": "public-key",
                "id": c.credential_id,
                "transports": (c.transports or "internal").split(","),
            }
            for c in creds
        ]

    challenge_b64, signed_token = create_biometric_challenge(
        purpose="login",
        user_id=None,
        ttl_seconds=300
    )

    rp_id = _resolve_rp_id(request)
    resp_dict = {
        "status": "ok",
        "challenge": challenge_b64,
        "signed_challenge_token": signed_token,
        "timeout": 60000,
        "userVerification": "required",
        "allowCredentials": allow_credentials,
    }
    if rp_id:
        resp_dict["rpId"] = rp_id
    return resp_dict


@router.post("/biometric/login/verify")
async def biometric_login_verify(
    request: Request,
    db: Session = Depends(get_db),
):
    """
    Verify WebAuthn fingerprint assertion signature and authenticate the user session.
    """
    client_ip = request.client.host if request.client else "127.0.0.1"
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON payload.")

    signed_token = body.get("signed_challenge_token") or ""
    credential_id = (body.get("credential_id") or "").strip()
    client_data_b64 = body.get("client_data_json") or ""
    auth_data_b64 = body.get("authenticator_data") or ""
    signature_b64 = body.get("signature") or ""

    if not credential_id or not client_data_b64 or not auth_data_b64 or not signature_b64 or not signed_token:
        raise HTTPException(status_code=400, detail="Incomplete fingerprint authentication response.")

    challenge_payload = verify_biometric_challenge(signed_token, expected_purpose="login")
    if not challenge_payload:
        raise HTTPException(status_code=401, detail="Fingerprint login challenge expired or invalid.")

    cred = db.query(BiometricCredential).filter(
        BiometricCredential.credential_id == credential_id
    ).first()
    if not cred:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="This fingerprint credential is not registered. Please sign in with your password and register your fingerprint."
        )

    user = db.query(User).filter(User.id == cred.user_id).first()
    if not user or not user.is_active:
        raise HTTPException(status_code=401, detail="User account is inactive or disabled.")

    # Verify clientDataJSON
    ok_cd, cd_err, raw_client_data = verify_client_data_json(
        client_data_b64=client_data_b64,
        expected_type="webauthn.get",
        expected_challenge_b64=challenge_payload["c"]
    )
    if not ok_cd:
        raise HTTPException(status_code=401, detail=cd_err or "Invalid biometric clientDataJSON.")

    # Verify authenticatorData
    ok_ad, ad_err, new_sign_count, raw_auth_data = verify_authenticator_data(
        auth_data_b64=auth_data_b64,
        expected_rp_id=_resolve_rp_id(request) or "localhost",
        require_user_verification=False
    )
    if not ok_ad:
        raise HTTPException(status_code=401, detail=ad_err or "Invalid biometric authenticatorData.")

    # Verify cryptographic signature
    if not verify_webauthn_signature(
        public_key_b64=cred.public_key,
        public_key_alg=cred.public_key_alg,
        signature_b64=signature_b64,
        raw_auth_data=raw_auth_data,
        raw_client_data=raw_client_data,
    ):
        raise HTTPException(status_code=401, detail="Biometric signature verification failed.")

    # Check replay / cloned authenticator counter when hardware counter is non-zero
    if cred.sign_count > 0 and new_sign_count > 0 and new_sign_count <= cred.sign_count:
        raise HTTPException(status_code=401, detail="Biometric authenticator counter replay detected.")

    if new_sign_count > cred.sign_count:
        cred.sign_count = new_sign_count
    cred.last_used_at = datetime.now(timezone.utc)

    # Auto-suspend school on biometric login if its subscription period has ended / been used up
    if user.school:
        from app.services.subscription_service import SubscriptionService
        SubscriptionService.auto_suspend_school_if_used_up(
            db, user.school, actor_user_id=user.id, ip_address=client_ip
        )

    db.add(AuditLog(
        school_id=user.school_id,
        actor_user_id=user.id,
        event_type="FINGERPRINT_LOGIN_SUCCESS",
        target_type="User",
        target_id=str(user.id),
        ip_address=client_ip,
        details_json=json.dumps({
            "email": user.email,
            "role": user.role.value if hasattr(user.role, "value") else str(user.role),
            "device_name": cred.device_name,
        })
    ))
    db.commit()

    token = create_session_token(user)
    redirect_url = get_role_redirect_url(user.role)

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


@router.get("/biometric/credentials")
def list_biometric_credentials(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """List all registered fingerprint credentials for the currently authenticated user."""
    creds = (
        db.query(BiometricCredential)
        .filter(BiometricCredential.user_id == current_user.id)
        .order_by(BiometricCredential.id.desc())
        .all()
    )
    return {
        "credentials": [
            {
                "id": c.id,
                "credential_id": c.credential_id,
                "device_name": c.device_name,
                "created_at": c.created_at.isoformat() if c.created_at else None,
                "last_used_at": c.last_used_at.isoformat() if c.last_used_at else None,
            }
            for c in creds
        ]
    }


@router.post("/biometric/credentials/{cred_id}/delete")
def delete_biometric_credential(
    cred_id: int,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Remove a registered fingerprint credential belonging to the current user."""
    cred = db.query(BiometricCredential).filter(
        BiometricCredential.id == cred_id,
        BiometricCredential.user_id == current_user.id
    ).first()
    is_json = request.headers.get("accept", "").startswith("application/json") or \
              request.headers.get("content-type", "").startswith("application/json")
    if not cred:
        if is_json:
            raise HTTPException(status_code=404, detail="Fingerprint credential not found.")
        return RedirectResponse(url="/account?error=Fingerprint+credential+not+found", status_code=303)

    removed_device = cred.device_name
    removed_cid = cred.credential_id
    db.delete(cred)
    db.commit()

    if is_json:
        return {
            "status": "success",
            "deleted_id": cred_id,
            "credential_id": removed_cid,
            "message": f"Removed fingerprint device '{removed_device}'."
        }
    return RedirectResponse(
        url=f"/account?success={quote_plus(f'Fingerprint credential ({removed_device}) removed.')}",
        status_code=303
    )

