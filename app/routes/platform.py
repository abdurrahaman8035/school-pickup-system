"""Platform Super Administrator route controllers for multi-tenant governance, SafePik plans, and global analytics."""

from datetime import date, datetime, timedelta
import json
import re
from typing import Any, Optional, Union
from urllib.parse import parse_qsl, quote_plus, urlencode, urlsplit, urlunsplit
from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, Response, UploadFile, status
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from app.templating import templates
from app.timezone import today_lagos
from sqlalchemy import case, func
from sqlalchemy.orm import Session, joinedload
from starlette.concurrency import run_in_threadpool

from app.database import get_db
from app.dependencies import require_role
from app.models.audit import AuditLog
from app.models.invoice import Invoice, InvoiceStatus
from app.models.school import School
from app.models.subscription import SchoolSubscription, SubscriptionPayment, SubscriptionPlan
from app.models.user import User, UserRole
from app.services.invoice_service import InvoiceService
from app.services.platform_service import PlatformService

router = APIRouter(prefix="/platform", tags=["Platform Super Administrator"])

# In-memory store for global platform runtime settings (support email, broadcast announcements)
_PLATFORM_SETTINGS = PlatformService.get_platform_settings()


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


def _parse_optional_int(value: Optional[str]) -> Optional[int]:
    """Parse an optional integer query parameter, treating empty strings as None."""
    if value is None:
        return None
    stripped = value.strip()
    if not stripped:
        return None
    if stripped.lstrip("-").isdigit() and not (stripped.startswith("-") and len(stripped) == 1):
        return int(stripped)
    raise HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        detail="Input should be a valid integer, unable to parse string as an integer",
    )


def _safe_redirect_with_flash(
    request: Request,
    fallback_url: str,
    next_url: Optional[str] = None,
    success: Optional[str] = None,
    error: Optional[str] = None,
) -> RedirectResponse:
    """Redirect to a safe internal /platform path with stale flash params stripped."""
    target = fallback_url
    candidate = (next_url or "").strip()
    if candidate.startswith("/platform") and not candidate.startswith("//"):
        target = candidate
    else:
        referer = request.headers.get("referer", "").strip()
        if referer:
            parsed_ref = urlsplit(referer)
            ref_path = parsed_ref.path or ""
            if ref_path.startswith("/platform"):
                target = urlunsplit(("", "", ref_path, parsed_ref.query, ""))

    parts = urlsplit(target)
    query_pairs = [(k, v) for (k, v) in parse_qsl(parts.query, keep_blank_values=True) if k not in ("success", "error")]
    if success:
        query_pairs.append(("success", success))
    if error:
        query_pairs.append(("error", error))

    final_url = urlunsplit(("", "", parts.path or fallback_url, urlencode(query_pairs), ""))
    return RedirectResponse(url=final_url, status_code=303)


# =========================================================================
# 1. PLATFORM DASHBOARD
# =========================================================================

@router.get("/dashboard")
def platform_dashboard(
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
    settings = PlatformService.get_platform_settings()
    default_term_rate_naira = float(settings.get("default_term_rate_naira", 500.0))

    # Retrieve academic term invoices and manual bank transfer settlements
    recent_invoices = (
        db.query(Invoice)
        .options(joinedload(Invoice.school))
        .order_by(Invoice.created_at.desc())
        .limit(10)
        .all()
    )

    # Retrieve subscription payments for verification overview
    recent_payments = (
        db.query(SubscriptionPayment)
        .options(
            joinedload(SubscriptionPayment.school),
            joinedload(SubscriptionPayment.plan)
        )
        .order_by(SubscriptionPayment.created_at.desc())
        .limit(10)
        .all()
    )
    pay_row = db.query(
        func.count(SubscriptionPayment.id),
        func.coalesce(func.sum(case((SubscriptionPayment.status == "SUCCESS", 1), else_=0)), 0),
        func.coalesce(func.sum(case((SubscriptionPayment.status == "PENDING", 1), else_=0)), 0),
        func.coalesce(func.sum(case((SubscriptionPayment.status == "SUCCESS", SubscriptionPayment.amount_naira), else_=0.0)), 0.0),
    ).first()
    total_payments_count = int(pay_row[0] or 0) if pay_row else 0
    total_verified_payments = int(pay_row[1] or 0) if pay_row else 0
    total_pending_payments = int(pay_row[2] or 0) if pay_row else 0
    total_verified_naira = float(pay_row[3] or 0.0) if pay_row else 0.0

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
                "total_paid_invoices_naira": metrics["total_paid_invoices_naira"],
                "total_pending_invoices_naira": metrics["total_pending_invoices_naira"],
                "total_invoiced_naira": metrics["total_invoiced_naira"],
                "total_invoices_count": metrics["total_invoices_count"],
                "paid_invoices_count": metrics["paid_invoices_count"],
                "pending_invoices_count": metrics["pending_invoices_count"],
                "fx_rate": metrics.get("fx_rate", 1350.0),
                "fx_rate_formatted": metrics.get("fx_rate_formatted", "₦1,350.00"),
                "default_term_rate_naira": default_term_rate_naira,
                "default_term_rate_formatted": f"₦{default_term_rate_naira:,.2f}",
                "total_payments_count": total_payments_count,
                "total_verified_payments": total_verified_payments,
                "total_pending_payments": total_pending_payments,
            },
            "recent_invoices": [
                {
                    "id": inv.id,
                    "invoice_number": inv.invoice_number,
                    "school_id": inv.school_id,
                    "school_name": inv.school.name if inv.school else None,
                    "school_code": inv.school.code if inv.school else None,
                    "academic_session": inv.academic_session,
                    "academic_term": inv.academic_term,
                    "student_count": inv.student_count,
                    "subtotal_naira": inv.subtotal_naira,
                    "vat_percent": inv.effective_vat_percent,
                    "vat_amount_naira": inv.vat_amount_naira,
                    "amount_naira": inv.amount_naira,
                    "status": inv.status,
                    "bank_reference": inv.bank_reference,
                    "due_date": inv.due_date.isoformat() if inv.due_date else None,
                    "paid_at": inv.paid_at.isoformat() if inv.paid_at else None,
                }
                for inv in recent_invoices
            ],
            "recent_payments": [
                {
                    "id": p.id,
                    "reference": p.reference,
                    "school_id": p.school_id,
                    "school_name": p.school.name if p.school else None,
                    "school_code": p.school.code if p.school else None,
                    "plan_name": p.plan.name if p.plan else "Per-Student Term License",
                    "student_count": p.student_count if p.student_count is not None else (p.school.active_students_count if p.school else 0),
                    "fee_per_student_naira": p.fee_per_student_naira,
                    "billing_cycle": p.billing_cycle,
                    "amount_naira": p.amount_naira,
                    "amount_usd": p.amount_usd,
                    "status": p.status,
                    "gateway": p.gateway,
                    "paystack_channel": p.paystack_channel,
                    "paid_at": p.paid_at.isoformat() if p.paid_at else None,
                    "created_at": p.created_at.isoformat() if p.created_at else None,
                }
                for p in recent_payments
            ]
        })

    return templates.TemplateResponse(
        request=request,
        name="platform/dashboard.html",
        context={
            "request": request,
            "current_user": current_user,
            "metrics": metrics,
            "settings": settings,
            "default_term_rate_naira": default_term_rate_naira,
            "fx_rate": metrics.get("fx_rate", 1350.0),
            "fx_rate_formatted": metrics.get("fx_rate_formatted", "₦1,350.00"),
            "recent_invoices": recent_invoices,
            "recent_payments": recent_payments,
            "total_payments_count": total_payments_count,
            "total_verified_payments": total_verified_payments,
            "total_pending_payments": total_pending_payments,
            "total_verified_naira": total_verified_naira,
            "success": success,
            "error": error,
        }
    )


# =========================================================================
# 2. SCHOOL TENANT MANAGEMENT
# =========================================================================

@router.get("/schools")
def list_all_schools(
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
def trigger_auto_suspend_check(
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
def render_create_school_form(
    request: Request,
    db: Session = Depends(get_db),
    error: Optional[str] = None,
    current_user: User = Depends(require_role(UserRole.SUPER_ADMIN))
):
    """Render institution onboarding form."""
    plans = PlatformService.list_plans(db)
    from datetime import timedelta
    today_d = today_lagos()
    settings = PlatformService.get_platform_settings()
    trial_days = int(settings.get("trial_days", 30) or 30)
    default_trial_end_d = today_d + timedelta(days=trial_days)
    default_term_rate_naira = settings.get("default_term_rate_naira", 500.0)

    return templates.TemplateResponse(
        request=request,
        name="platform/school_create.html",
        context={
            "request": request,
            "current_user": current_user,
            "plans": plans,
            "today_str": today_d.isoformat(),
            "default_trial_end_str": default_trial_end_d.isoformat(),
            "default_term_rate_naira": default_term_rate_naira,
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
    fee_per_student_naira: Optional[float] = Form(None),
    student_capacity: Optional[int] = Form(None),
    greeting: Optional[str] = Form("Hello"),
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
            plan_id = body.get("plan_id", plan_id)
            fee_per_student_naira = body.get("fee_per_student_naira", fee_per_student_naira)
            student_capacity = body.get("student_capacity", student_capacity)
            greeting = body.get("greeting", greeting)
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

    if not name or not code or not contact_email or not admin_email or not admin_password:
        err = "All required fields must be provided."
        if is_json:
            raise HTTPException(status_code=400, detail=err)
        plans = PlatformService.list_plans(db)
        from datetime import timedelta
        today_d = today_lagos()
        return templates.TemplateResponse(
            request=request,
            name="platform/school_create.html",
            context={
                "request": request,
                "current_user": current_user,
                "plans": plans,
                "today_str": today_d.isoformat(),
                "default_trial_end_str": (today_d + timedelta(days=90)).isoformat(),
                "default_term_rate_naira": PlatformService.get_default_term_rate_naira(),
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
            from datetime import timedelta
            today_d = today_lagos()
            return templates.TemplateResponse(
                request=request,
                name="platform/school_create.html",
                context={
                    "request": request,
                    "current_user": current_user,
                    "plans": plans,
                    "today_str": today_d.isoformat(),
                    "default_trial_end_str": (today_d + timedelta(days=90)).isoformat(),
                    "default_term_rate_naira": PlatformService.get_default_term_rate_naira(),
                    "error": upload_err,
                    "form": None
                },
                status_code=400
            )

    effective_logo_url = saved_logo_url or logo_url

    # Check subscription type: Free Trial vs Paid Subscription
    sub_type_clean = str(subscription_type or "TRIAL").strip().upper()
    is_trial_flag = (sub_type_clean == "TRIAL")

    effective_rate = float(fee_per_student_naira) if (fee_per_student_naira is not None and float(fee_per_student_naira) > 0) else PlatformService.get_default_term_rate_naira()

    school, err = PlatformService.create_school(
        db=db,
        super_admin=current_user,
        name=name,
        code=code,
        contact_email=contact_email,
        contact_phone=contact_phone,
        address=address,
        timezone_str=timezone,
        plan_id=int(plan_id) if plan_id else None,
        fee_per_student_naira=effective_rate,
        student_capacity=int(student_capacity) if student_capacity else None,
        greeting=greeting or "Hello",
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
        from datetime import timedelta
        today_d = today_lagos()
        return templates.TemplateResponse(
            request=request,
            name="platform/school_create.html",
            context={
                "request": request,
                "current_user": current_user,
                "plans": plans,
                "today_str": today_d.isoformat(),
                "default_trial_end_str": (today_d + timedelta(days=90)).isoformat(),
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
                "fee_per_student_naira": school.fee_per_student_naira,
                "fee_per_student_kobo": school.fee_per_student_kobo,
                "student_capacity": school.student_capacity,
                "greeting": school.display_greeting,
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
def get_school_details(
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
            "greeting": s.display_greeting,
            "student_count": details["student_count"],
            "staff_count": details["staff_count"],
            "plan": details["plan"].name if details["plan"] else None,
            "subscription_status": str(details["subscription"].status) if details["subscription"] else None,
            "invoices_count": len(details["invoices"]),
            "payments_count": len(details["payments"]),
        })

    lagos_today = today_lagos()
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
            "available_plans": details["available_plans"],
            "invoices": details["invoices"],
            "payments": details["payments"],
            "bank_settings": PlatformService.get_platform_settings(),
            "today_date": lagos_today.isoformat(),
            "default_statement_start": (lagos_today - timedelta(days=90)).isoformat(),
            "success": success,
            "error": error,
        }
    )


@router.get("/schools/{school_id}/statement")
def get_school_financial_statement(
    school_id: int,
    request: Request,
    db: Session = Depends(get_db),
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    record_type: Optional[str] = "ALL",
    format: Optional[str] = None,
    current_user: User = Depends(require_role(UserRole.SUPER_ADMIN)),
):
    """
    Generate a financial account statement (printable HTML, CSV download, or JSON)
    of a school's term invoices and payment transactions within a date range.
    """
    parsed_start: Optional[date] = None
    parsed_end: Optional[date] = None
    is_json = _is_json_request(request)

    try:
        if start_date and start_date.strip():
            parsed_start = date.fromisoformat(start_date.strip())
        if end_date and end_date.strip():
            parsed_end = date.fromisoformat(end_date.strip())
    except ValueError:
        err = "Invalid statement date format. Expected YYYY-MM-DD."
        if is_json:
            return JSONResponse({"success": False, "message": err}, status_code=400)
        return _safe_redirect_with_flash(request, f"/platform/schools/{school_id}", error=err)

    statement, err = PlatformService.get_school_statement(
        db=db,
        school_id=school_id,
        start_date=parsed_start,
        end_date=parsed_end,
        record_type=record_type or "ALL",
    )
    if err or not statement:
        if is_json:
            status_code = 404 if err == "Institution not found." else 400
            return JSONResponse({"success": False, "message": err or "Could not generate statement."}, status_code=status_code)
        if err == "Institution not found.":
            raise HTTPException(status_code=404, detail=err)
        return _safe_redirect_with_flash(request, f"/platform/schools/{school_id}", error=err)

    school = statement["school"]
    fmt = (format or "").strip().lower()

    if fmt == "csv":
        csv_body = PlatformService.build_school_statement_csv(statement)
        range_slug = f"{statement['start_date'] or 'start'}_to_{statement['end_date'] or 'today'}"
        safe_code = re.sub(r"[^A-Za-z0-9_-]", "_", school.code or str(school.id))
        filename = f"statement_{safe_code}_{range_slug}.csv"
        return Response(
            content=csv_body,
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    if is_json:
        return JSONResponse({
            "success": True,
            "statement_reference": statement["statement_reference"],
            "school": {"id": school.id, "name": school.name, "code": school.code},
            "start_date": statement["start_date"],
            "end_date": statement["end_date"],
            "period_label": statement["period_label"],
            "record_type": statement["record_type"],
            "generated_at": statement["generated_at"],
            "summary": statement["summary"],
            "invoices": [
                {
                    "id": inv.id,
                    "invoice_number": inv.invoice_number,
                    "issue_date": inv.issue_date.isoformat() if inv.issue_date else None,
                    "due_date": inv.due_date.isoformat() if inv.due_date else None,
                    "academic_term": inv.academic_term,
                    "academic_session": inv.academic_session,
                    "student_count": inv.student_count,
                    "subtotal_naira": inv.subtotal_naira,
                    "vat_percent": inv.effective_vat_percent,
                    "vat_amount_naira": inv.vat_amount_naira,
                    "amount_naira": inv.amount_naira,
                    "status": inv.status,
                    "bank_reference": inv.bank_reference,
                }
                for inv in statement["invoices"]
            ],
            "payments": [
                {
                    "id": pay.id,
                    "reference": pay.reference,
                    "billing_cycle": pay.billing_cycle,
                    "student_count": pay.student_count,
                    "amount_naira": pay.amount_naira,
                    "status": pay.status,
                    "gateway": pay.gateway,
                    "paid_at": pay.paid_at.isoformat() if pay.paid_at else None,
                    "created_at": pay.created_at.isoformat() if pay.created_at else None,
                }
                for pay in statement["payments"]
            ],
        })

    return templates.TemplateResponse(
        request=request,
        name="platform/school_statement.html",
        context={
            "request": request,
            "current_user": current_user,
            "school": school,
            "statement": statement,
            "bank_settings": PlatformService.get_platform_settings(),
            "today_date": today_lagos().isoformat(),
        },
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
    fee_per_student_naira: Optional[float] = Form(None),
    student_capacity: Optional[int] = Form(None),
    greeting: Optional[str] = Form(None),
    is_active: Optional[bool] = Form(True),
    logo: Optional[UploadFile] = File(None),
    logo_url: Optional[str] = Form(None),
    current_user: User = Depends(require_role(UserRole.SUPER_ADMIN))
):
    """Update institution details, logo, fee per student, and profile."""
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
            fee_per_student_naira = body.get("fee_per_student_naira", fee_per_student_naira)
            student_capacity = body.get("student_capacity", student_capacity)
            greeting = body.get("greeting", greeting)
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

    parsed_fee = float(fee_per_student_naira) if fee_per_student_naira is not None else None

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
        fee_per_student_naira=parsed_fee,
        student_capacity=int(student_capacity) if student_capacity else None,
        greeting=greeting,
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
            "greeting": school.display_greeting,
            "message": f"School '{school.name}' updated successfully."
        })

    return RedirectResponse(
        url=f"/platform/schools/{school_id}?success=School+profile+updated+successfully.",
        status_code=303
    )


@router.post("/schools/{school_id}/greeting")
async def update_school_greeting(
    school_id: int,
    request: Request,
    db: Session = Depends(get_db),
    greeting: Optional[str] = Form(None),
    next_url: Optional[str] = Form("/platform/dashboard"),
    current_user: User = Depends(require_role(UserRole.SUPER_ADMIN))
):
    """Update a school's dashboard greeting setting from Platform Admin."""
    client_ip = request.client.host if request.client else "127.0.0.1"
    is_json = request.headers.get("accept", "").startswith("application/json") or request.headers.get("content-type", "").startswith("application/json")
    if is_json and greeting is None:
        try:
            body = await request.json()
            greeting = body.get("greeting")
        except Exception:
            raise HTTPException(status_code=400, detail="Invalid JSON body")

    school, err = PlatformService.update_school_greeting(
        db=db,
        super_admin=current_user,
        school_id=school_id,
        greeting=greeting or "",
        ip_address=client_ip,
    )
    redirect_target = next_url if (next_url and next_url.startswith("/platform")) else "/platform/dashboard"
    if err:
        if is_json:
            raise HTTPException(status_code=400, detail=err)
        sep = "&" if "?" in redirect_target else "?"
        return RedirectResponse(url=f"{redirect_target}{sep}error={quote_plus(err)}", status_code=303)

    if is_json:
        return JSONResponse({
            "status": "success",
            "id": school.id,
            "name": school.name,
            "greeting": school.display_greeting,
            "message": f"Dashboard greeting for '{school.name}' updated to '{school.display_greeting}'."
        })

    sep = "&" if "?" in redirect_target else "?"
    return RedirectResponse(
        url=f"{redirect_target}{sep}success={quote_plus(f'Greeting for {school.name} set to \"{school.display_greeting}\".')}",
        status_code=303
    )


@router.post("/schools/{school_id}/delete")
def delete_school(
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
    fee_per_student_naira: Optional[float] = Form(None),
    student_capacity: Optional[int] = Form(None),
    status: Optional[str] = Form(None),
    billing_cycle: Optional[str] = Form(None),
    current_term: Optional[str] = Form(None),
    academic_session: Optional[str] = Form(None),
    starts_at: Optional[str] = Form(None),
    expires_at: Optional[str] = Form(None),
    current_user: User = Depends(require_role(UserRole.SUPER_ADMIN))
):
    """Change an institution's subscription settings, fee per student, status (Trial/Active), billing cycle, or term start and end dates."""
    client_ip = request.client.host if request.client else "127.0.0.1"

    is_json = request.headers.get("accept", "").startswith("application/json") or request.headers.get("content-type", "").startswith("application/json")
    if is_json and request.headers.get("content-type", "").startswith("application/json"):
        try:
            body = await request.json()
            plan_id = body.get("plan_id", plan_id)
            fee_per_student_naira = body.get("fee_per_student_naira", fee_per_student_naira)
            student_capacity = body.get("student_capacity", student_capacity)
            status = body.get("status", status)
            billing_cycle = body.get("billing_cycle", billing_cycle)
            current_term = body.get("current_term", current_term)
            academic_session = body.get("academic_session", academic_session)
            starts_at = body.get("starts_at", starts_at)
            expires_at = body.get("expires_at", expires_at)
        except Exception:
            raise HTTPException(status_code=400, detail="Invalid JSON body")

    parsed_fee = float(fee_per_student_naira) if fee_per_student_naira is not None else None
    parsed_plan_id = int(plan_id) if (plan_id is not None and str(plan_id).isdigit()) else None

    ok, msg = PlatformService.update_school_plan(
        db=db,
        school_id=school_id,
        super_admin=current_user,
        new_plan_id=parsed_plan_id,
        status_str=status,
        billing_cycle=billing_cycle,
        current_term=current_term,
        academic_session=academic_session,
        starts_at_str=starts_at,
        expires_at_str=expires_at,
        fee_per_student_naira=parsed_fee,
        student_capacity=int(student_capacity) if student_capacity else None,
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
def list_subscription_plans(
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

    _PLATFORM_SETTINGS.update(PlatformService.get_platform_settings())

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
def get_subscription_plan(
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

    _PLATFORM_SETTINGS.update(PlatformService.get_platform_settings())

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
def delete_subscription_plan(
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
# 4. PLATFORM GLOBAL SETTINGS
# =========================================================================

@router.get("/settings")
def get_platform_settings(
    request: Request,
    success: Optional[str] = None,
    error: Optional[str] = None,
    current_user: User = Depends(require_role(UserRole.SUPER_ADMIN))
):
    """View global platform configurations."""
    settings = PlatformService.get_platform_settings()
    accept = request.headers.get("accept", "")
    if accept.startswith("application/json") or request.query_params.get("format") == "json":
        return JSONResponse(settings)

    return templates.TemplateResponse(
        request=request,
        name="platform/settings.html",
        context={
            "request": request,
            "current_user": current_user,
            "settings": settings,
            "success": success,
            "error": error,
        }
    )


@router.post("/settings")
async def update_platform_settings(
    request: Request,
    db: Session = Depends(get_db),
    support_email: Optional[str] = Form(None),
    trial_days: Optional[Any] = Form(None),
    qr_expiry_minutes: Optional[Any] = Form(None),
    default_term_rate_naira: Optional[Any] = Form(None),
    bank_name: Optional[str] = Form(None),
    account_number: Optional[str] = Form(None),
    account_name: Optional[str] = Form(None),
    system_announcement: Optional[str] = Form(None),
    invoice_company_name: Optional[str] = Form(None),
    invoice_company_tagline: Optional[str] = Form(None),
    invoice_company_address: Optional[str] = Form(None),
    invoice_support_phone: Optional[str] = Form(None),
    invoice_support_email: Optional[str] = Form(None),
    invoice_tax_rc_number: Optional[str] = Form(None),
    invoice_header_title: Optional[str] = Form(None),
    invoice_payment_instructions: Optional[str] = Form(None),
    invoice_terms_and_conditions: Optional[str] = Form(None),
    invoice_footer_note: Optional[str] = Form(None),
    invoice_authorized_signatory: Optional[str] = Form(None),
    invoice_due_days: Optional[Any] = Form(None),
    invoice_vat_percent: Optional[Any] = Form(None),
    smtp_host: Optional[str] = Form(None),
    smtp_port: Optional[Any] = Form(None),
    smtp_user: Optional[str] = Form(None),
    smtp_password: Optional[str] = Form(None),
    smtp_use_tls: Optional[Any] = Form(None),
    smtp_use_ssl: Optional[Any] = Form(None),
    email_sender_name: Optional[str] = Form(None),
    email_sender_address: Optional[str] = Form(None),
    current_user: User = Depends(require_role(UserRole.SUPER_ADMIN))
):
    """Update global platform configuration parameters."""
    client_ip = request.client.host if request.client else "127.0.0.1"

    # Support JSON payload or Form data fallback
    is_json = request.headers.get("accept", "").startswith("application/json") or request.headers.get("content-type", "").startswith("application/json")
    body = None
    form_data = None
    bank_accounts_payload = None
    default_bank_account_id_payload = None
    if is_json:
        try:
            body = await request.json()
            if isinstance(body, dict):
                support_email = body.get("support_email", support_email)
                trial_days = body.get("trial_days", trial_days)
                qr_expiry_minutes = body.get("qr_expiry_minutes", qr_expiry_minutes)
                default_term_rate_naira = body.get("default_term_rate_naira", default_term_rate_naira)
                bank_name = body.get("bank_name", bank_name)
                account_number = body.get("account_number", account_number)
                account_name = body.get("account_name", account_name)
                if "bank_accounts" in body and isinstance(body["bank_accounts"], list):
                    bank_accounts_payload = body["bank_accounts"]
                default_bank_account_id_payload = body.get("default_bank_account_id")
                system_announcement = body.get("system_announcement", system_announcement)
        except Exception:
            pass

    # Direct form data fallback if fields were not bound directly
    try:
        form_data = await request.form()
        if support_email is None and "support_email" in form_data:
            support_email = form_data.get("support_email")
        if trial_days is None and "trial_days" in form_data:
            trial_days = form_data.get("trial_days")
        if qr_expiry_minutes is None and "qr_expiry_minutes" in form_data:
            qr_expiry_minutes = form_data.get("qr_expiry_minutes")
        if default_term_rate_naira is None and "default_term_rate_naira" in form_data:
            default_term_rate_naira = form_data.get("default_term_rate_naira")
        if bank_name is None and "bank_name" in form_data:
            bank_name = form_data.get("bank_name")
        if account_number is None and "account_number" in form_data:
            account_number = form_data.get("account_number")
        if account_name is None and "account_name" in form_data:
            account_name = form_data.get("account_name")
        if system_announcement is None and "system_announcement" in form_data:
            system_announcement = form_data.get("system_announcement")
    except Exception:
        pass

    updates = {}
    if support_email is not None and str(support_email).strip():
        updates["support_email"] = str(support_email).strip()
    if trial_days is not None:
        try:
            clean_trial = re.sub(r"[^\d]", "", str(trial_days).strip())
            if clean_trial:
                updates["trial_days"] = int(clean_trial)
        except (ValueError, TypeError):
            pass
    if qr_expiry_minutes is not None:
        try:
            clean_qr = re.sub(r"[^\d]", "", str(qr_expiry_minutes).strip())
            if clean_qr:
                updates["qr_expiry_minutes"] = max(1, int(clean_qr))
        except (ValueError, TypeError):
            pass
    if default_term_rate_naira is not None:
        try:
            clean_rate = re.sub(r"[^\d.]", "", str(default_term_rate_naira).strip())
            if clean_rate:
                rate_val = float(clean_rate)
                if rate_val > 0:
                    updates["default_term_rate_naira"] = round(rate_val, 2)
        except (ValueError, TypeError):
            pass
    if bank_accounts_payload:
        updates["bank_accounts"] = bank_accounts_payload
    if default_bank_account_id_payload:
        updates["default_bank_account_id"] = str(default_bank_account_id_payload).strip()

    # Parse dynamic multiple bank accounts submitted from HTML settings form
    if not bank_accounts_payload and form_data is not None and "bank_account_bank_name" in form_data:
        raw_ids = form_data.getlist("bank_account_id")
        raw_labels = form_data.getlist("bank_account_label")
        raw_banks = form_data.getlist("bank_account_bank_name")
        raw_nums = form_data.getlist("bank_account_number")
        raw_names = form_data.getlist("bank_account_name")
        default_idx_raw = str(form_data.get("default_bank_index") or "0").strip()
        try:
            default_idx = int(default_idx_raw)
        except (ValueError, TypeError):
            default_idx = 0

        parsed_accounts = []
        chosen_default_id = ""
        for idx, b_name in enumerate(raw_banks):
            clean_bank = str(b_name or "").strip()
            clean_num = str(raw_nums[idx] if idx < len(raw_nums) else "").strip()
            clean_name = str(raw_names[idx] if idx < len(raw_names) else "").strip()
            clean_label = str(raw_labels[idx] if idx < len(raw_labels) else "").strip()
            clean_id = str(raw_ids[idx] if idx < len(raw_ids) else "").strip() or f"acct_{idx + 1}"
            if not clean_bank or not clean_num:
                continue
            is_def = (idx == default_idx)
            if is_def:
                chosen_default_id = clean_id
            parsed_accounts.append({
                "id": clean_id,
                "label": clean_label,
                "bank_name": clean_bank,
                "account_number": clean_num,
                "account_name": clean_name or "5-Star Technologies Limited",
                "is_default": is_def,
            })

        if parsed_accounts:
            if not chosen_default_id:
                parsed_accounts[0]["is_default"] = True
                chosen_default_id = parsed_accounts[0]["id"]
            updates["bank_accounts"] = parsed_accounts
            updates["default_bank_account_id"] = chosen_default_id

    if "bank_accounts" not in updates:
        if bank_name is not None and str(bank_name).strip():
            updates["bank_name"] = str(bank_name).strip()
        if account_number is not None and str(account_number).strip():
            updates["account_number"] = str(account_number).strip()
        if account_name is not None and str(account_name).strip():
            updates["account_name"] = str(account_name).strip()
    if system_announcement is not None:
        updates["system_announcement"] = str(system_announcement).strip()

    # Invoice Template Fields
    bound_invoice_fields = {
        "invoice_company_name": invoice_company_name,
        "invoice_company_tagline": invoice_company_tagline,
        "invoice_company_address": invoice_company_address,
        "invoice_support_phone": invoice_support_phone,
        "invoice_support_email": invoice_support_email,
        "invoice_tax_rc_number": invoice_tax_rc_number,
        "invoice_header_title": invoice_header_title,
        "invoice_payment_instructions": invoice_payment_instructions,
        "invoice_terms_and_conditions": invoice_terms_and_conditions,
        "invoice_footer_note": invoice_footer_note,
        "invoice_authorized_signatory": invoice_authorized_signatory,
        "invoice_due_days": invoice_due_days,
        "invoice_vat_percent": invoice_vat_percent,
    }
    for key, bound_val in bound_invoice_fields.items():
        val = bound_val
        if is_json and isinstance(body, dict) and key in body:
            val = body[key]
        elif val is None and form_data is not None and key in form_data:
            val = form_data.get(key)
        if val is not None:
            if key == "invoice_due_days":
                try:
                    clean_d = re.sub(r"[^\d]", "", str(val).strip())
                    if clean_d:
                        updates[key] = int(clean_d)
                except Exception:
                    pass
            elif key == "invoice_vat_percent":
                try:
                    clean_v = re.sub(r"[^\d.]", "", str(val).strip())
                    if clean_v != "":
                        updates[key] = max(0.0, min(100.0, round(float(clean_v), 2)))
                except Exception:
                    pass
            else:
                updates[key] = str(val).strip()

    # Outgoing Email / SMTP Server Settings Fields
    bound_email_fields = {
        "smtp_host": smtp_host,
        "smtp_port": smtp_port,
        "smtp_user": smtp_user,
        "smtp_password": smtp_password,
        "smtp_use_tls": smtp_use_tls,
        "smtp_use_ssl": smtp_use_ssl,
        "email_sender_name": email_sender_name,
        "email_sender_address": email_sender_address,
    }
    for key, bound_val in bound_email_fields.items():
        val = bound_val
        if is_json and isinstance(body, dict) and key in body:
            val = body[key]
        elif val is None and form_data is not None and key in form_data:
            val = form_data.get(key)
        if val is not None:
            if key == "smtp_port":
                try:
                    clean_p = re.sub(r"[^\d]", "", str(val).strip())
                    if clean_p:
                        updates[key] = int(clean_p)
                except Exception:
                    pass
            elif key in ("smtp_use_tls", "smtp_use_ssl"):
                if isinstance(val, bool):
                    updates[key] = val
                else:
                    updates[key] = str(val).strip().lower() in ("true", "1", "yes", "on")
            elif key == "smtp_password":
                cleaned_pass = str(val).strip()
                if cleaned_pass:
                    updates[key] = cleaned_pass
            else:
                updates[key] = str(val).strip()
        elif not is_json and form_data is not None:
            # Checkbox missing in HTML form means it was unticked
            if key in ("smtp_use_tls", "smtp_use_ssl"):
                if "smtp_host" in form_data or "email_sender_address" in form_data:
                    updates[key] = False

    updated_settings = PlatformService.update_platform_settings(updates, sync_db=True, db=db)
    _PLATFORM_SETTINGS.update(updated_settings)

    # Record platform audit log
    try:
        audit = AuditLog(
            school_id=None,
            actor_user_id=current_user.id,
            event_type="PLATFORM_SETTINGS_UPDATED",
            target_type="PLATFORM_SETTINGS",
            target_id=None,
            details_json=json.dumps({
                "updated_keys": list(updates.keys()),
                "default_term_rate_naira": updated_settings.get("default_term_rate_naira"),
                "support_email": updated_settings.get("support_email"),
                "trial_days": updated_settings.get("trial_days"),
                "smtp_host": updated_settings.get("smtp_host"),
                "email_sender_address": updated_settings.get("email_sender_address"),
            }),
            ip_address=client_ip,
        )
        db.add(audit)
        db.commit()
    except Exception:
        db.rollback()

    if is_json:
        return JSONResponse({
            "success": True,
            "message": "Platform settings saved successfully.",
            "settings": updated_settings,
        })

    return RedirectResponse(
        url="/platform/settings?success=Platform+settings+saved+successfully.",
        status_code=303
    )


@router.post("/settings/test-email")
async def send_platform_test_email(
    request: Request,
    recipient_email: Optional[str] = Form(None),
    current_user: User = Depends(require_role(UserRole.SUPER_ADMIN))
):
    """Dispatch a test email using currently configured platform SMTP settings."""
    is_json = _is_json_request(request) or request.headers.get("content-type", "").startswith("application/json")
    if is_json:
        try:
            body = await request.json()
            if isinstance(body, dict):
                recipient_email = body.get("recipient_email", recipient_email)
        except Exception:
            pass
    else:
        try:
            form_data = await request.form()
            if "recipient_email" in form_data:
                recipient_email = form_data.get("recipient_email")
        except Exception:
            pass

    target_email = (recipient_email or "").strip() or current_user.email or "admin@safepik.ng"

    from app.services.email_service import EmailService
    success, err_msg = await run_in_threadpool(
        EmailService.send_test_email,
        target_email=target_email,
        tested_by_user=f"{current_user.first_name} {current_user.last_name} ({current_user.email})",
    )

    if not success:
        if is_json:
            return JSONResponse(status_code=400, content={"success": False, "error": err_msg})
        return RedirectResponse(
            url=f"/platform/settings?error=Failed+to+send+test+email:+{quote_plus(err_msg or 'Unknown error')}",
            status_code=303
        )

    msg = f"Test email successfully dispatched to {target_email}!"
    if is_json:
        return JSONResponse(status_code=200, content={"success": True, "message": msg})
    return RedirectResponse(
        url=f"/platform/settings?success={quote_plus(msg)}",
        status_code=303
    )


# =========================================================================
# 5. SUBSCRIPTION PAYMENTS & VERIFICATION
# =========================================================================

@router.get("/payments")
def platform_payments_list(
    request: Request,
    db: Session = Depends(get_db),
    status: Optional[str] = None,
    school_id: Optional[str] = None,
    q: Optional[str] = None,
    success: Optional[str] = None,
    error: Optional[str] = None,
    current_user: User = Depends(require_role(UserRole.SUPER_ADMIN))
):
    """Platform Super Administrator subscription payments ledger and verification."""
    parsed_school_id = _parse_optional_int(school_id)
    query = (
        db.query(SubscriptionPayment)
        .options(
            joinedload(SubscriptionPayment.school),
            joinedload(SubscriptionPayment.plan),
        )
        .join(School)
        .order_by(SubscriptionPayment.created_at.desc())
    )

    if status and status.upper() in ["SUCCESS", "PENDING", "FAILED"]:
        query = query.filter(SubscriptionPayment.status == status.upper())

    if parsed_school_id:
        query = query.filter(SubscriptionPayment.school_id == parsed_school_id)

    if q:
        search = f"%{q.strip()}%"
        query = query.filter(
            (SubscriptionPayment.reference.ilike(search)) |
            (School.name.ilike(search)) |
            (School.code.ilike(search))
        )

    payments = query.all()
    schools = db.query(School).order_by(School.name.asc()).all()

    # Aggregate payment metrics in 1 SQL query
    pay_agg = db.query(
        func.coalesce(func.sum(case((SubscriptionPayment.status == "SUCCESS", SubscriptionPayment.amount_naira), else_=0.0)), 0.0),
        func.coalesce(func.sum(case((SubscriptionPayment.status == "SUCCESS", SubscriptionPayment.amount_usd), else_=0.0)), 0.0),
        func.coalesce(func.sum(case((SubscriptionPayment.status == "SUCCESS", 1), else_=0)), 0),
        func.coalesce(func.sum(case((SubscriptionPayment.status == "PENDING", 1), else_=0)), 0),
        func.coalesce(func.sum(case((SubscriptionPayment.status == "PENDING", SubscriptionPayment.amount_naira), else_=0.0)), 0.0),
        func.count(SubscriptionPayment.id),
    ).first()
    total_revenue_naira = float(pay_agg[0] or 0.0) if pay_agg else 0.0
    total_revenue_usd = float(pay_agg[1] or 0.0) if pay_agg else 0.0
    total_verified_count = int(pay_agg[2] or 0) if pay_agg else 0
    total_pending_count = int(pay_agg[3] or 0) if pay_agg else 0
    total_pending_naira = float(pay_agg[4] or 0.0) if pay_agg else 0.0
    total_records = int(pay_agg[5] or 0) if pay_agg else 0

    if _is_json_request(request):
        fallback_school_ids = list({p.school_id for p in payments if p.student_count is None and p.school_id})
        fallback_counts = {}
        if fallback_school_ids:
            from app.models.student import Student
            fallback_counts = dict(
                db.query(Student.school_id, func.count(Student.id))
                .filter(Student.school_id.in_(fallback_school_ids), Student.is_active == True)
                .group_by(Student.school_id)
                .all()
            )
        return JSONResponse({
            "total_records": len(payments),
            "summary": {
                "total_revenue_naira": total_revenue_naira,
                "total_revenue_usd": total_revenue_usd,
                "total_verified_count": total_verified_count,
                "total_pending_count": total_pending_count,
                "total_pending_naira": total_pending_naira,
                "total_records": total_records,
            },
            "payments": [
                {
                    "id": p.id,
                    "reference": p.reference,
                    "school_id": p.school_id,
                    "school_name": p.school.name if p.school else None,
                    "school_code": p.school.code if p.school else None,
                    "plan_name": p.plan.name if p.plan else "Per-Student Term License",
                    "student_count": p.student_count if p.student_count is not None else fallback_counts.get(p.school_id, 0),
                    "fee_per_student_naira": p.fee_per_student_naira,
                    "billing_cycle": p.billing_cycle,
                    "amount_naira": p.amount_naira,
                    "amount_usd": p.amount_usd,
                    "status": p.status,
                    "gateway": p.gateway,
                    "paystack_channel": p.paystack_channel,
                    "paid_at": p.paid_at.isoformat() if p.paid_at else None,
                    "created_at": p.created_at.isoformat() if p.created_at else None,
                }
                for p in payments
            ]
        })

    return templates.TemplateResponse(
        request=request,
        name="platform/payments.html",
        context={
            "request": request,
            "current_user": current_user,
            "payments": payments,
            "schools": schools,
            "selected_status": status.upper() if status else "ALL",
            "selected_school_id": parsed_school_id,
            "search_query": q or "",
            "total_revenue_naira": total_revenue_naira,
            "total_revenue_usd": total_revenue_usd,
            "total_verified_count": total_verified_count,
            "total_pending_count": total_pending_count,
            "total_pending_naira": total_pending_naira,
            "total_records": total_records,
            "success": success,
            "error": error,
        }
    )


@router.post("/payments/{payment_id}/verify")
def platform_verify_payment(
    payment_id: int,
    request: Request,
    db: Session = Depends(get_db),
    next_url: Optional[str] = Form(None),
    current_user: User = Depends(require_role(UserRole.SUPER_ADMIN))
):
    """Manually verify a pending Paystack subscription payment and activate school subscription."""
    payment = db.query(SubscriptionPayment).filter_by(id=payment_id).first()
    if not payment:
        if _is_json_request(request):
            return JSONResponse({"success": False, "message": "Payment record not found."}, status_code=404)
        return _safe_redirect_with_flash(request, "/platform/payments", next_url=next_url, error="Payment record not found.")

    if payment.status == "SUCCESS":
        msg = f"Payment {payment.reference} is already verified and marked as successful."
        if _is_json_request(request):
            return JSONResponse({"success": True, "message": msg, "payment_id": payment.id, "status": "SUCCESS"})
        return _safe_redirect_with_flash(request, "/platform/payments", next_url=next_url, success=msg)

    from app.services.subscription_service import SubscriptionService
    ok, msg, sub = SubscriptionService.process_successful_payment(
        db,
        school_id=payment.school_id,
        payment_reference=payment.reference,
        channel=payment.paystack_channel or "manual_admin_verify"
    )

    if ok:
        db.commit()
        success_msg = f"Payment {payment.reference} has been successfully verified! School '{payment.school.name}' subscription is now active."
        if _is_json_request(request):
            return JSONResponse({"success": True, "message": success_msg, "payment_id": payment.id, "status": "SUCCESS"})
        return _safe_redirect_with_flash(request, "/platform/payments", next_url=next_url, success=success_msg)
    else:
        db.rollback()
        error_msg = f"Failed to verify payment: {msg}"
        if _is_json_request(request):
            return JSONResponse({"success": False, "message": error_msg}, status_code=400)
        return _safe_redirect_with_flash(request, "/platform/payments", next_url=next_url, error=error_msg)


# =========================================================================
# 6. ACADEMIC TERM INVOICES & MANUAL BANK TRANSFERS
# =========================================================================

@router.get("/invoices")
def platform_invoices_list(
    request: Request,
    db: Session = Depends(get_db),
    status: Optional[str] = None,
    school_id: Optional[str] = None,
    q: Optional[str] = None,
    success: Optional[str] = None,
    error: Optional[str] = None,
    current_user: User = Depends(require_role(UserRole.SUPER_ADMIN))
):
    """Platform Super Administrator term invoices ledger, batch billing, and bank transfer reconciliation."""
    parsed_school_id = _parse_optional_int(school_id)
    query = (
        db.query(Invoice)
        .options(joinedload(Invoice.school))
        .join(School)
        .order_by(Invoice.created_at.desc())
    )

    if status and status.upper() in ["PENDING", "PAID", "CANCELLED", "OVERDUE"]:
        query = query.filter(Invoice.status == status.upper())

    if parsed_school_id:
        query = query.filter(Invoice.school_id == parsed_school_id)

    if q:
        term = f"%{q.strip()}%"
        query = query.filter(
            (Invoice.invoice_number.ilike(term)) |
            (School.name.ilike(term)) |
            (School.code.ilike(term)) |
            (Invoice.bank_reference.ilike(term))
        )

    invoices = query.all()
    schools = db.query(School).order_by(School.name.asc()).all()

    inv_agg = db.query(
        func.coalesce(func.sum(Invoice.amount_naira), 0.0),
        func.coalesce(func.sum(case((Invoice.status == "PAID", Invoice.amount_naira), else_=0.0)), 0.0),
        func.coalesce(func.sum(case((Invoice.status == "PENDING", Invoice.amount_naira), else_=0.0)), 0.0),
        func.count(Invoice.id),
        func.coalesce(func.sum(case((Invoice.status == "PAID", 1), else_=0)), 0),
        func.coalesce(func.sum(case((Invoice.status == "PENDING", 1), else_=0)), 0),
    ).first()
    total_invoiced_naira = float(inv_agg[0] or 0.0) if inv_agg else 0.0
    total_paid_naira = float(inv_agg[1] or 0.0) if inv_agg else 0.0
    total_pending_naira = float(inv_agg[2] or 0.0) if inv_agg else 0.0
    total_invoices_count = int(inv_agg[3] or 0) if inv_agg else 0
    paid_invoices_count = int(inv_agg[4] or 0) if inv_agg else 0
    pending_invoices_count = int(inv_agg[5] or 0) if inv_agg else 0

    bank_settings = PlatformService.get_platform_settings()

    if _is_json_request(request):
        return JSONResponse({
            "invoices": [
                {
                    "id": inv.id,
                    "invoice_number": inv.invoice_number,
                    "school_id": inv.school_id,
                    "school_name": inv.school.name if inv.school else None,
                    "school_code": inv.school.code if inv.school else None,
                    "academic_session": inv.academic_session,
                    "academic_term": inv.academic_term,
                    "student_count": inv.student_count,
                    "fee_per_student_naira": inv.fee_per_student_naira,
                    "subtotal_naira": inv.subtotal_naira,
                    "vat_percent": inv.effective_vat_percent,
                    "vat_amount_naira": inv.vat_amount_naira,
                    "amount_naira": inv.amount_naira,
                    "status": inv.status,
                    "issue_date": inv.issue_date.isoformat() if inv.issue_date else None,
                    "due_date": inv.due_date.isoformat() if inv.due_date else None,
                    "paid_at": inv.paid_at.isoformat() if inv.paid_at else None,
                    "bank_reference": inv.bank_reference,
                    "reminder_7d_sent_at": inv.reminder_7d_sent_at.isoformat() if inv.reminder_7d_sent_at else None,
                    "reminder_3d_sent_at": inv.reminder_3d_sent_at.isoformat() if inv.reminder_3d_sent_at else None,
                    "days_until_due": inv.days_until_due(),
                }
                for inv in invoices
            ],
            "metrics": {
                "total_invoiced_naira": total_invoiced_naira,
                "total_paid_naira": total_paid_naira,
                "total_pending_naira": total_pending_naira,
                "total_invoices_count": total_invoices_count,
                "paid_invoices_count": paid_invoices_count,
                "pending_invoices_count": pending_invoices_count,
            }
        })

    return templates.TemplateResponse(
        request=request,
        name="platform/invoices.html",
        context={
            "request": request,
            "current_user": current_user,
            "invoices": invoices,
            "schools": schools,
            "selected_status": status.upper() if status else "ALL",
            "selected_school_id": parsed_school_id,
            "search_query": q or "",
            "total_invoiced_naira": total_invoiced_naira,
            "total_paid_naira": total_paid_naira,
            "total_pending_naira": total_pending_naira,
            "total_invoices_count": total_invoices_count,
            "paid_invoices_count": paid_invoices_count,
            "pending_invoices_count": pending_invoices_count,
            "bank_settings": bank_settings,
            "success": success,
            "error": error,
        }
    )


@router.get("/invoices/{invoice_id}")
def platform_invoice_detail(
    invoice_id: int,
    request: Request,
    db: Session = Depends(get_db),
    success: Optional[str] = None,
    error: Optional[str] = None,
    current_user: User = Depends(require_role(UserRole.SUPER_ADMIN))
):
    """View official academic term invoice and printable document."""
    invoice = db.query(Invoice).filter(Invoice.id == invoice_id).first()
    if not invoice:
        if _is_json_request(request):
            return JSONResponse({"success": False, "message": "Invoice not found."}, status_code=404)
        return RedirectResponse(url="/platform/invoices?error=" + quote_plus("Invoice not found."), status_code=303)

    bank_settings = PlatformService.get_platform_settings()

    if _is_json_request(request):
        return JSONResponse({
            "id": invoice.id,
            "invoice_number": invoice.invoice_number,
            "school_id": invoice.school_id,
            "school_name": invoice.school.name if invoice.school else None,
            "school_code": invoice.school.code if invoice.school else None,
            "academic_session": invoice.academic_session,
            "academic_term": invoice.academic_term,
            "student_count": invoice.student_count,
            "fee_per_student_naira": invoice.fee_per_student_naira,
            "subtotal_naira": invoice.subtotal_naira,
            "vat_percent": invoice.effective_vat_percent,
            "vat_amount_naira": invoice.vat_amount_naira,
            "amount_naira": invoice.amount_naira,
            "status": invoice.status,
            "issue_date": invoice.issue_date.isoformat() if invoice.issue_date else None,
            "due_date": invoice.due_date.isoformat() if invoice.due_date else None,
            "paid_at": invoice.paid_at.isoformat() if invoice.paid_at else None,
            "bank_name": invoice.bank_name or bank_settings.get("bank_name"),
            "account_number": invoice.account_number or bank_settings.get("account_number"),
            "account_name": invoice.account_name or bank_settings.get("account_name"),
            "bank_reference": invoice.bank_reference,
            "receipt_url": invoice.receipt_url,
            "reminder_7d_sent_at": invoice.reminder_7d_sent_at.isoformat() if invoice.reminder_7d_sent_at else None,
            "reminder_3d_sent_at": invoice.reminder_3d_sent_at.isoformat() if invoice.reminder_3d_sent_at else None,
            "days_until_due": invoice.days_until_due(),
            "notes": invoice.notes,
            "invoice_settings": bank_settings,
        })

    return templates.TemplateResponse(
        request=request,
        name="platform/invoice_detail.html",
        context={
            "request": request,
            "current_user": current_user,
            "invoice": invoice,
            "bank_settings": bank_settings,
            "invoice_settings": bank_settings,
            "success": success,
            "error": error,
        }
    )


@router.post("/invoices/generate")
async def platform_generate_invoice(
    request: Request,
    db: Session = Depends(get_db),
    school_id: Optional[int] = Form(None),
    academic_term: Optional[str] = Form("First Term"),
    academic_session: Optional[str] = Form("2026/2027"),
    due_days: Optional[int] = Form(None),
    apply_vat: Optional[Any] = Form(True),
    bank_account_id: Optional[str] = Form(None),
    notes: Optional[str] = Form(None),
    next_url: Optional[str] = Form(None),
    current_user: User = Depends(require_role(UserRole.SUPER_ADMIN))
):
    """Generate and issue a single term invoice for an institution."""
    default_due = int(PlatformService.get_platform_settings().get("invoice_due_days", 14) or 14)
    is_json = _is_json_request(request) or request.headers.get("content-type", "").startswith("application/json")
    if is_json and not school_id:
        try:
            body = await request.json()
            school_id = body.get("school_id")
            academic_term = body.get("academic_term", academic_term)
            academic_session = body.get("academic_session", academic_session)
            due_days = body.get("due_days", due_days or default_due)
            apply_vat = body.get("apply_vat", apply_vat)
            bank_account_id = body.get("bank_account_id", bank_account_id)
            notes = body.get("notes")
        except Exception:
            pass

    if isinstance(apply_vat, bool):
        use_vat = apply_vat
    elif apply_vat is None:
        use_vat = True
    else:
        use_vat = str(apply_vat).strip().lower() not in ("false", "0", "no", "off", "without", "exempt")

    if not school_id:
        err = "Please select a school institution to generate an invoice for."
        if is_json:
            return JSONResponse({"success": False, "message": err}, status_code=400)
        return _safe_redirect_with_flash(request, "/platform/invoices", next_url=next_url, error=err)

    invoice, err = InvoiceService.generate_invoice(
        db=db,
        school_id=int(school_id),
        session_str=academic_session,
        term_str=academic_term,
        due_days=int(due_days if due_days is not None else default_due),
        notes=notes,
        apply_vat=use_vat,
        bank_account_id=bank_account_id,
    )

    if err:
        if is_json:
            return JSONResponse({"success": False, "message": err}, status_code=400)
        return _safe_redirect_with_flash(request, "/platform/invoices", next_url=next_url, error=err)

    msg = f"Term invoice {invoice.invoice_number} (₦{invoice.amount_naira:,.2f}) generated successfully for {invoice.school.name}."
    if is_json:
        return JSONResponse({
            "success": True,
            "message": msg,
            "invoice": {
                "id": invoice.id,
                "invoice_number": invoice.invoice_number,
                "subtotal_naira": invoice.subtotal_naira,
                "vat_percent": invoice.effective_vat_percent,
                "vat_amount_naira": invoice.vat_amount_naira,
                "amount_naira": invoice.amount_naira,
                "bank_name": invoice.bank_name,
                "account_number": invoice.account_number,
                "account_name": invoice.account_name,
                "student_count": invoice.student_count,
                "due_date": invoice.due_date.isoformat(),
            }
        }, status_code=201)

    return _safe_redirect_with_flash(request, f"/platform/invoices/{invoice.id}", next_url=next_url, success=msg)


@router.post("/invoices/generate-batch")
async def platform_generate_batch_invoices(
    request: Request,
    db: Session = Depends(get_db),
    academic_term: Optional[str] = Form("Second Term"),
    academic_session: Optional[str] = Form("2026/2027"),
    due_days: Optional[int] = Form(None),
    current_user: User = Depends(require_role(UserRole.SUPER_ADMIN))
):
    """End-of-term action: Generate term invoices for all active schools."""
    default_due = int(PlatformService.get_platform_settings().get("invoice_due_days", 14) or 14)
    is_json = _is_json_request(request) or request.headers.get("content-type", "").startswith("application/json")
    if is_json:
        try:
            body = await request.json()
            academic_term = body.get("academic_term", academic_term)
            academic_session = body.get("academic_session", academic_session)
            due_days = body.get("due_days", due_days or default_due)
        except Exception:
            pass

    invoices = InvoiceService.generate_batch_invoices(
        db=db,
        session_str=academic_session,
        term_str=academic_term,
        due_days=int(due_days if due_days is not None else default_due),
    )

    msg = f"Generated {len(invoices)} term invoice{'s' if len(invoices) != 1 else ''} for {academic_term} ({academic_session})."
    if is_json:
        return JSONResponse({
            "success": True,
            "message": msg,
            "generated_count": len(invoices),
            "invoice_ids": [inv.id for inv in invoices],
        })

    return RedirectResponse(url="/platform/invoices?success=" + quote_plus(msg), status_code=303)


@router.post("/invoices/{invoice_id}/activate-payment")
async def platform_activate_invoice_payment(
    invoice_id: int,
    request: Request,
    db: Session = Depends(get_db),
    payment_reference: Optional[str] = Form(None),
    bank_reference: Optional[str] = Form(None),
    next_url: Optional[str] = Form(None),
    current_user: User = Depends(require_role(UserRole.SUPER_ADMIN))
):
    """
    Confirm bank transfer payment for an invoice and activate the school institution.
    Extends active term period and marks subscription ACTIVE.
    """
    ref = payment_reference or bank_reference
    is_json = _is_json_request(request) or request.headers.get("content-type", "").startswith("application/json")
    if is_json and not ref:
        try:
            body = await request.json()
            ref = body.get("payment_reference") or body.get("bank_reference")
        except Exception:
            pass

    client_ip = request.client.host if request.client else "127.0.0.1"

    invoice, err = InvoiceService.confirm_payment_and_activate_school(
        db=db,
        invoice_id=invoice_id,
        actor_user_id=current_user.id,
        payment_reference=ref,
        ip_address=client_ip,
    )

    if err:
        if is_json:
            return JSONResponse({"success": False, "message": err}, status_code=400)
        return _safe_redirect_with_flash(request, "/platform/invoices", next_url=next_url, error=err)

    msg = f"Payment of ₦{invoice.amount_naira:,.2f} confirmed! Institution '{invoice.school.name}' is now ACTIVE for {invoice.academic_term}."
    if is_json:
        return JSONResponse({
            "success": True,
            "message": msg,
            "invoice_id": invoice.id,
            "school_id": invoice.school.id,
            "school_status": "ACTIVE" if invoice.school.is_active else "INACTIVE",
            "subscription_status": (
                invoice.school.subscription.status.value
                if invoice.school.subscription and hasattr(invoice.school.subscription.status, "value")
                else str(invoice.school.subscription.status) if invoice.school.subscription else "ACTIVE"
            ),
            "term_end_date": invoice.school.term_end_date.isoformat() if invoice.school.term_end_date else None,
        })

    return _safe_redirect_with_flash(request, f"/platform/invoices/{invoice.id}", next_url=next_url, success=msg)


@router.post("/invoices/{invoice_id}/reverse-payment")
async def platform_reverse_invoice_payment(
    invoice_id: int,
    request: Request,
    db: Session = Depends(get_db),
    reason: Optional[str] = Form(None),
    next_url: Optional[str] = Form(None),
    current_user: User = Depends(require_role(UserRole.SUPER_ADMIN))
):
    """
    Reverse a mistaken PAID invoice and undo the school activation triggered by it.
    Reverts invoice back to PENDING and restores school/subscription status.
    """
    is_json = _is_json_request(request) or request.headers.get("content-type", "").startswith("application/json")
    if is_json and not reason:
        try:
            body = await request.json()
            reason = body.get("reason")
        except Exception:
            pass

    client_ip = request.client.host if request.client else "127.0.0.1"
    invoice, err = InvoiceService.reverse_payment_and_activation(
        db=db,
        invoice_id=invoice_id,
        actor_user_id=current_user.id,
        reason=reason,
        ip_address=client_ip,
    )

    if err:
        if is_json:
            return JSONResponse({"success": False, "message": err}, status_code=400)
        return _safe_redirect_with_flash(request, "/platform/invoices", next_url=next_url, error=err)

    msg = f"Invoice {invoice.invoice_number} payment reversed to PENDING and activation for '{invoice.school.name}' undone."
    if is_json:
        return JSONResponse({
            "success": True,
            "message": msg,
            "invoice_id": invoice.id,
            "invoice_status": invoice.status,
            "school_id": invoice.school.id,
            "school_status": "ACTIVE" if invoice.school.is_active else "INACTIVE",
            "subscription_status": invoice.school.subscription.status.value if invoice.school.subscription and hasattr(invoice.school.subscription.status, "value") else str(invoice.school.subscription.status) if invoice.school.subscription else None,
        })

    return _safe_redirect_with_flash(request, f"/platform/invoices/{invoice.id}", next_url=next_url, success=msg)


@router.post("/invoices/{invoice_id}/toggle-payment")
async def platform_toggle_invoice_payment(
    invoice_id: int,
    request: Request,
    db: Session = Depends(get_db),
    payment_reference: Optional[str] = Form(None),
    reason: Optional[str] = Form(None),
    next_url: Optional[str] = Form(None),
    current_user: User = Depends(require_role(UserRole.SUPER_ADMIN))
):
    """Toggle payment status between PENDING (unpaid) and PAID (activated school)."""
    invoice = db.query(Invoice).filter(Invoice.id == invoice_id).first()
    if not invoice:
        if _is_json_request(request):
            return JSONResponse({"success": False, "message": "Invoice not found."}, status_code=404)
        return _safe_redirect_with_flash(request, "/platform/invoices", next_url=next_url, error="Invoice not found.")

    if invoice.status == InvoiceStatus.PAID.value:
        return await platform_reverse_invoice_payment(
            invoice_id=invoice_id,
            request=request,
            db=db,
            reason=reason,
            next_url=next_url,
            current_user=current_user,
        )
    if invoice.status == InvoiceStatus.PENDING.value:
        return await platform_activate_invoice_payment(
            invoice_id=invoice_id,
            request=request,
            db=db,
            payment_reference=payment_reference,
            bank_reference=payment_reference,
            next_url=next_url,
            current_user=current_user,
        )

    err = f"Cannot toggle invoice status '{invoice.status}'."
    if _is_json_request(request):
        return JSONResponse({"success": False, "message": err}, status_code=400)
    return _safe_redirect_with_flash(request, "/platform/invoices", next_url=next_url, error=err)


@router.post("/invoices/{invoice_id}/cancel")
def platform_cancel_invoice(
    invoice_id: int,
    request: Request,
    db: Session = Depends(get_db),
    next_url: Optional[str] = Form(None),
    current_user: User = Depends(require_role(UserRole.SUPER_ADMIN))
):
    """Cancel a pending term invoice."""
    invoice = db.query(Invoice).filter(Invoice.id == invoice_id).first()
    if not invoice:
        if _is_json_request(request):
            return JSONResponse({"success": False, "message": "Invoice not found."}, status_code=404)
        return _safe_redirect_with_flash(request, "/platform/invoices", next_url=next_url, error="Invoice not found.")

    invoice.status = InvoiceStatus.CANCELLED.value
    db.commit()

    msg = f"Invoice {invoice.invoice_number} cancelled."
    if _is_json_request(request):
        return JSONResponse({"success": True, "message": msg})

    return _safe_redirect_with_flash(request, "/platform/invoices", next_url=next_url, success=msg)


@router.post("/invoices/send-reminders")
async def platform_send_invoice_reminders(
    request: Request,
    db: Session = Depends(get_db),
    target_date: Optional[str] = Form(None),
    current_user: User = Depends(require_role(UserRole.SUPER_ADMIN))
):
    """
    Trigger automated due date reminder sweep (7 and 3 days before due date).
    Dispatches professional reminder emails to school contacts and administrators.
    """
    is_json = _is_json_request(request)
    if is_json:
        try:
            body = await request.json()
            target_date = body.get("target_date", target_date)
        except Exception:
            pass

    ref_d = None
    if target_date and str(target_date).strip():
        try:
            ref_d = datetime.strptime(str(target_date).strip(), "%Y-%m-%d").date()
        except ValueError:
            pass

    base_url = str(request.base_url).rstrip("/")
    result = await run_in_threadpool(
        InvoiceService.send_due_date_reminders,
        db,
        target_date=ref_d,
        base_url=base_url,
    )

    msg = (
        f"Reminders check complete: {result['total_sent']} email(s) sent "
        f"({result['reminders_7d_sent']} 7-day, {result['reminders_3d_sent']} 3-day) "
        f"across {result['total_pending_checked']} pending invoice(s)."
    )

    if is_json:
        return JSONResponse({
            "success": True,
            "message": msg,
            "result": result
        })

    redirect_url = request.headers.get("referer") or "/platform/invoices"
    sep = "&" if "?" in redirect_url else "?"
    return RedirectResponse(url=f"{redirect_url}{sep}success={quote_plus(msg)}", status_code=303)


@router.post("/invoices/{invoice_id}/send-reminder")
async def platform_send_single_invoice_reminder(
    invoice_id: int,
    request: Request,
    db: Session = Depends(get_db),
    recipient_email: Optional[str] = Form(None),
    custom_note: Optional[str] = Form(None),
    next_url: Optional[str] = Form(None),
    current_user: User = Depends(require_role(UserRole.SUPER_ADMIN))
):
    """Platform Super Admin dispatches an on-demand reminder email for a specific invoice."""
    is_json = _is_json_request(request)
    if is_json:
        try:
            body = await request.json()
            recipient_email = body.get("recipient_email", recipient_email)
            custom_note = body.get("custom_note", custom_note)
        except Exception:
            pass

    base_url = str(request.base_url).rstrip("/")
    client_ip = request.client.host if request.client else "127.0.0.1"

    success, message = await run_in_threadpool(
        InvoiceService.send_manual_invoice_reminder,
        db=db,
        invoice_id=invoice_id,
        recipient_email=recipient_email,
        custom_note=custom_note,
        actor_user_id=current_user.id,
        ip_address=client_ip,
        base_url=base_url,
    )

    if not success:
        if is_json:
            return JSONResponse({"success": False, "message": message}, status_code=400)
        return _safe_redirect_with_flash(request, f"/platform/invoices/{invoice_id}", next_url=next_url, error=message)

    if is_json:
        return JSONResponse({"success": True, "message": message})

    return _safe_redirect_with_flash(request, f"/platform/invoices/{invoice_id}", next_url=next_url, success=message)

