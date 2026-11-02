"""Platform Super Administrator service for SchoolPass management, school lifecycle, and global analytics."""

import csv
from datetime import date, datetime, timedelta, timezone
import io
import json
import os
import re
from typing import Any, Dict, List, Optional, Tuple, Union
import uuid
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models.school import School, SchoolSetting
from app.models.subscription import SchoolSubscription, SubscriptionPlan, SubscriptionStatus
from app.models.user import User, UserRole, ParentProfile, StaffProfile
from app.models.student import Student, ClassGroup, StudentGuardian
from app.models.attendance import ArrivalRecord, PickupRecord
from app.models.qr_pass import QRPass
from app.models.audit import AuditLog
from app.security.hashing import hash_password
from app.services.exchange_rate_service import ExchangeRateService
from app.services.student_service import sanitize_csv_field


class PlatformService:
    """Business logic for platform super administrators."""

    ALLOWED_LOGO_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".svg", ".gif"}
    MAX_LOGO_SIZE_BYTES = 5 * 1024 * 1024  # 5 MB

    @staticmethod
    async def save_uploaded_logo(
        file: Any,
        school_code: str
    ) -> Tuple[Optional[str], Optional[str]]:
        """
        Validate and save uploaded school logo file into app/static/uploads/logos/.
        Returns (web_path, error_message).
        """
        if not file or not getattr(file, "filename", None):
            return None, None

        filename = file.filename.strip()
        if not filename:
            return None, None

        ext = os.path.splitext(filename)[1].lower()
        if ext not in PlatformService.ALLOWED_LOGO_EXTENSIONS:
            allowed_str = ", ".join(sorted(PlatformService.ALLOWED_LOGO_EXTENSIONS))
            return None, f"Unsupported logo format '{ext}'. Allowed formats: {allowed_str}"

        # Read contents
        if hasattr(file, "read"):
            import inspect
            if inspect.iscoroutinefunction(file.read):
                content = await file.read()
            else:
                content = file.read()
        else:
            return None, "Invalid file upload object."

        if len(content) > PlatformService.MAX_LOGO_SIZE_BYTES:
            return None, "School logo image exceeds maximum allowed size of 5MB."

        # Ensure upload directory exists
        static_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), "static", "uploads", "logos")
        os.makedirs(static_dir, exist_ok=True)

        # Sanitize school code for file prefix
        safe_code = re.sub(r"[^A-Za-z0-9]", "_", school_code.strip()).strip("_").lower() or "school"
        unique_name = f"logo_{safe_code}_{uuid.uuid4().hex[:8]}{ext}"
        target_path = os.path.join(static_dir, unique_name)

        with open(target_path, "wb") as f_out:
            f_out.write(content)

        return f"/static/uploads/logos/{unique_name}", None

    @staticmethod
    def auto_suspend_used_up_schools(
        db: Session,
        actor_user_id: Optional[int] = None,
        ip_address: str = "127.0.0.1"
    ) -> List[School]:
        """Sweep all schools and auto-suspend any school whose subscription plan is used up."""
        from app.services.subscription_service import SubscriptionService
        return SubscriptionService.auto_suspend_used_up_schools(db, actor_user_id=actor_user_id, ip_address=ip_address)

    @staticmethod
    def get_platform_metrics(db: Session) -> Dict[str, Any]:
        """Aggregate global SchoolPass KPIs across all school tenants."""
        today = date.today()

        total_schools = db.query(func.count(School.id)).scalar() or 0
        active_schools = db.query(func.count(School.id)).filter(School.is_active == True).scalar() or 0
        suspended_schools = total_schools - active_schools

        total_students = db.query(func.count(Student.id)).scalar() or 0
        total_staff = db.query(func.count(User.id)).filter(User.role == UserRole.STAFF.value).scalar() or 0
        total_parents = db.query(func.count(User.id)).filter(User.role == UserRole.PARENT.value).scalar() or 0

        total_arrivals_today = db.query(func.count(ArrivalRecord.id)).filter(
            ArrivalRecord.arrival_date == today
        ).scalar() or 0

        start_of_today = datetime.combine(today, datetime.min.time(), tzinfo=timezone.utc)
        total_pickups_today = db.query(func.count(PickupRecord.id)).filter(
            PickupRecord.pickup_time >= start_of_today
        ).scalar() or 0

        # Subscriptions breakdown & MRR (in Dollars / Cents per Term)
        active_subs = (
            db.query(SchoolSubscription)
            .join(SubscriptionPlan)
            .filter(SchoolSubscription.status == SubscriptionStatus.ACTIVE)
            .all()
        )
        total_mrr_cents = sum(sub.plan.price_kobo for sub in active_subs if sub.plan)

        total_trial_schools = db.query(func.count(SchoolSubscription.id)).filter(
            SchoolSubscription.status == SubscriptionStatus.TRIAL
        ).scalar() or 0
        total_paid_schools = db.query(func.count(SchoolSubscription.id)).filter(
            SchoolSubscription.status == SubscriptionStatus.ACTIVE
        ).scalar() or 0

        plans = db.query(SubscriptionPlan).all()
        plan_breakdown = {}
        for p in plans:
            count = db.query(func.count(SchoolSubscription.id)).filter(
                SchoolSubscription.plan_id == p.id
            ).scalar() or 0
            plan_breakdown[p.name] = {
                "code": p.code,
                "count": count,
                "price_dollars": p.price_kobo // 100,
                "price_naira": p.price_kobo // 100,
                "currency": p.currency or "USD",
            }

        # Recent 5 schools
        recent_schools = db.query(School).order_by(School.created_at.desc()).limit(5).all()

        # Recent platform audit logs
        recent_audits = (
            db.query(AuditLog)
            .order_by(AuditLog.created_at.desc())
            .limit(10)
            .all()
        )

        fx_rate = ExchangeRateService.get_usd_to_ngn_rate()
        total_mrr_dollars = total_mrr_cents / 100.0
        total_mrr_naira = round(total_mrr_dollars * fx_rate, 2)

        return {
            "total_schools": total_schools,
            "active_schools": active_schools,
            "suspended_schools": suspended_schools,
            "total_trial_schools": total_trial_schools,
            "total_paid_schools": total_paid_schools,
            "total_students": total_students,
            "total_staff": total_staff,
            "total_parents": total_parents,
            "total_arrivals_today": total_arrivals_today,
            "total_pickups_today": total_pickups_today,
            "total_mrr_cents": total_mrr_cents,
            "total_mrr_dollars": int(total_mrr_dollars) if total_mrr_dollars.is_integer() else round(total_mrr_dollars, 2),
            "total_mrr_kobo": int(round(total_mrr_naira * 100)),
            "total_mrr_naira": total_mrr_naira,
            "fx_rate": fx_rate,
            "fx_rate_formatted": f"₦{fx_rate:,.2f}",
            "plan_breakdown": plan_breakdown,
            "recent_schools": recent_schools,
            "recent_audits": recent_audits,
        }

    @staticmethod
    def list_schools(
        db: Session,
        status_filter: Optional[str] = None,
        search_query: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """List all schools with student and staff counts and subscription status."""
        query = db.query(School)

        if status_filter == "active":
            query = query.filter(School.is_active == True)
        elif status_filter == "suspended" or status_filter == "inactive":
            query = query.filter(School.is_active == False)

        if search_query:
            term = f"%{search_query.strip().lower()}%"
            query = query.filter(
                (func.lower(School.name).like(term)) | (func.lower(School.code).like(term))
            )

        schools = query.order_by(School.name.asc()).all()
        results = []

        for s in schools:
            student_count = db.query(func.count(Student.id)).filter(Student.school_id == s.id).scalar() or 0
            staff_count = db.query(func.count(User.id)).filter(
                User.school_id == s.id, User.role == UserRole.STAFF.value
            ).scalar() or 0

            plan_name = "None"
            plan_code = "NONE"
            sub_status = "NONE"
            if s.subscription:
                sub_status = (
                    s.subscription.status.value
                    if hasattr(s.subscription.status, "value")
                    else str(s.subscription.status)
                )
                if s.subscription.plan:
                    plan_name = s.subscription.plan.name
                    plan_code = s.subscription.plan.code

            results.append({
                "id": s.id,
                "name": s.name,
                "code": s.code,
                "contact_email": s.contact_email,
                "contact_phone": s.contact_phone,
                "timezone": s.timezone,
                "is_active": s.is_active,
                "student_count": student_count,
                "staff_count": staff_count,
                "plan_name": plan_name,
                "plan_code": plan_code,
                "subscription_status": sub_status,
                "created_at": s.created_at,
            })

        return results

    @staticmethod
    def get_school_details(db: Session, school_id: int) -> Optional[Dict[str, Any]]:
        """Fetch comprehensive institution profile, administrators, subscription quotas, and metrics."""
        school = db.query(School).filter(School.id == school_id).first()
        if not school:
            return None

        # Admins for this school
        admins = db.query(User).filter(
            User.school_id == school_id,
            User.role == UserRole.SCHOOL_ADMIN.value
        ).all()

        student_count = db.query(func.count(Student.id)).filter(Student.school_id == school_id).scalar() or 0
        staff_count = db.query(func.count(User.id)).filter(
            User.school_id == school_id,
            User.role == UserRole.STAFF.value
        ).scalar() or 0
        parent_count = db.query(func.count(User.id)).filter(
            User.school_id == school_id,
            User.role == UserRole.PARENT.value
        ).scalar() or 0

        # Subscription and limits
        sub = school.subscription
        plan = sub.plan if sub else None

        max_students = plan.max_students if plan else 0
        max_staff = plan.max_staff if plan else 0
        student_usage_pct = int((student_count / max_students) * 100) if max_students > 0 else 0
        staff_usage_pct = int((staff_count / max_staff) * 100) if max_staff > 0 else 0

        # Term / Trial duration tracking
        days_remaining = None
        starts_at_date = None
        expires_at_date = None
        if sub:
            now_utc = datetime.now(timezone.utc)
            if sub.expires_at:
                delta = (sub.expires_at.date() - now_utc.date()).days
                days_remaining = max(0, delta)
                expires_at_date = sub.expires_at.strftime("%Y-%m-%d")
            elif school.term_end_date:
                expires_at_date = school.term_end_date.strftime("%Y-%m-%d")

            if sub.starts_at:
                starts_at_date = sub.starts_at.strftime("%Y-%m-%d")
            elif school.term_start_date:
                starts_at_date = school.term_start_date.strftime("%Y-%m-%d")
        else:
            if school.term_start_date:
                starts_at_date = school.term_start_date.strftime("%Y-%m-%d")
            if school.term_end_date:
                expires_at_date = school.term_end_date.strftime("%Y-%m-%d")

        # Recent 10 audit logs for this school
        audits = (
            db.query(AuditLog)
            .filter(AuditLog.school_id == school_id)
            .order_by(AuditLog.created_at.desc())
            .limit(10)
            .all()
        )

        # All available plans for upgrade/downgrade selector
        all_plans = db.query(SubscriptionPlan).filter(SubscriptionPlan.is_active == True).all()

        return {
            "school": school,
            "admins": admins,
            "student_count": student_count,
            "staff_count": staff_count,
            "parent_count": parent_count,
            "subscription": sub,
            "plan": plan,
            "days_remaining": days_remaining,
            "starts_at_date": starts_at_date,
            "expires_at_date": expires_at_date,
            "available_statuses": [s.value for s in SubscriptionStatus],
            "student_usage_pct": min(student_usage_pct, 100),
            "staff_usage_pct": min(staff_usage_pct, 100),
            "audits": audits,
            "available_plans": all_plans,
        }

    @staticmethod
    def create_school(
        db: Session,
        super_admin: User,
        name: str,
        code: str,
        contact_email: str,
        contact_phone: Optional[str],
        address: Optional[str],
        timezone_str: str,
        plan_id: int,
        admin_first_name: str,
        admin_last_name: str,
        admin_email: str,
        admin_password: str,
        admin_phone: Optional[str] = None,
        is_trial: bool = True,
        trial_start_date: Optional[str] = None,
        trial_end_date: Optional[str] = None,
        logo_url: Optional[str] = None,
        payment_reference: Optional[str] = None,
        ip_address: str = "127.0.0.1",
    ) -> Tuple[Optional[School], Optional[str]]:
        """
        Atomically provision a new school institution, its subscription tier,
        free trial or paid term parameters, and its primary School Administrator account.
        """
        clean_code = code.strip().upper()
        clean_school_email = contact_email.strip().lower()
        clean_admin_email = admin_email.strip().lower()

        # Validation: code uniqueness
        existing_code = db.query(School).filter(School.code == clean_code).first()
        if existing_code:
            return None, f"School code '{clean_code}' is already registered."

        # Validation: admin email uniqueness
        existing_user = db.query(User).filter(User.email == clean_admin_email).first()
        if existing_user:
            return None, f"An account with email '{clean_admin_email}' already exists."

        # Verify plan
        plan = db.query(SubscriptionPlan).filter(SubscriptionPlan.id == plan_id).first()
        if not plan:
            return None, "Selected subscription plan does not exist."

        # Term / Trial date processing
        now_utc = datetime.now(timezone.utc)
        if trial_start_date:
            try:
                d_start = datetime.strptime(trial_start_date.strip(), "%Y-%m-%d").date()
                starts_at = datetime.combine(d_start, datetime.min.time(), tzinfo=timezone.utc)
            except Exception:
                starts_at = now_utc
        else:
            starts_at = now_utc

        if trial_end_date:
            try:
                d_end = datetime.strptime(trial_end_date.strip(), "%Y-%m-%d").date()
                expires_at = datetime.combine(d_end, datetime.max.time().replace(microsecond=0), tzinfo=timezone.utc)
            except Exception:
                expires_at = starts_at + timedelta(days=90)
        else:
            # 1 Academic Term is standard 90 days (~3 months)
            expires_at = starts_at + timedelta(days=90)

        if expires_at <= starts_at:
            return None, "Subscription end date must be after start date."

        initial_sub_status = SubscriptionStatus.TRIAL if is_trial else SubscriptionStatus.ACTIVE

        # 1. Create School
        new_school = School(
            name=name.strip(),
            code=clean_code,
            contact_email=clean_school_email,
            contact_phone=contact_phone.strip() if contact_phone else None,
            address=address.strip() if address else None,
            timezone=timezone_str or "Africa/Lagos",
            is_active=True,
            logo_url=logo_url.strip() if logo_url else None,
            current_term="First Term",
            academic_session="2026/2027",
            term_start_date=starts_at.date(),
            term_end_date=expires_at.date(),
        )
        db.add(new_school)
        db.flush()

        # 2. Create School Subscription (1-Term Trial or Paid Term)
        sub = SchoolSubscription(
            school_id=new_school.id,
            plan_id=plan.id,
            status=initial_sub_status,
            starts_at=starts_at,
            expires_at=expires_at,
            auto_renew=True,
            billing_cycle="term",
        )
        db.add(sub)
        db.flush()

        # 3. Create Primary School Administrator User
        admin_user = User(
            school_id=new_school.id,
            email=clean_admin_email,
            hashed_password=hash_password(admin_password),
            first_name=admin_first_name.strip(),
            last_name=admin_last_name.strip(),
            phone_number=admin_phone.strip() if admin_phone else contact_phone,
            role=UserRole.SCHOOL_ADMIN,
            is_active=True,
            is_verified=True,
        )
        db.add(admin_user)
        db.flush()

        # 4. Audit Log
        audit = AuditLog(
            school_id=new_school.id,
            actor_user_id=super_admin.id,
            event_type="PLATFORM_SCHOOL_CREATED",
            target_type="School",
            target_id=str(new_school.id),
            ip_address=ip_address,
            details_json=json.dumps({
                "school_name": new_school.name,
                "school_code": new_school.code,
                "plan": plan.name,
                "subscription_type": "TRIAL" if is_trial else "PAID",
                "subscription_status": sub.status.value if hasattr(sub.status, "value") else str(sub.status),
                "has_logo": bool(new_school.logo_url),
                "logo_url": new_school.logo_url,
                "payment_reference": payment_reference,
                "starts_at": sub.starts_at.isoformat(),
                "expires_at": sub.expires_at.isoformat() if sub.expires_at else None,
                "initial_admin": admin_user.email,
            }),
        )
        db.add(audit)
        db.commit()
        db.refresh(new_school)

        return new_school, None

    @staticmethod
    def update_school(
        db: Session,
        super_admin: User,
        school_id: int,
        name: str,
        code: str,
        contact_email: str,
        contact_phone: Optional[str],
        address: Optional[str],
        timezone_str: str,
        is_active: bool,
        logo_url: Optional[str] = None,
        ip_address: str = "127.0.0.1",
    ) -> Tuple[Optional[School], Optional[str]]:
        """Update institution profile, contact info, logo, and active state."""
        school = db.query(School).filter(School.id == school_id).first()
        if not school:
            return None, "School institution not found."

        clean_code = code.strip().upper()
        if clean_code != school.code:
            existing = db.query(School).filter(School.code == clean_code).first()
            if existing:
                return None, f"School code '{clean_code}' is already registered to another institution."

        old_data = {
            "name": school.name,
            "code": school.code,
            "contact_email": school.contact_email,
            "is_active": school.is_active,
            "logo_url": school.logo_url,
        }

        school.name = name.strip()
        school.code = clean_code
        school.contact_email = contact_email.strip().lower()
        school.contact_phone = contact_phone.strip() if contact_phone else None
        school.address = address.strip() if address else None
        school.timezone = timezone_str or "Africa/Lagos"
        school.is_active = is_active
        if logo_url is not None:
            school.logo_url = logo_url.strip() if logo_url else None

        audit = AuditLog(
            school_id=school.id,
            actor_user_id=super_admin.id,
            event_type="PLATFORM_SCHOOL_UPDATED",
            target_type="School",
            target_id=str(school.id),
            ip_address=ip_address,
            details_json=json.dumps({
                "old": old_data,
                "new": {
                    "name": school.name,
                    "code": school.code,
                    "contact_email": school.contact_email,
                    "is_active": school.is_active,
                }
            }),
        )
        db.add(audit)
        db.commit()
        db.refresh(school)

        return school, None

    @staticmethod
    def delete_school(
        db: Session,
        super_admin: User,
        school_id: int,
        ip_address: str = "127.0.0.1",
    ) -> Tuple[bool, str]:
        """
        Permanently delete a school tenant and all its associated institutional data.
        Deletes in strict dependency order to satisfy foreign key constraints.
        """
        school = db.query(School).filter(School.id == school_id).first()
        if not school:
            return False, "School institution not found."

        school_name = school.name
        school_code = school.code

        # 1. Pickup records
        db.query(PickupRecord).filter(PickupRecord.school_id == school_id).delete(synchronize_session=False)

        # 2. Arrival records
        db.query(ArrivalRecord).filter(ArrivalRecord.school_id == school_id).delete(synchronize_session=False)

        # 3. QR passes
        db.query(QRPass).filter(QRPass.school_id == school_id).delete(synchronize_session=False)

        # 4. Student Guardian links
        student_ids = [s[0] for s in db.query(Student.id).filter(Student.school_id == school_id).all()]
        if student_ids:
            db.query(StudentGuardian).filter(StudentGuardian.student_id.in_(student_ids)).delete(synchronize_session=False)

        # 5. Students
        db.query(Student).filter(Student.school_id == school_id).delete(synchronize_session=False)

        # 6. Class groups
        db.query(ClassGroup).filter(ClassGroup.school_id == school_id).delete(synchronize_session=False)

        # 7. Parent & Staff profiles of users in this school
        user_ids = [u[0] for u in db.query(User.id).filter(User.school_id == school_id).all()]
        if user_ids:
            db.query(ParentProfile).filter(ParentProfile.user_id.in_(user_ids)).delete(synchronize_session=False)
            db.query(StaffProfile).filter(StaffProfile.user_id.in_(user_ids)).delete(synchronize_session=False)

        # 8. Users in this school
        db.query(User).filter(User.school_id == school_id).delete(synchronize_session=False)

        # 9. School subscriptions & settings
        db.query(SchoolSubscription).filter(SchoolSubscription.school_id == school_id).delete(synchronize_session=False)
        db.query(SchoolSetting).filter(SchoolSetting.school_id == school_id).delete(synchronize_session=False)

        # 10. School audit logs
        db.query(AuditLog).filter(AuditLog.school_id == school_id).delete(synchronize_session=False)

        # 11. Finally, delete the School record
        db.delete(school)

        # 12. Record global audit entry
        global_audit = AuditLog(
            school_id=None,
            actor_user_id=super_admin.id,
            event_type="PLATFORM_SCHOOL_DELETED",
            target_type="School",
            target_id=str(school_id),
            ip_address=ip_address,
            details_json=json.dumps({"name": school_name, "code": school_code}),
        )
        db.add(global_audit)
        db.commit()

        return True, f"Institution '{school_name}' ({school_code}) has been permanently deleted."

    @staticmethod
    def update_school_status(
        db: Session,
        school_id: int,
        super_admin: User,
        action: str,
        reason: Optional[str] = None,
        ip_address: str = "127.0.0.1",
    ) -> Tuple[bool, str]:
        """
        Transition school state between ACTIVE, SUSPENDED, and DEACTIVATED.
        When inactive/suspended, all tenant accounts are immediately locked out.
        """
        school = db.query(School).filter(School.id == school_id).first()
        if not school:
            return False, "School not found."

        act = action.strip().lower()
        prev_status = "ACTIVE" if school.is_active else "INACTIVE"

        if act == "activate":
            school.is_active = True
            if school.subscription:
                school.subscription.status = SubscriptionStatus.ACTIVE
                now_utc = datetime.now(timezone.utc)
                if school.subscription.expires_at:
                    exp = school.subscription.expires_at if school.subscription.expires_at.tzinfo else school.subscription.expires_at.replace(tzinfo=timezone.utc)
                    if exp <= now_utc:
                        # Reset expiration to a standard 90-day term so re-activated school is active
                        school.subscription.expires_at = now_utc + timedelta(days=90)
            new_status = "ACTIVE"
            msg = f"School '{school.name}' has been successfully activated."
        elif act == "suspend":
            school.is_active = False
            if school.subscription:
                school.subscription.status = SubscriptionStatus.SUSPENDED
            new_status = "SUSPENDED"
            msg = f"School '{school.name}' has been SUSPENDED."
        elif act == "deactivate":
            school.is_active = False
            if school.subscription:
                school.subscription.status = SubscriptionStatus.CANCELLED
            new_status = "DEACTIVATED"
            msg = f"School '{school.name}' has been deactivated."
        else:
            return False, f"Unknown status action: {action}"

        audit = AuditLog(
            school_id=school.id,
            actor_user_id=super_admin.id,
            event_type="PLATFORM_SCHOOL_STATUS_CHANGED",
            target_type="School",
            target_id=str(school.id),
            ip_address=ip_address,
            details_json=json.dumps({
                "action": act,
                "previous_state": prev_status,
                "new_state": new_status,
                "reason": reason or "Super admin administrative action",
            }),
        )
        db.add(audit)
        db.commit()

        return True, msg

    @staticmethod
    def update_school_plan(
        db: Session,
        school_id: int,
        super_admin: User,
        new_plan_id: int,
        status_str: Optional[str] = None,
        billing_cycle: Optional[str] = None,
        current_term: Optional[str] = None,
        academic_session: Optional[str] = None,
        starts_at_str: Optional[str] = None,
        expires_at_str: Optional[str] = None,
        auto_renew: Optional[bool] = None,
        ip_address: str = "127.0.0.1",
    ) -> Tuple[bool, str]:
        """Upgrade, downgrade, or update trial/term dates, academic term schedule, and status of a school's subscription."""
        school = db.query(School).filter(School.id == school_id).first()
        if not school:
            return False, "School not found."

        new_plan = db.query(SubscriptionPlan).filter(SubscriptionPlan.id == new_plan_id).first()
        if not new_plan:
            return False, "Selected plan not found."

        now_utc = datetime.now(timezone.utc)

        # Parse dates if supplied
        d_start = None
        d_end = None
        if starts_at_str and starts_at_str.strip():
            try:
                d_start = datetime.strptime(starts_at_str.strip(), "%Y-%m-%d").date()
            except Exception:
                return False, "Invalid start date format (must be YYYY-MM-DD)."

        if expires_at_str and expires_at_str.strip():
            try:
                d_end = datetime.strptime(expires_at_str.strip(), "%Y-%m-%d").date()
            except Exception:
                return False, "Invalid end date format (must be YYYY-MM-DD)."

        # Determine effective billing cycle
        effective_cycle = (billing_cycle or (school.subscription.billing_cycle if school.subscription else "term") or "term").lower()

        # Validate date relationship and 4-month rule for single term
        if d_start and d_end:
            if d_end <= d_start:
                return False, "Term end date must be after start date."
            if effective_cycle == "term":
                from app.services.subscription_service import SubscriptionService
                valid_term, term_err = SubscriptionService.validate_term_dates(d_start, d_end)
                if not valid_term:
                    return False, term_err

        # Create or update subscription
        if not school.subscription:
            sub = SchoolSubscription(
                school_id=school.id,
                plan_id=new_plan.id,
                status=SubscriptionStatus.TRIAL if status_str == "TRIAL" else SubscriptionStatus.ACTIVE,
                starts_at=datetime.combine(d_start, datetime.min.time(), tzinfo=timezone.utc) if d_start else now_utc,
                expires_at=datetime.combine(d_end, datetime.max.time().replace(microsecond=0), tzinfo=timezone.utc) if d_end else (now_utc + timedelta(days=90)),
                auto_renew=auto_renew if auto_renew is not None else True,
                billing_cycle=effective_cycle,
            )
            db.add(sub)
        else:
            sub = school.subscription
            sub.plan_id = new_plan.id
            sub.billing_cycle = effective_cycle
            if d_start:
                sub.starts_at = datetime.combine(d_start, datetime.min.time(), tzinfo=timezone.utc)
            if d_end:
                sub.expires_at = datetime.combine(d_end, datetime.max.time().replace(microsecond=0), tzinfo=timezone.utc)
            if auto_renew is not None:
                sub.auto_renew = auto_renew

        # Sync School Academic Term & Session schedule
        if current_term and current_term.strip():
            school.current_term = current_term.strip()
        if academic_session and academic_session.strip():
            school.academic_session = academic_session.strip()
        if d_start:
            school.term_start_date = d_start
        if d_end:
            school.term_end_date = d_end

        # Update status if supplied and sync school.is_active
        if status_str:
            clean_status = status_str.strip().upper()
            try:
                sub.status = SubscriptionStatus(clean_status)
                if clean_status in ["ACTIVE", "TRIAL"]:
                    school.is_active = True
                elif clean_status in ["SUSPENDED", "CANCELLED", "PAST_DUE"]:
                    school.is_active = False
            except ValueError:
                pass

        audit = AuditLog(
            school_id=school.id,
            actor_user_id=super_admin.id,
            event_type="PLATFORM_SCHOOL_PLAN_CHANGED",
            target_type="SchoolSubscription",
            target_id=str(school.id),
            ip_address=ip_address,
            details_json=json.dumps({
                "new_plan": new_plan.name,
                "new_plan_code": new_plan.code,
                "status": sub.status.value if hasattr(sub.status, "value") else str(sub.status),
                "billing_cycle": sub.billing_cycle,
                "current_term": school.current_term,
                "academic_session": school.academic_session,
                "term_start_date": school.term_start_date.isoformat() if school.term_start_date else None,
                "term_end_date": school.term_end_date.isoformat() if school.term_end_date else None,
                "starts_at": sub.starts_at.isoformat() if sub.starts_at else None,
                "expires_at": sub.expires_at.isoformat() if sub.expires_at else None,
                "school_is_active": school.is_active,
            }),
        )
        db.add(audit)
        db.commit()

        status_text = "1-Term Free Trial" if sub.status == SubscriptionStatus.TRIAL else "Active Subscription"
        cycle_text = "Full Session (10% OFF)" if sub.is_session_subscription else "Single Term"
        return True, f"Subscription & schedule for '{school.name}' updated to {new_plan.name} ({status_text} - {cycle_text})."

    @staticmethod
    def list_plans(db: Session) -> List[Dict[str, Any]]:
        """List all subscription tiers with enrollment numbers."""
        plans = db.query(SubscriptionPlan).order_by(SubscriptionPlan.price_kobo.asc()).all()
        results = []
        for p in plans:
            enrolled = db.query(func.count(SchoolSubscription.id)).filter(
                SchoolSubscription.plan_id == p.id
            ).scalar() or 0
            results.append({
                "id": p.id,
                "name": p.name,
                "code": p.code,
                "min_students": getattr(p, "min_students", 0) or 0,
                "max_students": p.max_students,
                "capacity_display": p.capacity_display,
                "max_staff": p.max_staff,
                "price_cents": p.price_kobo,
                "price_dollars": round(p.price_kobo / 100.0, 2) if (p.price_kobo % 100 != 0) else (p.price_kobo // 100),
                "price_kobo": p.price_kobo,
                "price_naira": round(p.price_kobo / 100.0, 2) if (p.price_kobo % 100 != 0) else (p.price_kobo // 100),
                "currency": p.currency or "USD",
                "billing_interval": getattr(p, "billing_interval", "term") or "term",
                "description": getattr(p, "description", None) or p.capacity_display,
                "features_json": p.features_json,
                "features_dict": p.features_dict,
                "is_active": p.is_active,
                "enrolled_count": enrolled,
            })
        return results

    @staticmethod
    def get_plan(db: Session, plan_id: int) -> Optional[SubscriptionPlan]:
        """Fetch subscription plan by primary key."""
        return db.query(SubscriptionPlan).filter(SubscriptionPlan.id == plan_id).first()

    @staticmethod
    def get_plan_details(db: Session, plan_id: int) -> Optional[Dict[str, Any]]:
        """Fetch subscription plan with enrolled school count."""
        plan = db.query(SubscriptionPlan).filter(SubscriptionPlan.id == plan_id).first()
        if not plan:
            return None
        enrolled = db.query(func.count(SchoolSubscription.id)).filter(
            SchoolSubscription.plan_id == plan.id
        ).scalar() or 0
        return {
            "plan": plan,
            "enrolled_count": enrolled,
            "min_students": getattr(plan, "min_students", 0) or 0,
            "max_students": plan.max_students,
            "capacity_display": plan.capacity_display,
            "max_staff": plan.max_staff,
            "billing_interval": getattr(plan, "billing_interval", "term") or "term",
            "description": getattr(plan, "description", None),
            "features_json": plan.features_json,
            "features_dict": plan.features_dict,
            "price_dollars": round(plan.price_kobo / 100.0, 2) if (plan.price_kobo % 100 != 0) else (plan.price_kobo // 100),
            "price_cents": plan.price_kobo,
            "price_naira": round(plan.price_kobo / 100.0, 2) if (plan.price_kobo % 100 != 0) else (plan.price_kobo // 100),
        }

    @staticmethod
    def create_plan(
        db: Session,
        super_admin: User,
        name: str,
        code: str,
        max_students: int,
        max_staff: int,
        price_dollars: Union[float, int],
        min_students: int = 0,
        billing_interval: str = "term",
        description: Optional[str] = None,
        features_json: Optional[str] = None,
        currency: str = "USD",
        price_naira: Optional[Union[float, int]] = None,
        ip_address: str = "127.0.0.1",
    ) -> Tuple[Optional[SubscriptionPlan], Optional[str]]:
        """Define a new platform subscription tier priced in Dollars."""
        clean_code = code.strip().upper()
        existing = db.query(SubscriptionPlan).filter(SubscriptionPlan.code == clean_code).first()
        if existing:
            return None, f"Subscription plan code '{clean_code}' already exists."

        # If price_naira was passed by legacy tests or callers, honor it as dollar value
        final_price_dollars = float(price_dollars if price_dollars is not None else (price_naira or 0))

        plan = SubscriptionPlan(
            name=name.strip(),
            code=clean_code,
            min_students=int(min_students) if min_students is not None else 0,
            max_students=max_students,
            max_staff=max_staff,
            price_kobo=int(round(final_price_dollars * 100)),  # stored in cents
            currency=currency.strip().upper() if currency else "USD",
            billing_interval=billing_interval or "term",
            description=description.strip() if description else None,
            features_json=features_json,
            is_active=True,
        )
        db.add(plan)
        db.flush()

        audit = AuditLog(
            school_id=None,
            actor_user_id=super_admin.id,
            event_type="PLATFORM_PLAN_CREATED",
            target_type="SubscriptionPlan",
            target_id=str(plan.id),
            ip_address=ip_address,
            details_json=json.dumps({
                "plan_name": plan.name,
                "code": plan.code,
                "min_students": plan.min_students,
                "max_students": plan.max_students,
                "capacity": plan.capacity_display,
                "price_dollars": final_price_dollars,
                "currency": plan.currency,
            }),
        )
        db.add(audit)
        db.commit()
        db.refresh(plan)

        return plan, None

    @staticmethod
    def update_plan(
        db: Session,
        super_admin: User,
        plan_id: int,
        name: str,
        code: str,
        max_students: int,
        max_staff: int,
        price_dollars: Union[float, int],
        min_students: Optional[int] = None,
        billing_interval: Optional[str] = "term",
        description: Optional[str] = None,
        features_json: Optional[str] = None,
        is_active: bool = True,
        currency: str = "USD",
        ip_address: str = "127.0.0.1",
    ) -> Tuple[Optional[SubscriptionPlan], Optional[str]]:
        """Update an existing subscription plan tier's quotas, price, and status."""
        plan = db.query(SubscriptionPlan).filter(SubscriptionPlan.id == plan_id).first()
        if not plan:
            return None, "Subscription plan not found."

        clean_code = code.strip().upper()
        if clean_code != plan.code:
            existing = db.query(SubscriptionPlan).filter(SubscriptionPlan.code == clean_code).first()
            if existing:
                return None, f"Plan code '{clean_code}' is already used by another plan."

        old_details = {
            "name": plan.name,
            "code": plan.code,
            "min_students": getattr(plan, "min_students", 0),
            "max_students": plan.max_students,
            "capacity": plan.capacity_display,
            "max_staff": plan.max_staff,
            "price_dollars": round(plan.price_kobo / 100.0, 2) if (plan.price_kobo % 100 != 0) else (plan.price_kobo // 100),
            "is_active": plan.is_active,
        }

        final_price = float(price_dollars)
        plan.name = name.strip()
        plan.code = clean_code
        if min_students is not None:
            plan.min_students = int(min_students)
        plan.max_students = max_students
        plan.max_staff = max_staff
        plan.price_kobo = int(round(final_price * 100))  # cents
        plan.currency = currency.strip().upper() if currency else "USD"
        if billing_interval is not None:
            plan.billing_interval = billing_interval
        if description is not None:
            plan.description = description.strip() if description else None
        if features_json is not None:
            plan.features_json = features_json
        plan.is_active = is_active

        audit = AuditLog(
            school_id=None,
            actor_user_id=super_admin.id,
            event_type="PLATFORM_PLAN_UPDATED",
            target_type="SubscriptionPlan",
            target_id=str(plan.id),
            ip_address=ip_address,
            details_json=json.dumps({
                "plan_id": plan.id,
                "old": old_details,
                "new": {
                    "name": plan.name,
                    "code": plan.code,
                    "min_students": plan.min_students,
                    "max_students": plan.max_students,
                    "capacity": plan.capacity_display,
                    "max_staff": plan.max_staff,
                    "price_dollars": final_price,
                    "is_active": plan.is_active,
                }
            }),
        )
        db.add(audit)
        db.commit()
        db.refresh(plan)

        return plan, None

    @staticmethod
    def delete_plan(
        db: Session,
        super_admin: User,
        plan_id: int,
        ip_address: str = "127.0.0.1",
    ) -> Tuple[bool, str]:
        """
        Safely delete a subscription plan.
        Enforces foreign key safeguard: Cannot delete if any schools are actively enrolled.
        """
        plan = db.query(SubscriptionPlan).filter(SubscriptionPlan.id == plan_id).first()
        if not plan:
            return False, "Subscription plan not found."

        enrolled_count = db.query(func.count(SchoolSubscription.id)).filter(
            SchoolSubscription.plan_id == plan_id
        ).scalar() or 0

        if enrolled_count > 0:
            return False, (
                f"Cannot delete plan '{plan.name}' because {enrolled_count} school(s) "
                f"are currently enrolled. Please reassign those schools or deactivate the plan instead."
            )

        plan_name = plan.name
        plan_code = plan.code

        db.delete(plan)

        audit = AuditLog(
            school_id=None,
            actor_user_id=super_admin.id,
            event_type="PLATFORM_PLAN_DELETED",
            target_type="SubscriptionPlan",
            target_id=str(plan_id),
            ip_address=ip_address,
            details_json=json.dumps({"plan_name": plan_name, "code": plan_code}),
        )
        db.add(audit)
        db.commit()

        return True, f"Subscription plan '{plan_name}' has been permanently deleted."

    @staticmethod
    def get_platform_audit_logs(
        db: Session,
        event_filter: Optional[str] = None,
        school_id_filter: Optional[int] = None,
        limit: int = 150,
    ) -> List[AuditLog]:
        """Query platform-wide audit events with optional event/school filtering."""
        query = db.query(AuditLog)

        if event_filter:
            query = query.filter(AuditLog.event_type == event_filter.strip())

        if school_id_filter:
            query = query.filter(AuditLog.school_id == school_id_filter)

        return query.order_by(AuditLog.created_at.desc()).limit(limit).all()

    @staticmethod
    def export_audit_logs_csv(
        db: Session,
        event_filter: Optional[str] = None,
        school_id_filter: Optional[int] = None,
    ) -> str:
        """Export platform audit records to CSV with formula injection sanitization."""
        logs = PlatformService.get_platform_audit_logs(
            db, event_filter=event_filter, school_id_filter=school_id_filter, limit=1000
        )

        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow([
            "Audit ID",
            "Timestamp UTC",
            "School ID",
            "School Name",
            "Actor Email",
            "Event Type",
            "Target Type",
            "Target ID",
            "IP Address",
            "Details",
        ])

        for log in logs:
            school_name = log.school.name if log.school else "Platform Global"
            actor_email = log.actor.email if log.actor else "System"

            writer.writerow([
                log.id,
                log.created_at.isoformat() if log.created_at else "",
                log.school_id or "",
                sanitize_csv_field(school_name),
                sanitize_csv_field(actor_email),
                sanitize_csv_field(log.event_type),
                sanitize_csv_field(log.target_type),
                sanitize_csv_field(log.target_id),
                sanitize_csv_field(log.ip_address),
                sanitize_csv_field(log.details_json or ""),
            ])

        return output.getvalue()
