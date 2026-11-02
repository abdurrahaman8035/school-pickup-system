"""Platform Super Administrator route controllers for multi-tenant governance, SchoolPass plans, and global analytics."""

import json
from typing import Optional
from urllib.parse import quote_plus
from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, Response, UploadFile, status
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies import require_role
from app.models.school import School
from app.models.subscription import SubscriptionPlan
from app.models.user import User, UserRole
from app.models.audit import AuditLog
from app.services.platform_service import PlatformService

router = APIRouter(prefix="/platform", tags=["Platform Super Administrator"])
templates = Jinja2Templates(directory="app/templates")

# In-memory store for global platform runtime settings (support email, broadcast announcements)
_PLATFORM_SETTINGS = {
    "support_email": "support@schoolpass.ng",
    "trial_days": 30,
    "currency": "USD",
    "qr_expiry_minutes": 10,
    "system_announcement": "",
}


def _is_json_request(request: Request) -> bool:
    """Determine whether request explicitly requests JSON or is a machine client."""
    accept = request.headers.get("accept", "")
    if request.query_params.get("format") == "json":
        return True
    if accept.startswith("application/json"):
        return True
    # If explicitly requesting HTML via browser document navigation
    if "text/html" in accept:
        return False
    # If accept is */* without text/html preference, default to False if user agent is standard browser
    return False


# =========================================================================
# 1. PLATFORM DASHBOARD
# =========================================================================

@router.get("/dashboard")
async def platform_dashboard(
    request: Request,
    db: Session = Depends(get_db),
    success: Optional[str] = None,
    error: Optional[str] = None,
    current_user: User = Depends(require_role(UserRole.SUPER_ADMIN))
):
    """Platform Super Administrator global executive dashboard."""
    # Ensure any schools whose subscription plan is used up are auto-suspended before calculating metrics
    PlatformService.auto_suspend_used_up_schools(db, actor_user_id=current_user.id)
    metrics = PlatformService.get_platform_metrics(db)

    accept = request.headers.get("accept", "")
    if accept.startswith("application/json") or request.query_params.get("format") == "json":
        return JSONResponse({
            "message": f"Welcome {current_user.full_name} to Platform Control",
            "role": current_user.role.value if hasattr(current_user.role, "value") else str(current_user.role),
            "metrics": {
                "total_schools": metrics["total_schools"],
                "active_schools": metrics["active_schools"],
                "suspended_schools": metrics["suspended_schools"],
                "total_students": metrics["total_students"],
                "total_staff": metrics["total_staff"],
                "total_arrivals_today": metrics["total_arrivals_today"],
                "total_pickups_today": metrics["total_pickups_today"],
                "total_mrr_dollars": metrics["total_mrr_dollars"],
                "total_mrr_naira": metrics["total_mrr_naira"],
                "fx_rate": metrics.get("fx_rate", 1350.0),
                "fx_rate_formatted": metrics.get("fx_rate_formatted", "₦1,350.00"),
            }
        })

    return templates.TemplateResponse(
        request=request,
        name="platform/dashboard.html",
        context={
            "request": request,
            "current_user": current_user,
            "metrics": metrics,
            "fx_rate": metrics.get("fx_rate", 1350.0),
            "fx_rate_formatted": metrics.get("fx_rate_formatted", "₦1,350.00"),
            "success": success,
            "error": error,
        }
    )


# =========================================================================
# 2. SCHOOL TENANT MANAGEMENT
# =========================================================================

@router.get("/schools")
async def list_all_schools(
    request: Request,
    db: Session = Depends(get_db),
    status: Optional[str] = None,
    q: Optional[str] = None,
    success: Optional[str] = None,
    error: Optional[str] = None,
    current_user: User = Depends(require_role(UserRole.SUPER_ADMIN))
):
    """
    List all schools across the platform.
    Supports both JSON API (default for TestClient) and HTML table views.
    """
    PlatformService.auto_suspend_used_up_schools(db, actor_user_id=current_user.id)
    schools_data = PlatformService.list_schools(db, status_filter=status, search_query=q)

    # Content negotiation: if browser explicitly asks for text/html, render template; otherwise JSON.
    accept = request.headers.get("accept", "")
    wants_html = "text/html" in accept and not accept.startswith("application/json") and request.query_params.get("format") != "json"

    if wants_html:
        return templates.TemplateResponse(
            request=request,
            name="platform/schools_list.html",
            context={
                "request": request,
                "current_user": current_user,
                "schools": schools_data,
                "status_filter": status,
                "search_query": q,
                "success": success,
                "error": error,
            }
        )

    # Machine/JSON response (compatible with automated tests)
    return [
        {
            "id": s["id"],
            "name": s["name"],
            "code": s["code"],
            "is_active": s["is_active"],
            "timezone": s["timezone"],
            "contact_email": s["contact_email"],
            "contact_phone": s["contact_phone"],
            "student_count": s["student_count"],
            "staff_count": s["staff_count"],
            "plan_name": s["plan_name"],
            "subscription_status": s["subscription_status"],
        }
        for s in schools_data
    ]


@router.post("/schools/auto-suspend-check")
async def trigger_auto_suspend_check(
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.SUPER_ADMIN))
):
    """
    Trigger platform sweep to auto-suspend schools with used-up subscription plans.
    Supports both JSON API and HTML redirect with flash notification.
    """
    client_ip = request.client.host if request.client else "127.0.0.1"
    newly_suspended = PlatformService.auto_suspend_used_up_schools(
        db, actor_user_id=current_user.id, ip_address=client_ip
    )
    total_schools = db.query(School).count()
    msg = f"Subscription auto-suspend check completed: {len(newly_suspended)} school(s) were auto-suspended."

    accept = request.headers.get("accept", "")
    if accept.startswith("application/json") or request.query_params.get("format") == "json":
        return JSONResponse({
            "status": "success",
            "message": msg,
            "checked_schools_count": total_schools,
            "auto_suspended_count": len(newly_suspended),
            "suspended_schools": [
                {"id": s.id, "name": s.name, "code": s.code} for s in newly_suspended
            ]
        })

    return RedirectResponse(
        url=f"/platform/schools?success={quote_plus(msg)}",
        status_code=status.HTTP_303_SEE_OTHER
    )


@router.get("/schools/create")
async def render_create_school_form(
    request: Request,
    db: Session = Depends(get_db),
    error: Optional[str] = None,
    current_user: User = Depends(require_role(UserRole.SUPER_ADMIN))
):
    """Render institution onboarding form."""
    plans = PlatformService.list_plans(db)
    from datetime import date, timedelta
    today_d = date.today()
    default_trial_end_d = today_d + timedelta(days=90)

    return templates.TemplateResponse(
        request=request,
        name="platform/school_create.html",
        context={
            "request": request,
            "current_user": current_user,
            "plans": plans,
            "today_str": today_d.isoformat(),
            "default_trial_end_str": default_trial_end_d.isoformat(),
            "error": error,
            "form": None,
        }
    )


@router.post("/schools/create")
async def create_school(
    request: Request,
    db: Session = Depends(get_db),
    name: Optional[str] = Form(None),
    code: Optional[str] = Form(None),
    contact_email: Optional[str] = Form(None),
    contact_phone: Optional[str] = Form(None),
    address: Optional[str] = Form(None),
    timezone: Optional[str] = Form("Africa/Lagos"),
    plan_id: Optional[int] = Form(None),
    admin_first_name: Optional[str] = Form(None),
    admin_last_name: Optional[str] = Form(None),
    admin_email: Optional[str] = Form(None),
    admin_password: Optional[str] = Form(None),
    admin_phone: Optional[str] = Form(None),
    subscription_type: Optional[str] = Form("TRIAL"),
    trial_start_date: Optional[str] = Form(None),
    trial_end_date: Optional[str] = Form(None),
    payment_reference: Optional[str] = Form(None),
    logo: Optional[UploadFile] = File(None),
    logo_url: Optional[str] = Form(None),
    current_user: User = Depends(require_role(UserRole.SUPER_ADMIN))
):
    """Provision a new institution, its subscription, logo, and primary admin account."""
    client_ip = request.client.host if request.client else "127.0.0.1"

    # Support JSON payload
    is_json = request.headers.get("accept", "").startswith("application/json") or request.headers.get("content-type", "").startswith("application/json")
    if is_json and not name:
        try:
            body = await request.json()
            name = body.get("name")
            code = body.get("code")
            contact_email = body.get("contact_email")
            contact_phone = body.get("contact_phone")
            address = body.get("address")
            timezone = body.get("timezone", "Africa/Lagos")
            plan_id = body.get("plan_id")
            admin_first_name = body.get("admin_first_name")
            admin_last_name = body.get("admin_last_name")
            admin_email = body.get("admin_email")
            admin_password = body.get("admin_password")
            admin_phone = body.get("admin_phone")
            subscription_type = body.get("subscription_type", "TRIAL" if body.get("is_trial", True) else "PAID")
            trial_start_date = body.get("trial_start_date")
            trial_end_date = body.get("trial_end_date")
            payment_reference = body.get("payment_reference")
            logo_url = body.get("logo_url")
        except Exception:
            raise HTTPException(status_code=400, detail="Invalid JSON body")

    if not name or not code or not contact_email or not plan_id or not admin_email or not admin_password:
        err = "All required fields must be provided."
        if is_json:
            raise HTTPException(status_code=400, detail=err)
        plans = PlatformService.list_plans(db)
        from datetime import date, timedelta
        return templates.TemplateResponse(
            request=request,
            name="platform/school_create.html",
            context={
                "request": request,
                "current_user": current_user,
                "plans": plans,
                "today_str": date.today().isoformat(),
                "default_trial_end_str": (date.today() + timedelta(days=90)).isoformat(),
                "error": err,
                "form": None
            },
            status_code=400
        )

    # Process uploaded logo file if supplied
    saved_logo_url = None
    if logo and getattr(logo, "filename", None):
        saved_logo_url, upload_err = await PlatformService.save_uploaded_logo(logo, code or "school")
        if upload_err:
            if is_json:
                raise HTTPException(status_code=400, detail=upload_err)
            plans = PlatformService.list_plans(db)
            from datetime import date, timedelta
            return templates.TemplateResponse(
                request=request,
                name="platform/school_create.html",
                context={
                    "request": request,
                    "current_user": current_user,
                    "plans": plans,
                    "today_str": date.today().isoformat(),
                    "default_trial_end_str": (date.today() + timedelta(days=90)).isoformat(),
                    "error": upload_err,
                    "form": None
                },
                status_code=400
            )

    effective_logo_url = saved_logo_url or logo_url

    # Check subscription type: Free Trial vs Paid Subscription
    sub_type_clean = str(subscription_type or "TRIAL").strip().upper()
    is_trial_flag = (sub_type_clean == "TRIAL")

    school, err = PlatformService.create_school(
        db=db,
        super_admin=current_user,
        name=name,
        code=code,
        contact_email=contact_email,
        contact_phone=contact_phone,
        address=address,
        timezone_str=timezone,
        plan_id=int(plan_id),
        admin_first_name=admin_first_name or "Admin",
        admin_last_name=admin_last_name or "User",
        admin_email=admin_email,
        admin_password=admin_password,
        admin_phone=admin_phone,
        is_trial=is_trial_flag,
        trial_start_date=trial_start_date,
        trial_end_date=trial_end_date,
        logo_url=effective_logo_url,
        payment_reference=payment_reference,
        ip_address=client_ip,
    )

    if err:
        if is_json:
            raise HTTPException(status_code=400, detail=err)
        plans = PlatformService.list_plans(db)
        from datetime import date, timedelta
        return templates.TemplateResponse(
            request=request,
            name="platform/school_create.html",
            context={
                "request": request,
                "current_user": current_user,
                "plans": plans,
                "today_str": date.today().isoformat(),
                "default_trial_end_str": (date.today() + timedelta(days=90)).isoformat(),
                "error": err,
                "form": None
            },
            status_code=400
        )

    if is_json:
        return JSONResponse(
            status_code=status.HTTP_201_CREATED,
            content={
                "id": school.id,
                "name": school.name,
                "code": school.code,
                "logo_url": school.logo_url,
                "subscription_type": "TRIAL" if is_trial_flag else "PAID",
                "subscription_status": school.subscription.status.value if school.subscription and hasattr(school.subscription.status, "value") else str(school.subscription.status) if school.subscription else "ACTIVE",
                "message": f"School '{school.name}' provisioned successfully."
            }
        )

    return RedirectResponse(
        url=f"/platform/schools/{school.id}?success=School+{school.name}+provisioned+successfully.",
        status_code=303
    )


@router.get("/schools/{school_id}")
async def get_school_details(
    school_id: int,
    request: Request,
    db: Session = Depends(get_db),
    success: Optional[str] = None,
    error: Optional[str] = None,
    current_user: User = Depends(require_role(UserRole.SUPER_ADMIN))
):
    """Detailed profile, resource quotas, and administrators of an institution."""
    target_school = db.query(School).filter(School.id == school_id).first()
    if target_school:
        from app.services.subscription_service import SubscriptionService
        SubscriptionService.auto_suspend_school_if_used_up(db, target_school, actor_user_id=current_user.id)

    details = PlatformService.get_school_details(db, school_id)
    if not details:
        raise HTTPException(status_code=404, detail="Institution not found.")

    accept = request.headers.get("accept", "")
    if accept.startswith("application/json") or request.query_params.get("format") == "json":
        s = details["school"]
        return JSONResponse({
            "id": s.id,
            "name": s.name,
            "code": s.code,
            "contact_email": s.contact_email,
            "is_active": s.is_active,
            "student_count": details["student_count"],
            "staff_count": details["staff_count"],
            "plan": details["plan"].name if details["plan"] else None,
            "subscription_status": str(details["subscription"].status) if details["subscription"] else None,
        })

    return templates.TemplateResponse(
        request=request,
        name="platform/school_detail.html",
        context={
            "request": request,
            "current_user": current_user,
            "school": details["school"],
            "admins": details["admins"],
            "student_count": details["student_count"],
            "staff_count": details["staff_count"],
            "parent_count": details["parent_count"],
            "subscription": details["subscription"],
            "plan": details["plan"],
            "days_remaining": details["days_remaining"],
            "starts_at_date": details["starts_at_date"],
            "expires_at_date": details["expires_at_date"],
            "available_statuses": details["available_statuses"],
            "student_usage_pct": details["student_usage_pct"],
            "staff_usage_pct": details["staff_usage_pct"],
            "audits": details["audits"],
            "available_plans": details["available_plans"],
            "success": success,
            "error": error,
        }
    )


@router.post("/schools/{school_id}/edit")
async def edit_school(
    school_id: int,
    request: Request,
    db: Session = Depends(get_db),
    name: Optional[str] = Form(None),
    code: Optional[str] = Form(None),
    contact_email: Optional[str] = Form(None),
    contact_phone: Optional[str] = Form(None),
    address: Optional[str] = Form(None),
    timezone: Optional[str] = Form("Africa/Lagos"),
    is_active: Optional[bool] = Form(True),
    logo: Optional[UploadFile] = File(None),
    logo_url: Optional[str] = Form(None),
    current_user: User = Depends(require_role(UserRole.SUPER_ADMIN))
):
    """Update institution details, logo, and profile."""
    client_ip = request.client.host if request.client else "127.0.0.1"
    is_json = request.headers.get("accept", "").startswith("application/json") or request.headers.get("content-type", "").startswith("application/json")
    if is_json and not name:
        try:
            body = await request.json()
            name = body.get("name")
            code = body.get("code")
            contact_email = body.get("contact_email")
            contact_phone = body.get("contact_phone")
            address = body.get("address")
            timezone = body.get("timezone", "Africa/Lagos")
            is_active = body.get("is_active", True)
            logo_url = body.get("logo_url")
        except Exception:
            raise HTTPException(status_code=400, detail="Invalid JSON body")

    if not name or not code or not contact_email:
        err = "Name, code, and contact email are required."
        if is_json:
            raise HTTPException(status_code=400, detail=err)
        return RedirectResponse(url=f"/platform/schools/{school_id}?error={err}", status_code=303)

    saved_logo_url = None
    if logo and getattr(logo, "filename", None):
        saved_logo_url, upload_err = await PlatformService.save_uploaded_logo(logo, code or "school")
        if upload_err:
            if is_json:
                raise HTTPException(status_code=400, detail=upload_err)
            return RedirectResponse(url=f"/platform/schools/{school_id}?error={upload_err}", status_code=303)

    effective_logo_url = saved_logo_url or logo_url

    school, err = PlatformService.update_school(
        db=db,
        super_admin=current_user,
        school_id=school_id,
        name=name,
        code=code,
        contact_email=contact_email,
        contact_phone=contact_phone,
        address=address,
        timezone_str=timezone,
        is_active=bool(is_active),
        logo_url=effective_logo_url,
        ip_address=client_ip,
    )
    if err:
        if is_json:
            raise HTTPException(status_code=400, detail=err)
        return RedirectResponse(url=f"/platform/schools/{school_id}?error={err}", status_code=303)

    if is_json:
        return JSONResponse({
            "status": "success",
            "id": school.id,
            "name": school.name,
            "code": school.code,
            "message": f"School '{school.name}' updated successfully."
        })

    return RedirectResponse(
        url=f"/platform/schools/{school_id}?success=School+profile+updated+successfully.",
        status_code=303
    )


@router.post("/schools/{school_id}/delete")
async def delete_school(
    school_id: int,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.SUPER_ADMIN))
):
    """Permanently delete an institution and its associated data."""
    client_ip = request.client.host if request.client else "127.0.0.1"
    is_json = request.headers.get("accept", "").startswith("application/json") or request.headers.get("content-type", "").startswith("application/json")

    ok, msg = PlatformService.delete_school(
        db=db,
        super_admin=current_user,
        school_id=school_id,
        ip_address=client_ip,
    )
    if not ok:
        if is_json:
            raise HTTPException(status_code=400, detail=msg)
        return RedirectResponse(url=f"/platform/schools/{school_id}?error={msg}", status_code=303)

    if is_json:
        return JSONResponse({"status": "success", "message": msg})

    return RedirectResponse(url=f"/platform/schools?success={msg}", status_code=303)


@router.post("/schools/{school_id}/status")
async def update_school_status(
    school_id: int,
    request: Request,
    db: Session = Depends(get_db),
    action: Optional[str] = Form(None),
    reason: Optional[str] = Form(None),
    current_user: User = Depends(require_role(UserRole.SUPER_ADMIN))
):
    """Toggle school status between ACTIVE, SUSPENDED, and DEACTIVATED."""
    client_ip = request.client.host if request.client else "127.0.0.1"

    is_json = request.headers.get("accept", "").startswith("application/json") or request.headers.get("content-type", "").startswith("application/json")
    if is_json and not action:
        try:
            body = await request.json()
            action = body.get("action")
            reason = body.get("reason")
        except Exception:
            raise HTTPException(status_code=400, detail="Invalid JSON body")

    if not action:
        raise HTTPException(status_code=400, detail="Action required (activate, suspend, or deactivate).")

    ok, msg = PlatformService.update_school_status(
        db=db,
        school_id=school_id,
        super_admin=current_user,
        action=action,
        reason=reason,
        ip_address=client_ip,
    )

    if not ok:
        raise HTTPException(status_code=400, detail=msg)

    if is_json:
        return JSONResponse({"status": "success", "message": msg})

    return RedirectResponse(
        url=f"/platform/schools/{school_id}?success={msg}",
        status_code=303
    )


@router.post("/schools/{school_id}/subscription")
async def update_school_subscription(
    school_id: int,
    request: Request,
    db: Session = Depends(get_db),
    plan_id: Optional[int] = Form(None),
    status: Optional[str] = Form(None),
    billing_cycle: Optional[str] = Form(None),
    current_term: Optional[str] = Form(None),
    academic_session: Optional[str] = Form(None),
    starts_at: Optional[str] = Form(None),
    expires_at: Optional[str] = Form(None),
    auto_renew: Optional[bool] = Form(None),
    current_user: User = Depends(require_role(UserRole.SUPER_ADMIN))
):
    """Change an institution's subscription plan, status (Trial/Active), billing cycle, or term start and end dates."""
    client_ip = request.client.host if request.client else "127.0.0.1"

    is_json = request.headers.get("accept", "").startswith("application/json") or request.headers.get("content-type", "").startswith("application/json")
    if is_json and not plan_id and request.headers.get("content-type", "").startswith("application/json"):
        try:
            body = await request.json()
            plan_id = body.get("plan_id")
            status = body.get("status")
            billing_cycle = body.get("billing_cycle")
            current_term = body.get("current_term")
            academic_session = body.get("academic_session")
            starts_at = body.get("starts_at")
            expires_at = body.get("expires_at")
            auto_renew = body.get("auto_renew")
        except Exception:
            raise HTTPException(status_code=400, detail="Invalid JSON body")

    if not plan_id:
        if is_json:
            raise HTTPException(status_code=400, detail="Plan ID is required.")
        return RedirectResponse(
            url=f"/platform/schools/{school_id}?error={quote_plus('Plan ID is required.')}",
            status_code=303
        )

    ok, msg = PlatformService.update_school_plan(
        db=db,
        school_id=school_id,
        super_admin=current_user,
        new_plan_id=int(plan_id),
        status_str=status,
        billing_cycle=billing_cycle,
        current_term=current_term,
        academic_session=academic_session,
        starts_at_str=starts_at,
        expires_at_str=expires_at,
        auto_renew=auto_renew,
        ip_address=client_ip,
    )

    if not ok:
        if is_json:
            raise HTTPException(status_code=400, detail=msg)
        return RedirectResponse(
            url=f"/platform/schools/{school_id}?error={quote_plus(msg)}",
            status_code=303
        )

    if is_json:
        return JSONResponse({"status": "success", "message": msg})

    return RedirectResponse(
        url=f"/platform/schools/{school_id}?success={quote_plus(msg)}",
        status_code=303
    )


# =========================================================================
# 3. SUBSCRIPTION PLAN TIERS
# =========================================================================

@router.get("/plans")
async def list_subscription_plans(
    request: Request,
    db: Session = Depends(get_db),
    success: Optional[str] = None,
    error: Optional[str] = None,
    current_user: User = Depends(require_role(UserRole.SUPER_ADMIN))
):
    """List all available platform subscription tiers."""
    plans = PlatformService.list_plans(db)
    from app.services.exchange_rate_service import ExchangeRateService
    fx_rate = ExchangeRateService.get_usd_to_ngn_rate()

    accept = request.headers.get("accept", "")
    if accept.startswith("application/json") or request.query_params.get("format") == "json":
        return plans

    return templates.TemplateResponse(
        request=request,
        name="platform/plans_list.html",
        context={
            "request": request,
            "current_user": current_user,
            "plans": plans,
            "fx_rate": fx_rate,
            "fx_rate_formatted": f"₦{fx_rate:,.2f}",
            "success": success,
            "error": error,
        }
    )


@router.post("/plans/create")
async def create_subscription_plan(
    request: Request,
    db: Session = Depends(get_db),
    name: Optional[str] = Form(None),
    code: Optional[str] = Form(None),
    min_students: Optional[int] = Form(0),
    max_students: Optional[int] = Form(None),
    max_staff: Optional[int] = Form(None),
    price_dollars: Optional[float] = Form(None),
    price_naira: Optional[float] = Form(None),
    currency: Optional[str] = Form("USD"),
    billing_interval: Optional[str] = Form("term"),
    description: Optional[str] = Form(None),
    feat_sms: Optional[bool] = Form(False),
    feat_branding: Optional[bool] = Form(False),
    feat_priority: Optional[bool] = Form(False),
    feat_dedicated: Optional[bool] = Form(False),
    current_user: User = Depends(require_role(UserRole.SUPER_ADMIN))
):
    """Create a new platform subscription plan priced in USD."""
    client_ip = request.client.host if request.client else "127.0.0.1"

    is_json = request.headers.get("accept", "").startswith("application/json") or request.headers.get("content-type", "").startswith("application/json")
    if is_json and not name:
        try:
            body = await request.json()
            name = body.get("name")
            code = body.get("code")
            min_students = body.get("min_students", 0)
            max_students = body.get("max_students")
            max_staff = body.get("max_staff")
            price_dollars = body.get("price_dollars", body.get("price_naira"))
            currency = body.get("currency", "USD")
            billing_interval = body.get("billing_interval", "term")
            description = body.get("description")
            feat_sms = body.get("feat_sms", False)
            feat_branding = body.get("feat_branding", False)
            feat_priority = body.get("feat_priority", False)
            feat_dedicated = body.get("feat_dedicated", False)
        except Exception:
            raise HTTPException(status_code=400, detail="Invalid JSON body")

    final_price = price_dollars if price_dollars is not None else price_naira

    if not name or not code or max_students is None or max_staff is None or final_price is None:
        err = "All plan fields are required."
        if is_json:
            raise HTTPException(status_code=400, detail=err)
        return RedirectResponse(url=f"/platform/plans?error={err}", status_code=303)

    features_json = json.dumps({
        "qr_generation": True,
        "reports": True,
        "audit_export": True,
        "sms_alerts": bool(feat_sms),
        "custom_branding": bool(feat_branding),
        "priority_support": bool(feat_priority),
        "dedicated_manager": bool(feat_dedicated),
    })

    plan, err = PlatformService.create_plan(
        db=db,
        super_admin=current_user,
        name=name,
        code=code,
        min_students=int(min_students or 0),
        max_students=int(max_students),
        max_staff=int(max_staff),
        price_dollars=float(final_price),
        currency=currency or "USD",
        billing_interval=billing_interval or "term",
        description=description,
        features_json=features_json,
        ip_address=client_ip,
    )

    if err:
        if is_json:
            raise HTTPException(status_code=400, detail=err)
        return RedirectResponse(url=f"/platform/plans?error={err}", status_code=303)

    if is_json:
        return JSONResponse(
            status_code=status.HTTP_201_CREATED,
            content={
                "id": plan.id,
                "name": plan.name,
                "code": plan.code,
                "min_students": plan.min_students,
                "max_students": plan.max_students,
                "capacity_display": plan.capacity_display,
                "price_dollars": round(plan.price_kobo / 100.0, 2) if (plan.price_kobo % 100 != 0) else (plan.price_kobo // 100),
                "currency": plan.currency,
            }
        )

    return RedirectResponse(
        url=f"/platform/plans?success=Plan+{plan.name}+created+successfully.",
        status_code=303
    )


@router.get("/plans/{plan_id}")
async def get_subscription_plan(
    plan_id: int,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.SUPER_ADMIN))
):
    """Retrieve details for a single subscription plan."""
    details = PlatformService.get_plan_details(db, plan_id)
    if not details:
        raise HTTPException(status_code=404, detail="Subscription plan not found.")

    p = details["plan"]
    return {
        "id": p.id,
        "name": p.name,
        "code": p.code,
        "min_students": getattr(p, "min_students", 0) or 0,
        "max_students": p.max_students,
        "capacity_display": p.capacity_display,
        "max_staff": p.max_staff,
        "price_dollars": details["price_dollars"],
        "currency": p.currency,
        "billing_interval": getattr(p, "billing_interval", "term") or "term",
        "description": getattr(p, "description", None),
        "features_json": p.features_json,
        "is_active": p.is_active,
        "enrolled_count": details["enrolled_count"],
    }


@router.post("/plans/{plan_id}/edit")
async def update_subscription_plan(
    plan_id: int,
    request: Request,
    db: Session = Depends(get_db),
    name: Optional[str] = Form(None),
    code: Optional[str] = Form(None),
    min_students: Optional[int] = Form(None),
    max_students: Optional[int] = Form(None),
    max_staff: Optional[int] = Form(None),
    price_dollars: Optional[float] = Form(None),
    price_naira: Optional[float] = Form(None),
    is_active: Optional[bool] = Form(True),
    currency: Optional[str] = Form("USD"),
    billing_interval: Optional[str] = Form("term"),
    description: Optional[str] = Form(None),
    feat_sms: Optional[bool] = Form(False),
    feat_branding: Optional[bool] = Form(False),
    feat_priority: Optional[bool] = Form(False),
    feat_dedicated: Optional[bool] = Form(False),
    current_user: User = Depends(require_role(UserRole.SUPER_ADMIN))
):
    """Update an existing subscription plan tier's parameters."""
    client_ip = request.client.host if request.client else "127.0.0.1"

    is_json = request.headers.get("accept", "").startswith("application/json") or request.headers.get("content-type", "").startswith("application/json")
    if is_json and not name:
        try:
            body = await request.json()
            name = body.get("name")
            code = body.get("code")
            min_students = body.get("min_students")
            max_students = body.get("max_students")
            max_staff = body.get("max_staff")
            price_dollars = body.get("price_dollars", body.get("price_naira"))
            is_active = body.get("is_active", True)
            currency = body.get("currency", "USD")
            billing_interval = body.get("billing_interval", "term")
            description = body.get("description")
            feat_sms = body.get("feat_sms", False)
            feat_branding = body.get("feat_branding", False)
            feat_priority = body.get("feat_priority", False)
            feat_dedicated = body.get("feat_dedicated", False)
        except Exception:
            raise HTTPException(status_code=400, detail="Invalid JSON body")

    final_price = price_dollars if price_dollars is not None else price_naira

    if not name or not code or max_students is None or max_staff is None or final_price is None:
        err = "All plan fields are required."
        if is_json:
            raise HTTPException(status_code=400, detail=err)
        return RedirectResponse(url=f"/platform/plans?error={err}", status_code=303)

    features_json = json.dumps({
        "qr_generation": True,
        "reports": True,
        "audit_export": True,
        "sms_alerts": bool(feat_sms),
        "custom_branding": bool(feat_branding),
        "priority_support": bool(feat_priority),
        "dedicated_manager": bool(feat_dedicated),
    })

    plan, err = PlatformService.update_plan(
        db=db,
        super_admin=current_user,
        plan_id=plan_id,
        name=name,
        code=code,
        min_students=int(min_students) if min_students is not None else None,
        max_students=int(max_students),
        max_staff=int(max_staff),
        price_dollars=float(final_price),
        billing_interval=billing_interval or "term",
        description=description,
        features_json=features_json,
        is_active=bool(is_active),
        currency=currency or "USD",
        ip_address=client_ip,
    )

    if err:
        if is_json:
            raise HTTPException(status_code=400, detail=err)
        return RedirectResponse(url=f"/platform/plans?error={err}", status_code=303)

    if is_json:
        return JSONResponse(
            status_code=status.HTTP_200_OK,
            content={
                "id": plan.id,
                "name": plan.name,
                "code": plan.code,
                "min_students": plan.min_students,
                "max_students": plan.max_students,
                "capacity_display": plan.capacity_display,
                "price_dollars": round(plan.price_kobo / 100.0, 2) if (plan.price_kobo % 100 != 0) else (plan.price_kobo // 100),
                "currency": plan.currency,
                "is_active": plan.is_active,
                "message": f"Plan '{plan.name}' updated successfully."
            }
        )

    return RedirectResponse(
        url=f"/platform/plans?success=Plan+{plan.name}+updated+successfully.",
        status_code=303
    )


@router.post("/plans/{plan_id}/delete")
async def delete_subscription_plan(
    plan_id: int,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.SUPER_ADMIN))
):
    """
    Permanently delete a subscription plan tier.
    Enforces foreign key safeguard: Cannot delete if schools are enrolled.
    """
    client_ip = request.client.host if request.client else "127.0.0.1"
    is_json = request.headers.get("accept", "").startswith("application/json") or request.headers.get("content-type", "").startswith("application/json")

    ok, msg = PlatformService.delete_plan(
        db=db,
        super_admin=current_user,
        plan_id=plan_id,
        ip_address=client_ip,
    )

    if not ok:
        if is_json:
            raise HTTPException(status_code=400, detail=msg)
        return RedirectResponse(url=f"/platform/plans?error={msg}", status_code=303)

    if is_json:
        return JSONResponse({"status": "success", "message": msg})

    return RedirectResponse(url=f"/platform/plans?success={msg}", status_code=303)


# =========================================================================
# 4. PLATFORM AUDIT LOG EXPLORER & CSV EXPORT
# =========================================================================

@router.get("/audit-logs")
async def platform_audit_logs(
    request: Request,
    db: Session = Depends(get_db),
    event: Optional[str] = None,
    school_id: Optional[int] = None,
    current_user: User = Depends(require_role(UserRole.SUPER_ADMIN))
):
    """Platform-wide security audit trail."""
    logs = PlatformService.get_platform_audit_logs(
        db, event_filter=event, school_id_filter=school_id, limit=150
    )
    schools = db.query(School).order_by(School.name.asc()).all()

    accept = request.headers.get("accept", "")
    if accept.startswith("application/json") or request.query_params.get("format") == "json":
        return [
            {
                "id": l.id,
                "created_at": l.created_at.isoformat() if l.created_at else None,
                "school_id": l.school_id,
                "school_name": l.school.name if l.school else None,
                "event_type": l.event_type,
                "actor": l.actor.email if l.actor else None,
                "target_type": l.target_type,
                "target_id": l.target_id,
                "ip_address": l.ip_address,
                "details_json": l.details_json,
            }
            for l in logs
        ]

    return templates.TemplateResponse(
        request=request,
        name="platform/audit_logs.html",
        context={
            "request": request,
            "current_user": current_user,
            "logs": logs,
            "schools": schools,
            "event_filter": event,
            "school_id_filter": school_id,
        }
    )


@router.get("/audit-logs/export-csv")
async def export_platform_audit_csv(
    db: Session = Depends(get_db),
    event: Optional[str] = None,
    school_id: Optional[int] = None,
    current_user: User = Depends(require_role(UserRole.SUPER_ADMIN))
):
    """Export platform audit records to CSV with formula injection sanitization."""
    csv_content = PlatformService.export_audit_logs_csv(
        db, event_filter=event, school_id_filter=school_id
    )
    filename = "platform_security_audit_logs.csv"
    return Response(
        content=csv_content,
        media_type="text/csv",
        headers={"Content-Disposition": f"attachment; filename={filename}"}
    )


# =========================================================================
# 5. PLATFORM GLOBAL SETTINGS
# =========================================================================

@router.get("/settings")
async def get_platform_settings(
    request: Request,
    success: Optional[str] = None,
    current_user: User = Depends(require_role(UserRole.SUPER_ADMIN))
):
    """View global platform configurations."""
    accept = request.headers.get("accept", "")
    if accept.startswith("application/json"):
        return _PLATFORM_SETTINGS

    return templates.TemplateResponse(
        request=request,
        name="platform/settings.html",
        context={
            "request": request,
            "current_user": current_user,
            "settings": _PLATFORM_SETTINGS,
            "success": success,
        }
    )


@router.post("/settings")
async def update_platform_settings(
    request: Request,
    db: Session = Depends(get_db),
    support_email: Optional[str] = Form(None),
    trial_days: Optional[int] = Form(None),
    system_announcement: Optional[str] = Form(None),
    current_user: User = Depends(require_role(UserRole.SUPER_ADMIN))
):
    """Update global platform configuration parameters."""
    client_ip = request.client.host if request.client else "127.0.0.1"

    if support_email:
        _PLATFORM_SETTINGS["support_email"] = support_email.strip()
    if trial_days is not None:
        _PLATFORM_SETTINGS["trial_days"] = int(trial_days)
    if system_announcement is not None:
        _PLATFORM_SETTINGS["system_announcement"] = system_announcement.strip()

    audit = AuditLog(
        school_id=None,
        actor_user_id=current_user.id,
        event_type="PLATFORM_SETTINGS_UPDATED",
        target_type="PlatformSettings",
        target_id="global",
        ip_address=client_ip,
        details_json=json.dumps(_PLATFORM_SETTINGS),
    )
    db.add(audit)
    db.commit()

    return RedirectResponse(
        url="/platform/settings?success=Platform+settings+saved+successfully.",
        status_code=303
    )
