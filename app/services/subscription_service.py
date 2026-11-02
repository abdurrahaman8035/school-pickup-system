"""SchoolPass Subscription Service.

Handles subscription lifecycle operations, including checking whether a school tenant
has used up its subscription plan (e.g. term expiration, past due status, or quota exhaustion)
and automatically suspending non-operational schools.
"""

from datetime import datetime, timezone
import json
import logging
from typing import List, Optional, Tuple
from sqlalchemy.orm import Session

from app.models.audit import AuditLog
from app.models.school import School
from app.models.subscription import SchoolSubscription, SubscriptionStatus

logger = logging.getLogger("school_pickup.subscription_service")


class SubscriptionService:
    """Business logic for subscription lifecycle and automated policy enforcement."""

    @staticmethod
    def is_school_subscription_used_up(school: School) -> Tuple[bool, str]:
        """
        Evaluate if a school has used up its subscription plan.
        
        Returns:
            (True, reason_string) if the subscription plan is used up / expired.
            (False, "") if the subscription is active, ongoing, or still within validity.
        """
        if not school:
            return False, ""

        sub = school.subscription
        if not sub:
            return True, "No subscription plan configured for this institution."

        # Explicitly marked terminal / past-due statuses
        if sub.status == SubscriptionStatus.PAST_DUE:
            return True, "Subscription plan payment is past due and grace period has elapsed."
        if sub.status == SubscriptionStatus.CANCELLED:
            return True, "Subscription plan was cancelled."

        # Date expiration: plan period has elapsed / days remaining is 0
        if sub.is_expired:
            exp_str = sub.expires_at_formatted if hasattr(sub, "expires_at_formatted") else str(sub.expires_at)
            return True, f"Subscription plan expired on {exp_str} and validity period was used up."

        if sub.days_remaining is not None and sub.days_remaining <= 0 and sub.expires_at is not None:
            now_utc = datetime.now(timezone.utc)
            exp = sub.expires_at if sub.expires_at.tzinfo else sub.expires_at.replace(tzinfo=timezone.utc)
            if now_utc >= exp:
                return True, "Subscription plan validity term has been completely used up."

        return False, ""

    @staticmethod
    def auto_suspend_school_if_used_up(
        db: Session,
        school: School,
        actor_user_id: Optional[int] = None,
        ip_address: str = "127.0.0.1",
    ) -> Tuple[bool, Optional[str]]:
        """
        Check if a school has used up its subscription plan and automatically suspend it.
        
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

        is_used_up, reason = SubscriptionService.is_school_subscription_used_up(school)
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
    def auto_suspend_used_up_schools(
        db: Session,
        actor_user_id: Optional[int] = None,
        ip_address: str = "127.0.0.1",
    ) -> List[School]:
        """
        Sweep all registered schools and auto-suspend any school whose subscription plan is used up.
        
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
