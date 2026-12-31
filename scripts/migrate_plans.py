"""
Migration script to clean up subscription plans:
Keeps ONLY:
1. Paid subscription per child per term (PER_STUDENT_TERM)
2. Free trial (FREE_TRIAL)

Removes:
- Starter (STARTER)
- Professional (PRO)
- Enterprise (ENTERPRISE)
- Custom Package / Custom Plan (CUSTOM)
"""

from app.database import SessionLocal
from app.models.subscription import SubscriptionPlan, SchoolSubscription, SubscriptionPayment


def run_migration():
    db = SessionLocal()
    try:
        # 1. Upsert or find the 2 target plans
        plans_def = {
            "PER_STUDENT_TERM": {
                "name": "Paid subscription per child per term",
                "min_students": 0,
                "max_students": 10000,
                "max_staff": 500,
                "price_kobo": 50000,
                "currency": "NGN",
                "billing_interval": "term",
                "description": "Paid subscription based on registered students per term (e.g. ₦500 or ₦1,000 per student per term)",
                "features_json": '{"qr_generation": true, "sms_alerts": true, "reports": true, "audit_export": true, "custom_branding": true, "priority_support": true, "teacher_screen": true}',
                "is_active": True,
            },
            "FREE_TRIAL": {
                "name": "Free trial",
                "min_students": 0,
                "max_students": 10000,
                "max_staff": 500,
                "price_kobo": 0,
                "currency": "NGN",
                "billing_interval": "term",
                "description": "Complimentary trial period for newly onboarded schools with start and end periods",
                "features_json": '{"qr_generation": true, "sms_alerts": true, "reports": true, "audit_export": true, "custom_branding": true, "priority_support": true, "teacher_screen": true}',
                "is_active": True,
            },
        }

        persisted_plans = {}
        for code, data in plans_def.items():
            plan = db.query(SubscriptionPlan).filter(SubscriptionPlan.code == code).first()
            if not plan:
                plan = SubscriptionPlan(code=code, **data)
                db.add(plan)
                db.flush()
                print(f"Created plan: {code} (ID: {plan.id})")
            else:
                for k, v in data.items():
                    setattr(plan, k, v)
                db.flush()
                print(f"Updated plan: {code} (ID: {plan.id})")
            persisted_plans[code] = plan

        paid_plan = persisted_plans["PER_STUDENT_TERM"]

        # 2. Reassign any school subscriptions pointing to plans NOT in the 2 target plans
        target_ids = {p.id for p in persisted_plans.values()}
        legacy_plans = db.query(SubscriptionPlan).filter(~SubscriptionPlan.id.in_(target_ids)).all()
        print(f"Found {len(legacy_plans)} legacy plans to clean up.")

        for legacy_plan in legacy_plans:
            # Reassign subscriptions
            subs = db.query(SchoolSubscription).filter(SchoolSubscription.plan_id == legacy_plan.id).all()
            for sub in subs:
                sub.plan_id = paid_plan.id
                print(f"Reassigned subscription {sub.id} (school {sub.school_id}) to plan {paid_plan.code}")

            # Reassign payments if any
            payments = db.query(SubscriptionPayment).filter(SubscriptionPayment.plan_id == legacy_plan.id).all()
            for pay in payments:
                pay.plan_id = paid_plan.id
                print(f"Reassigned payment {pay.id} to plan {paid_plan.code}")

            db.flush()
            # Now delete the legacy plan
            db.delete(legacy_plan)
            print(f"Deleted legacy plan {legacy_plan.code} ({legacy_plan.name}, ID: {legacy_plan.id})")

        db.commit()

        # Verify
        remaining = db.query(SubscriptionPlan).all()
        print("Final Active Plans:")
        for r in remaining:
            print(f"- {r.name} ({r.code}): ₦{r.price_kobo / 100:.2f}, interval: {r.billing_interval}, max students: {r.max_students}")

    finally:
        db.close()


if __name__ == "__main__":
    run_migration()
