"""SchoolPass Subscription Service.

Handles subscription lifecycle operations, including checking whether a school tenant
has reached the end of its subscription period or used up its subscription plan
(e.g. period expiration, past due status, or student capacity exhaustion),
and automatically suspending non-operational schools.
"""

from datetime import datetime, timezone, timedelta, date
import calendar
import json
import logging
from typing import List, Optional, Tuple
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models.audit import AuditLog
from app.models.school import School
from app.models.subscription import SchoolSubscription, SubscriptionPlan, SubscriptionStatus, SubscriptionPayment
from app.services.exchange_rate_service import ExchangeRateService

logger = logging.getLogger("school_pickup.subscription_service")


class SubscriptionService:
    """Business logic for subscription lifecycle and automated policy enforcement."""

    @staticmethod
    def validate_term_dates(start_date: date, end_date: date) -> Tuple[bool, Optional[str]]:
        """
        Validate academic term start and end dates.
        Constraint: term end date cannot be more than 4 months from start date.
        """
        if not start_date or not end_date:
            return False, "Both term start date and end date are required."
        if end_date <= start_date:
            return False, "Term end date must be after term start date."

        # Compute maximum allowed end date: exactly 4 calendar months
        year = start_date.year + (start_date.month + 4 - 1) // 12
        month = (start_date.month + 4 - 1) % 12 + 1
        max_days_in_month = calendar.monthrange(year, month)[1]
        max_end_date = date(year, month, min(start_date.day, max_days_in_month))

        if end_date > max_end_date:
            return False, (
                f"Academic term duration cannot exceed 4 months from start date. "
                f"Maximum allowed end date is {max_end_date.strftime('%B %d, %Y')}."
            )

        return True, None

    @staticmethod
    def update_school_term_dates(
        db: Session,
        school_id: int,
        current_term: str,
        academic_session: str,
        start_date: date,
        end_date: date,
        actor_user_id: Optional[int] = None,
        ip_address: str = "127.0.0.1",
    ) -> Tuple[bool, str]:
        """
        Set or update a school's current academic term, session, start date and end date.
        Enforces maximum 4-month term duration constraint.
        """
        school = db.query(School).filter_by(id=school_id).first()
        if not school:
            return False, "School not found."

        valid, err_msg = SubscriptionService.validate_term_dates(start_date, end_date)
        if not valid:
            return False, err_msg or "Invalid term dates."

        term_clean = (current_term or "First Term").strip()
        session_clean = (academic_session or "2026/2027").strip()

        school.current_term = term_clean
        school.academic_session = session_clean
        school.term_start_date = start_date
        school.term_end_date = end_date

        # If school has an active single-term subscription or trial, sync subscription dates
        sub = school.subscription
        if sub and not sub.is_session_subscription:
            sub.starts_at = datetime.combine(start_date, datetime.min.time(), tzinfo=timezone.utc)
            now_utc = datetime.now(timezone.utc)
            new_exp = datetime.combine(end_date, datetime.max.time().replace(microsecond=0), tzinfo=timezone.utc)
            if new_exp > now_utc or sub.is_expired:
                sub.expires_at = new_exp

        # Audit log entry
        audit = AuditLog(
            school_id=school.id,
            actor_user_id=actor_user_id,
            event_type="SCHOOL_TERM_DATES_UPDATED",
            target_type="School",
            target_id=str(school.id),
            ip_address=ip_address,
            details_json=json.dumps({
                "action": "update_term_dates",
                "current_term": term_clean,
                "academic_session": session_clean,
                "term_start_date": start_date.isoformat(),
                "term_end_date": end_date.isoformat(),
                "duration_days": (end_date - start_date).days,
            }),
        )
        db.add(audit)
        db.commit()

        return True, f"Academic term dates updated successfully for {term_clean} ({session_clean})."

    @staticmethod
    def calculate_pricing(
        plan: SubscriptionPlan,
        billing_cycle: str = "term",
        fx_rate: Optional[float] = None,
    ) -> dict:
        """
        Calculate subscription pricing for a single term or whole session (3 terms with 10% discount).
        """
        if fx_rate is None:
            fx_rate = ExchangeRateService.get_usd_to_ngn_rate()

        cycle = (billing_cycle or "term").lower()
        is_session = cycle == "session"
        terms_count = 3 if is_session else 1
        discount_percent = 10.0 if is_session else 0.0

        base_cents = plan.price_kobo
        base_usd = plan.price_dollars

        if is_session:
            undiscounted_cents = base_cents * 3
            discount_cents = round(undiscounted_cents * 0.10)
            final_cents = undiscounted_cents - discount_cents

            undiscounted_usd = round(base_usd * 3, 2)
            discount_usd = round(undiscounted_usd * 0.10, 2)
            final_usd = round(undiscounted_usd - discount_usd, 2)
        else:
            undiscounted_cents = base_cents
            discount_cents = 0
            final_cents = base_cents

            undiscounted_usd = base_usd
            discount_usd = 0.0
            final_usd = base_usd

        amount_kobo = ExchangeRateService.convert_cents_to_kobo(final_cents, fx_rate)
        amount_naira = round(amount_kobo / 100.0, 2)

        undiscounted_kobo = ExchangeRateService.convert_cents_to_kobo(undiscounted_cents, fx_rate)
        undiscounted_naira = round(undiscounted_kobo / 100.0, 2)
        naira_savings = round(undiscounted_naira - amount_naira, 2) if is_session else 0.0

        return {
            "billing_cycle": "session" if is_session else "term",
            "billing_cycle_display": "Full Academic Session (3 Terms - 10% OFF)" if is_session else "Single Academic Term",
            "terms_count": terms_count,
            "discount_percent": discount_percent,
            "undiscounted_usd": undiscounted_usd,
            "discount_usd": discount_usd,
            "final_usd": final_usd,
            "final_cents": final_cents,
            "amount_kobo": amount_kobo,
            "amount_naira": amount_naira,
            "undiscounted_naira": undiscounted_naira,
            "naira_savings": naira_savings,
            "fx_rate": fx_rate,
        }

    @staticmethod
    def is_end_of_period_reached(school: School) -> Tuple[bool, str]:
        """
        Check if the school has reached the end of its subscription period.
        
        Returns:
            (True, reason) if the subscription expiration date/time has arrived.
            (False, "") if the subscription is still within its active validity period or ongoing.
        """
        if not school:
            return False, ""

        sub = school.subscription
        if not sub:
            return True, "No subscription plan configured for this institution."

        if not sub.expires_at:
            # Ongoing / unlimited plan has no end date
            return False, ""

        now_utc = datetime.now(timezone.utc)
        exp = sub.expires_at if sub.expires_at.tzinfo else sub.expires_at.replace(tzinfo=timezone.utc)

        if now_utc >= exp or sub.is_expired:
            exp_str = sub.expires_at_formatted if hasattr(sub, "expires_at_formatted") else str(sub.expires_at)
            return True, f"End of subscription period reached (period ended on {exp_str})."

        if sub.days_remaining is not None and sub.days_remaining <= 0 and now_utc >= exp:
            return True, "End of subscription period reached (0 days remaining)."

        return False, ""

    @staticmethod
    def is_plan_capacity_used_up(db: Session, school: School) -> Tuple[bool, str]:
        """
        Check if the school has used up its subscription plan capacity (all student quota exhausted).
        
        Returns:
            (True, reason) if student capacity has reached or exceeded plan limit.
            (False, "") if capacity is not yet used up or unlimited.
        """
        if not school or not school.subscription or not school.subscription.plan:
            return False, ""

        plan = school.subscription.plan
        if plan.max_students and plan.max_students > 0:
            from app.models.student import Student
            student_count = db.query(func.count(Student.id)).filter(
                Student.school_id == school.id,
                Student.is_active == True
            ).scalar() or 0
            if student_count >= plan.max_students:
                return True, f"School has used up its subscription plan capacity ({student_count}/{plan.max_students} students enrolled)."

        return False, ""

    @staticmethod
    def is_school_subscription_used_up(school: School, db: Optional[Session] = None) -> Tuple[bool, str]:
        """
        Evaluate if a school has used up its subscription plan or reached the end of its period.
        
        Evaluates:
        1. End of subscription period reached (expiration timestamp in the past or now).
        2. Terminal subscription status (PAST_DUE or CANCELLED).
        3. Plan capacity completely used up (when DB session is available).
        
        Returns:
            (True, reason_string) if the subscription plan is used up / period ended.
            (False, "") if the subscription is active, ongoing, and within capacity.
        """
        if not school:
            return False, ""

        sub = school.subscription
        if not sub:
            return True, "No subscription plan configured for this institution."

        # 1. End of subscription period reached
        period_ended, period_reason = SubscriptionService.is_end_of_period_reached(school)
        if period_ended:
            return True, period_reason

        # 2. Terminal / past-due statuses
        if sub.status == SubscriptionStatus.PAST_DUE:
            return True, "Subscription plan payment is past due and grace period has elapsed."
        if sub.status == SubscriptionStatus.CANCELLED:
            return True, "Subscription plan was cancelled."

        # 3. Plan quota / capacity used up (if DB session provided)
        if db is not None:
            cap_used_up, cap_reason = SubscriptionService.is_plan_capacity_used_up(db, school)
            if cap_used_up:
                return True, cap_reason

        return False, ""

    @staticmethod
    def auto_suspend_school_if_used_up(
        db: Session,
        school: School,
        actor_user_id: Optional[int] = None,
        ip_address: str = "127.0.0.1",
    ) -> Tuple[bool, Optional[str]]:
        """
        Check if a school has reached the end of its subscription period or used up its plan,
        and automatically suspend it if so.
        
        When suspended:
        - school.is_active is set to False
        - school.subscription.status is set to SubscriptionStatus.SUSPENDED
        - An audit log event 'SUBSCRIPTION_AUTO_SUSPENDED' is recorded
        - Users can still log in, but adding students/staff and scanner access are blocked
        
        Returns:
            (True, reason) if the school was newly auto-suspended.
            (False, None) if not used up or already suspended.
        """
        if not school:
            return False, None

        is_used_up, reason = SubscriptionService.is_school_subscription_used_up(school, db=db)
        if not is_used_up:
            return False, None

        sub = school.subscription

        # Check if already fully suspended in DB to prevent redundant writes / duplicate audit entries
        already_suspended = (not school.is_active) and (sub is not None and sub.status == SubscriptionStatus.SUSPENDED)
        if already_suspended:
            return False, None

        # Transition state to SUSPENDED
        school.is_active = False
        if sub:
            sub.status = SubscriptionStatus.SUSPENDED

        # Record audit trail
        audit = AuditLog(
            school_id=school.id,
            actor_user_id=actor_user_id,
            event_type="SUBSCRIPTION_AUTO_SUSPENDED",
            target_type="School",
            target_id=str(school.id),
            ip_address=ip_address,
            details_json=json.dumps({
                "action": "auto_suspend",
                "reason": reason,
                "school_name": school.name,
                "school_code": school.code,
                "plan_name": sub.plan.name if sub and sub.plan else "Unknown",
                "plan_code": sub.plan.code if sub and sub.plan else None,
                "end_of_period_reached": SubscriptionService.is_end_of_period_reached(school)[0],
                "expired_at": sub.expires_at.isoformat() if sub and sub.expires_at else None,
            }),
        )
        db.add(audit)

        try:
            db.commit()
            logger.warning(
                "School '%s' (%s) AUTO-SUSPENDED: %s",
                school.name, school.code, reason
            )
            return True, reason
        except Exception as e:
            db.rollback()
            logger.error("Failed to persist auto-suspend for school %s: %s", school.id, e)
            raise

    @staticmethod
    def auto_suspend_school_if_period_ended(
        db: Session,
        school: School,
        actor_user_id: Optional[int] = None,
        ip_address: str = "127.0.0.1",
    ) -> Tuple[bool, Optional[str]]:
        """Specifically check if the end of subscription period has been reached and auto-suspend."""
        period_ended, reason = SubscriptionService.is_end_of_period_reached(school)
        if not period_ended:
            return False, None
        return SubscriptionService.auto_suspend_school_if_used_up(
            db, school, actor_user_id=actor_user_id, ip_address=ip_address
        )

    @staticmethod
    def auto_suspend_used_up_schools(
        db: Session,
        actor_user_id: Optional[int] = None,
        ip_address: str = "127.0.0.1",
    ) -> List[School]:
        """
        Sweep all registered schools and auto-suspend any school whose subscription period
        has reached its end or whose subscription plan is used up.
        
        Returns:
            List of School objects that were newly auto-suspended during this sweep.
        """
        schools = db.query(School).all()
        suspended_schools: List[School] = []

        for school in schools:
            newly_suspended, _ = SubscriptionService.auto_suspend_school_if_used_up(
                db=db,
                school=school,
                actor_user_id=actor_user_id,
                ip_address=ip_address,
            )
            if newly_suspended:
                suspended_schools.append(school)

        return suspended_schools

    @staticmethod
    def auto_suspend_schools_whose_period_ended(
        db: Session,
        actor_user_id: Optional[int] = None,
        ip_address: str = "127.0.0.1",
    ) -> List[School]:
        """
        Sweep all registered schools and auto-suspend those that reached the end of their period.
        """
        schools = db.query(School).all()
        suspended_schools: List[School] = []

        for school in schools:
            newly_suspended, _ = SubscriptionService.auto_suspend_school_if_period_ended(
                db=db,
                school=school,
                actor_user_id=actor_user_id,
                ip_address=ip_address,
            )
            if newly_suspended:
                suspended_schools.append(school)

        return suspended_schools

    @staticmethod
    def process_successful_payment(
        db: Session,
        school_id: int,
        payment_reference: str,
        channel: Optional[str] = "paystack",
        actor_user_id: Optional[int] = None,
        ip_address: str = "127.0.0.1",
    ) -> Tuple[bool, str, Optional[SchoolSubscription]]:
        """
        Process a successfully verified Paystack payment:
        1. Mark SubscriptionPayment as SUCCESS.
        2. Activate or renew the school's SchoolSubscription.
        3. Ensure school.is_active = True and operational.
        4. Record SUBSCRIPTION_PAYMENT_SUCCESS in AuditLog.
        """
        payment = db.query(SubscriptionPayment).filter_by(reference=payment_reference).first()
        if not payment:
            return False, f"Payment record for reference '{payment_reference}' not found.", None

        school = db.query(School).filter_by(id=school_id).first()
        if not school:
            return False, f"School with ID {school_id} not found.", None

        plan = db.query(SubscriptionPlan).filter_by(id=payment.plan_id).first()
        if not plan:
            return False, f"Plan with ID {payment.plan_id} not found.", None

        now_utc = datetime.now(timezone.utc)
        current_date = now_utc.date()

        meta = {}
        if payment.metadata_json:
            try:
                meta = json.loads(payment.metadata_json)
            except Exception:
                meta = {}

        chosen_start_date = None
        chosen_end_date = None
        if meta.get("term_start_date"):
            try:
                chosen_start_date = datetime.strptime(meta["term_start_date"], "%Y-%m-%d").date()
            except Exception:
                pass
        if meta.get("term_end_date"):
            try:
                chosen_end_date = datetime.strptime(meta["term_end_date"], "%Y-%m-%d").date()
            except Exception:
                pass

        if meta.get("current_term"):
            school.current_term = meta["current_term"]
        if meta.get("academic_session"):
            school.academic_session = meta["academic_session"]

        payment_cycle = (payment.billing_cycle or "term").lower()

        if chosen_start_date and chosen_end_date:
            school.term_start_date = chosen_start_date
            school.term_end_date = chosen_end_date
            new_starts_at = datetime.combine(chosen_start_date, datetime.min.time(), tzinfo=timezone.utc)

            if payment_cycle == "session":
                # Full academic session: covers 3 terms (~365 days)
                duration_days = 365
                new_expires_at = datetime.combine(chosen_start_date + timedelta(days=duration_days), datetime.max.time().replace(microsecond=0), tzinfo=timezone.utc)
            else:
                # Single term: covers chosen term end date
                duration_days = (chosen_end_date - chosen_start_date).days
                new_expires_at = datetime.combine(chosen_end_date, datetime.max.time().replace(microsecond=0), tzinfo=timezone.utc)
        else:
            # Fallback default when no custom dates were chosen: term start date is current date with 90 days (or 365 days for session)
            school.term_start_date = current_date
            new_starts_at = datetime.combine(current_date, datetime.min.time(), tzinfo=timezone.utc)

            if payment_cycle == "session":
                duration_days = 365
                term_end_date = current_date + timedelta(days=90)
                school.term_end_date = term_end_date
                new_expires_at = datetime.combine(current_date + timedelta(days=duration_days), datetime.max.time().replace(microsecond=0), tzinfo=timezone.utc)
            else:
                duration_days = 90
                term_end_date = current_date + timedelta(days=duration_days)
                school.term_end_date = term_end_date
                new_expires_at = datetime.combine(term_end_date, datetime.max.time().replace(microsecond=0), tzinfo=timezone.utc)

        sub = school.subscription

        if sub:
            if chosen_start_date and chosen_end_date:
                sub.starts_at = new_starts_at
                sub.expires_at = new_expires_at
            else:
                sub_exp = None
                if sub.expires_at:
                    sub_exp = sub.expires_at if sub.expires_at.tzinfo else sub.expires_at.replace(tzinfo=timezone.utc)

                if sub_exp and sub_exp > now_utc and not sub.is_expired:
                    sub.expires_at = sub_exp + timedelta(days=duration_days)
                    if school.term_end_date:
                        school.term_end_date = sub.expires_at.date()
                else:
                    sub.starts_at = new_starts_at
                    sub.expires_at = new_expires_at

            sub.status = SubscriptionStatus.ACTIVE
            sub.plan_id = plan.id
            sub.billing_cycle = payment_cycle
        else:
            sub = SchoolSubscription(
                school_id=school.id,
                plan_id=plan.id,
                status=SubscriptionStatus.ACTIVE,
                starts_at=new_starts_at,
                expires_at=new_expires_at,
                billing_cycle=payment_cycle,
            )
            db.add(sub)
            db.flush()

        # Update payment record
        payment.status = "SUCCESS"
        payment.paid_at = now_utc
        payment.subscription_id = sub.id
        if channel:
            payment.paystack_channel = channel

        # Re-activate school tenant
        school.is_active = True

        # Audit log entry
        audit = AuditLog(
            school_id=school.id,
            actor_user_id=actor_user_id,
            event_type="SUBSCRIPTION_PAYMENT_SUCCESS",
            target_type="SchoolSubscription",
            target_id=str(sub.id),
            ip_address=ip_address,
            details_json=json.dumps({
                "action": "paystack_payment_success",
                "reference": payment_reference,
                "amount_naira": payment.amount_naira,
                "amount_usd": payment.amount_usd,
                "fx_rate": payment.fx_rate,
                "billing_cycle": payment_cycle,
                "discount_percent": payment.discount_percent,
                "plan_name": plan.name,
                "plan_code": plan.code,
                "term_start_date": school.term_start_date.isoformat() if school.term_start_date else None,
                "term_end_date": school.term_end_date.isoformat() if school.term_end_date else None,
                "current_term": school.current_term,
                "academic_session": school.academic_session,
                "duration_days": duration_days,
                "new_expires_at": sub.expires_at.isoformat() if sub.expires_at else None,
            }),
        )
        db.add(audit)

        db.commit()
        logger.info("Successfully activated subscription for school '%s' (%s) via Paystack reference %s", school.name, school.code, payment_reference)
        return True, "Payment verified and subscription activated successfully.", sub
