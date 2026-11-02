"""SchoolPass Subscription Service.

Handles subscription lifecycle operations, including checking whether a school tenant
has reached the end of its subscription period or used up its subscription plan
(e.g. period expiration, past due status, or student capacity exhaustion),
and automatically suspending non-operational schools.
"""

from datetime import datetime, timezone
import json
import logging
from typing import List, Optional, Tuple
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models.audit import AuditLog
from app.models.school import School
from app.models.subscription import SchoolSubscription, SubscriptionStatus

logger = logging.getLogger("school_pickup.subscription_service")


class SubscriptionService:
    """Business logic for subscription lifecycle and automated policy enforcement."""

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
