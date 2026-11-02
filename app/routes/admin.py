"""School administration routes for student management, classes, and guardian authorization."""

from datetime import date, datetime, timedelta, timezone
import json
from typing import List, Optional
import uuid
from urllib.parse import quote_plus
from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, Response, UploadFile, status
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies import require_role, verify_school_access
from app.models.user import User, UserRole, ParentProfile
from app.models.student import Student, ClassGroup, GuardianRelationshipType, StudentGuardian
from app.models.attendance import ArrivalRecord, ArrivalStatus
from app.models.subscription import SchoolSubscription, SubscriptionPlan, SubscriptionPayment
from app.schemas.student import (
    StudentCreateRequest,
    StudentUpdateRequest,
    StudentResponse,
    GuardianLinkRequest,
    GuardianLinkUpdateRequest,
    ClassGroupCreateRequest
)
from app.services.student_service import StudentService
from app.services.guardian_service import GuardianService
from app.services.reporting_service import ReportingService
from app.services.staff_service import StaffService
from app.services.exchange_rate_service import ExchangeRateService
from app.services.paystack_service import PaystackService
from app.services.subscription_service import SubscriptionService

router = APIRouter(prefix="/admin", tags=["School Administration"])
templates = Jinja2Templates(directory="app/templates")


# ==========================================
# 1. School Admin Dashboard
# ==========================================

@router.get("/dashboard")
async def admin_dashboard(
    request: Request,
    payment_success: Optional[int] = None,
    payment_ref: Optional[str] = None,
    payment_error: Optional[str] = None,
    term_success: Optional[int] = None,
    term_error: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN))
):
    """School Administrator dashboard overview with subscription, Paystack status, and academic term calendar."""
    school_id = current_user.school_id
    if not school_id:
        raise HTTPException(status_code=400, detail="Administrator not associated with a school.")

    total_students = db.query(Student).filter(Student.school_id == school_id).count()
    total_classes = db.query(ClassGroup).filter(ClassGroup.school_id == school_id).count()
    total_staff = db.query(User).filter(
        User.school_id == school_id,
        User.role.in_([UserRole.STAFF, UserRole.SCHOOL_ADMIN])
    ).count()

    today = date.today()
    on_campus_count = db.query(ArrivalRecord).filter(
        ArrivalRecord.school_id == school_id,
        ArrivalRecord.arrival_date == today,
        ArrivalRecord.status == ArrivalStatus.ON_CAMPUS
    ).count()

    recent_students = db.query(Student).filter(
        Student.school_id == school_id
    ).order_by(Student.id.desc()).limit(10).all()

    total_guardians = db.query(ParentProfile).join(User).filter(
        (User.school_id == school_id) | (ParentProfile.id.in_(
            db.query(StudentGuardian.parent_id).filter(StudentGuardian.school_id == school_id).distinct()
        ))
    ).distinct().count()

    # Subscription state for school admin overview
    subscription = current_user.school.subscription if current_user.school else None
    if not subscription and school_id:
        subscription = db.query(SchoolSubscription).filter(SchoolSubscription.school_id == school_id).first()

    # Live FX Rate and Pricing (Term vs Full Session with 10% Discount)
    fx_rate = ExchangeRateService.get_usd_to_ngn_rate()
    plan_naira_equivalent = 0.0
    term_pricing = None
    session_pricing = None

    if subscription and subscription.plan and subscription.plan.price_dollars > 0:
        plan_naira_equivalent = ExchangeRateService.convert_usd_to_ngn(subscription.plan.price_dollars, fx_rate)
        term_pricing = SubscriptionService.calculate_pricing(subscription.plan, billing_cycle="term", fx_rate=fx_rate)
        session_pricing = SubscriptionService.calculate_pricing(subscription.plan, billing_cycle="session", fx_rate=fx_rate)

    is_json = request.headers.get("accept", "").startswith("application/json")
    if is_json:
        sub_data = None
        if subscription:
            sub_data = {
                "plan_type": subscription.plan_type_display,
                "plan_name": subscription.plan.name if subscription.plan else "Standard Plan",
                "plan_code": subscription.plan.code if subscription.plan else None,
                "billing_cycle": subscription.billing_cycle,
                "is_session": subscription.is_session_subscription,
                "status": subscription.status.value if hasattr(subscription.status, "value") else str(subscription.status),
                "status_display": subscription.status_display,
                "days_remaining": subscription.days_remaining,
                "days_remaining_display": subscription.days_remaining_display,
                "expires_at": subscription.expires_at.isoformat() if subscription.expires_at else None,
                "expires_at_formatted": subscription.expires_at_formatted,
                "capacity": subscription.plan.capacity_display if subscription.plan else None,
                "price_dollars": subscription.plan.price_dollars if subscription.plan else 0,
                "price_formatted": subscription.plan_price_formatted,
                "price_display": subscription.plan_price_display,
                "billing_interval": subscription.plan.billing_interval if subscription.plan else "term",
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
            "subscription": sub_data
        }

    today_date = datetime.now(timezone.utc).date()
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
            "payment_success": payment_success,
            "payment_ref": payment_ref,
            "payment_error": payment_error,
            "term_success": term_success,
            "term_error": term_error,
            "is_operational": current_user.school.is_operational if current_user.school else True,
            "is_period_ended": current_user.school.is_period_ended if current_user.school else False,
            "end_of_period_reached": current_user.school.end_of_period_reached if current_user.school else False,
            "total_students": total_students,
            "total_classes": total_classes,
            "total_staff": total_staff,
            "total_guardians": total_guardians,
            "on_campus_count": on_campus_count,
            "recent_students": recent_students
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

        if end_d < datetime.now(timezone.utc).date():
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
    else:
        target_plan = db.query(SubscriptionPlan).filter_by(is_active=True).first()

    if not target_plan:
        raise HTTPException(status_code=400, detail="No subscription plan available to purchase.")

    if target_plan.price_kobo <= 0:
        raise HTTPException(status_code=400, detail="This plan has custom pricing. Please contact platform support.")

    # Calculate pricing with support for full session 10% discount and live FX rate
    fx_rate = ExchangeRateService.get_usd_to_ngn_rate()
    pricing = SubscriptionService.calculate_pricing(
        target_plan,
        billing_cycle=billing_cycle or "term",
        fx_rate=fx_rate
    )

    amount_kobo = pricing["amount_kobo"]
    amount_naira = pricing["amount_naira"]
    amount_usd = pricing["final_usd"]
    discount_percent = pricing["discount_percent"]
    original_usd = pricing["undiscounted_usd"]
    discount_usd = pricing["discount_usd"]
    cycle = pricing["billing_cycle"]

    term_val = current_term or school.current_term or "First Term"
    session_val = academic_session or school.academic_session or "2026/2027"

    reference = f"PSK_{uuid.uuid4().hex[:14].upper()}"
    base_url = str(request.base_url).rstrip("/")
    callback_url = f"{base_url}/admin/subscription/paystack/callback"

    # Create pending SubscriptionPayment record
    payment = SubscriptionPayment(
        school_id=school.id,
        subscription_id=sub.id if sub else None,
        plan_id=target_plan.id,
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
            "plan_id": target_plan.id,
            "plan_name": target_plan.name,
            "plan_code": target_plan.code,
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
async def paystack_callback(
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
async def paystack_mock_checkout(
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
async def paystack_mock_complete(
    reference: str = Form(...),
    action: str = Form("success"),
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN))
):
    """Process simulated checkout completion (success or cancel)."""
    if action == "cancel":
        return RedirectResponse(url="/admin/dashboard?payment_error=Transaction+cancelled+by+user", status_code=303)
    return RedirectResponse(url=f"/admin/subscription/paystack/callback?reference={reference}", status_code=303)



# ==========================================
# 2. Student Directory & Search
# ==========================================

@router.get("/students")
async def list_students(
    request: Request,
    search: Optional[str] = None,
    class_id: Optional[int] = None,
    message: Optional[str] = None,
    error: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN, UserRole.STAFF))
):
    """List and filter enrolled students for the current school."""
    school_id = current_user.school_id
    students = StudentService.list_students(db, school_id, class_id=class_id, search=search)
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
            "selected_class_id": class_id,
            "message": message,
            "error": error
        }
    )


# ==========================================
# 3. Student Registration & Profile
# ==========================================

@router.get("/students/create", response_class=HTMLResponse)
async def create_student_page(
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
        req_data = StudentCreateRequest(
            admission_number=str(form.get("admission_number", "")),
            first_name=str(form.get("first_name", "")),
            last_name=str(form.get("last_name", "")),
            gender=str(form.get("gender", "")) or None,
            class_group_id=class_id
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
            is_active=student.is_active
        ).model_dump()

    return RedirectResponse(url=f"/admin/students/{student.id}", status_code=303)


@router.get("/students/{student_id}")
async def get_student_detail(
    student_id: int,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN, UserRole.STAFF))
):
    """View full student profile and authorized guardians."""
    school_id = current_user.school_id
    student = StudentService.get_student(db, school_id, student_id)
    if not student:
        raise HTTPException(status_code=404, detail="Student not found in your school.")

    # Retrieve all parent profiles in the system to offer in the link modal
    available_parents = db.query(ParentProfile).join(User).all()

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
            "available_parents": available_parents
        }
    )


@router.get("/students/{student_id}/edit", response_class=HTMLResponse)
async def edit_student_page(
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
        req_data = StudentUpdateRequest(
            first_name=str(form.get("first_name", "")),
            last_name=str(form.get("last_name", "")),
            gender=str(form.get("gender", "")) or None,
            class_group_id=class_id,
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
async def toggle_guardian_pickup(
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
async def list_guardians(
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
            "relationship_types": list(GuardianRelationshipType),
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
    """Create a new guardian and optionally link an enrolled student."""
    client_ip = request.client.host if request.client else "127.0.0.1"
    is_json = request.headers.get("content-type", "").startswith("application/json") or request.headers.get("accept", "").startswith("application/json")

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
        raw_student_id = data.get("student_id")
        student_id = int(raw_student_id) if raw_student_id else None
        relationship_str = data.get("relationship_type", "MOTHER")
        can_pickup = bool(data.get("can_pickup", True))
        can_dropoff = bool(data.get("can_dropoff", True))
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
        raw_student_id = form.get("student_id")
        student_id = int(raw_student_id) if raw_student_id and str(raw_student_id).strip() else None
        relationship_str = form.get("relationship_type", "MOTHER")
        can_pickup = form.get("can_pickup") in ("true", "True", "on", "1", True)
        can_dropoff = form.get("can_dropoff") in ("true", "True", "on", "1", True)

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
        student_id=student_id,
        relationship_type=rel_type,
        can_pickup=can_pickup,
        can_dropoff=can_dropoff,
        client_ip=client_ip
    )

    if err:
        if is_json:
            return JSONResponse(status_code=400, content={"detail": err})
        return RedirectResponse(url=f"/admin/guardians?error={quote_plus(err)}", status_code=303)

    if is_json:
        return {"status": "success", "guardian_id": parent_prof.id, "message": "Guardian registered successfully."}

    return RedirectResponse(url="/admin/guardians?message=Guardian+registered+successfully.", status_code=303)


@router.get("/guardians/{parent_id}")
async def get_guardian_route(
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
async def delete_guardian_route(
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
    """Link an enrolled student to an existing guardian."""
    client_ip = request.client.host if request.client else "127.0.0.1"
    is_json = request.headers.get("content-type", "").startswith("application/json") or request.headers.get("accept", "").startswith("application/json")

    if request.headers.get("content-type", "").startswith("application/json"):
        data = await request.json()
        student_id = int(data.get("student_id", 0))
        relationship_str = data.get("relationship_type", "MOTHER")
        can_pickup = bool(data.get("can_pickup", True))
        can_dropoff = bool(data.get("can_dropoff", True))
        restrictions_note = data.get("restrictions_note")
    else:
        form = await request.form()
        student_id = int(form.get("student_id", 0))
        relationship_str = form.get("relationship_type", "MOTHER")
        can_pickup = form.get("can_pickup") in ("true", "True", "on", "1", True)
        can_dropoff = form.get("can_dropoff") in ("true", "True", "on", "1", True)
        restrictions_note = form.get("restrictions_note") or None

    try:
        rel_type = GuardianRelationshipType(relationship_str)
    except Exception:
        rel_type = GuardianRelationshipType.MOTHER

    success, msg = GuardianService.link_child_to_guardian(
        db=db,
        school_id=current_user.school_id,
        parent_id=parent_id,
        student_id=student_id,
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
        return {"status": "success", "message": msg}

    return RedirectResponse(url=f"/admin/guardians?message={quote_plus(msg)}", status_code=303)


@router.post("/guardians/{parent_id}/unlink-child/{link_id}")
async def unlink_child_from_guardian_route(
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


# ==========================================
# 5. CSV Export with Formula Injection Protection
# ==========================================

@router.get("/students/export/csv")
async def export_students_csv(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN))
):
    """Export school student directory as CSV with formula injection sanitization."""
    csv_content = StudentService.export_students_csv(db, current_user.school_id)
    filename = f"students_school_{current_user.school_id}_{date.today().isoformat()}.csv"
    return Response(
        content=csv_content,
        media_type="text/csv",
        headers={"Content-Disposition": f"attachment; filename={filename}"}
    )


@router.get("/students/import/template")
async def download_student_csv_template(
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
        result = StudentService.import_students_csv(
            db=db,
            school_id=current_user.school_id,
            actor_user_id=current_user.id,
            file_bytes=file_bytes,
            auto_create_classes=auto_create_classes,
            client_ip=client_ip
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
async def get_school_students_api(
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
async def attendance_report_page(
    request: Request,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    class_id: Optional[int] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN))
):
    """View gate arrival attendance reports with date filtering."""
    parsed_start = date.fromisoformat(start_date) if start_date else date.today()
    parsed_end = date.fromisoformat(end_date) if end_date else parsed_start

    report = ReportingService.get_attendance_report(
        db=db,
        school_id=current_user.school_id,
        start_date=parsed_start,
        end_date=parsed_end,
        class_id=class_id
    )
    classes = db.query(ClassGroup).filter(ClassGroup.school_id == current_user.school_id).all()

    is_json = request.headers.get("accept", "").startswith("application/json")
    if is_json:
        return {
            "start_date": str(parsed_start),
            "end_date": str(parsed_end),
            "total_arrivals": report["total_arrivals"],
            "on_campus_count": report["on_campus_count"],
            "picked_up_count": report["picked_up_count"],
            "records_count": len(report["records"])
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
            "selected_class_id": class_id
        }
    )


@router.get("/reports/attendance/export/csv")
async def export_attendance_csv(
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN))
):
    """Download attendance history CSV report with formula injection escaping."""
    parsed_start = date.fromisoformat(start_date) if start_date else date.today()
    parsed_end = date.fromisoformat(end_date) if end_date else parsed_start

    csv_data = ReportingService.export_attendance_csv(
        db=db,
        school_id=current_user.school_id,
        start_date=parsed_start,
        end_date=parsed_end
    )
    filename = f"attendance_report_{parsed_start}_{parsed_end}.csv"
    return Response(
        content=csv_data,
        media_type="text/csv",
        headers={"Content-Disposition": f"attachment; filename={filename}"}
    )


@router.get("/reports/pickups")
async def pickups_report_page(
    request: Request,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN))
):
    """View verified departure and pickup reports with collector audit."""
    parsed_start = date.fromisoformat(start_date) if start_date else date.today()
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
async def export_pickups_csv(
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN))
):
    """Download verified pickup history CSV report."""
    parsed_start = date.fromisoformat(start_date) if start_date else date.today()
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
async def list_staff_page(
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN))
):
    """View all staff and gate operator accounts for this school."""
    staff_members = StaffService.list_school_staff(db, current_user.school_id)

    is_json = request.headers.get("accept", "").startswith("application/json")
    if is_json:
        return [
            {
                "id": u.id,
                "email": u.email,
                "full_name": u.full_name,
                "role": u.role.value if hasattr(u.role, "value") else str(u.role),
                "is_active": u.is_active
            }
            for u in staff_members
        ]

    return templates.TemplateResponse(
        request=request,
        name="admin/staff_list.html",
        context={
            "current_user": current_user,
            "staff_members": staff_members
        }
    )


@router.post("/staff/create")
async def create_staff_account(
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN))
):
    """Create a new staff or admin user account for this school."""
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

    if request.headers.get("content-type", "").startswith("application/json"):
        payload = await request.json()
        email = str(payload.get("email", "")).strip()
        password = str(payload.get("password", "")).strip()
        first_name = str(payload.get("first_name", "")).strip()
        last_name = str(payload.get("last_name", "")).strip()
        phone_number = str(payload.get("phone_number", "")).strip() or None
        role_str = str(payload.get("role", "STAFF"))
    else:
        form = await request.form()
        email = str(form.get("email", "")).strip()
        password = str(form.get("password", "")).strip()
        first_name = str(form.get("first_name", "")).strip()
        last_name = str(form.get("last_name", "")).strip()
        phone_number = str(form.get("phone_number", "")).strip() or None
        role_str = str(form.get("role", "STAFF"))

    role = UserRole(role_str)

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
        client_ip=client_ip
    )

    is_json = request.headers.get("accept", "").startswith("application/json")
    if is_json:
        return {"status": "success", "user_id": new_staff.id}

    return RedirectResponse(url="/admin/staff", status_code=303)


@router.post("/staff/{user_id}/toggle-active")
async def toggle_staff_active_status(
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

    return RedirectResponse(url="/admin/staff", status_code=303)


# ==========================================
# 9. Audit Trail & Compliance Explorer
# ==========================================

@router.get("/audit-logs")
async def audit_logs_page(
    request: Request,
    event_type: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN))
):
    """View immutable security and gate operational audit events."""
    logs = ReportingService.get_audit_logs(db, current_user.school_id, event_type=event_type, limit=100)

    is_json = request.headers.get("accept", "").startswith("application/json")
    if is_json:
        return [
            {
                "id": l.id,
                "event_type": l.event_type,
                "actor_name": l.actor.full_name if l.actor else "System",
                "target_type": l.target_type,
                "target_id": l.target_id,
                "timestamp": l.created_at.isoformat(),
                "details": l.details_json
            }
            for l in logs
        ]

    return templates.TemplateResponse(
        request=request,
        name="admin/audit_logs.html",
        context={
            "current_user": current_user,
            "logs": logs,
            "selected_event": event_type
        }
    )


@router.get("/audit-logs/export/csv")
async def export_audit_logs_csv(
    event_type: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.SCHOOL_ADMIN))
):
    """Download full audit trail CSV for compliance review."""
    csv_data = ReportingService.export_audit_logs_csv(
        db=db,
        school_id=current_user.school_id,
        event_type=event_type
    )
    filename = f"audit_trail_school_{current_user.school_id}_{date.today().isoformat()}.csv"
    return Response(
        content=csv_data,
        media_type="text/csv",
        headers={"Content-Disposition": f"attachment; filename={filename}"}
    )

