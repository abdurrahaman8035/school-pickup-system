"""
Synthetic seed data script for multi-school platform development and testing.

Populates:
- 1 Super Admin account
- 2 Independent Schools (Greenwood Academy Lagos & Starlight Preparatory Abuja)
- School Admins, Staff members, and Parents with Argon2id hashed passwords
- Classes and synthetic student profiles
- Explicit guardian-student authorization links (including multiple guardians & multi-child parents)
- Subscription plans and active school subscriptions
- Sample arrival and pickup transactions
- Initial audit logs

Default password for all seeded demo accounts: Password123!
"""

from datetime import date, datetime, time, timedelta, timezone
import sys
from pathlib import Path
import logging

# Ensure project root is in sys.path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.database import SessionLocal
from app.models import (
    School,
    SchoolSetting,
    SubscriptionPlan,
    SchoolSubscription,
    SubscriptionStatus,
    User,
    UserRole,
    StaffProfile,
    ParentProfile,
    ClassGroup,
    Student,
    StudentGuardian,
    GuardianRelationshipType,
    ArrivalRecord,
    ArrivalStatus,
    PickupRecord,
    PickupVerificationOutcome,
    AuditLog,
)
from app.security.hashing import hash_password

logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
logger = logging.getLogger("seed_data")

DEFAULT_PASSWORD = "Password123!"


def seed_database(reset: bool = False):
    from app.database import engine
    from app.models.base import Base

    if reset:
        logger.info("Reset requested. Dropping all tables and recreating schema...")
        Base.metadata.drop_all(bind=engine)
        Base.metadata.create_all(bind=engine)

    db = SessionLocal()
    try:
        # Check if already seeded or initialized
        if not reset:
            # Check if database has already been initialized (either by existing schools, super admin, or audit log)
            already_initialized = (
                db.query(School).first() is not None or
                db.query(User).filter(User.role == UserRole.SUPER_ADMIN).first() is not None or
                db.query(AuditLog).filter(AuditLog.event_type == "SYSTEM_SEED").first() is not None
            )
            if already_initialized:
                logger.info("Database has already been initialized previously. Skipping seed to preserve user data and prevent restoring deleted items.")
                return

        logger.info("Beginning synthetic seed data creation...")
        hashed_pw = hash_password(DEFAULT_PASSWORD)
        now_utc = datetime.now(timezone.utc)
        today = date.today()

        # ==========================================
        # 1. SUBSCRIPTION PLANS
        # ==========================================
        plan_starter = SubscriptionPlan(
            name="Starter",
            code="STARTER",
            min_students=0,
            max_students=150,
            max_staff=15,
            price_kobo=1499,  # $14.99 per term (stored in cents)
            currency="USD",
            billing_interval="term",
            description="Up to 150 students",
            features_json='{"qr_generation": true, "sms_alerts": false, "reports": true}',
            is_active=True
        )
        plan_pro = SubscriptionPlan(
            name="Professional",
            code="PRO",
            min_students=151,
            max_students=500,
            max_staff=50,
            price_kobo=2999,  # $29.99 per term (stored in cents)
            currency="USD",
            billing_interval="term",
            description="151–500 students",
            features_json='{"qr_generation": true, "sms_alerts": true, "reports": true, "audit_export": true}',
            is_active=True
        )
        plan_enterprise = SubscriptionPlan(
            name="Enterprise",
            code="ENTERPRISE",
            min_students=501,
            max_students=1000,
            max_staff=100,
            price_kobo=5999,  # $59.99 per term (stored in cents)
            currency="USD",
            billing_interval="term",
            description="501–1,000 students",
            features_json='{"qr_generation": true, "sms_alerts": true, "reports": true, "audit_export": true, "custom_branding": true, "priority_support": true}',
            is_active=True
        )
        plan_custom = SubscriptionPlan(
            name="Custom Package",
            code="CUSTOM",
            min_students=1001,
            max_students=10000,
            max_staff=500,
            price_kobo=0,  # Custom quote per term
            currency="USD",
            billing_interval="term",
            description="For schools with over 1,000 students",
            features_json='{"qr_generation": true, "sms_alerts": true, "reports": true, "audit_export": true, "custom_branding": true, "priority_support": true, "dedicated_manager": true}',
            is_active=True
        )
        db.add_all([plan_starter, plan_pro, plan_enterprise, plan_custom])
        db.flush()

        # ==========================================
        # 2. PLATFORM SUPER ADMINISTRATOR
        # ==========================================
        super_admin = User(
            school_id=None,
            email="superadmin@schoolpickup.local",
            hashed_password=hashed_pw,
            first_name="Platform",
            last_name="SuperAdmin",
            phone_number="+2348010000001",
            role=UserRole.SUPER_ADMIN,
            is_active=True,
            is_verified=True
        )
        db.add(super_admin)
        db.flush()

        # ==========================================
        # 3. SCHOOL 1: GREENWOOD ACADEMY, LAGOS
        # ==========================================
        school_greenwood = School(
            name="Greenwood Academy, Lagos",
            code="GWA-LAGOS",
            address="14 Admiralty Way, Lekki Phase 1, Lagos State, Nigeria",
            contact_email="info@greenwood.edu.ng",
            contact_phone="+2348021110001",
            timezone="Africa/Lagos",
            is_active=True
        )
        db.add(school_greenwood)
        db.flush()

        # School 1 Subscription
        sub_greenwood = SchoolSubscription(
            school_id=school_greenwood.id,
            plan_id=plan_pro.id,
            status=SubscriptionStatus.ACTIVE,
            starts_at=now_utc - timedelta(days=30),
            expires_at=now_utc + timedelta(days=335),
            auto_renew=True
        )
        db.add(sub_greenwood)

        # School 1 Settings
        setting_qr_expire = SchoolSetting(
            school_id=school_greenwood.id,
            key="qr_pass_validity_seconds",
            value="120",
            description="Duration in seconds before an active QR code expires"
        )
        db.add(setting_qr_expire)

        # School 1 Admin
        admin_greenwood = User(
            school_id=school_greenwood.id,
            email="admin@greenwood.edu.ng",
            hashed_password=hashed_pw,
            first_name="Folashade",
            last_name="Alabi",
            phone_number="+2348021110002",
            role=UserRole.SCHOOL_ADMIN,
            is_active=True,
            is_verified=True
        )
        db.add(admin_greenwood)
        db.flush()

        # School 1 Staff Members
        staff1_user = User(
            school_id=school_greenwood.id,
            email="teacher.ade@greenwood.edu.ng",
            hashed_password=hashed_pw,
            first_name="Adeola",
            last_name="Ogunleye",
            phone_number="+2348021110003",
            role=UserRole.STAFF,
            is_active=True,
            is_verified=True
        )
        staff2_user = User(
            school_id=school_greenwood.id,
            email="security.ibrahim@greenwood.edu.ng",
            hashed_password=hashed_pw,
            first_name="Ibrahim",
            last_name="Yusuf",
            phone_number="+2348021110004",
            role=UserRole.STAFF,
            is_active=True,
            is_verified=True
        )
        db.add_all([staff1_user, staff2_user])
        db.flush()

        staff1_profile = StaffProfile(
            user_id=staff1_user.id,
            employee_id="GWA-STF-01",
            department="Primary Section",
            can_scan_qr=True,
            can_manual_release=True,
            can_approve_emergency=True
        )
        staff2_profile = StaffProfile(
            user_id=staff2_user.id,
            employee_id="GWA-SEC-01",
            department="Campus Security",
            can_scan_qr=True,
            can_manual_release=False,
            can_approve_emergency=False
        )
        db.add_all([staff1_profile, staff2_profile])

        # School 1 Classes
        class_nursery = ClassGroup(school_id=school_greenwood.id, name="Nursery 1", grade_level="Early Years")
        class_primary2 = ClassGroup(school_id=school_greenwood.id, name="Primary 2A", grade_level="Primary 2")
        class_primary5 = ClassGroup(school_id=school_greenwood.id, name="Primary 5B", grade_level="Primary 5")
        db.add_all([class_nursery, class_primary2, class_primary5])
        db.flush()

        # School 1 Students (Synthetic records)
        student_chioma = Student(
            school_id=school_greenwood.id,
            admission_number="GWA/2026/001",
            first_name="Chioma",
            last_name="Adeyemi",
            gender="Female",
            class_group_id=class_primary2.id,
            is_active=True
        )
        student_femi = Student(
            school_id=school_greenwood.id,
            admission_number="GWA/2026/002",
            first_name="Femi",
            last_name="Adeyemi",
            gender="Male",
            class_group_id=class_nursery.id,
            is_active=True
        )
        student_tunde = Student(
            school_id=school_greenwood.id,
            admission_number="GWA/2026/003",
            first_name="Tunde",
            last_name="Bakare",
            gender="Male",
            class_group_id=class_primary5.id,
            is_active=True
        )
        db.add_all([student_chioma, student_femi, student_tunde])
        db.flush()

        # School 1 Parents
        parent_funke_user = User(
            school_id=school_greenwood.id,
            email="funke.adeyemi@example.ng",
            hashed_password=hashed_pw,
            first_name="Funke",
            last_name="Adeyemi",
            phone_number="+2348033330001",
            role=UserRole.PARENT,
            is_active=True,
            is_verified=True
        )
        parent_babatunde_user = User(
            school_id=school_greenwood.id,
            email="babatunde.bakare@example.ng",
            hashed_password=hashed_pw,
            first_name="Babatunde",
            last_name="Bakare",
            phone_number="+2348033330002",
            role=UserRole.PARENT,
            is_active=True,
            is_verified=True
        )
        parent_driver_user = User(
            school_id=school_greenwood.id,
            email="musa.driver@example.ng",
            hashed_password=hashed_pw,
            first_name="Musa",
            last_name="Danjuma",
            phone_number="+2348033330003",
            role=UserRole.PARENT,
            is_active=True,
            is_verified=True
        )
        db.add_all([parent_funke_user, parent_babatunde_user, parent_driver_user])
        db.flush()

        parent_funke_profile = ParentProfile(
            user_id=parent_funke_user.id,
            address="Block B2, Ocean View Estate, Lekki, Lagos",
            emergency_contact_phone="+2348033330009"
        )
        parent_babatunde_profile = ParentProfile(
            user_id=parent_babatunde_user.id,
            address="Plot 10, Victoria Garden City, Lagos",
            emergency_contact_phone="+2348033330010"
        )
        parent_driver_profile = ParentProfile(
            user_id=parent_driver_user.id,
            address="12 Maroko Road, Sandfield, Lekki, Lagos",
            emergency_contact_phone="+2348033330011"
        )
        db.add_all([parent_funke_profile, parent_babatunde_profile, parent_driver_profile])
        db.flush()

        # School 1 Guardian Links (Explicit Authorization)
        # Funke is Mother of Chioma and Femi (Both pickup & drop-off authorized)
        link_funke_chioma = StudentGuardian(
            school_id=school_greenwood.id,
            student_id=student_chioma.id,
            parent_id=parent_funke_profile.id,
            relationship_type=GuardianRelationshipType.MOTHER,
            can_dropoff=True,
            can_pickup=True,
            is_active=True
        )
        link_funke_femi = StudentGuardian(
            school_id=school_greenwood.id,
            student_id=student_femi.id,
            parent_id=parent_funke_profile.id,
            relationship_type=GuardianRelationshipType.MOTHER,
            can_dropoff=True,
            can_pickup=True,
            is_active=True
        )
        # Musa Danjuma is Designated Driver for Chioma and Femi (Pickup authorized)
        link_driver_chioma = StudentGuardian(
            school_id=school_greenwood.id,
            student_id=student_chioma.id,
            parent_id=parent_driver_profile.id,
            relationship_type=GuardianRelationshipType.DESIGNATED_DRIVER,
            can_dropoff=True,
            can_pickup=True,
            is_active=True
        )
        link_driver_femi = StudentGuardian(
            school_id=school_greenwood.id,
            student_id=student_femi.id,
            parent_id=parent_driver_profile.id,
            relationship_type=GuardianRelationshipType.DESIGNATED_DRIVER,
            can_dropoff=True,
            can_pickup=True,
            is_active=True
        )
        # Babatunde is Father of Tunde Bakare
        link_babatunde_tunde = StudentGuardian(
            school_id=school_greenwood.id,
            student_id=student_tunde.id,
            parent_id=parent_babatunde_profile.id,
            relationship_type=GuardianRelationshipType.FATHER,
            can_dropoff=True,
            can_pickup=True,
            is_active=True
        )
        db.add_all([link_funke_chioma, link_funke_femi, link_driver_chioma, link_driver_femi, link_babatunde_tunde])
        db.flush()

        # ==========================================
        # 4. SAMPLE ATTENDANCE RECORDS FOR TODAY
        # ==========================================
        # Chioma arrived this morning at 07:45 AM and is currently ON_CAMPUS
        arrival_chioma = ArrivalRecord(
            school_id=school_greenwood.id,
            student_id=student_chioma.id,
            arrival_date=today,
            arrival_time=datetime.combine(today, time(7, 45), tzinfo=timezone.utc),
            staff_id=staff1_user.id,
            status=ArrivalStatus.ON_CAMPUS,
            notes="Arrived on time via parent drop-off."
        )
        # Femi arrived at 07:45 AM and was collected at 12:30 PM (PICKED_UP)
        arrival_femi = ArrivalRecord(
            school_id=school_greenwood.id,
            student_id=student_femi.id,
            arrival_date=today,
            arrival_time=datetime.combine(today, time(7, 45), tzinfo=timezone.utc),
            staff_id=staff1_user.id,
            status=ArrivalStatus.PICKED_UP,
            notes="Early nursery departure."
        )
        db.add_all([arrival_chioma, arrival_femi])
        db.flush()

        # Pickup record completing Femi's arrival
        pickup_femi = PickupRecord(
            school_id=school_greenwood.id,
            student_id=student_femi.id,
            arrival_id=arrival_femi.id,
            collector_parent_id=parent_funke_profile.id,
            pickup_time=datetime.combine(today, time(12, 30), tzinfo=timezone.utc),
            staff_id=staff1_user.id,
            verification_outcome=PickupVerificationOutcome.VERIFIED_GUARDIAN,
            notes="Mother presented physical identification matching portal profile."
        )
        db.add(pickup_femi)

        # ==========================================
        # 5. SCHOOL 2: STARLIGHT PREPARATORY, ABUJA
        # (Demonstrates tenant data isolation)
        # ==========================================
        school_starlight = School(
            name="Starlight Preparatory School, Abuja",
            code="SPS-ABUJA",
            address="Plot 45, Diplomatic Zone, Maitama, Abuja, Nigeria",
            contact_email="admin@starlight.edu.ng",
            contact_phone="+2348092220001",
            timezone="Africa/Lagos",
            is_active=True
        )
        db.add(school_starlight)
        db.flush()

        sub_starlight = SchoolSubscription(
            school_id=school_starlight.id,
            plan_id=plan_starter.id,
            status=SubscriptionStatus.ACTIVE,
            starts_at=now_utc - timedelta(days=10),
            expires_at=now_utc + timedelta(days=355),
            auto_renew=True
        )
        db.add(sub_starlight)

        admin_starlight = User(
            school_id=school_starlight.id,
            email="admin@starlight.edu.ng",
            hashed_password=hashed_pw,
            first_name="Zainab",
            last_name="Mohammed",
            phone_number="+2348092220002",
            role=UserRole.SCHOOL_ADMIN,
            is_active=True,
            is_verified=True
        )
        staff_starlight = User(
            school_id=school_starlight.id,
            email="staff.chinedu@starlight.edu.ng",
            hashed_password=hashed_pw,
            first_name="Chinedu",
            last_name="Eze",
            phone_number="+2348092220003",
            role=UserRole.STAFF,
            is_active=True,
            is_verified=True
        )
        db.add_all([admin_starlight, staff_starlight])
        db.flush()

        staff_starlight_profile = StaffProfile(
            user_id=staff_starlight.id,
            employee_id="SPS-STF-01",
            department="Gate Operations",
            can_scan_qr=True,
            can_manual_release=True
        )
        db.add(staff_starlight_profile)

        class_starlight_grade1 = ClassGroup(
            school_id=school_starlight.id, name="Grade 1 Star", grade_level="Grade 1"
        )
        db.add(class_starlight_grade1)
        db.flush()

        student_amina = Student(
            school_id=school_starlight.id,
            admission_number="SPS/2026/001",
            first_name="Amina",
            last_name="Bello",
            gender="Female",
            class_group_id=class_starlight_grade1.id,
            is_active=True
        )
        db.add(student_amina)
        db.flush()

        parent_aisha_user = User(
            school_id=school_starlight.id,
            email="aisha.bello@example.ng",
            hashed_password=hashed_pw,
            first_name="Aisha",
            last_name="Bello",
            phone_number="+2348094440001",
            role=UserRole.PARENT,
            is_active=True,
            is_verified=True
        )
        db.add(parent_aisha_user)
        db.flush()

        parent_aisha_profile = ParentProfile(
            user_id=parent_aisha_user.id,
            address="Maitama Hills, Abuja",
            emergency_contact_phone="+2348094440009"
        )
        db.add(parent_aisha_profile)
        db.flush()

        link_aisha_amina = StudentGuardian(
            school_id=school_starlight.id,
            student_id=student_amina.id,
            parent_id=parent_aisha_profile.id,
            relationship_type=GuardianRelationshipType.MOTHER,
            can_dropoff=True,
            can_pickup=True,
            is_active=True
        )
        db.add(link_aisha_amina)

        # ==========================================
        # 6. INITIAL AUDIT LOGS
        # ==========================================
        audit_seed1 = AuditLog(
            school_id=None,
            actor_user_id=super_admin.id,
            event_type="SYSTEM_SEED",
            target_type="Platform",
            target_id="0",
            ip_address="127.0.0.1",
            details_json='{"action": "Initial database seed completed with synthetic schools and test accounts"}'
        )
        audit_seed2 = AuditLog(
            school_id=school_greenwood.id,
            actor_user_id=staff1_user.id,
            event_type="ARRIVAL_CONFIRMED",
            target_type="Student",
            target_id=str(student_chioma.id),
            ip_address="127.0.0.1",
            details_json=f'{{"student": "{student_chioma.full_name}", "admission": "{student_chioma.admission_number}"}}'
        )
        db.add_all([audit_seed1, audit_seed2])

        # Commit all entities
        db.commit()
        logger.info("Successfully populated synthetic multi-school database!")
        print("\n=== SYNTHETIC SEED DATA CREATION SUCCESSFUL ===")
        print("Default Password for All Accounts: Password123!\n")
        print("1. Platform Super Admin:")
        print("   - Email: superadmin@schoolpickup.local")
        print("\n2. School 1: Greenwood Academy, Lagos (Code: GWA-LAGOS)")
        print("   - School Admin: admin@greenwood.edu.ng")
        print("   - Staff (Teacher): teacher.ade@greenwood.edu.ng")
        print("   - Staff (Security): security.ibrahim@greenwood.edu.ng")
        print("   - Parent (2 children): funke.adeyemi@example.ng")
        print("   - Parent (1 child): babatunde.bakare@example.ng")
        print("   - Authorized Driver: musa.driver@example.ng")
        print("   - Students: Chioma Adeyemi (GWA/2026/001), Femi Adeyemi (GWA/2026/002), Tunde Bakare (GWA/2026/003)")
        print("\n3. School 2: Starlight Preparatory School, Abuja (Code: SPS-ABUJA)")
        print("   - School Admin: admin@starlight.edu.ng")
        print("   - Staff: staff.chinedu@starlight.edu.ng")
        print("   - Parent: aisha.bello@example.ng")
        print("   - Student: Amina Bello (SPS/2026/001)\n")

    except Exception as e:
        db.rollback()
        logger.error("Failed to seed database: %s", e)
        raise
    finally:
        db.close()


if __name__ == "__main__":
    reset_flag = "--reset" in sys.argv
    seed_database(reset=reset_flag)
