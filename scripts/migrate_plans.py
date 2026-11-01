"""
Migration script to clean up subscription plans:
Keeps ONLY:
- Starter: $14.99 per term — up to 150 students (STARTER)
- Professional: $29.99 per term — 151–500 students (PRO)
- Enterprise: $59.99 per term — 501–1,000 students (ENTERPRISE)
- Custom Package: For schools with over 1,000 students (CUSTOM)
"""

from app.database import SessionLocal
from app.models.subscription import SubscriptionPlan, SchoolSubscription
from app.models.student import Student


def run_migration():
    db = SessionLocal()
    try:
        # 1. Upsert or find the 4 target plans
        plans_def = {
            "STARTER": {
                "name": "Starter",
                "max_students": 150,
                "max_staff": 15,
                "price_kobo": 1499,
                "currency": "USD",
                "features_json": '{"qr_generation": true, "sms_alerts": false, "reports": true}',
                "is_active": True,
            },
            "PRO": {
                "name": "Professional",
                "max_students": 500,
                "max_staff": 50,
                "price_kobo": 2999,
                "currency": "USD",
                "features_json": '{"qr_generation": true, "sms_alerts": true, "reports": true, "audit_export": true}',
                "is_active": True,
            },
            "ENTERPRISE": {
                "name": "Enterprise",
                "max_students": 1000,
                "max_staff": 100,
                "price_kobo": 5999,
                "currency": "USD",
                "features_json": '{"qr_generation": true, "sms_alerts": true, "reports": true, "audit_export": true, "custom_branding": true, "priority_support": true}',
                "is_active": True,
            },
            "CUSTOM": {
                "name": "Custom Package",
                "max_students": 10000,
                "max_staff": 500,
                "price_kobo": 0,
                "currency": "USD",
                "features_json": '{"qr_generation": true, "sms_alerts": true, "reports": true, "audit_export": true, "custom_branding": true, "priority_support": true, "dedicated_manager": true}',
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

        # 2. Reassign any school subscriptions pointing to plans NOT in the 4 target plans
        target_ids = {p.id for p in persisted_plans.values()}
        other_plans = db.query(SubscriptionPlan).filter(~SubscriptionPlan.id.in_(target_ids)).all()
        print(f"Found {len(other_plans)} legacy/extra plans to clean up.")

        for legacy_plan in other_plans:
            subs = db.query(SchoolSubscription).filter(SchoolSubscription.plan_id == legacy_plan.id).all()
            for sub in subs:
                # determine right plan based on student count
                st_count = db.query(Student).filter(Student.school_id == sub.school_id).count()
                if st_count <= 150:
                    sub.plan_id = persisted_plans["STARTER"].id
                elif st_count <= 500:
                    sub.plan_id = persisted_plans["PRO"].id
                elif st_count <= 1000:
                    sub.plan_id = persisted_plans["ENTERPRISE"].id
                else:
                    sub.plan_id = persisted_plans["CUSTOM"].id
                print(f"Reassigned subscription {sub.id} (school {sub.school_id}) to plan {sub.plan_id}")
            db.flush()
            # Now delete the legacy plan
            db.delete(legacy_plan)
            print(f"Deleted legacy plan {legacy_plan.code} (ID: {legacy_plan.id})")

        db.commit()

        # Verify
        remaining = db.query(SubscriptionPlan).all()
        print("Final Active Plans:")
        for r in remaining:
            print(f"- {r.name} ({r.code}): ${r.price_dollars:.2f} (kobo={r.price_kobo}), max students: {r.max_students}")

    finally:
        db.close()


if __name__ == "__main__":
    run_migration()
