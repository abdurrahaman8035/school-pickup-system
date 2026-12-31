"""Universal user account management routes for profile updates and password changes."""

from typing import Optional
from urllib.parse import quote_plus
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.config import get_settings
from app.database import get_db
from app.dependencies import get_current_user, get_current_user_optional
from app.models.audit import AuditLog
from app.models.biometric import BiometricCredential
from app.models.user import User, UserRole, ParentProfile, StaffProfile
from app.security.hashing import hash_password, verify_password
from app.security.session import create_session_token
from app.services.guardian_service import GuardianService
from app.services.staff_service import StaffService
from app.templating import templates

settings = get_settings()
router = APIRouter(prefix="/account", tags=["Account Management"])


@router.get("", response_class=HTMLResponse)
@router.get("/", response_class=HTMLResponse)
def account_page(
    request: Request,
    success: Optional[str] = None,
    error: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: Optional[User] = Depends(get_current_user_optional)
):
    """Render the unified account profile and security settings dashboard for any user."""
    if not current_user:
        return RedirectResponse(url="/auth/login", status_code=303)

    biometric_credentials = (
        db.query(BiometricCredential)
        .filter(BiometricCredential.user_id == current_user.id)
        .order_by(BiometricCredential.id.desc())
        .all()
    )

    return templates.TemplateResponse(
        request=request,
        name="account/profile.html",
        context={
            "request": request,
            "current_user": current_user,
            "parent_profile": current_user.parent_profile,
            "staff_profile": current_user.staff_profile,
            "biometric_credentials": biometric_credentials,
            "success": success,
            "error": error
        }
    )


@router.post("/profile")
async def update_profile(
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """Update demographic and contact information for the authenticated user."""
    is_content_json = request.headers.get("content-type", "").startswith("application/json")
    is_json = is_content_json or request.headers.get("accept", "").startswith("application/json")

    if is_content_json:
        data = await request.json()
        first_name = (data.get("first_name") or "").strip()
        last_name = (data.get("last_name") or "").strip()
        email = (data.get("email") or "").strip().lower()
        username = (data.get("username") or "").strip().lower() or None
        phone_number = (data.get("phone_number") or "").strip() or None
        address = (data.get("address") or "").strip() or None
        emergency_contact_phone = (data.get("emergency_contact_phone") or "").strip() or None
        identification_number = (data.get("identification_number") or "").strip() or None
        department = (data.get("department") or "").strip() or None
        employee_id = (data.get("employee_id") or "").strip() or None
        photo_file = None
    else:
        form = await request.form()
        first_name = (form.get("first_name") or "").strip()
        last_name = (form.get("last_name") or "").strip()
        email = (form.get("email") or "").strip().lower()
        username = (form.get("username") or "").strip().lower() or None
        phone_number = (form.get("phone_number") or "").strip() or None
        address = (form.get("address") or "").strip() or None
        emergency_contact_phone = (form.get("emergency_contact_phone") or "").strip() or None
        identification_number = (form.get("identification_number") or "").strip() or None
        department = (form.get("department") or "").strip() or None
        employee_id = (form.get("employee_id") or "").strip() or None
        photo_file = form.get("photo")

    if not first_name or not last_name:
        err = "First name and last name are required."
        if is_json:
            return JSONResponse(status_code=400, content={"detail": err})
        return RedirectResponse(url=f"/account?error={quote_plus(err)}", status_code=303)

    if not email:
        err = "Email address is required."
        if is_json:
            return JSONResponse(status_code=400, content={"detail": err})
        return RedirectResponse(url=f"/account?error={quote_plus(err)}", status_code=303)

    # Check for email uniqueness if modified
    if email != current_user.email.lower():
        existing_email = db.query(User).filter(User.email == email, User.id != current_user.id).first()
        if existing_email:
            err = f"Email address '{email}' is already in use by another account."
            if is_json:
                return JSONResponse(status_code=400, content={"detail": err})
            return RedirectResponse(url=f"/account?error={quote_plus(err)}", status_code=303)

    # Check for username uniqueness if modified
    clean_username = username or email
    if clean_username != (current_user.username or ""):
        existing_username = db.query(User).filter(User.username == clean_username, User.id != current_user.id).first()
        if existing_username:
            err = f"Username '{clean_username}' is already in use by another user."
            if is_json:
                return JSONResponse(status_code=400, content={"detail": err})
            return RedirectResponse(url=f"/account?error={quote_plus(err)}", status_code=303)

    # Update User base fields
    current_user.first_name = first_name
    current_user.last_name = last_name
    current_user.email = email
    current_user.username = clean_username
    current_user.phone_number = phone_number

    # Update Parent Profile if user is parent/guardian
    if current_user.parent_profile:
        pp = current_user.parent_profile
        pp.address = address
        pp.emergency_contact_phone = emergency_contact_phone
        pp.identification_number = identification_number
        if photo_file and getattr(photo_file, "filename", None):
            saved_photo, upload_err = await GuardianService.save_uploaded_guardian_photo(
                photo_file, prefix=f"{first_name}_{last_name}"
            )
            if upload_err:
                if is_json:
                    return JSONResponse(status_code=400, content={"detail": upload_err})
                return RedirectResponse(url=f"/account?error={quote_plus(upload_err)}", status_code=303)
            if saved_photo:
                pp.photo_url = saved_photo

    # Update Staff Profile if user is staff
    if current_user.staff_profile:
        sp = current_user.staff_profile
        sp.department = department
        sp.employee_id = employee_id
        if photo_file and getattr(photo_file, "filename", None):
            saved_photo, upload_err = await StaffService.save_uploaded_staff_photo(
                photo_file, prefix=f"{first_name}_{last_name}"
            )
            if upload_err:
                if is_json:
                    return JSONResponse(status_code=400, content={"detail": upload_err})
                return RedirectResponse(url=f"/account?error={quote_plus(upload_err)}", status_code=303)
            if saved_photo:
                sp.photo_url = saved_photo

    db.commit()
    db.refresh(current_user)

    msg = "Account details updated successfully."
    if is_json:
        return {"status": "success", "message": msg}
    return RedirectResponse(url=f"/account?success={quote_plus(msg)}", status_code=303)


@router.post("/password")
async def update_password(
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """Change the authenticated user's account password."""
    is_content_json = request.headers.get("content-type", "").startswith("application/json")
    is_json = is_content_json or request.headers.get("accept", "").startswith("application/json")

    if is_content_json:
        data = await request.json()
        current_password = data.get("current_password", "")
        new_password = data.get("new_password", "")
        confirm_password = data.get("confirm_password", "")
    else:
        form = await request.form()
        current_password = form.get("current_password", "")
        new_password = form.get("new_password", "")
        confirm_password = form.get("confirm_password", "")

    if not current_password or not new_password or not confirm_password:
        err = "Current password, new password, and confirmation are all required."
        if is_json:
            return JSONResponse(status_code=400, content={"detail": err})
        return RedirectResponse(url=f"/account?error={quote_plus(err)}", status_code=303)

    if not await run_in_threadpool(verify_password, current_password, current_user.hashed_password):
        err = "Current password is incorrect. Please verify and try again."
        if is_json:
            return JSONResponse(status_code=400, content={"detail": err})
        return RedirectResponse(url=f"/account?error={quote_plus(err)}", status_code=303)

    if len(new_password) < 8:
        err = "New password must be at least 8 characters long."
        if is_json:
            return JSONResponse(status_code=400, content={"detail": err})
        return RedirectResponse(url=f"/account?error={quote_plus(err)}", status_code=303)

    if new_password != confirm_password:
        err = "New password and confirm password do not match."
        if is_json:
            return JSONResponse(status_code=400, content={"detail": err})
        return RedirectResponse(url=f"/account?error={quote_plus(err)}", status_code=303)

    # Hash and save new password
    current_user.hashed_password = await run_in_threadpool(hash_password, new_password)
    if current_user.parent_profile:
        current_user.parent_profile.display_password = new_password

    try:
        client_ip = request.client.host if request.client else "127.0.0.1"
        db.add(
            AuditLog(
                school_id=current_user.school_id,
                actor_user_id=current_user.id,
                event_type="ACCOUNT_PASSWORD_CHANGED",
                target_type="User",
                target_id=str(current_user.id),
                ip_address=client_ip,
                details_json='{"reason": "User updated password via Account Settings"}'
            )
        )
    except Exception:
        pass

    db.commit()
    db.refresh(current_user)

    new_token = create_session_token(current_user)
    msg = "Password changed successfully! Your account credentials have been updated."
    if is_json:
        json_resp = JSONResponse(status_code=200, content={"status": "success", "message": msg})
        json_resp.set_cookie(
            key=settings.SESSION_COOKIE_NAME,
            value=new_token,
            max_age=settings.SESSION_MAX_AGE_SECONDS,
            httponly=True,
            samesite="lax",
            secure=settings.SESSION_SECURE_COOKIE
        )
        return json_resp

    redir_resp = RedirectResponse(url=f"/account?success={quote_plus(msg)}", status_code=303)
    redir_resp.set_cookie(
        key=settings.SESSION_COOKIE_NAME,
        value=new_token,
        max_age=settings.SESSION_MAX_AGE_SECONDS,
        httponly=True,
        samesite="lax",
        secure=settings.SESSION_SECURE_COOKIE
    )
    return redir_resp
