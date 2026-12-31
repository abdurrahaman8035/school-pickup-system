"""School administration routes for student management, classes, and guardian authorization."""

from datetime import date, datetime, timedelta, timezone
import json
from typing import List, Optional
import uuid
from urllib.parse import quote_plus
from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, Response, UploadFile, status
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from sqlalchemy import case, func
from sqlalchemy.orm import Session, joinedload, selectinload
from starlette.concurrency import run_in_threadpool

from app.database import get_db
from app.dependencies import require_role, verify_school_access
from app.models.user import User, UserRole, ParentProfile
from app.models.student import Student, ClassGroup, GuardianRelationshipType, StudentGuardian
from app.models.attendance import ArrivalRecord, ArrivalStatus
from app.models.invoice import Invoice, InvoiceStatus
from app.models.subscription import SchoolSubscription, SubscriptionPlan, SubscriptionPayment
from app.schemas.student import (
    StudentCreateRequest,
    StudentUpdateRequest,
    StudentResponse,
    GuardianLinkRequest,
    GuardianLinkUpdateRequest,
    ClassGroupCreateRequest
)
from app.services.invoice_service import InvoiceService
from app.services.platform_service import PlatformService
from app.services.student_service import StudentService
from app.services.guardian_service import GuardianService
from app.services.reporting_service import ReportingService
from app.services.staff_service import StaffService
from app.services.exchange_rate_service import ExchangeRateService
from app.services.paystack_service import PaystackService
from app.services.subscription_service import SubscriptionService
from app.templating import templates
from app.timezone import format_lagos, today_lagos

router = APIRouter(prefix="/admin", tags=["School Administration"])


# ==========================================
# 1. School Admin Dashboard
# ==========================================

@router.get("/dashboard")
def admin_dashboard(
    request: Request,
    payment_success: Optional[str] = None,
    payment_ref: Optional[str] = None,
    payment_error: Optional[str] = None,
    term_success: Optional[str] = None,
    term_error: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN))
):
    """School Administrator dashboard overview with subscription, Paystack status, and academic term calendar."""
    parsed_payment_success = 1 if (payment_success and str(payment_success).strip() in ("1", "true", "True")) else None
    parsed_term_success = 1 if (term_success and str(term_success).strip() in ("1", "true", "True")) else None
    school_id = current_user.school_id
    if not school_id:
        raise HTTPException(status_code=400, detail="Administrator not associated with a school.")

    student_agg = db.query(
        func.count(Student.id),
        func.coalesce(func.sum(case((Student.is_active == True, 1), else_=0)), 0),
    ).filter(Student.school_id == school_id).first()
    total_students = int(student_agg[0] or 0) if student_agg else 0
    active_students_count = int(student_agg[1] or 0) if student_agg else 0
    total_classes = db.query(ClassGroup).filter(ClassGroup.school_id == school_id).count()
    total_staff = db.query(User).filter(
        User.school_id == school_id,
        User.role.in_([UserRole.STAFF, UserRole.SCHOOL_ADMIN])
    ).count()

    today = today_lagos()
    on_campus_count = db.query(ArrivalRecord).filter(
        ArrivalRecord.school_id == school_id,
        ArrivalRecord.arrival_date == today,
        ArrivalRecord.status == ArrivalStatus.ON_CAMPUS
    ).count()

    recent_students = (
        db.query(Student)
        .options(
            joinedload(Student.class_group),
            selectinload(Student.guardian_links)
        )
        .filter(Student.school_id == school_id)
        .order_by(Student.id.desc())
        .limit(10)
        .all()
    )

    total_guardians = db.query(ParentProfile).join(User).filter(
        (User.school_id == school_id) | (ParentProfile.id.in_(
            db.query(StudentGuardian.parent_id).filter(StudentGuardian.school_id == school_id).distinct()
        ))
    ).distinct().count()

    # Subscription state for school admin overview
    subscription = current_user.school.subscription if current_user.school else None
    if not subscription and school_id:
        subscription = db.query(SchoolSubscription).filter(SchoolSubscription.school_id == school_id).first()

    # Live FX Rate and Pricing (Term vs Full Session with 10% Discount) based on enrolled students
    fx_rate = ExchangeRateService.get_usd_to_ngn_rate()
    plan_naira_equivalent = 0.0
    term_pricing = None
    session_pricing = None

    if current_user.school:
        term_pricing = SubscriptionService.calculate_school_billing(
            school=current_user.school,
            billing_cycle="term",
            student_count=active_students_count,
        )
        session_pricing = SubscriptionService.calculate_school_billing(
            school=current_user.school,
            billing_cycle="session",
            student_count=active_students_count,
        )
        plan_naira_equivalent = term_pricing["amount_naira"]

    latest_invoice = db.query(Invoice).filter(
        Invoice.school_id == school_id
    ).order_by(Invoice.id.desc()).first()
    bank_settings = PlatformService.get_platform_settings()

    is_json = request.headers.get("accept", "").startswith("application/json")
    if is_json:
        sub_data = None
        if subscription:
            sub_data = {
                "plan_type": subscription.plan_type_display,
                "plan_name": subscription.plan_type_display,
                "subscription_type": subscription.subscription_type,
                "subscription_type_display": subscription.subscription_type_display,
                "plan_code": None,
                "student_count": active_students_count if current_user.school else 0,
                "fee_per_student_naira": current_user.school.fee_per_student_naira if current_user.school else 500.0,
                "billing_cycle": subscription.billing_cycle,
                "is_session": subscription.is_session_subscription,
                "status": subscription.status.value if hasattr(subscription.status, "value") else str(subscription.status),
                "status_display": subscription.status_display,
                "days_remaining": subscription.days_remaining,
                "days_remaining_display": subscription.days_remaining_display,
                "starts_at": subscription.starts_at.isoformat() if subscription.starts_at else None,
                "starts_at_formatted": subscription.starts_at_formatted,
                "expires_at": subscription.expires_at.isoformat() if subscription.expires_at else None,
                "expires_at_formatted": subscription.expires_at_formatted,
                "period_display": subscription.period_display,
                "capacity": f"{active_students_count if current_user.school else 0} students registered",
                "price_dollars": round(plan_naira_equivalent / fx_rate, 2) if fx_rate > 0 else 0,
                "price_formatted": subscription.plan_price_formatted,
                "price_display": subscription.plan_price_display,
                "billing_interval": "term",
                "fx_rate": fx_rate,
                "fx_rate_formatted": f"₦{fx_rate:,.2f}",
                "naira_equivalent": plan_naira_equivalent,
                "naira_equivalent_formatted": f"₦{plan_naira_equivalent:,.2f}",
                "term_pricing": term_pricing,
                "session_pricing": session_pricing,
                "is_expired": subscription.is_expired,
                "end_of_period_reached": subscription.end_of_period_reached,
                "is_period_ended": subscription.is_period_ended,
                "is_operational": current_user.school.is_operational if current_user.school else True
            }
        return {
            "school_id": school_id,
            "school_name": current_user.school.name,
            "school_logo_url": current_user.school.logo_url if current_user.school else None,
            "current_term": current_user.school.current_term if current_user.school else None,
            "academic_session": current_user.school.academic_session if current_user.school else None,
            "term_start_date": current_user.school.term_start_date.isoformat() if current_user.school and current_user.school.term_start_date else None,
            "term_end_date": current_user.school.term_end_date.isoformat() if current_user.school and current_user.school.term_end_date else None,
            "term_duration_days": current_user.school.term_duration_days if current_user.school else None,
            "total_students": total_students,
            "total_classes": total_classes,
            "total_staff": total_staff,
            "total_guardians": total_guardians,
            "on_campus_count": on_campus_count,
            "fx_rate": fx_rate,
            "fx_rate_formatted": f"₦{fx_rate:,.2f}",
            "plan_naira_equivalent": plan_naira_equivalent,
            "term_pricing": term_pricing,
            "session_pricing": session_pricing,
            "is_operational": current_user.school.is_operational if current_user.school else True,
            "end_of_period_reached": current_user.school.end_of_period_reached if current_user.school else False,
            "subscription": sub_data,
            "latest_invoice": {
                "id": latest_invoice.id,
                "invoice_number": latest_invoice.invoice_number,
                "amount_naira": latest_invoice.amount_naira,
                "status": latest_invoice.status,
                "due_date": latest_invoice.due_date.isoformat() if latest_invoice.due_date else None,
            } if latest_invoice else None,
            "bank_settings": {
                "bank_name": bank_settings.get("bank_name", "Zenith Bank Plc"),
                "account_number": bank_settings.get("account_number", "1012345678"),
                "account_name": bank_settings.get("account_name", "5-Star Technologies Limited"),
            }
        }

    today_date = today_lagos()
    default_term_start = today_date.isoformat()
    default_term_end = (today_date + timedelta(days=90)).isoformat()
    if current_user.school:
        s_start = current_user.school.term_start_date
        s_end = current_user.school.term_end_date
        if s_start and s_end and s_end >= today_date:
            default_term_start = s_start.isoformat()
            default_term_end = s_end.isoformat()

    return templates.TemplateResponse(
        request=request,
        name="admin/dashboard.html",
        context={
            "current_user": current_user,
            "school": current_user.school,
            "subscription": subscription,
            "fx_rate": fx_rate,
            "fx_rate_formatted": f"₦{fx_rate:,.2f}",
            "plan_naira_equivalent": plan_naira_equivalent,
            "term_pricing": term_pricing,
            "session_pricing": session_pricing,
            "default_term_start": default_term_start,
            "default_term_end": default_term_end,
            "payment_success": parsed_payment_success,
            "payment_ref": payment_ref,
            "payment_error": payment_error,
            "term_success": parsed_term_success,
            "term_error": term_error,
            "is_operational": current_user.school.is_operational if current_user.school else True,
            "is_period_ended": current_user.school.is_period_ended if current_user.school else False,
            "end_of_period_reached": current_user.school.end_of_period_reached if current_user.school else False,
            "total_students": total_students,
            "total_classes": total_classes,
            "total_staff": total_staff,
            "total_guardians": total_guardians,
            "on_campus_count": on_campus_count,
            "recent_students": recent_students,
            "latest_invoice": latest_invoice,
            "bank_settings": bank_settings,
        }
    )


# ==========================================
# 1B. Academic Term Calendar & Schedule
# ==========================================

@router.post("/term/update")
async def update_term_schedule(
    request: Request,
    current_term: Optional[str] = Form("First Term"),
    academic_session: Optional[str] = Form("2026/2027"),
    term_start_date: Optional[str] = Form(None),
    term_end_date: Optional[str] = Form(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN))
):
    """
    Set academic term start and end dates for the school.
    Enforces maximum 4-month term duration constraint.
    """
    school = current_user.school
    if not school:
        raise HTTPException(status_code=400, detail="Administrator not associated with an institution.")

    client_ip = request.client.host if request.client else "127.0.0.1"

    is_json = request.headers.get("accept", "").startswith("application/json") or request.headers.get("content-type", "").startswith("application/json")
    if is_json and request.headers.get("content-type", "").startswith("application/json"):
        try:
            body = await request.json()
            current_term = body.get("current_term", current_term or "First Term")
            academic_session = body.get("academic_session", academic_session or "2026/2027")
            term_start_date = body.get("term_start_date", term_start_date)
            term_end_date = body.get("term_end_date", term_end_date)
        except Exception:
            pass

    if not term_start_date or not term_end_date:
        err = "Both term start date and end date are required."
        if is_json:
            raise HTTPException(status_code=400, detail=err)
        return RedirectResponse(url=f"/admin/dashboard?term_error={quote_plus(err)}", status_code=303)

    try:
        d_start = datetime.strptime(term_start_date.strip(), "%Y-%m-%d").date()
    except Exception:
        err = "Invalid term start date format. Please use YYYY-MM-DD."
        if is_json:
            raise HTTPException(status_code=400, detail=err)
        return RedirectResponse(url=f"/admin/dashboard?term_error={quote_plus(err)}", status_code=303)

    try:
        d_end = datetime.strptime(term_end_date.strip(), "%Y-%m-%d").date()
    except Exception:
        err = "Invalid term end date format. Please use YYYY-MM-DD."
        if is_json:
            raise HTTPException(status_code=400, detail=err)
        return RedirectResponse(url=f"/admin/dashboard?term_error={quote_plus(err)}", status_code=303)

    ok, msg = SubscriptionService.update_school_term_dates(
        db=db,
        school_id=school.id,
        current_term=current_term,
        academic_session=academic_session,
        start_date=d_start,
        end_date=d_end,
        actor_user_id=current_user.id,
        ip_address=client_ip
    )

    if not ok:
        if is_json:
            raise HTTPException(status_code=400, detail=msg)
        return RedirectResponse(url=f"/admin/dashboard?term_error={quote_plus(msg)}", status_code=303)

    if is_json:
        return {
            "status": "success",
            "message": msg,
            "current_term": school.current_term,
            "academic_session": school.academic_session,
            "term_start_date": school.term_start_date.isoformat() if school.term_start_date else None,
            "term_end_date": school.term_end_date.isoformat() if school.term_end_date else None,
            "term_duration_days": school.term_duration_days,
        }

    return RedirectResponse(url="/admin/dashboard?term_success=1", status_code=303)


# ==========================================
# 1C. Paystack Subscription Payment Routes
# ==========================================

@router.post("/subscription/paystack/initialize")
async def paystack_initialize(
    request: Request,
    plan_id: Optional[int] = Form(None),
    billing_cycle: Optional[str] = Form("term"),
    term_start_date: Optional[str] = Form(None),
    term_end_date: Optional[str] = Form(None),
    current_term: Optional[str] = Form(None),
    academic_session: Optional[str] = Form(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN))
):
    """
    Initialize a Paystack payment session for the school's subscription.
    Allows admins to specify their active term beginning and ending dates.
    Supports single term or whole session (3 terms: 1st, 2nd, and 3rd) with 10% discount.
    Converts USD price to NGN using the current live exchange rate.
    """
    school = current_user.school
    if not school:
        raise HTTPException(status_code=400, detail="User is not associated with an institution.")

    is_json = request.headers.get("accept", "").startswith("application/json") or request.headers.get("content-type", "").startswith("application/json")
    if is_json and request.headers.get("content-type", "").startswith("application/json"):
        try:
            body = await request.json()
            plan_id = body.get("plan_id", plan_id)
            billing_cycle = body.get("billing_cycle", billing_cycle or "term")
            term_start_date = body.get("term_start_date", term_start_date)
            term_end_date = body.get("term_end_date", term_end_date)
            current_term = body.get("current_term", current_term)
            academic_session = body.get("academic_session", academic_session)
        except Exception:
            pass

    # Validate custom chosen term dates if provided
    start_d = None
    end_d = None
    if term_start_date and term_end_date:
        try:
            start_d = datetime.strptime(term_start_date.strip(), "%Y-%m-%d").date()
        except Exception:
            err = "Invalid term start date format. Please use YYYY-MM-DD."
            if is_json:
                raise HTTPException(status_code=400, detail=err)
            return RedirectResponse(url=f"/admin/dashboard?payment_error={quote_plus(err)}", status_code=303)

        try:
            end_d = datetime.strptime(term_end_date.strip(), "%Y-%m-%d").date()
        except Exception:
            err = "Invalid term end date format. Please use YYYY-MM-DD."
            if is_json:
                raise HTTPException(status_code=400, detail=err)
            return RedirectResponse(url=f"/admin/dashboard?payment_error={quote_plus(err)}", status_code=303)

        if end_d < today_lagos():
            err = "Term ending date cannot be in the past."
            if is_json:
                raise HTTPException(status_code=400, detail=err)
            return RedirectResponse(url=f"/admin/dashboard?payment_error={quote_plus(err)}", status_code=303)

        valid_dates, date_err = SubscriptionService.validate_term_dates(start_d, end_d)
        if not valid_dates:
            if is_json:
                raise HTTPException(status_code=400, detail=date_err)
            return RedirectResponse(url=f"/admin/dashboard?payment_error={quote_plus(date_err)}", status_code=303)
    elif term_start_date or term_end_date:
        err = "Both term start date and end date must be provided."
        if is_json:
            raise HTTPException(status_code=400, detail=err)
        return RedirectResponse(url=f"/admin/dashboard?payment_error={quote_plus(err)}", status_code=303)

    sub = school.subscription
    target_plan = None
    if plan_id:
        target_plan = db.query(SubscriptionPlan).filter_by(id=plan_id).first()
    elif sub and sub.plan:
        target_plan = sub.plan

    # Calculate pricing based on current registered students and school's specified per-student fee
    pricing = SubscriptionService.calculate_school_billing(
        school=school,
        billing_cycle=billing_cycle or "term"
    )

    amount_kobo = pricing["amount_kobo"]
    amount_naira = pricing["amount_naira"]
    amount_usd = pricing["final_usd"]
    discount_percent = pricing["discount_percent"]
    original_usd = pricing["undiscounted_usd"]
    discount_usd = pricing["discount_usd"]
    cycle = pricing["billing_cycle"]
    student_count = pricing["student_count"]
    fee_per_student_kobo = pricing["fee_per_student_kobo"]
    fx_rate = pricing["fx_rate"]

    # Minimum amount for Paystack checkout (if school currently has 0 registered students, charge 1 student rate minimum)
    if amount_kobo <= 0:
        amount_kobo = fee_per_student_kobo
        amount_naira = round(amount_kobo / 100.0, 2)
        amount_usd = round(amount_naira / fx_rate, 2) if fx_rate > 0 else 0.0

    term_val = current_term or school.current_term or "First Term"
    session_val = academic_session or school.academic_session or "2026/2027"

    reference = f"PSK_{uuid.uuid4().hex[:14].upper()}"
    base_url = str(request.base_url).rstrip("/")
    callback_url = f"{base_url}/admin/subscription/paystack/callback"

    # Create pending SubscriptionPayment record
    payment = SubscriptionPayment(
        school_id=school.id,
        subscription_id=sub.id if sub else None,
        plan_id=target_plan.id if target_plan else None,
        student_count=student_count,
        fee_per_student_kobo=fee_per_student_kobo,
        reference=reference,
        amount_kobo=amount_kobo,
        amount_naira=amount_naira,
        amount_usd=amount_usd,
        fx_rate=fx_rate,
        currency="NGN",
        billing_cycle=cycle,
        discount_percent=discount_percent,
        original_amount_usd=original_usd,
        discount_amount_usd=discount_usd,
        status="PENDING",
        gateway="PAYSTACK",
        metadata_json=json.dumps({
            "school_id": school.id,
            "school_name": school.name,
            "school_code": school.code,
            "student_count": student_count,
            "fee_per_student_naira": pricing["fee_per_student_naira"],
            "fee_per_student_kobo": fee_per_student_kobo,
            "plan_id": target_plan.id if target_plan else None,
            "plan_name": target_plan.name if target_plan else "Per-Student Term License",
            "plan_code": target_plan.code if target_plan else "PER_STUDENT",
            "billing_cycle": cycle,
            "terms_count": pricing["terms_count"],
            "discount_percent": discount_percent,
            "discount_usd": discount_usd,
            "original_usd": original_usd,
            "terms_covered": ["First Term", "Second Term", "Third Term"] if cycle == "session" else [term_val],
            "admin_email": current_user.email,
            "fx_rate": fx_rate,
            "usd_amount": amount_usd,
            "term_start_date": start_d.isoformat() if start_d else None,
            "term_end_date": end_d.isoformat() if end_d else None,
            "current_term": term_val,
            "academic_session": session_val,
        })
    )
    db.add(payment)
    db.commit()

    # Call PaystackService
    paystack_res = PaystackService.initialize_transaction(
        email=current_user.email,
        amount_kobo=amount_kobo,
        callback_url=callback_url,
        reference=reference,
        metadata={
            "school_id": school.id,
            "plan_id": target_plan.id,
            "school_code": school.code,
            "billing_cycle": cycle,
            "discount_percent": discount_percent,
            "term_start_date": start_d.isoformat() if start_d else None,
            "term_end_date": end_d.isoformat() if end_d else None,
            "current_term": term_val,
            "academic_session": session_val,
        }
    )

    auth_url = paystack_res.get("data", {}).get("authorization_url")
    if not auth_url:
        raise HTTPException(status_code=502, detail="Failed to obtain Paystack checkout URL.")

    if is_json:
        return {
            "status": "success",
            "authorization_url": auth_url,
            "reference": reference,
            "amount_naira": amount_naira,
            "amount_kobo": amount_kobo,
            "amount_usd": amount_usd,
            "original_amount_usd": original_usd,
            "discount_percent": discount_percent,
            "discount_amount_usd": discount_usd,
            "billing_cycle": cycle,
            "term_start_date": start_d.isoformat() if start_d else None,
            "term_end_date": end_d.isoformat() if end_d else None,
            "current_term": term_val,
            "academic_session": session_val,
            "fx_rate": fx_rate,
            "plan_name": target_plan.name
        }

    return RedirectResponse(url=auth_url, status_code=303)


@router.get("/subscription/paystack/callback")
def paystack_callback(
    request: Request,
    reference: Optional[str] = None,
    trxref: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN))
):
    """Handle redirect back from Paystack, verify transaction, and activate subscription."""
    ref = reference or trxref
    if not ref:
        return RedirectResponse(url="/admin/dashboard?payment_error=No+transaction+reference+provided", status_code=303)

    payment = db.query(SubscriptionPayment).filter_by(reference=ref).first()
    if not payment:
        return RedirectResponse(url=f"/admin/dashboard?payment_error=Transaction+reference+{ref}+not+found", status_code=303)

    if payment.school_id != current_user.school_id:
        return RedirectResponse(url="/admin/dashboard?payment_error=Unauthorized+transaction", status_code=303)

    # If already marked SUCCESS, redirect cleanly
    if payment.status == "SUCCESS":
        return RedirectResponse(url=f"/admin/dashboard?payment_success=1&payment_ref={ref}", status_code=303)

    # Verify transaction with Paystack
    verify_res = PaystackService.verify_transaction(ref)
    data = verify_res.get("data", {})
    trx_status = data.get("status")

    if trx_status == "success":
        channel = data.get("channel", "paystack")
        client_ip = request.client.host if request.client else "127.0.0.1"
        success, msg, sub = SubscriptionService.process_successful_payment(
            db=db,
            school_id=current_user.school_id,
            payment_reference=ref,
            channel=channel,
            actor_user_id=current_user.id,
            ip_address=client_ip
        )
        if success:
            return RedirectResponse(url=f"/admin/dashboard?payment_success=1&payment_ref={ref}", status_code=303)
        return RedirectResponse(url=f"/admin/dashboard?payment_error={quote_plus(msg)}", status_code=303)

    # Verification failed
    payment.status = "FAILED"
    db.commit()
    return RedirectResponse(url="/admin/dashboard?payment_error=Payment+verification+failed", status_code=303)


@router.get("/subscription/paystack/mock-checkout")
def paystack_mock_checkout(
    request: Request,
    reference: str,
    amount: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN))
):
    """Interactive simulated Paystack checkout interface for sandbox/testing."""
    payment = db.query(SubscriptionPayment).filter_by(reference=reference).first()
    meta = {}
    if payment and payment.metadata_json:
        try:
            meta = json.loads(payment.metadata_json)
        except Exception:
            pass
    return templates.TemplateResponse(
        request=request,
        name="admin/paystack_mock_checkout.html",
        context={
            "request": request,
            "reference": reference,
            "amount_kobo": amount,
            "amount_naira": round(amount / 100.0, 2),
            "payment": payment,
            "metadata": meta,
            "current_user": current_user
        }
    )


@router.post("/subscription/paystack/mock-complete")
def paystack_mock_complete(
    reference: str = Form(...),
    action: str = Form("success"),
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN))
):
    """Process simulated checkout completion (success or cancel)."""
    if action == "cancel":
        return RedirectResponse(url="/admin/dashboard?payment_error=Transaction+cancelled+by+user", status_code=303)
    return RedirectResponse(url=f"/admin/subscription/paystack/callback?reference={reference}", status_code=303)



# ==========================================
# 1D. Academic Term Invoices & Bank Transfers
# ==========================================

@router.get("/invoices")
def school_admin_invoices(
    request: Request,
    db: Session = Depends(get_db),
    success: Optional[str] = None,
    error: Optional[str] = None,
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN))
):
    """View all term invoices and manual bank transfer instructions for the institution."""
    school = current_user.school
    if not school:
        raise HTTPException(status_code=400, detail="Institution not found.")

    invoices = db.query(Invoice).filter(Invoice.school_id == school.id).order_by(Invoice.created_at.desc()).all()
    bank_settings = PlatformService.get_platform_settings()

    is_json = request.headers.get("accept", "").startswith("application/json") or request.query_params.get("format") == "json"
    if is_json:
        return JSONResponse({
            "school_id": school.id,
            "school_name": school.name,
            "invoices": [
                {
                    "id": inv.id,
                    "invoice_number": inv.invoice_number,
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
                }
                for inv in invoices
            ],
            "bank_settings": bank_settings,
        })

    return templates.TemplateResponse(
        request=request,
        name="admin/invoices.html",
        context={
            "request": request,
            "current_user": current_user,
            "school": school,
            "invoices": invoices,
            "bank_settings": bank_settings,
            "success": success,
            "error": error,
        }
    )


@router.get("/invoices/{invoice_id}")
def school_admin_invoice_detail(
    invoice_id: int,
    request: Request,
    db: Session = Depends(get_db),
    success: Optional[str] = None,
    error: Optional[str] = None,
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN))
):
    """View printable official academic term invoice with bank transfer details."""
    school = current_user.school
    invoice = db.query(Invoice).filter(Invoice.id == invoice_id, Invoice.school_id == school.id).first()
    if not invoice:
        if request.headers.get("accept", "").startswith("application/json"):
            return JSONResponse({"success": False, "message": "Invoice not found."}, status_code=404)
        return RedirectResponse(url="/admin/invoices?error=" + quote_plus("Invoice not found."), status_code=303)

    bank_settings = PlatformService.get_platform_settings()

    if request.headers.get("accept", "").startswith("application/json"):
        return JSONResponse({
            "id": invoice.id,
            "invoice_number": invoice.invoice_number,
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
            "bank_name": invoice.bank_name,
            "account_number": invoice.account_number,
            "account_name": invoice.account_name,
            "bank_reference": invoice.bank_reference,
            "notes": invoice.notes,
        })

    return templates.TemplateResponse(
        request=request,
        name="admin/invoice_detail.html",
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


@router.post("/invoices/{invoice_id}/submit-transfer")
async def school_admin_submit_transfer(
    invoice_id: int,
    request: Request,
    db: Session = Depends(get_db),
    bank_reference: Optional[str] = Form(None),
    notes: Optional[str] = Form(None),
    receipt_file: Optional[UploadFile] = File(None),
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN))
):
    """Submit proof or narration of manual bank transfer and optional payment receipt (img, pdf)."""
    school = current_user.school
    is_json = request.headers.get("accept", "").startswith("application/json") or request.headers.get("content-type", "").startswith("application/json")
    receipt_url: Optional[str] = None
    if is_json and not bank_reference:
        try:
            body = await request.json()
            bank_reference = body.get("bank_reference")
            notes = body.get("notes")
            receipt_url = body.get("receipt_url")
        except Exception:
            pass

    invoice = db.query(Invoice).filter(Invoice.id == invoice_id, Invoice.school_id == school.id).first()
    if not invoice:
        if is_json:
            return JSONResponse({"success": False, "message": "Invoice not found."}, status_code=404)
        return RedirectResponse(url="/admin/invoices?error=" + quote_plus("Invoice not found."), status_code=303)

    if not bank_reference or not bank_reference.strip():
        err = "Please provide the bank transfer reference or narration."
        if is_json:
            return JSONResponse({"success": False, "message": err}, status_code=400)
        return RedirectResponse(url=f"/admin/invoices/{invoice_id}?error=" + quote_plus(err), status_code=303)

    # Process uploaded payment receipt file (img, pdf) if provided
    if receipt_file and getattr(receipt_file, "filename", None) and receipt_file.filename.strip():
        saved_receipt_url, upload_err = await InvoiceService.save_uploaded_receipt(
            file=receipt_file,
            invoice_number=invoice.invoice_number
        )
        if upload_err:
            if is_json:
                return JSONResponse({"success": False, "message": upload_err}, status_code=400)
            return RedirectResponse(url=f"/admin/invoices/{invoice_id}?error=" + quote_plus(upload_err), status_code=303)
        receipt_url = saved_receipt_url

    InvoiceService.submit_transfer_details(
        db=db,
        invoice_id=invoice.id,
        bank_reference=bank_reference,
        notes=notes,
        receipt_url=receipt_url,
    )

    if receipt_url or invoice.receipt_url:
        msg = f"Bank transfer reference '{bank_reference.strip()}' and payment receipt submitted successfully! SafePik administrators will verify and activate your school shortly."
    else:
        msg = f"Bank transfer reference '{bank_reference.strip()}' submitted successfully! SafePik administrators will verify and activate your school shortly."

    if is_json:
        return JSONResponse({
            "success": True,
            "message": msg,
            "invoice_id": invoice.id,
            "bank_reference": invoice.bank_reference,
            "receipt_url": invoice.receipt_url,
        })

    return RedirectResponse(url=f"/admin/invoices/{invoice_id}?success=" + quote_plus(msg), status_code=303)


# ==========================================
# 2. Student Directory & Search
# ==========================================

@router.get("/students")
def list_students(
    request: Request,
    search: Optional[str] = None,
    class_id: Optional[str] = None,
    message: Optional[str] = None,
    error: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN, UserRole.STAFF))
):
    """List and filter enrolled students for the current school."""
    school_id = current_user.school_id
    parsed_class_id = int(str(class_id).strip()) if class_id and str(class_id).strip().isdigit() else None
    students = StudentService.list_students(db, school_id, class_id=parsed_class_id, search=search)
    classes = StudentService.list_classes(db, school_id)

    is_json = request.headers.get("accept", "").startswith("application/json")
    if is_json:
        return [
            StudentResponse(
                id=s.id,
                school_id=s.school_id,
                admission_number=s.admission_number,
                first_name=s.first_name,
                last_name=s.last_name,
                full_name=s.full_name,
                gender=s.gender,
                class_group_id=s.class_group_id,
                class_group_name=s.class_group.name if s.class_group else None,
                is_active=s.is_active
            ).model_dump()
            for s in students
        ]

    return templates.TemplateResponse(
        request=request,
        name="admin/students_list.html",
        context={
            "current_user": current_user,
            "students": students,
            "classes": classes,
            "search": search,
            "selected_class_id": parsed_class_id,
            "is_operational": current_user.school.is_operational if current_user.school else True,
            "message": message,
            "error": error
        }
    )


@router.post("/students/migrate-class")
async def migrate_students_class_endpoint(
    request: Request,
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN)),
    db: Session = Depends(get_db),
):
    """Migrate multiple selected students or an entire source class to another class group."""
    is_json = (
        request.headers.get("accept", "").startswith("application/json")
        or "application/json" in request.headers.get("content-type", "")
    )
    school_id = current_user.school_id

    if current_user.school and not current_user.school.is_operational:
        msg = "Your subscription plan has expired and you need to subscribe again."
        if is_json:
            raise HTTPException(status_code=403, detail=msg)
        return RedirectResponse(url=f"/admin/students?error={quote_plus(msg)}", status_code=303)

    student_ids: List[int] = []
    source_class_id: Optional[int] = None
    target_class_id: Optional[int] = None
    only_active = True
    next_url = "/admin/students"

    if "application/json" in request.headers.get("content-type", ""):
        try:
            body = await request.json()
        except Exception:
            body = {}
        raw_ids = body.get("student_ids") or []
        student_ids = [int(x) for x in raw_ids if str(x).isdigit()]
        if body.get("source_class_id") is not None and str(body.get("source_class_id")).strip() != "":
            try:
                source_class_id = int(body.get("source_class_id"))
            except (TypeError, ValueError):
                source_class_id = None
        if body.get("target_class_id") is not None and str(body.get("target_class_id")).strip() != "":
            try:
                target_class_id = int(body.get("target_class_id"))
            except (TypeError, ValueError):
                target_class_id = None
        if "only_active" in body:
            only_active = bool(body.get("only_active"))
        candidate_next = str(body.get("next_url") or "").strip()
        if candidate_next.startswith("/admin") and not candidate_next.startswith("//"):
            next_url = candidate_next
    else:
        form = await request.form()
        student_ids = [int(x) for x in form.getlist("student_ids") if str(x).isdigit()]
        raw_src = str(form.get("source_class_id") or "").strip()
        if raw_src.isdigit():
            source_class_id = int(raw_src)
        raw_tgt = str(form.get("target_class_id") or "").strip()
        if raw_tgt.isdigit():
            target_class_id = int(raw_tgt)
        only_active_val = str(form.get("only_active") or "true").strip().lower()
        only_active = only_active_val not in ("false", "0", "no", "off")
        candidate_next = str(form.get("next_url") or "").strip()
        if candidate_next.startswith("/admin") and not candidate_next.startswith("//"):
            next_url = candidate_next

    sep = "&" if "?" in next_url else "?"
    client_ip = request.client.host if request.client else "127.0.0.1"

    try:
        result = StudentService.migrate_students_class(
            db=db,
            school_id=school_id,
            target_class_id=target_class_id,
            student_ids=student_ids or None,
            source_class_id=source_class_id,
            only_active=only_active,
            actor_user_id=current_user.id,
            ip_address=client_ip,
        )
        if is_json:
            return JSONResponse(result)
        return RedirectResponse(url=f"{next_url}{sep}message={quote_plus(result['message'])}", status_code=303)
    except HTTPException as e:
        if is_json:
            raise e
        return RedirectResponse(url=f"{next_url}{sep}error={quote_plus(str(e.detail))}", status_code=303)
    except Exception as e:
        if is_json:
            raise HTTPException(status_code=400, detail=str(e))
        return RedirectResponse(url=f"{next_url}{sep}error={quote_plus(f'Failed to migrate students: {str(e)}')}", status_code=303)


# ==========================================
# 3. Student Registration & Profile
# ==========================================

@router.get("/students/create", response_class=HTMLResponse)
def create_student_page(
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN))
):
    """Render student registration form."""
    if current_user.school and not current_user.school.is_operational:
        return RedirectResponse(
            url="/admin/students?error=" + quote_plus("Your subscription plan has expired and you need to subscribe again."),
            status_code=status.HTTP_303_SEE_OTHER
        )
    classes = StudentService.list_classes(db, current_user.school_id)
    return templates.TemplateResponse(
        request=request,
        name="admin/student_form.html",
        context={"request": request, "current_user": current_user, "classes": classes, "student": None}
    )


@router.post("/students/create")
async def create_student(
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN))
):
    """Handle student registration via Form or JSON."""
    client_ip = request.client.host if request.client else "127.0.0.1"
    is_json = request.headers.get("content-type", "").startswith("application/json") or \
              request.headers.get("accept", "").startswith("application/json")

    if current_user.school and not current_user.school.is_operational:
        msg = "Your subscription plan has expired. You need to subscribe again to register students."
        if is_json:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=msg)
        return RedirectResponse(
            url="/admin/students?error=" + quote_plus("Your subscription plan has expired and you need to subscribe again."),
            status_code=status.HTTP_303_SEE_OTHER
        )

    if is_json:
        data_dict = await request.json()
        req_data = StudentCreateRequest(**data_dict)
    else:
        form = await request.form()
        class_id_raw = form.get("class_group_id")
        class_id = int(class_id_raw) if class_id_raw and str(class_id_raw).isdigit() else None

        photo_file = form.get("photo")
        saved_photo_url = None
        if photo_file and getattr(photo_file, "filename", None):
            saved_photo_url, upload_err = await StudentService.save_uploaded_student_photo(
                photo_file,
                prefix=str(form.get("admission_number", "student"))
            )
            if upload_err:
                classes = StudentService.list_classes(db, current_user.school_id)
                return templates.TemplateResponse(
                    request=request,
                    name="admin/student_form.html",
                    context={"request": request, "current_user": current_user, "classes": classes, "student": None, "error": upload_err},
                    status_code=400
                )
        elif form.get("photo_url"):
            saved_photo_url = str(form.get("photo_url")).strip() or None

        req_data = StudentCreateRequest(
            admission_number=str(form.get("admission_number", "")),
            first_name=str(form.get("first_name", "")),
            last_name=str(form.get("last_name", "")),
            gender=str(form.get("gender", "")) or None,
            class_group_id=class_id,
            photo_url=saved_photo_url
        )

    try:
        student = StudentService.create_student(
            db=db,
            school_id=current_user.school_id,
            actor_user_id=current_user.id,
            data=req_data,
            client_ip=client_ip
        )
    except HTTPException as e:
        if is_json:
            raise e
        classes = StudentService.list_classes(db, current_user.school_id)
        return templates.TemplateResponse(
            request=request,
            name="admin/student_form.html",
            context={"request": request, "current_user": current_user, "classes": classes, "student": None, "error": e.detail},
            status_code=400
        )

    if is_json:
        return StudentResponse(
            id=student.id,
            school_id=student.school_id,
            admission_number=student.admission_number,
            first_name=student.first_name,
            last_name=student.last_name,
            full_name=student.full_name,
            gender=student.gender,
            class_group_id=student.class_group_id,
            class_group_name=student.class_group.name if student.class_group else None,
            photo_url=student.photo_url,
            is_active=student.is_active
        ).model_dump()

    return RedirectResponse(url=f"/admin/students/{student.id}", status_code=303)


@router.get("/students/{student_id}")
def get_student_detail(
    student_id: int,
    request: Request,
    success: Optional[str] = None,
    error: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN, UserRole.STAFF))
):
    """View full student profile and authorized guardians."""
    school_id = current_user.school_id
    student = StudentService.get_student(db, school_id, student_id)
    if not student:
        raise HTTPException(status_code=404, detail="Student not found in your school.")

    # Retrieve only parent profiles belonging strictly to this school or linked to this school's students
    linked_parent_ids = (
        db.query(StudentGuardian.parent_id)
        .filter(StudentGuardian.school_id == school_id)
        .distinct()
    )
    available_parents = (
        db.query(ParentProfile)
        .options(joinedload(ParentProfile.user))
        .join(User)
        .filter(
            User.role == UserRole.PARENT,
            (User.school_id == school_id) | (ParentProfile.id.in_(linked_parent_ids))
        )
        .order_by(User.first_name.asc(), User.last_name.asc())
        .all()
    )
    already_linked_parent_ids = {g.parent_id for g in student.guardian_links}

    # Retrieve recent gate attendance & pickup logs for this student
    recent_arrivals = (
        db.query(ArrivalRecord)
        .options(
            joinedload(ArrivalRecord.staff),
            joinedload(ArrivalRecord.pickup_record),
        )
        .filter(
            ArrivalRecord.school_id == school_id,
            ArrivalRecord.student_id == student.id
        )
        .order_by(ArrivalRecord.arrival_date.desc(), ArrivalRecord.arrival_time.desc())
        .limit(10)
        .all()
    )
    today_arrival = next((a for a in recent_arrivals if a.arrival_date == today_lagos()), None)

    is_json = request.headers.get("accept", "").startswith("application/json")
    if is_json:
        return {
            "id": student.id,
            "school_id": student.school_id,
            "admission_number": student.admission_number,
            "first_name": student.first_name,
            "last_name": student.last_name,
            "full_name": student.full_name,
            "gender": student.gender,
            "class_group": student.class_group.name if student.class_group else None,
            "photo_url": student.photo_url,
            "is_active": student.is_active,
            "guardians": [
                {
                    "link_id": g.id,
                    "parent_id": g.parent_id,
                    "parent_name": g.parent.user.full_name,
                    "relationship": g.relationship_type.value if hasattr(g.relationship_type, "value") else str(g.relationship_type),
                    "can_dropoff": g.can_dropoff,
                    "can_pickup": g.can_pickup,
                    "is_active": g.is_active,
                    "restrictions": g.restrictions_note
                }
                for g in student.guardian_links
            ]
        }

    return templates.TemplateResponse(
        request=request,
        name="admin/student_detail.html",
        context={
            "current_user": current_user,
            "student": student,
            "available_parents": available_parents,
            "already_linked_parent_ids": already_linked_parent_ids,
            "recent_arrivals": recent_arrivals,
            "today_arrival": today_arrival,
            "is_operational": current_user.school.is_operational if current_user.school else True,
            "success": success,
            "error": error,
        }
    )


@router.get("/students/{student_id}/edit", response_class=HTMLResponse)
def edit_student_page(
    student_id: int,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN))
):
    """Render student edit form."""
    student = StudentService.get_student(db, current_user.school_id, student_id)
    if not student:
        raise HTTPException(status_code=404, detail="Student not found.")

    classes = StudentService.list_classes(db, current_user.school_id)
    return templates.TemplateResponse(
        request=request,
        name="admin/student_form.html",
        context={"request": request, "current_user": current_user, "classes": classes, "student": student}
    )


@router.post("/students/{student_id}/edit")
async def edit_student(
    student_id: int,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN))
):
    """Save updated student details."""
    client_ip = request.client.host if request.client else "127.0.0.1"
    is_json = request.headers.get("content-type", "").startswith("application/json")

    if is_json:
        data_dict = await request.json()
        req_data = StudentUpdateRequest(**data_dict)
    else:
        form = await request.form()
        class_id_raw = form.get("class_group_id")
        class_id = int(class_id_raw) if class_id_raw and str(class_id_raw).isdigit() else None

        saved_photo_url = None
        photo_file = form.get("photo")
        if photo_file and getattr(photo_file, "filename", None):
            saved_photo_url, upload_err = await StudentService.save_uploaded_student_photo(
                photo_file,
                prefix=f"student_{student_id}"
            )
            if upload_err:
                student = StudentService.get_student(db, current_user.school_id, student_id)
                classes = StudentService.list_classes(db, current_user.school_id)
                return templates.TemplateResponse(
                    request=request,
                    name="admin/student_form.html",
                    context={"request": request, "current_user": current_user, "classes": classes, "student": student, "error": upload_err},
                    status_code=400
                )
        elif form.get("photo_url") is not None:
            raw_url = str(form.get("photo_url")).strip()
            saved_photo_url = raw_url if raw_url else None

        req_data = StudentUpdateRequest(
            first_name=str(form.get("first_name", "")),
            last_name=str(form.get("last_name", "")),
            gender=str(form.get("gender", "")) or None,
            class_group_id=class_id,
            photo_url=saved_photo_url,
            is_active=bool(form.get("is_active"))
        )

    student = StudentService.update_student(
        db=db,
        school_id=current_user.school_id,
        student_id=student_id,
        actor_user_id=current_user.id,
        data=req_data,
        client_ip=client_ip
    )

    if is_json:
        return {"status": "success", "student_id": student.id}

    return RedirectResponse(url=f"/admin/students/{student.id}", status_code=303)


# ==========================================
# 4. Guardian Linking & Explicit Permissions
# ==========================================

@router.post("/students/{student_id}/guardians")
async def link_guardian(
    student_id: int,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN))
):
    """Link a parent/guardian to a student with explicit drop-off and pickup permissions."""
    client_ip = request.client.host if request.client else "127.0.0.1"
    is_json = request.headers.get("content-type", "").startswith("application/json")

    if current_user.school and not current_user.school.is_operational:
        msg = "Your school account or subscription is currently inactive or suspended. Linking guardians is disabled."
        if is_json:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=msg)
        return RedirectResponse(
            url=f"/admin/students/{student_id}?error={quote_plus(msg)}",
            status_code=status.HTTP_303_SEE_OTHER
        )

    if is_json:
        body = await request.json()
        link_req = GuardianLinkRequest(**body)
    else:
        form = await request.form()
        link_req = GuardianLinkRequest(
            parent_id=int(form.get("parent_id", 0)),
            relationship_type=GuardianRelationshipType(str(form.get("relationship_type", "MOTHER"))),
            can_dropoff=bool(form.get("can_dropoff")),
            can_pickup=bool(form.get("can_pickup")),
            restrictions_note=str(form.get("restrictions_note", "")) or None
        )

    link = GuardianService.link_guardian(
        db=db,
        school_id=current_user.school_id,
        student_id=student_id,
        actor_user_id=current_user.id,
        data=link_req,
        client_ip=client_ip
    )

    if is_json:
        return {"status": "success", "link_id": link.id}

    return RedirectResponse(url=f"/admin/students/{student_id}", status_code=303)


@router.post("/guardians/{link_id}/toggle-pickup")
def toggle_guardian_pickup(
    link_id: int,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN))
):
    """Toggle pickup authorization for a linked guardian."""
    client_ip = request.client.host if request.client else "127.0.0.1"
    link = db.query(Student).join(Student.guardian_links).filter(
        Student.school_id == current_user.school_id
    ).first()

    # Find the specific link
    target_link = db.query(Student.guardian_links.property.mapper.class_).filter_by(
        id=link_id,
        school_id=current_user.school_id
    ).first()

    if not target_link:
        raise HTTPException(status_code=404, detail="Guardian link not found in your school.")

    new_pickup_state = not target_link.can_pickup
    update_req = GuardianLinkUpdateRequest(
        can_dropoff=target_link.can_dropoff,
        can_pickup=new_pickup_state,
        is_active=target_link.is_active,
        restrictions_note="Pickup authorization revoked by admin" if not new_pickup_state else None
    )

    GuardianService.update_guardian_authorization(
        db=db,
        school_id=current_user.school_id,
        link_id=link_id,
        actor_user_id=current_user.id,
        data=update_req,
        client_ip=client_ip
    )

    return RedirectResponse(url=f"/admin/students/{target_link.student_id}", status_code=303)


# ==========================================
# 4B. Guardians Management Directory & Profiles
# ==========================================

@router.get("/guardians")
def list_guardians(
    request: Request,
    message: Optional[str] = None,
    error: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN, UserRole.STAFF))
):
    """List guardians and linked children for school administration."""
    school_id = current_user.school_id
    guardians = GuardianService.list_guardians_for_school(db, school_id)
    students = StudentService.list_students(db, school_id, is_active=True)
    guardian_requests = GuardianService.list_guardian_requests_for_school(db, school_id)
    pending_requests_count = sum(1 for r in guardian_requests if r.status == "PENDING")

    is_json = request.headers.get("accept", "").startswith("application/json")
    if is_json:
        return guardians

    return templates.TemplateResponse(
        request=request,
        name="admin/guardians_list.html",
        context={
            "request": request,
            "current_user": current_user,
            "guardians": guardians,
            "students": students,
            "guardian_requests": guardian_requests,
            "pending_requests_count": pending_requests_count,
            "relationship_types": list(GuardianRelationshipType),
            "is_operational": current_user.school.is_operational if current_user.school else True,
            "message": message,
            "error": error
        }
    )


@router.get("/guardians/requests")
@router.get("/guardian-requests")
def list_guardian_requests_page(
    request: Request,
    status: Optional[str] = None,
    message: Optional[str] = None,
    error: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN, UserRole.STAFF))
):
    """Dedicated management page for Parent Requests for New Guardians."""
    school_id = current_user.school_id
    all_requests = GuardianService.list_guardian_requests_for_school(db, school_id)
    pending_count = sum(1 for r in all_requests if r.status == "PENDING")
    approved_count = sum(1 for r in all_requests if r.status == "APPROVED")
    rejected_count = sum(1 for r in all_requests if r.status == "REJECTED")

    if status and status.upper() in ("PENDING", "APPROVED", "REJECTED"):
        filtered_requests = [r for r in all_requests if r.status == status.upper()]
    else:
        filtered_requests = all_requests

    is_json = request.headers.get("accept", "").startswith("application/json")
    if is_json:
        return [
            {
                "id": r.id,
                "student_id": r.student_id,
                "student_name": r.student.full_name if r.student else "",
                "first_name": r.first_name,
                "last_name": r.last_name,
                "full_name": r.full_name,
                "email": r.email,
                "phone_number": r.phone_number,
                "relationship_type": r.relationship_type,
                "photo_url": r.photo_url,
                "can_pickup": r.can_pickup,
                "can_dropoff": r.can_dropoff,
                "status": r.status,
                "created_at": r.created_at.isoformat() if r.created_at else None,
                "requesting_parent_name": r.requesting_parent.full_name if r.requesting_parent else "",
                "requesting_parent_phone": r.requesting_parent.phone_number if r.requesting_parent else "",
                "rejection_reason": r.rejection_reason
            }
            for r in filtered_requests
        ]

    return templates.TemplateResponse(
        request=request,
        name="admin/guardian_requests.html",
        context={
            "request": request,
            "current_user": current_user,
            "guardian_requests": filtered_requests,
            "all_requests": all_requests,
            "pending_requests_count": pending_count,
            "approved_requests_count": approved_count,
            "rejected_requests_count": rejected_count,
            "current_status_filter": (status.upper() if status else ""),
            "is_operational": current_user.school.is_operational if current_user.school else True,
            "message": message,
            "error": error
        }
    )


@router.post("/guardians/create")
async def create_guardian_route(
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN))
):
    """Create a new guardian and optionally link one or multiple enrolled students."""
    client_ip = request.client.host if request.client else "127.0.0.1"
    is_json = request.headers.get("content-type", "").startswith("application/json") or request.headers.get("accept", "").startswith("application/json")

    if current_user.school and not current_user.school.is_operational:
        msg = "Your school account or subscription is currently inactive or suspended. Registering guardians is disabled."
        if is_json:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=msg)
        return RedirectResponse(
            url=f"/admin/guardians?error={quote_plus(msg)}",
            status_code=status.HTTP_303_SEE_OTHER
        )

    target_student_ids: List[int] = []

    if request.headers.get("content-type", "").startswith("application/json"):
        data = await request.json()
        first_name = data.get("first_name", "")
        last_name = data.get("last_name", "")
        email = data.get("email", "")
        username = data.get("username")
        password = data.get("password", "")
        phone_number = data.get("phone_number")
        address = data.get("address")
        emergency_contact_phone = data.get("emergency_contact_phone")
        identification_number = data.get("identification_number")

        raw_student_ids = data.get("student_ids")
        if isinstance(raw_student_ids, list):
            for x in raw_student_ids:
                if str(x).isdigit() and int(x) > 0 and int(x) not in target_student_ids:
                    target_student_ids.append(int(x))
        elif raw_student_ids and str(raw_student_ids).isdigit() and int(raw_student_ids) > 0:
            target_student_ids.append(int(raw_student_ids))

        raw_student_id = data.get("student_id")
        if raw_student_id is not None:
            if isinstance(raw_student_id, list):
                for x in raw_student_id:
                    if str(x).isdigit() and int(x) > 0 and int(x) not in target_student_ids:
                        target_student_ids.append(int(x))
            elif str(raw_student_id).isdigit() and int(raw_student_id) > 0:
                sid = int(raw_student_id)
                if sid not in target_student_ids:
                    target_student_ids.append(sid)

        relationship_str = data.get("relationship_type", "MOTHER")
        can_pickup = bool(data.get("can_pickup", True))
        can_dropoff = bool(data.get("can_dropoff", True))
        photo_url = data.get("photo_url")
    else:
        form = await request.form()
        first_name = form.get("first_name", "")
        last_name = form.get("last_name", "")
        email = form.get("email", "")
        username = form.get("username") or None
        password = form.get("password", "")
        phone_number = form.get("phone_number") or None
        address = form.get("address") or None
        emergency_contact_phone = form.get("emergency_contact_phone") or None
        identification_number = form.get("identification_number") or None

        raw_entries = form.getlist("student_ids") or form.getlist("student_id")
        for entry in raw_entries:
            for part in str(entry).split(","):
                part_clean = part.strip()
                if part_clean.isdigit() and int(part_clean) > 0:
                    sid = int(part_clean)
                    if sid not in target_student_ids:
                        target_student_ids.append(sid)

        relationship_str = form.get("relationship_type", "MOTHER")
        can_pickup = form.get("can_pickup") in ("true", "True", "on", "1", True)
        can_dropoff = form.get("can_dropoff") in ("true", "True", "on", "1", True)

        photo_file = form.get("photo")
        photo_url = None
        if photo_file and getattr(photo_file, "filename", None):
            photo_url, upload_err = await GuardianService.save_uploaded_guardian_photo(
                photo_file,
                prefix=f"{first_name}_{last_name}".strip("_") or "guardian"
            )
            if upload_err:
                return RedirectResponse(url=f"/admin/guardians?error={quote_plus(upload_err)}", status_code=303)
        elif form.get("photo_url"):
            photo_url = str(form.get("photo_url")).strip() or None

        if not photo_url:
            return RedirectResponse(
                url=f"/admin/guardians?error={quote_plus('Guardian photograph is required. Please upload a clear photo.')}",
                status_code=303
            )

    try:
        rel_type = GuardianRelationshipType(relationship_str)
    except Exception:
        rel_type = GuardianRelationshipType.MOTHER

    parent_prof, err = GuardianService.create_guardian(
        db=db,
        school_id=current_user.school_id,
        actor_user_id=current_user.id,
        first_name=first_name,
        last_name=last_name,
        email=email,
        password=password,
        username=username,
        phone_number=phone_number,
        address=address,
        emergency_contact_phone=emergency_contact_phone,
        identification_number=identification_number,
        student_id=target_student_ids[0] if target_student_ids else None,
        student_ids=target_student_ids,
        relationship_type=rel_type,
        photo_url=photo_url,
        can_pickup=can_pickup,
        can_dropoff=can_dropoff,
        client_ip=client_ip
    )

    if err:
        if is_json:
            return JSONResponse(status_code=400, content={"detail": err})
        return RedirectResponse(url=f"/admin/guardians?error={quote_plus(err)}", status_code=303)

    if target_student_ids and len(target_student_ids) > 1:
        success_msg = f"Guardian registered and {len(target_student_ids)} students linked successfully."
    else:
        success_msg = "Guardian registered successfully."

    if is_json:
        return {"status": "success", "guardian_id": parent_prof.id, "message": success_msg, "linked_student_ids": target_student_ids}

    return RedirectResponse(url=f"/admin/guardians?message={quote_plus(success_msg)}", status_code=303)


@router.get("/guardians/{parent_id}")
def get_guardian_route(
    parent_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN, UserRole.STAFF))
):
    """Fetch guardian profile and linked children details."""
    details = GuardianService.get_guardian_details(db, current_user.school_id, parent_id)
    if not details:
        raise HTTPException(status_code=404, detail="Guardian not found in your school.")
    return details


@router.post("/guardians/{parent_id}/edit")
async def edit_guardian_route(
    parent_id: int,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN))
):
    """Update guardian contact information, address, and active state."""
    client_ip = request.client.host if request.client else "127.0.0.1"
    is_json = request.headers.get("content-type", "").startswith("application/json") or request.headers.get("accept", "").startswith("application/json")

    if request.headers.get("content-type", "").startswith("application/json"):
        data = await request.json()
        first_name = data.get("first_name", "")
        last_name = data.get("last_name", "")
        email = data.get("email", "")
        username = data.get("username")
        password = data.get("password")
        phone_number = data.get("phone_number")
        address = data.get("address")
        emergency_contact_phone = data.get("emergency_contact_phone")
        identification_number = data.get("identification_number")
        is_active = bool(data.get("is_active", True))
        photo_url = data.get("photo_url")
    else:
        form = await request.form()
        first_name = form.get("first_name", "")
        last_name = form.get("last_name", "")
        email = form.get("email", "")
        username = form.get("username") or None
        password = form.get("password") or None
        phone_number = form.get("phone_number") or None
        address = form.get("address") or None
        emergency_contact_phone = form.get("emergency_contact_phone") or None
        identification_number = form.get("identification_number") or None
        is_active = form.get("is_active") in ("true", "True", "on", "1", True)

        photo_file = form.get("photo")
        photo_url = None
        if photo_file and getattr(photo_file, "filename", None):
            photo_url, upload_err = await GuardianService.save_uploaded_guardian_photo(
                photo_file,
                prefix=f"{first_name}_{last_name}".strip("_") or "guardian"
            )
            if upload_err:
                return RedirectResponse(url=f"/admin/guardians?error={quote_plus(upload_err)}", status_code=303)
        elif form.get("photo_url"):
            photo_url = str(form.get("photo_url")).strip() or None

    parent_prof, err = GuardianService.update_guardian(
        db=db,
        school_id=current_user.school_id,
        parent_id=parent_id,
        actor_user_id=current_user.id,
        first_name=first_name,
        last_name=last_name,
        email=email,
        username=username,
        password=password,
        phone_number=phone_number,
        address=address,
        emergency_contact_phone=emergency_contact_phone,
        identification_number=identification_number,
        photo_url=photo_url,
        is_active=is_active,
        client_ip=client_ip
    )

    if err:
        if is_json:
            return JSONResponse(status_code=400, content={"detail": err})
        return RedirectResponse(url=f"/admin/guardians?error={quote_plus(err)}", status_code=303)

    if is_json:
        return {"status": "success", "guardian_id": parent_prof.id, "message": "Guardian updated successfully."}

    return RedirectResponse(url="/admin/guardians?message=Guardian+details+updated+successfully.", status_code=303)


@router.post("/guardians/{parent_id}/delete")
def delete_guardian_route(
    parent_id: int,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN))
):
    """Delete or unlink a guardian and revoke all associated active QR passes."""
    client_ip = request.client.host if request.client else "127.0.0.1"
    is_json = request.headers.get("content-type", "").startswith("application/json") or request.headers.get("accept", "").startswith("application/json")

    success, msg = GuardianService.delete_guardian(
        db=db,
        school_id=current_user.school_id,
        parent_id=parent_id,
        actor_user_id=current_user.id,
        client_ip=client_ip
    )

    if not success:
        if is_json:
            return JSONResponse(status_code=400, content={"detail": msg})
        return RedirectResponse(url=f"/admin/guardians?error={quote_plus(msg)}", status_code=303)

    if is_json:
        return {"status": "success", "message": msg}

    return RedirectResponse(url=f"/admin/guardians?message={quote_plus(msg)}", status_code=303)


@router.post("/guardians/{parent_id}/link-child")
async def link_child_to_guardian_route(
    parent_id: int,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN))
):
    """Link one or more enrolled students to an existing guardian."""
    client_ip = request.client.host if request.client else "127.0.0.1"
    is_json = request.headers.get("content-type", "").startswith("application/json") or request.headers.get("accept", "").startswith("application/json")

    if current_user.school and not current_user.school.is_operational:
        msg = "Your school account or subscription is currently inactive or suspended. Linking students to guardians is disabled."
        if is_json:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=msg)
        return RedirectResponse(
            url=f"/admin/guardians?error={quote_plus(msg)}",
            status_code=status.HTTP_303_SEE_OTHER
        )

    target_student_ids: List[int] = []

    if request.headers.get("content-type", "").startswith("application/json"):
        data = await request.json()
        raw_student_ids = data.get("student_ids")
        if isinstance(raw_student_ids, list):
            for x in raw_student_ids:
                if str(x).isdigit() and int(x) > 0 and int(x) not in target_student_ids:
                    target_student_ids.append(int(x))
        elif raw_student_ids and str(raw_student_ids).isdigit() and int(raw_student_ids) > 0:
            target_student_ids.append(int(raw_student_ids))

        raw_student_id = data.get("student_id")
        if raw_student_id is not None:
            if isinstance(raw_student_id, list):
                for x in raw_student_id:
                    if str(x).isdigit() and int(x) > 0 and int(x) not in target_student_ids:
                        target_student_ids.append(int(x))
            elif str(raw_student_id).isdigit() and int(raw_student_id) > 0:
                sid = int(raw_student_id)
                if sid not in target_student_ids:
                    target_student_ids.append(sid)

        relationship_str = data.get("relationship_type", "MOTHER")
        can_pickup = bool(data.get("can_pickup", True))
        can_dropoff = bool(data.get("can_dropoff", True))
        restrictions_note = data.get("restrictions_note")
    else:
        form = await request.form()
        raw_entries = form.getlist("student_ids") or form.getlist("student_id")
        for entry in raw_entries:
            for part in str(entry).split(","):
                part_clean = part.strip()
                if part_clean.isdigit() and int(part_clean) > 0:
                    sid = int(part_clean)
                    if sid not in target_student_ids:
                        target_student_ids.append(sid)

        relationship_str = form.get("relationship_type", "MOTHER")
        can_pickup = form.get("can_pickup") in ("true", "True", "on", "1", True)
        can_dropoff = form.get("can_dropoff") in ("true", "True", "on", "1", True)
        restrictions_note = form.get("restrictions_note") or None

    try:
        rel_type = GuardianRelationshipType(relationship_str)
    except Exception:
        rel_type = GuardianRelationshipType.MOTHER

    if not target_student_ids:
        msg = "Please select at least one student to link to this guardian."
        if is_json:
            return JSONResponse(status_code=400, content={"detail": msg})
        return RedirectResponse(url=f"/admin/guardians?error={quote_plus(msg)}", status_code=303)

    success, msg, newly_linked_ids = GuardianService.link_children_to_guardian(
        db=db,
        school_id=current_user.school_id,
        parent_id=parent_id,
        student_ids=target_student_ids,
        relationship_type=rel_type,
        can_pickup=can_pickup,
        can_dropoff=can_dropoff,
        restrictions_note=restrictions_note,
        actor_user_id=current_user.id,
        client_ip=client_ip
    )

    if not success:
        if is_json:
            return JSONResponse(status_code=400, content={"detail": msg})
        return RedirectResponse(url=f"/admin/guardians?error={quote_plus(msg)}", status_code=303)

    if is_json:
        return {"status": "success", "message": msg, "linked_student_ids": newly_linked_ids}

    return RedirectResponse(url=f"/admin/guardians?message={quote_plus(msg)}", status_code=303)


@router.post("/guardians/{parent_id}/unlink-child/{link_id}")
def unlink_child_from_guardian_route(
    parent_id: int,
    link_id: int,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN))
):
    """Unlink a student from a guardian and revoke any active QR passes."""
    client_ip = request.client.host if request.client else "127.0.0.1"
    is_json = request.headers.get("content-type", "").startswith("application/json") or request.headers.get("accept", "").startswith("application/json")

    success, msg = GuardianService.unlink_child_from_guardian(
        db=db,
        school_id=current_user.school_id,
        link_id=link_id,
        actor_user_id=current_user.id,
        client_ip=client_ip
    )

    if not success:
        if is_json:
            return JSONResponse(status_code=400, content={"detail": msg})
        return RedirectResponse(url=f"/admin/guardians?error={quote_plus(msg)}", status_code=303)

    if is_json:
        return {"status": "success", "message": msg}

    return RedirectResponse(url=f"/admin/guardians?message={quote_plus(msg)}", status_code=303)


@router.post("/guardians/requests/{request_id}/approve")
def approve_guardian_request_route(
    request_id: int,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN))
):
    """School Administrator approves a parent's request to add a new guardian."""
    client_ip = request.client.host if request.client else "127.0.0.1"
    is_json = request.headers.get("accept", "").startswith("application/json") or request.headers.get("content-type", "").startswith("application/json")

    return_to = request.query_params.get("return_to")
    if not return_to:
        referer = request.headers.get("referer", "")
        if "/admin/guardians/requests" in referer or "/admin/guardian-requests" in referer:
            return_to = "/admin/guardians/requests"
        else:
            return_to = "/admin/guardians"

    if current_user.school and not current_user.school.is_operational:
        msg = "Your school account or subscription is currently inactive or suspended. Approving guardian requests is disabled."
        if is_json:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=msg)
        return RedirectResponse(url=f"{return_to}?error={quote_plus(msg)}", status_code=status.HTTP_303_SEE_OTHER)

    req_obj, err = GuardianService.approve_guardian_request(
        db=db,
        school_id=current_user.school_id,
        request_id=request_id,
        reviewer_user_id=current_user.id,
        client_ip=client_ip
    )

    if err:
        if is_json:
            return JSONResponse(status_code=400, content={"detail": err})
        return RedirectResponse(url=f"{return_to}?error={quote_plus(err)}", status_code=303)

    msg = f"Guardian request for {req_obj.full_name} approved! Account activated and portal access granted."
    if is_json:
        return {"status": "success", "message": msg, "request_id": req_obj.id}
    return RedirectResponse(url=f"{return_to}?message={quote_plus(msg)}", status_code=303)


@router.post("/guardians/requests/{request_id}/reject")
async def reject_guardian_request_route(
    request_id: int,
    request: Request,
    reason: Optional[str] = Form(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN))
):
    """School Administrator declines a parent's request to add a new guardian."""
    is_json = request.headers.get("accept", "").startswith("application/json") or request.headers.get("content-type", "").startswith("application/json")

    return_to = request.query_params.get("return_to")
    if not return_to:
        referer = request.headers.get("referer", "")
        if "/admin/guardians/requests" in referer or "/admin/guardian-requests" in referer:
            return_to = "/admin/guardians/requests"
        else:
            return_to = "/admin/guardians"

    if is_json and not reason:
        try:
            body = await request.json()
            reason = body.get("reason")
        except Exception:
            pass

    req_obj, err = GuardianService.reject_guardian_request(
        db=db,
        school_id=current_user.school_id,
        request_id=request_id,
        reviewer_user_id=current_user.id,
        reason=reason
    )

    if err:
        if is_json:
            return JSONResponse(status_code=400, content={"detail": err})
        return RedirectResponse(url=f"{return_to}?error={quote_plus(err)}", status_code=303)

    msg = f"Guardian request for {req_obj.full_name} has been rejected."
    if is_json:
        return {"status": "success", "message": msg, "request_id": req_obj.id}
    return RedirectResponse(url=f"{return_to}?message={quote_plus(msg)}", status_code=303)


# ==========================================
# 5. CSV Export with Formula Injection Protection
# ==========================================

@router.get("/students/export/csv")
def export_students_csv(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN))
):
    """Export school student directory as CSV with formula injection sanitization."""
    csv_content = StudentService.export_students_csv(db, current_user.school_id)
    filename = f"students_school_{current_user.school_id}_{today_lagos().isoformat()}.csv"
    return Response(
        content=csv_content,
        media_type="text/csv",
        headers={"Content-Disposition": f"attachment; filename={filename}"}
    )


@router.get("/students/import/template")
def download_student_csv_template(
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN))
):
    """Download demo CSV template with sample data for bulk student import."""
    csv_content = StudentService.generate_sample_csv_template()
    return Response(
        content=csv_content,
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="demo_students_import.csv"'}
    )


@router.post("/students/import/csv")
async def import_students_csv(
    request: Request,
    file: UploadFile = File(...),
    auto_create_classes: bool = Form(True),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN))
):
    """Upload and bulk import students from a CSV file."""
    client_ip = request.client.host if request.client else "127.0.0.1"
    is_json = request.headers.get("accept", "").startswith("application/json") or \
              request.headers.get("content-type", "").startswith("application/json")

    if current_user.school and not current_user.school.is_operational:
        msg = "Your subscription plan has expired. You need to subscribe again to import students."
        if is_json:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=msg)
        return RedirectResponse(
            url=f"/admin/students?error={quote_plus('Your subscription plan has expired and you need to subscribe again.')}",
            status_code=status.HTTP_303_SEE_OTHER
        )

    # Read uploaded file bytes
    file_bytes = await file.read()

    try:
        result = await run_in_threadpool(
            StudentService.import_students_csv,
            db=db,
            school_id=current_user.school_id,
            actor_user_id=current_user.id,
            file_bytes=file_bytes,
            auto_create_classes=auto_create_classes,
            client_ip=client_ip,
        )
    except HTTPException as e:
        if is_json:
            raise e
        return RedirectResponse(
            url=f"/admin/students?error={quote_plus(e.detail)}",
            status_code=303
        )
    except Exception as e:
        if is_json:
            raise HTTPException(status_code=400, detail=str(e))
        return RedirectResponse(
            url=f"/admin/students?error={quote_plus(f'Failed to process file: {str(e)}')}",
            status_code=303
        )

    if is_json:
        return result

    return RedirectResponse(
        url=f"/admin/students?message={quote_plus(result['message'])}",
        status_code=303
    )


# ==========================================
# 6. Cross-School Tenant Verification API
# ==========================================

@router.get("/schools/{school_id}/students")
def get_school_students_api(
    school_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN, UserRole.STAFF))
):
    """
    Tenant-protected API returning students strictly for the authorized school.
    Verifies that cross-tenant access is rejected with 403 Forbidden.
    """
    verify_school_access(school_id, current_user)
    students = StudentService.list_students(db, school_id)
    return [
        {
            "id": s.id,
            "admission_number": s.admission_number,
            "name": s.full_name,
            "school_id": s.school_id
        }
        for s in students
    ]


# ==========================================
# 7. Attendance & Pickup Reports
# ==========================================

@router.get("/reports/attendance")
def attendance_report_page(
    request: Request,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    class_id: Optional[str] = None,
    status: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN))
):
    """View gate arrival attendance reports with date, class, and campus presence status filtering."""
    parsed_start = date.fromisoformat(start_date) if start_date else today_lagos()
    parsed_end = date.fromisoformat(end_date) if end_date else parsed_start
    parsed_class_id = int(str(class_id).strip()) if class_id and str(class_id).strip().isdigit() else None
    parsed_status = str(status).strip() if status and str(status).strip() else None

    report = ReportingService.get_attendance_report(
        db=db,
        school_id=current_user.school_id,
        start_date=parsed_start,
        end_date=parsed_end,
        class_id=parsed_class_id,
        status=parsed_status
    )
    classes = db.query(ClassGroup).filter(ClassGroup.school_id == current_user.school_id).all()

    is_json = request.headers.get("accept", "").startswith("application/json")
    if is_json:
        return {
            "start_date": str(parsed_start),
            "end_date": str(parsed_end),
            "selected_status": parsed_status,
            "total_arrivals": report["total_arrivals"],
            "on_campus_count": report["on_campus_count"],
            "picked_up_count": report["picked_up_count"],
            "records_count": len(report["records"]),
            "records": [
                {
                    "id": r.id,
                    "student_id": r.student_id,
                    "student_name": r.student.full_name,
                    "admission_number": r.student.admission_number,
                    "class_name": r.student.class_group.name if r.student.class_group else None,
                    "status": r.status.value if hasattr(r.status, "value") else str(r.status),
                    "arrival_date": str(r.arrival_date),
                    "arrival_time": format_lagos(r.arrival_time, "%I:%M:%S %p"),
                    "guardians": [
                        {
                            "parent_id": link.parent_id,
                            "full_name": link.parent.user.full_name,
                            "relationship": link.relationship_type.value if hasattr(link.relationship_type, "value") else str(link.relationship_type),
                            "phone_number": link.parent.user.phone_number,
                            "profile_url": f"/admin/students/{r.student_id}#guardians",
                        }
                        for link in (r.student.guardian_links if r.student else [])
                        if link.is_active and link.parent and link.parent.user
                    ],
                }
                for r in report["records"]
            ]
        }

    return templates.TemplateResponse(
        request=request,
        name="admin/reports_attendance.html",
        context={
            "current_user": current_user,
            "report": report,
            "classes": classes,
            "start_date": str(parsed_start),
            "end_date": str(parsed_end),
            "selected_class_id": parsed_class_id,
            "selected_status": parsed_status
        }
    )


@router.get("/reports/attendance/export/csv")
def export_attendance_csv(
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    class_id: Optional[str] = None,
    status: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN))
):
    """Download attendance history CSV report with formula injection escaping."""
    parsed_start = date.fromisoformat(start_date) if start_date else today_lagos()
    parsed_end = date.fromisoformat(end_date) if end_date else parsed_start
    parsed_class_id = int(str(class_id).strip()) if class_id and str(class_id).strip().isdigit() else None
    parsed_status = str(status).strip() if status and str(status).strip() else None

    csv_data = ReportingService.export_attendance_csv(
        db=db,
        school_id=current_user.school_id,
        start_date=parsed_start,
        end_date=parsed_end,
        class_id=parsed_class_id,
        status=parsed_status
    )
    status_suffix = f"_{parsed_status.lower()}" if parsed_status else ""
    filename = f"attendance_report_{parsed_start}_{parsed_end}{status_suffix}.csv"
    return Response(
        content=csv_data,
        media_type="text/csv",
        headers={"Content-Disposition": f"attachment; filename={filename}"}
    )


@router.get("/reports/pickups")
def pickups_report_page(
    request: Request,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN))
):
    """View verified departure and pickup reports with collector audit."""
    parsed_start = date.fromisoformat(start_date) if start_date else today_lagos()
    parsed_end = date.fromisoformat(end_date) if end_date else parsed_start

    pickups = ReportingService.get_pickups_report(
        db=db,
        school_id=current_user.school_id,
        start_date=parsed_start,
        end_date=parsed_end
    )

    is_json = request.headers.get("accept", "").startswith("application/json")
    if is_json:
        return {
            "start_date": str(parsed_start),
            "end_date": str(parsed_end),
            "total_pickups": len(pickups)
        }

    return templates.TemplateResponse(
        request=request,
        name="admin/reports_pickups.html",
        context={
            "current_user": current_user,
            "pickups": pickups,
            "start_date": str(parsed_start),
            "end_date": str(parsed_end)
        }
    )


@router.get("/reports/pickups/export/csv")
def export_pickups_csv(
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN))
):
    """Download verified pickup history CSV report."""
    parsed_start = date.fromisoformat(start_date) if start_date else today_lagos()
    parsed_end = date.fromisoformat(end_date) if end_date else parsed_start

    csv_data = ReportingService.export_pickups_csv(
        db=db,
        school_id=current_user.school_id,
        start_date=parsed_start,
        end_date=parsed_end
    )
    filename = f"pickups_report_{parsed_start}_{parsed_end}.csv"
    return Response(
        content=csv_data,
        media_type="text/csv",
        headers={"Content-Disposition": f"attachment; filename={filename}"}
    )


# ==========================================
# 8. Staff Management
# ==========================================

@router.get("/staff")
def list_staff_page(
    request: Request,
    message: Optional[str] = None,
    error: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN))
):
    """View all staff and gate operator accounts for this school with optional classroom release alert assignments."""
    staff_members = StaffService.list_school_staff(db, current_user.school_id)
    classes = db.query(ClassGroup).filter(ClassGroup.school_id == current_user.school_id).order_by(ClassGroup.name).all()

    is_json = request.headers.get("accept", "").startswith("application/json")
    if is_json:
        return [
            {
                "id": u.id,
                "email": u.email,
                "full_name": u.full_name,
                "role": u.role.value if hasattr(u.role, "value") else str(u.role),
                "is_active": u.is_active,
                "assigned_class_id": u.staff_profile.assigned_class_id if u.staff_profile else None,
                "assigned_class_name": u.staff_profile.assigned_class.name if (u.staff_profile and u.staff_profile.assigned_class) else None,
                "assigned_class_ids": u.staff_profile.assigned_class_ids if u.staff_profile else [],
                "assigned_class_names": u.staff_profile.assigned_classes_names if u.staff_profile else [],
                "assigned_classes_display": u.staff_profile.assigned_classes_display if u.staff_profile else "General / Gate",
                "photo_url": u.staff_profile.photo_url if u.staff_profile else None
            }
            for u in staff_members
        ]

    return templates.TemplateResponse(
        request=request,
        name="admin/staff_list.html",
        context={
            "current_user": current_user,
            "staff_members": staff_members,
            "classes": classes,
            "is_operational": current_user.school.is_operational if current_user.school else True,
            "message": message,
            "error": error
        }
    )


@router.post("/staff/create")
async def create_staff_account(
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN))
):
    """Create a new staff or admin user account for this school with single or multiple class assignments."""
    is_json = request.headers.get("accept", "").startswith("application/json") or \
              request.headers.get("content-type", "").startswith("application/json")

    if current_user.school and not current_user.school.is_operational:
        msg = "Your subscription plan has expired. You need to subscribe again to add staff."
        if is_json:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=msg)
        return RedirectResponse(
            url=f"/admin/staff?error={quote_plus('Your subscription plan has expired and you need to subscribe again.')}",
            status_code=status.HTTP_303_SEE_OTHER
        )

    client_ip = request.client.host if request.client else "127.0.0.1"

    assigned_class_ids: List[int] = []
    photo_url: Optional[str] = None

    if request.headers.get("content-type", "").startswith("application/json"):
        payload = await request.json()
        email = str(payload.get("email", "")).strip()
        password = str(payload.get("password", "")).strip()
        first_name = str(payload.get("first_name", "")).strip()
        last_name = str(payload.get("last_name", "")).strip()
        phone_number = str(payload.get("phone_number", "")).strip() or None
        role_str = str(payload.get("role", "STAFF"))
        photo_url = str(payload.get("photo_url", "")).strip() or None
        raw_ids = payload.get("assigned_class_ids")
        if raw_ids and isinstance(raw_ids, list):
            assigned_class_ids = [int(x) for x in raw_ids if str(x).strip().isdigit()]
        elif payload.get("assigned_class_id"):
            raw_id = str(payload.get("assigned_class_id")).strip()
            if raw_id.isdigit():
                assigned_class_ids = [int(raw_id)]
    else:
        form = await request.form()
        email = str(form.get("email", "")).strip()
        password = str(form.get("password", "")).strip()
        first_name = str(form.get("first_name", "")).strip()
        last_name = str(form.get("last_name", "")).strip()
        phone_number = str(form.get("phone_number", "")).strip() or None
        role_str = str(form.get("role", "STAFF"))
        form_ids = form.getlist("assigned_class_ids")
        if form_ids:
            assigned_class_ids = [int(x) for x in form_ids if str(x).strip().isdigit()]
        elif form.get("assigned_class_id"):
            raw_id = str(form.get("assigned_class_id")).strip()
            if raw_id.isdigit():
                assigned_class_ids = [int(raw_id)]

        photo_file = form.get("photo")
        if photo_file and hasattr(photo_file, "filename") and photo_file.filename:
            saved_photo, upload_err = await StaffService.save_uploaded_staff_photo(
                photo_file, prefix=f"{first_name}_{last_name}"
            )
            if upload_err:
                if is_json:
                    raise HTTPException(status_code=400, detail=upload_err)
                return RedirectResponse(url=f"/admin/staff?error={quote_plus(upload_err)}", status_code=303)
            photo_url = saved_photo

    role = UserRole(role_str)
    primary_class_id = assigned_class_ids[0] if assigned_class_ids else None

    new_staff = StaffService.create_staff_user(
        db=db,
        school_id=current_user.school_id,
        creator_admin_id=current_user.id,
        email=email,
        password=password,
        first_name=first_name,
        last_name=last_name,
        phone_number=phone_number,
        role=role,
        assigned_class_id=primary_class_id,
        assigned_class_ids=assigned_class_ids,
        photo_url=photo_url,
        client_ip=client_ip
    )

    success_msg = f"Staff account {new_staff.full_name} created successfully."
    if is_json:
        return {
            "status": "success",
            "message": success_msg,
            "user_id": new_staff.id,
            "assigned_class_id": primary_class_id,
            "assigned_class_ids": assigned_class_ids,
            "photo_url": photo_url
        }

    return RedirectResponse(url=f"/admin/staff?message={quote_plus(success_msg)}", status_code=303)


@router.get("/staff/{user_id}")
def get_staff_detail_page(
    user_id: int,
    request: Request,
    message: Optional[str] = None,
    error: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN))
):
    """View full staff profile details, assigned classes, and operational gate scan records."""
    detail = StaffService.get_staff_profile_detail(db, current_user.school_id, user_id)
    if not detail:
        raise HTTPException(status_code=404, detail="Staff member not found in your school.")

    staff_user = detail["user"]
    staff_profile = detail["staff_profile"]

    is_json = request.headers.get("accept", "").startswith("application/json")
    if is_json:
        return {
            "id": staff_user.id,
            "school_id": staff_user.school_id,
            "email": staff_user.email,
            "first_name": staff_user.first_name,
            "last_name": staff_user.last_name,
            "full_name": staff_user.full_name,
            "phone_number": staff_user.phone_number,
            "role": staff_user.role.value if hasattr(staff_user.role, "value") else str(staff_user.role),
            "is_active": staff_user.is_active,
            "employee_id": staff_profile.employee_id,
            "department": staff_profile.department,
            "can_scan_qr": staff_profile.can_scan_qr,
            "can_manual_release": staff_profile.can_manual_release,
            "can_approve_emergency": staff_profile.can_approve_emergency,
            "assigned_class_id": staff_profile.assigned_class_id,
            "assigned_class_ids": staff_profile.assigned_class_ids,
            "assigned_class_names": staff_profile.assigned_classes_names,
            "photo_url": staff_profile.photo_url,
            "stats": detail["stats"]
        }

    return templates.TemplateResponse(
        request=request,
        name="admin/staff_detail.html",
        context={
            "current_user": current_user,
            "staff_user": staff_user,
            "staff_profile": staff_profile,
            "assigned_classes": detail["assigned_classes"],
            "assigned_class_ids": detail["assigned_class_ids"],
            "all_classes": detail["all_classes"],
            "stats": detail["stats"],
            "recent_arrivals": detail["recent_arrivals"],
            "recent_pickups": detail["recent_pickups"],
            "message": message,
            "error": error
        }
    )


@router.post("/staff/{user_id}/edit")
async def edit_staff_profile_endpoint(
    user_id: int,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN))
):
    """Edit personal info, role, department, permissions, photo, and multi-class assignments for a staff member."""
    is_json = request.headers.get("accept", "").startswith("application/json") or \
              request.headers.get("content-type", "").startswith("application/json")

    assigned_class_ids: Optional[List[int]] = None
    photo_url: Optional[str] = None
    remove_photo: bool = False

    if request.headers.get("content-type", "").startswith("application/json"):
        payload = await request.json()
        first_name = str(payload.get("first_name", "")).strip()
        last_name = str(payload.get("last_name", "")).strip()
        phone_number = str(payload.get("phone_number", "")).strip() or None
        role_str = payload.get("role")
        department = str(payload.get("department", "")).strip() or None
        employee_id = str(payload.get("employee_id", "")).strip() or None
        can_scan_qr = bool(payload.get("can_scan_qr", True))
        can_manual_release = bool(payload.get("can_manual_release", True))
        can_approve_emergency = bool(payload.get("can_approve_emergency", False))
        if "photo_url" in payload:
            photo_url = str(payload.get("photo_url") or "").strip() or None
        remove_photo = bool(payload.get("remove_photo", False))
        if "assigned_class_ids" in payload:
            raw_ids = payload.get("assigned_class_ids")
            if isinstance(raw_ids, list):
                assigned_class_ids = [int(x) for x in raw_ids if str(x).strip().isdigit()]
    else:
        form = await request.form()
        first_name = str(form.get("first_name", "")).strip()
        last_name = str(form.get("last_name", "")).strip()
        phone_number = str(form.get("phone_number", "")).strip() or None
        role_str = form.get("role")
        department = str(form.get("department", "")).strip() or None
        employee_id = str(form.get("employee_id", "")).strip() or None
        can_scan_qr = bool(form.get("can_scan_qr"))
        can_manual_release = bool(form.get("can_manual_release"))
        can_approve_emergency = bool(form.get("can_approve_emergency"))
        remove_photo = str(form.get("remove_photo", "")).strip() in ("1", "true", "True", "yes")

        photo_file = form.get("photo")
        if photo_file and hasattr(photo_file, "filename") and photo_file.filename:
            saved_photo, upload_err = await StaffService.save_uploaded_staff_photo(
                photo_file, prefix=f"{first_name}_{last_name}"
            )
            if upload_err:
                if is_json:
                    raise HTTPException(status_code=400, detail=upload_err)
                return RedirectResponse(url=f"/admin/staff/{user_id}?error={quote_plus(upload_err)}", status_code=303)
            photo_url = saved_photo

        form_ids = form.getlist("assigned_class_ids")
        if "has_class_selection" in form:
            assigned_class_ids = [int(x) for x in form_ids if str(x).strip().isdigit()]

    role = UserRole(role_str) if role_str else None

    updated_user = StaffService.update_staff_profile(
        db=db,
        school_id=current_user.school_id,
        target_user_id=user_id,
        first_name=first_name,
        last_name=last_name,
        phone_number=phone_number,
        role=role,
        department=department,
        employee_id=employee_id,
        can_scan_qr=can_scan_qr,
        can_manual_release=can_manual_release,
        can_approve_emergency=can_approve_emergency,
        assigned_class_ids=assigned_class_ids,
        photo_url=photo_url,
        remove_photo=remove_photo
    )

    msg = f"Profile for {updated_user.full_name} updated successfully."
    if is_json:
        return {
            "status": "success",
            "message": msg,
            "user_id": updated_user.id,
            "photo_url": updated_user.staff_profile.photo_url if updated_user.staff_profile else None
        }

    return RedirectResponse(url=f"/admin/staff/{user_id}?message={quote_plus(msg)}", status_code=303)


@router.post("/staff/{user_id}/photo")
async def update_staff_photo_endpoint(
    user_id: int,
    request: Request,
    photo: Optional[UploadFile] = File(None),
    remove_photo: bool = Form(False),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN))
):
    """Directly upload, replace, or remove a staff member's photograph."""
    is_json = request.headers.get("accept", "").startswith("application/json") or \
              request.headers.get("content-type", "").startswith("application/json")

    staff = db.query(User).filter(User.id == user_id, User.school_id == current_user.school_id).first()
    if not staff:
        raise HTTPException(status_code=404, detail="Staff account not found in your school.")

    new_photo_url: Optional[str] = None

    if request.headers.get("content-type", "").startswith("application/json"):
        payload = await request.json()
        remove_photo = bool(payload.get("remove_photo", False))
        if "photo_url" in payload:
            new_photo_url = str(payload.get("photo_url") or "").strip() or None
    else:
        if photo and photo.filename:
            saved_photo, upload_err = await StaffService.save_uploaded_staff_photo(
                photo, prefix=f"{staff.first_name}_{staff.last_name}"
            )
            if upload_err:
                if is_json:
                    raise HTTPException(status_code=400, detail=upload_err)
                return RedirectResponse(url=f"/admin/staff/{user_id}?error={quote_plus(upload_err)}", status_code=303)
            new_photo_url = saved_photo

    if not staff.staff_profile:
        staff.staff_profile = StaffProfile(user_id=staff.id)
        db.add(staff.staff_profile)
        db.flush()

    if remove_photo:
        staff.staff_profile.photo_url = None
        msg = f"Photograph removed for {staff.full_name}."
    elif new_photo_url is not None:
        staff.staff_profile.photo_url = new_photo_url
        msg = f"Photograph updated successfully for {staff.full_name}."
    else:
        msg = "No photograph changes were submitted."

    db.commit()
    db.refresh(staff)

    if is_json:
        return {
            "status": "success",
            "message": msg,
            "photo_url": staff.staff_profile.photo_url
        }

    return RedirectResponse(url=f"/admin/staff/{user_id}?message={quote_plus(msg)}", status_code=303)


@router.post("/staff/{user_id}/delete")
def delete_staff_account_endpoint(
    user_id: int,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN))
):
    """Delete or safely retire a staff member account."""
    is_json = request.headers.get("accept", "").startswith("application/json") or \
              request.headers.get("content-type", "").startswith("application/json")

    success, msg = StaffService.delete_staff_user(
        db=db,
        school_id=current_user.school_id,
        target_user_id=user_id,
        admin_user_id=current_user.id
    )

    if is_json:
        return {"status": "success" if success else "error", "message": msg}

    return RedirectResponse(url=f"/admin/staff?message={quote_plus(msg)}", status_code=303)


@router.post("/staff/{user_id}/assign-class")
async def assign_staff_class(
    user_id: int,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN))
):
    """Assign or reassign an existing staff member to one or multiple classes for receiving child release alerts."""
    is_json = request.headers.get("accept", "").startswith("application/json") or \
              request.headers.get("content-type", "").startswith("application/json")

    role_str = None
    phone_number = None
    assigned_class_ids: Optional[List[int]] = None
    assigned_class_id_raw = None

    if request.headers.get("content-type", "").startswith("application/json"):
        payload = await request.json()
        role_str = payload.get("role")
        phone_number = payload.get("phone_number")
        if "assigned_class_ids" in payload:
            raw_ids = payload.get("assigned_class_ids")
            if isinstance(raw_ids, list):
                assigned_class_ids = [int(x) for x in raw_ids if str(x).strip().isdigit()]
        elif "assigned_class_id" in payload:
            assigned_class_id_raw = payload.get("assigned_class_id")
    else:
        form = await request.form()
        role_str = form.get("role")
        phone_number = form.get("phone_number")
        form_ids = form.getlist("assigned_class_ids")
        if form_ids:
            assigned_class_ids = [int(x) for x in form_ids if str(x).strip().isdigit()]
        elif "has_class_selection" in form:
            assigned_class_ids = []
        elif "assigned_class_id" in form:
            assigned_class_id_raw = form.get("assigned_class_id")

    if assigned_class_ids is None:
        if assigned_class_id_raw is not None:
            raw_str = str(assigned_class_id_raw).strip()
            if raw_str.isdigit():
                assigned_class_ids = [int(raw_str)]
            else:
                assigned_class_ids = []
        else:
            assigned_class_ids = []

    parsed_class_id = assigned_class_ids[0] if assigned_class_ids else None
    role = UserRole(role_str) if role_str else None

    updated_user = StaffService.update_staff_assignment(
        db=db,
        school_id=current_user.school_id,
        target_user_id=user_id,
        assigned_class_id=parsed_class_id,
        assigned_class_ids=assigned_class_ids,
        role=role,
        phone_number=phone_number
    )

    class_names = [c.name for c in updated_user.staff_profile.assigned_classes_list]
    class_name = ", ".join(class_names) if class_names else "General / All Classes"
    msg = f"Assigned {updated_user.full_name} to {class_name} for release alerts."

    if is_json:
        return {
            "status": "success",
            "message": msg,
            "user_id": updated_user.id,
            "assigned_class_id": parsed_class_id,
            "assigned_class_ids": assigned_class_ids,
            "assigned_class_name": class_name,
            "assigned_class_names": class_names
        }

    referer = request.headers.get("referer", "")
    if f"/admin/staff/{user_id}" in referer:
        return RedirectResponse(url=f"/admin/staff/{user_id}?message={quote_plus(msg)}", status_code=303)

    return RedirectResponse(url=f"/admin/staff?message={quote_plus(msg)}", status_code=303)


@router.post("/staff/{user_id}/toggle-active")
def toggle_staff_active_status(
    user_id: int,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN))
):
    """Activate or deactivate a staff member."""
    client_ip = request.client.host if request.client else "127.0.0.1"
    StaffService.toggle_staff_status(
        db=db,
        school_id=current_user.school_id,
        target_user_id=user_id,
        admin_user_id=current_user.id,
        client_ip=client_ip
    )

    is_json = request.headers.get("accept", "").startswith("application/json")
    if is_json:
        return {"status": "success"}

    referer = request.headers.get("referer", "")
    if f"/admin/staff/{user_id}" in referer:
        return RedirectResponse(url=f"/admin/staff/{user_id}?message={quote_plus('Staff status updated successfully.')}", status_code=303)

    return RedirectResponse(url="/admin/staff", status_code=303)


@router.get("/classroom-alerts")
def admin_classroom_alerts_alias(
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN))
):
    """Direct alias to Classroom Dispatch & Arrival Alerts Terminal for School Admin."""
    return RedirectResponse(url="/staff/classroom-alerts", status_code=303)


@router.get("/teacher-dashboard")
@router.get("/class-dashboard")
def admin_teacher_dashboard_alias(
    class_id: Optional[str] = None,
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN))
):
    """Direct alias to Class Teacher Dashboard for School Admin."""
    qs = f"?class_id={quote_plus(str(class_id))}" if class_id else ""
    return RedirectResponse(url=f"/staff/teacher-dashboard{qs}", status_code=303)


# ==========================================
# 11. Staff Bulk Import & Export
# ==========================================

@router.get("/staff/export/csv")
def export_staff_csv_endpoint(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN))
):
    """Download sanitized CSV of all authorized staff and school administrators."""
    csv_content = StaffService.export_staff_csv(db, current_user.school_id)
    filename = f"staff_school_{current_user.school_id}_{today_lagos().isoformat()}.csv"
    return Response(
        content=csv_content,
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'}
    )


@router.get("/staff/import/template")
def download_staff_csv_template(
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN))
):
    """Download demo CSV template with sample data for bulk staff registration."""
    csv_content = StaffService.generate_sample_csv_template()
    return Response(
        content=csv_content,
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="demo_staff_import.csv"'}
    )


@router.post("/staff/import/csv")
async def import_staff_csv_endpoint(
    request: Request,
    file: UploadFile = File(...),
    auto_create_classes: bool = Form(True),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN))
):
    """Upload and bulk import staff accounts from a CSV file."""
    client_ip = request.client.host if request.client else "127.0.0.1"
    is_json = request.headers.get("accept", "").startswith("application/json") or \
              request.headers.get("content-type", "").startswith("application/json")

    if current_user.school and not current_user.school.is_operational:
        msg = "Your subscription plan has expired. You need to subscribe again to import staff."
        if is_json:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=msg)
        return RedirectResponse(
            url=f"/admin/staff?error={quote_plus('Your subscription plan has expired and you need to subscribe again.')}",
            status_code=status.HTTP_303_SEE_OTHER
        )

    file_bytes = await file.read()

    try:
        result = await run_in_threadpool(
            StaffService.import_staff_csv,
            db=db,
            school_id=current_user.school_id,
            actor_user_id=current_user.id,
            file_bytes=file_bytes,
            auto_create_classes=auto_create_classes,
            client_ip=client_ip,
        )
    except HTTPException as e:
        if is_json:
            raise e
        return RedirectResponse(
            url=f"/admin/staff?error={quote_plus(e.detail)}",
            status_code=303
        )
    except Exception as e:
        if is_json:
            raise HTTPException(status_code=400, detail=str(e))
        return RedirectResponse(
            url=f"/admin/staff?error={quote_plus(f'Failed to process file: {str(e)}')}",
            status_code=303
        )

    if is_json:
        return result

    return RedirectResponse(
        url=f"/admin/staff?message={quote_plus(result['message'])}",
        status_code=303
    )


@router.post("/staff/import/demo")
def import_demo_staff_endpoint(
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN))
):
    """One-click import of realistic demo staff members for evaluation and testing."""
    client_ip = request.client.host if request.client else "127.0.0.1"
    is_json = request.headers.get("accept", "").startswith("application/json") or \
              request.headers.get("content-type", "").startswith("application/json")

    if current_user.school and not current_user.school.is_operational:
        msg = "Your subscription plan has expired. You need to subscribe again to import staff."
        if is_json:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=msg)
        return RedirectResponse(
            url=f"/admin/staff?error={quote_plus('Your subscription plan has expired and you need to subscribe again.')}",
            status_code=status.HTTP_303_SEE_OTHER
        )

    try:
        result = StaffService.import_demo_staff(
            db=db,
            school_id=current_user.school_id,
            actor_user_id=current_user.id,
            client_ip=client_ip
        )
    except HTTPException as e:
        if is_json:
            raise e
        return RedirectResponse(
            url=f"/admin/staff?error={quote_plus(e.detail)}",
            status_code=303
        )
    except Exception as e:
        if is_json:
            raise HTTPException(status_code=400, detail=str(e))
        return RedirectResponse(
            url=f"/admin/staff?error={quote_plus(f'Failed to load demo staff: {str(e)}')}",
            status_code=303
        )

    if is_json:
        return result

    return RedirectResponse(
        url=f"/admin/staff?message={quote_plus(result['message'])}",
        status_code=303
    )


# ==========================================
# 11. Classes & Sections Management
# ==========================================

@router.get("/classes")
def list_classes_page(
    request: Request,
    section_id: Optional[int] = None,
    action: Optional[str] = None,
    message: Optional[str] = None,
    error: Optional[str] = None,
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN)),
    db: Session = Depends(get_db)
):
    """View all classes and sections for this school with student counts and assigned teachers."""
    school_id = current_user.school_id
    all_classes_summary = StudentService.get_classes_summary(db, school_id)
    sections = StudentService.list_sections(db, school_id)
    staff_members = StaffService.list_school_staff(db, school_id, active_only=True)
    is_operational = current_user.school.is_operational if current_user.school else True

    # Filter classes by section if requested
    if section_id is not None:
        if section_id == -1:
            # Show unassigned classes only
            classes_summary = [c for c in all_classes_summary if not c.get("section_id")]
        elif section_id > 0:
            classes_summary = [c for c in all_classes_summary if c.get("section_id") == section_id]
        else:
            classes_summary = all_classes_summary
    else:
        classes_summary = all_classes_summary

    total_classes = len(all_classes_summary)
    total_pupils_in_classes = sum(c["student_count"] for c in all_classes_summary)
    assigned_teachers_count = sum(1 for c in all_classes_summary if c["primary_teacher"])
    total_sections = len(sections)

    is_json = request.headers.get("accept") == "application/json"
    if is_json:
        return {
            "classes": [
                {
                    "id": c["id"],
                    "name": c["name"],
                    "grade_level": c["grade_level"],
                    "section_id": c["section_id"],
                    "section_name": c["section_name"],
                    "student_count": c["student_count"],
                    "primary_teacher": {
                        "id": c["primary_teacher"].id,
                        "full_name": c["primary_teacher"].full_name,
                        "email": c["primary_teacher"].email,
                        "phone_number": c["primary_teacher"].phone_number
                    } if c["primary_teacher"] else None,
                    "teachers_count": len(c["teachers"])
                }
                for c in classes_summary
            ],
            "sections": [
                {
                    "id": s["id"],
                    "name": s["name"],
                    "description": s["description"],
                    "class_count": s["class_count"],
                    "student_count": s["student_count"],
                    "class_ids": s["class_ids"]
                }
                for s in sections
            ],
            "total_classes": total_classes,
            "total_sections": total_sections,
            "total_pupils_in_classes": total_pupils_in_classes,
            "assigned_teachers_count": assigned_teachers_count
        }

    return templates.TemplateResponse(
        name="admin/classes_list.html",
        context={
            "request": request,
            "current_user": current_user,
            "classes_summary": classes_summary,
            "all_classes_summary": all_classes_summary,
            "sections": sections,
            "selected_section_id": section_id,
            "staff_members": staff_members,
            "total_classes": total_classes,
            "total_sections": total_sections,
            "total_pupils_in_classes": total_pupils_in_classes,
            "assigned_teachers_count": assigned_teachers_count,
            "is_operational": is_operational,
            "action": action,
            "message": message,
            "error": error
        }
    )


@router.post("/classes/create")
async def create_class_endpoint(
    request: Request,
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN)),
    db: Session = Depends(get_db)
):
    """Create a new class within the school and optionally assign to a section and teacher."""
    is_json = request.headers.get("accept") == "application/json" or request.headers.get("content-type") == "application/json"

    if current_user.school and not current_user.school.is_operational:
        msg = "Your subscription plan has expired. Please subscribe again to add classes."
        if is_json:
            raise HTTPException(status_code=403, detail=msg)
        return RedirectResponse(
            url=f"/admin/classes?error={quote_plus(msg)}",
            status_code=303
        )

    name = ""
    grade_level = None
    assigned_teacher_id = None
    section_id = None

    if request.headers.get("content-type") == "application/json":
        body = await request.json()
        name = str(body.get("name") or "").strip()
        grade_level = body.get("grade_level")
        raw_teacher = body.get("assigned_teacher_id")
        assigned_teacher_id = int(raw_teacher) if raw_teacher and str(raw_teacher).isdigit() else None
        raw_sec = body.get("section_id")
        section_id = int(raw_sec) if raw_sec and str(raw_sec).isdigit() and int(raw_sec) > 0 else None
    else:
        form = await request.form()
        name = str(form.get("name") or "").strip()
        grade_level = form.get("grade_level")
        raw_teacher = form.get("assigned_teacher_id")
        assigned_teacher_id = int(raw_teacher) if raw_teacher and str(raw_teacher).isdigit() else None
        raw_sec = form.get("section_id")
        section_id = int(raw_sec) if raw_sec and str(raw_sec).isdigit() and int(raw_sec) > 0 else None

    if not name:
        msg = "Class name is required."
        if is_json:
            raise HTTPException(status_code=400, detail=msg)
        return RedirectResponse(url=f"/admin/classes?error={quote_plus(msg)}", status_code=303)

    try:
        class_group = StudentService.create_class(
            db=db,
            school_id=current_user.school_id,
            actor_user_id=current_user.id,
            data=ClassGroupCreateRequest(
                name=name,
                grade_level=str(grade_level).strip() if grade_level else None,
                section_id=section_id
            ),
            assigned_teacher_id=assigned_teacher_id,
            section_id=section_id
        )
        msg = f"Class '{class_group.name}' created successfully."
        if is_json:
            return {"message": msg, "class_id": class_group.id, "name": class_group.name}
        return RedirectResponse(url=f"/admin/classes?message={quote_plus(msg)}", status_code=303)
    except HTTPException as e:
        if is_json:
            raise e
        return RedirectResponse(url=f"/admin/classes?error={quote_plus(e.detail)}", status_code=303)
    except Exception as e:
        if is_json:
            raise HTTPException(status_code=400, detail=str(e))
        return RedirectResponse(url=f"/admin/classes?error={quote_plus(f'Failed to create class: {str(e)}')}", status_code=303)


@router.post("/classes/{class_id}/edit")
async def edit_class_endpoint(
    class_id: int,
    request: Request,
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN)),
    db: Session = Depends(get_db)
):
    """Edit class name, grade level, section assignment, and assigned class teacher."""
    is_json = request.headers.get("accept") == "application/json" or request.headers.get("content-type") == "application/json"

    if current_user.school and not current_user.school.is_operational:
        msg = "Your subscription plan has expired. Please subscribe again."
        if is_json:
            raise HTTPException(status_code=403, detail=msg)
        return RedirectResponse(
            url=f"/admin/classes?error={quote_plus(msg)}",
            status_code=303
        )

    name = ""
    grade_level = None
    assigned_teacher_id = None
    section_id = None

    if request.headers.get("content-type") == "application/json":
        body = await request.json()
        name = str(body.get("name") or "").strip()
        grade_level = body.get("grade_level")
        raw_teacher = body.get("assigned_teacher_id")
        assigned_teacher_id = int(raw_teacher) if raw_teacher is not None and str(raw_teacher).strip().isdigit() else None
        raw_sec = body.get("section_id")
        if raw_sec is not None and str(raw_sec).strip() != "":
            section_id = int(raw_sec) if str(raw_sec).strip().lstrip('-').isdigit() else 0
    else:
        form = await request.form()
        name = str(form.get("name") or "").strip()
        grade_level = form.get("grade_level")
        raw_teacher = form.get("assigned_teacher_id")
        assigned_teacher_id = int(raw_teacher) if raw_teacher is not None and str(raw_teacher).strip().isdigit() else None
        raw_sec = form.get("section_id")
        if raw_sec is not None and str(raw_sec).strip() != "":
            section_id = int(raw_sec) if str(raw_sec).strip().lstrip('-').isdigit() else 0

    if not name:
        msg = "Class name cannot be empty."
        if is_json:
            raise HTTPException(status_code=400, detail=msg)
        return RedirectResponse(url=f"/admin/classes?error={quote_plus(msg)}", status_code=303)

    try:
        class_group = StudentService.update_class(
            db=db,
            school_id=current_user.school_id,
            class_id=class_id,
            name=name,
            grade_level=str(grade_level).strip() if grade_level else None,
            assigned_teacher_id=assigned_teacher_id,
            section_id=section_id
        )
        msg = f"Class '{class_group.name}' updated successfully."
        if is_json:
            return {"message": msg, "class_id": class_group.id, "name": class_group.name}
        return RedirectResponse(url=f"/admin/classes?message={quote_plus(msg)}", status_code=303)
    except HTTPException as e:
        if is_json:
            raise e
        return RedirectResponse(url=f"/admin/classes?error={quote_plus(e.detail)}", status_code=303)
    except Exception as e:
        if is_json:
            raise HTTPException(status_code=400, detail=str(e))
        return RedirectResponse(url=f"/admin/classes?error={quote_plus(f'Failed to update class: {str(e)}')}", status_code=303)


# ==========================================
# Sections CRUD Endpoints
# ==========================================

@router.post("/sections/create")
async def create_section_endpoint(
    request: Request,
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN)),
    db: Session = Depends(get_db)
):
    """Create a new academic section and optionally assign class groups."""
    is_json = request.headers.get("accept") == "application/json" or request.headers.get("content-type") == "application/json"

    if current_user.school and not current_user.school.is_operational:
        msg = "Your subscription plan has expired. Please subscribe again to add sections."
        if is_json:
            raise HTTPException(status_code=403, detail=msg)
        return RedirectResponse(url=f"/admin/classes?error={quote_plus(msg)}", status_code=303)

    name = ""
    description = None
    class_ids: List[int] = []

    if request.headers.get("content-type") == "application/json":
        body = await request.json()
        name = str(body.get("name") or "").strip()
        description = str(body.get("description") or "").strip() or None
        raw_cids = body.get("class_ids") or []
        class_ids = [int(c) for c in raw_cids if str(c).isdigit()]
    else:
        form = await request.form()
        name = str(form.get("name") or "").strip()
        description = str(form.get("description") or "").strip() or None
        class_ids = [int(c) for c in form.getlist("class_ids") if str(c).isdigit()]

    if not name:
        msg = "Section name is required."
        if is_json:
            raise HTTPException(status_code=400, detail=msg)
        return RedirectResponse(url=f"/admin/classes?error={quote_plus(msg)}", status_code=303)

    try:
        section = StudentService.create_section(
            db=db,
            school_id=current_user.school_id,
            name=name,
            description=description,
            class_ids=class_ids
        )
        msg = f"Section '{section.name}' created successfully."
        if class_ids:
            msg += f" {len(class_ids)} class(es) assigned."
        if is_json:
            return {"message": msg, "section_id": section.id, "name": section.name}
        return RedirectResponse(url=f"/admin/classes?message={quote_plus(msg)}", status_code=303)
    except HTTPException as e:
        if is_json:
            raise e
        return RedirectResponse(url=f"/admin/classes?error={quote_plus(e.detail)}", status_code=303)
    except Exception as e:
        if is_json:
            raise HTTPException(status_code=400, detail=str(e))
        return RedirectResponse(url=f"/admin/classes?error={quote_plus(f'Failed to create section: {str(e)}')}", status_code=303)


@router.post("/sections/{section_id}/edit")
async def edit_section_endpoint(
    section_id: int,
    request: Request,
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN)),
    db: Session = Depends(get_db)
):
    """Edit section name, description, and optionally synchronize assigned classes."""
    is_json = request.headers.get("accept") == "application/json" or request.headers.get("content-type") == "application/json"

    if current_user.school and not current_user.school.is_operational:
        msg = "Your subscription plan has expired. Please subscribe again."
        if is_json:
            raise HTTPException(status_code=403, detail=msg)
        return RedirectResponse(url=f"/admin/classes?error={quote_plus(msg)}", status_code=303)

    name = ""
    description = None
    class_ids = None

    if request.headers.get("content-type") == "application/json":
        body = await request.json()
        name = str(body.get("name") or "").strip()
        description = str(body.get("description") or "").strip() or None
        if "class_ids" in body:
            class_ids = [int(c) for c in body.get("class_ids") if str(c).isdigit()]
    else:
        form = await request.form()
        name = str(form.get("name") or "").strip()
        description = str(form.get("description") or "").strip() or None
        if "class_ids" in form:
            class_ids = [int(c) for c in form.getlist("class_ids") if str(c).isdigit()]

    if not name:
        msg = "Section name cannot be empty."
        if is_json:
            raise HTTPException(status_code=400, detail=msg)
        return RedirectResponse(url=f"/admin/classes?error={quote_plus(msg)}", status_code=303)

    try:
        section = StudentService.update_section(
            db=db,
            school_id=current_user.school_id,
            section_id=section_id,
            name=name,
            description=description,
            class_ids=class_ids
        )
        msg = f"Section '{section.name}' updated successfully."
        if is_json:
            return {"message": msg, "section_id": section.id, "name": section.name}
        return RedirectResponse(url=f"/admin/classes?message={quote_plus(msg)}", status_code=303)
    except HTTPException as e:
        if is_json:
            raise e
        return RedirectResponse(url=f"/admin/classes?error={quote_plus(e.detail)}", status_code=303)
    except Exception as e:
        if is_json:
            raise HTTPException(status_code=400, detail=str(e))
        return RedirectResponse(url=f"/admin/classes?error={quote_plus(f'Failed to update section: {str(e)}')}", status_code=303)


@router.post("/sections/{section_id}/assign-classes")
async def assign_classes_to_section_endpoint(
    section_id: int,
    request: Request,
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN)),
    db: Session = Depends(get_db)
):
    """Assign or reassign multiple classes to a section."""
    is_json = request.headers.get("accept") == "application/json" or request.headers.get("content-type") == "application/json"

    if current_user.school and not current_user.school.is_operational:
        msg = "Your subscription plan has expired. Please subscribe again."
        if is_json:
            raise HTTPException(status_code=403, detail=msg)
        return RedirectResponse(url=f"/admin/classes?error={quote_plus(msg)}", status_code=303)

    class_ids: List[int] = []
    if request.headers.get("content-type") == "application/json":
        body = await request.json()
        raw_cids = body.get("class_ids") or []
        class_ids = [int(c) for c in raw_cids if str(c).isdigit()]
    else:
        form = await request.form()
        class_ids = [int(c) for c in form.getlist("class_ids") if str(c).isdigit()]

    try:
        section = StudentService.assign_classes_to_section(
            db=db,
            school_id=current_user.school_id,
            section_id=section_id,
            class_ids=class_ids
        )
        msg = f"Assigned {len(class_ids)} class(es) to section '{section.name}'."
        if is_json:
            return {"message": msg, "section_id": section.id, "class_ids": class_ids}
        return RedirectResponse(url=f"/admin/classes?message={quote_plus(msg)}", status_code=303)
    except HTTPException as e:
        if is_json:
            raise e
        return RedirectResponse(url=f"/admin/classes?error={quote_plus(e.detail)}", status_code=303)
    except Exception as e:
        if is_json:
            raise HTTPException(status_code=400, detail=str(e))
        return RedirectResponse(url=f"/admin/classes?error={quote_plus(f'Failed to assign classes: {str(e)}')}", status_code=303)


@router.post("/sections/{section_id}/delete")
def delete_section_endpoint(
    section_id: int,
    request: Request,
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN)),
    db: Session = Depends(get_db)
):
    """Safely delete an academic section, unlinking any assigned classes."""
    is_json = request.headers.get("accept") == "application/json" or request.headers.get("content-type") == "application/json"

    if current_user.school and not current_user.school.is_operational:
        msg = "Your subscription plan has expired. Please subscribe again."
        if is_json:
            raise HTTPException(status_code=403, detail=msg)
        return RedirectResponse(url=f"/admin/classes?error={quote_plus(msg)}", status_code=303)

    try:
        ok, msg = StudentService.delete_section(
            db=db,
            school_id=current_user.school_id,
            section_id=section_id
        )
        if is_json:
            return {"message": msg}
        return RedirectResponse(url=f"/admin/classes?message={quote_plus(msg)}", status_code=303)
    except HTTPException as e:
        if is_json:
            raise e
        return RedirectResponse(url=f"/admin/classes?error={quote_plus(e.detail)}", status_code=303)
    except Exception as e:
        if is_json:
            raise HTTPException(status_code=400, detail=str(e))
        return RedirectResponse(url=f"/admin/classes?error={quote_plus(f'Failed to delete section: {str(e)}')}", status_code=303)


@router.post("/classes/{class_id}/delete")
def delete_class_endpoint(
    class_id: int,
    request: Request,
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN)),
    db: Session = Depends(get_db)
):
    """Delete a class or section, safely unlinking enrolled pupils and assigned teachers."""
    is_json = request.headers.get("accept") == "application/json" or request.headers.get("content-type") == "application/json"

    if current_user.school and not current_user.school.is_operational:
        msg = "Your subscription plan has expired. Please subscribe again."
        if is_json:
            raise HTTPException(status_code=403, detail=msg)
        return RedirectResponse(
            url=f"/admin/classes?error={quote_plus(msg)}",
            status_code=303
        )

    try:
        ok, msg = StudentService.delete_class(
            db=db,
            school_id=current_user.school_id,
            class_id=class_id
        )
        if is_json:
            return {"message": msg}
        return RedirectResponse(url=f"/admin/classes?message={quote_plus(msg)}", status_code=303)
    except HTTPException as e:
        if is_json:
            raise e
        return RedirectResponse(url=f"/admin/classes?error={quote_plus(e.detail)}", status_code=303)
    except Exception as e:
        if is_json:
            raise HTTPException(status_code=400, detail=str(e))
        return RedirectResponse(url=f"/admin/classes?error={quote_plus(f'Failed to delete class: {str(e)}')}", status_code=303)


@router.get("/classes/{class_id}")
def class_detail_page(
    class_id: int,
    request: Request,
    message: Optional[str] = None,
    error: Optional[str] = None,
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN)),
    db: Session = Depends(get_db)
):
    """Dedicated detail view of a class group: teacher info and enrolled class members with guardian contact details."""
    detail = StudentService.get_class_detail(db, current_user.school_id, class_id)
    if not detail:
        msg = "Class not found."
        if request.headers.get("accept") == "application/json":
            raise HTTPException(status_code=404, detail=msg)
        return RedirectResponse(url=f"/admin/classes?error={quote_plus(msg)}", status_code=303)

    staff_members = StaffService.list_school_staff(db, current_user.school_id, active_only=True)
    sections = StudentService.list_sections(db, current_user.school_id)
    all_classes = StudentService.list_classes(db, current_user.school_id)
    is_operational = current_user.school.is_operational if current_user.school else True

    is_json = request.headers.get("accept") == "application/json"
    if is_json:
        return {
            "id": detail["id"],
            "name": detail["name"],
            "grade_level": detail["grade_level"],
            "student_count": detail["student_count"],
            "primary_teacher": {
                "id": detail["primary_teacher"].id,
                "full_name": detail["primary_teacher"].full_name,
                "email": detail["primary_teacher"].email,
                "phone_number": detail["primary_teacher"].phone_number
            } if detail["primary_teacher"] else None,
            "students": [
                {
                    "id": s.id,
                    "first_name": s.first_name,
                    "last_name": s.last_name,
                    "admission_number": s.admission_number,
                    "gender": s.gender,
                    "photo_url": s.photo_url
                }
                for s in detail["students"]
            ]
        }

    return templates.TemplateResponse(
        name="admin/class_detail.html",
        context={
            "request": request,
            "current_user": current_user,
            "detail": detail,
            "class_group": detail["class_group"],
            "students": detail["students"],
            "teachers": detail["teachers"],
            "primary_teacher": detail["primary_teacher"],
            "staff_members": staff_members,
            "sections": sections,
            "classes": all_classes,
            "is_operational": is_operational,
            "message": message,
            "error": error
        }
    )




