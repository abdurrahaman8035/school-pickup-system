"""Database engine, session factory, and SQLite foreign key and performance configuration."""

import os
from typing import Generator
from sqlalchemy import create_engine, event
from sqlalchemy.orm import declarative_base, sessionmaker, Session

from app.config import get_settings

settings = get_settings()

# Configure database engine
# SQLite requires check_same_thread=False for multi-threaded FastAPI workers
is_sqlite = "sqlite" in settings.DATABASE_URL
is_sqlite_memory = is_sqlite and (":memory:" in settings.DATABASE_URL or "mode=memory" in settings.DATABASE_URL)
connect_args = {"check_same_thread": False, "timeout": 30.0} if is_sqlite else {}
sql_echo = os.environ.get("SQL_ECHO", "").strip().lower() in ("1", "true", "yes")

engine_kwargs = {
    "connect_args": connect_args,
    "echo": sql_echo,
    "future": True,
}
if not is_sqlite_memory:
    # Larger connection pool supports simultaneous concurrent multi-school traffic without QueuePool saturation
    engine_kwargs.update({
        "pool_size": 20,
        "max_overflow": 40,
        "pool_timeout": 30,
        "pool_recycle": 1800,
        "pool_pre_ping": True,
    })

engine = create_engine(
    settings.DATABASE_URL,
    **engine_kwargs,
)

# Enforce SQLite foreign key constraints and apply high-speed WAL / memory cache PRAGMAs
@event.listens_for(engine, "connect")
def set_sqlite_pragma(dbapi_connection, connection_record):
    if is_sqlite:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON;")
        cursor.execute("PRAGMA journal_mode=WAL;")
        cursor.execute("PRAGMA synchronous=NORMAL;")
        cursor.execute("PRAGMA temp_store=MEMORY;")
        cursor.execute("PRAGMA cache_size=-64000;")
        cursor.execute("PRAGMA mmap_size=268435456;")
        cursor.execute("PRAGMA wal_autocheckpoint=1000;")
        cursor.execute("PRAGMA busy_timeout=15000;")
        cursor.close()

# SessionLocal class for creating new database sessions per request
SessionLocal = sessionmaker(
    bind=engine,
    autocommit=False,
    autoflush=False,
    expire_on_commit=False,
    future=True
)

def ensure_subscription_columns():
    """Ensure newly introduced columns on subscription_plans exist for SQLite."""
    if "sqlite" in settings.DATABASE_URL:
        try:
            with engine.connect() as conn:
                from sqlalchemy import text
                res = conn.execute(text("PRAGMA table_info(subscription_plans)")).fetchall()
                cols = [r[1] for r in res]
                if cols:  # table exists
                    if "min_students" not in cols:
                        conn.execute(text("ALTER TABLE subscription_plans ADD COLUMN min_students INTEGER DEFAULT 0"))
                    if "description" not in cols:
                        conn.execute(text("ALTER TABLE subscription_plans ADD COLUMN description VARCHAR(255)"))
                    if "billing_interval" not in cols:
                        conn.execute(text("ALTER TABLE subscription_plans ADD COLUMN billing_interval VARCHAR(50) DEFAULT 'term'"))
                    conn.commit()
        except Exception:
            pass

ensure_subscription_columns()


def ensure_user_and_guardian_columns():
    """Ensure newly introduced columns on users and parent_profiles exist for SQLite."""
    if "sqlite" in settings.DATABASE_URL:
        try:
            with engine.connect() as conn:
                from sqlalchemy import text
                # 1. users table
                res_u = conn.execute(text("PRAGMA table_info(users)")).fetchall()
                cols_u = [r[1] for r in res_u]
                if cols_u and "username" not in cols_u:
                    conn.execute(text("ALTER TABLE users ADD COLUMN username VARCHAR(100)"))

                # 2. parent_profiles table
                res_p = conn.execute(text("PRAGMA table_info(parent_profiles)")).fetchall()
                cols_p = [r[1] for r in res_p]
                if cols_p and "display_password" not in cols_p:
                    conn.execute(text("ALTER TABLE parent_profiles ADD COLUMN display_password VARCHAR(255)"))
                if cols_p and "photo_url" not in cols_p:
                    conn.execute(text("ALTER TABLE parent_profiles ADD COLUMN photo_url VARCHAR(500)"))

                # 3. staff_profiles table
                res_sp = conn.execute(text("PRAGMA table_info(staff_profiles)")).fetchall()
                cols_sp = [r[1] for r in res_sp]
                if cols_sp and "assigned_class_id" not in cols_sp:
                    conn.execute(text("ALTER TABLE staff_profiles ADD COLUMN assigned_class_id INTEGER"))
                if cols_sp and "photo_url" not in cols_sp:
                    conn.execute(text("ALTER TABLE staff_profiles ADD COLUMN photo_url VARCHAR(500)"))

                # 4. staff_class_assignments table
                conn.execute(text("""
                    CREATE TABLE IF NOT EXISTS staff_class_assignments (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        school_id INTEGER NOT NULL REFERENCES schools(id) ON DELETE CASCADE,
                        staff_profile_id INTEGER NOT NULL REFERENCES staff_profiles(id) ON DELETE CASCADE,
                        class_group_id INTEGER NOT NULL REFERENCES class_groups(id) ON DELETE CASCADE,
                        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                        CONSTRAINT uq_staff_class_assignment UNIQUE (staff_profile_id, class_group_id)
                    )
                """))
                conn.execute(text("CREATE INDEX IF NOT EXISTS ix_staff_class_assignments_school_id ON staff_class_assignments(school_id)"))
                conn.execute(text("CREATE INDEX IF NOT EXISTS ix_staff_class_assignments_staff_profile_id ON staff_class_assignments(staff_profile_id)"))
                conn.execute(text("CREATE INDEX IF NOT EXISTS ix_staff_class_assignments_class_group_id ON staff_class_assignments(class_group_id)"))

                # Backfill existing assigned_class_id from staff_profiles
                conn.execute(text("""
                    INSERT OR IGNORE INTO staff_class_assignments (school_id, staff_profile_id, class_group_id, created_at)
                    SELECT u.school_id, sp.id, sp.assigned_class_id, CURRENT_TIMESTAMP
                    FROM staff_profiles sp
                    JOIN users u ON u.id = sp.user_id
                    WHERE sp.assigned_class_id IS NOT NULL AND u.school_id IS NOT NULL
                """))

                # 5. qr_passes table
                res_qr = conn.execute(text("PRAGMA table_info(qr_passes)")).fetchall()
                cols_qr = [r[1] for r in res_qr]
                if cols_qr and "additional_student_ids" not in cols_qr:
                    conn.execute(text("ALTER TABLE qr_passes ADD COLUMN additional_student_ids VARCHAR(255)"))

                conn.commit()
        except Exception:
            pass

ensure_user_and_guardian_columns()


def ensure_school_and_term_columns():
    """Ensure newly introduced columns on schools, subscriptions, and payments exist for SQLite."""
    if "sqlite" in settings.DATABASE_URL:
        try:
            with engine.connect() as conn:
                from sqlalchemy import text
                # 1. schools table
                res_s = conn.execute(text("PRAGMA table_info(schools)")).fetchall()
                cols_s = [r[1] for r in res_s]
                if cols_s:
                    if "current_term" not in cols_s:
                        conn.execute(text("ALTER TABLE schools ADD COLUMN current_term VARCHAR(50) DEFAULT 'First Term'"))
                    if "academic_session" not in cols_s:
                        conn.execute(text("ALTER TABLE schools ADD COLUMN academic_session VARCHAR(50) DEFAULT '2026/2027'"))
                    if "term_start_date" not in cols_s:
                        conn.execute(text("ALTER TABLE schools ADD COLUMN term_start_date DATE"))
                    if "term_end_date" not in cols_s:
                        conn.execute(text("ALTER TABLE schools ADD COLUMN term_end_date DATE"))
                    if "fee_per_student_kobo" not in cols_s:
                        conn.execute(text("ALTER TABLE schools ADD COLUMN fee_per_student_kobo INTEGER DEFAULT 50000"))
                    if "student_capacity" not in cols_s:
                        conn.execute(text("ALTER TABLE schools ADD COLUMN student_capacity INTEGER DEFAULT NULL"))
                    if "greeting" not in cols_s:
                        conn.execute(text("ALTER TABLE schools ADD COLUMN greeting VARCHAR(120) DEFAULT 'Hello'"))

                # 2. school_subscriptions table
                res_sub = conn.execute(text("PRAGMA table_info(school_subscriptions)")).fetchall()
                cols_sub = [r[1] for r in res_sub]
                if cols_sub:
                    if "billing_cycle" not in cols_sub:
                        conn.execute(text("ALTER TABLE school_subscriptions ADD COLUMN billing_cycle VARCHAR(50) DEFAULT 'term'"))
                    if "auto_renew" not in cols_sub:
                        conn.execute(text("ALTER TABLE school_subscriptions ADD COLUMN auto_renew BOOLEAN DEFAULT 0"))

                # 3. subscription_payments table
                res_pay = conn.execute(text("PRAGMA table_info(subscription_payments)")).fetchall()
                cols_pay = [r[1] for r in res_pay]
                if cols_pay:
                    if "billing_cycle" not in cols_pay:
                        conn.execute(text("ALTER TABLE subscription_payments ADD COLUMN billing_cycle VARCHAR(50) DEFAULT 'term'"))
                    if "discount_percent" not in cols_pay:
                        conn.execute(text("ALTER TABLE subscription_payments ADD COLUMN discount_percent FLOAT DEFAULT 0.0"))
                    if "original_amount_usd" not in cols_pay:
                        conn.execute(text("ALTER TABLE subscription_payments ADD COLUMN original_amount_usd FLOAT DEFAULT 0.0"))
                    if "discount_amount_usd" not in cols_pay:
                        conn.execute(text("ALTER TABLE subscription_payments ADD COLUMN discount_amount_usd FLOAT DEFAULT 0.0"))
                    if "student_count" not in cols_pay:
                        conn.execute(text("ALTER TABLE subscription_payments ADD COLUMN student_count INTEGER"))
                    if "fee_per_student_kobo" not in cols_pay:
                        conn.execute(text("ALTER TABLE subscription_payments ADD COLUMN fee_per_student_kobo INTEGER"))

                conn.commit()
        except Exception:
            pass

ensure_school_and_term_columns()


def ensure_guardian_requests_and_alerts_tables():
    """Ensure guardian_requests, gate_alerts, and invoices tables exist, and verify columns."""
    try:
        from app.models.base import Base
        from app.models.guardian_request import GuardianRequest
        from app.models.gate_alert import GateAlert
        from app.models.invoice import Invoice
        Base.metadata.create_all(bind=engine, tables=[GuardianRequest.__table__, GateAlert.__table__, Invoice.__table__])
    except Exception:
        pass

    try:
        from sqlalchemy import inspect, text
        inspector = inspect(engine)
        if "invoices" in inspector.get_table_names():
            cols_inv = {col["name"] for col in inspector.get_columns("invoices")}
            ts_type = "DATETIME" if is_sqlite else "TIMESTAMP WITH TIME ZONE"
            float_type = "FLOAT" if is_sqlite else "DOUBLE PRECISION"
            missing_cols = [
                ("receipt_url", "VARCHAR(255)"),
                ("reminder_7d_sent_at", ts_type),
                ("reminder_3d_sent_at", ts_type),
                ("subtotal_kobo", "INTEGER"),
                ("vat_percent", f"{float_type} DEFAULT 0.0 NOT NULL"),
                ("vat_amount_kobo", "INTEGER DEFAULT 0 NOT NULL"),
            ]
            with engine.connect() as conn:
                for col_name, col_ddl in missing_cols:
                    if col_name not in cols_inv:
                        conn.execute(text(f"ALTER TABLE invoices ADD COLUMN {col_name} {col_ddl}"))
                conn.commit()
    except Exception:
        pass

ensure_guardian_requests_and_alerts_tables()


def ensure_audit_logs_table():
    """Ensure audit_logs table exists for system audit logging."""
    try:
        from app.models.base import Base
        from app.models.audit import AuditLog
        Base.metadata.create_all(bind=engine, tables=[AuditLog.__table__])
    except Exception:
        pass

ensure_audit_logs_table()


def ensure_school_sections_table():
    """Ensure school_sections table exists and section_id column is present on class_groups."""
    try:
        from app.models.base import Base
        from app.models.student import SchoolSection
        Base.metadata.create_all(bind=engine, tables=[SchoolSection.__table__])
    except Exception:
        pass

    if "sqlite" in settings.DATABASE_URL:
        try:
            with engine.connect() as conn:
                from sqlalchemy import text
                res = conn.execute(text("PRAGMA table_info(class_groups)")).fetchall()
                cols = [r[1] for r in res]
                if cols and "section_id" not in cols:
                    conn.execute(text("ALTER TABLE class_groups ADD COLUMN section_id INTEGER REFERENCES school_sections(id)"))
                    conn.commit()
        except Exception:
            pass

ensure_school_sections_table()


def cleanup_legacy_subscription_plans():
    """
    Ensure legacy plans (STARTER, PRO, ENTERPRISE, CUSTOM) are purged.
    The system strictly operates on 2 plan types:
    1. Paid subscription per child per term (PER_STUDENT_TERM)
    2. Free trial (FREE_TRIAL)
    Also ensures the Paid subscription plan price stays synchronized with the Global Standard Term Rate.
    """
    try:
        from app.models.subscription import SubscriptionPlan, SchoolSubscription, SubscriptionPayment
        from app.services.platform_service import PlatformService
        db = SessionLocal()
        try:
            # Get global default standard term rate
            global_rate_naira = PlatformService.get_default_term_rate_naira()
            paid_price_kobo = int(round(global_rate_naira * 100))

            # 1. Ensure Paid subscription per child per term plan exists and price matches global rate
            paid_plan = db.query(SubscriptionPlan).filter(
                (SubscriptionPlan.code == "PER_STUDENT_TERM") |
                (SubscriptionPlan.name == "Paid subscription per child per term")
            ).first()

            if not paid_plan:
                paid_plan = SubscriptionPlan(
                    name="Paid subscription per child per term",
                    code="PER_STUDENT_TERM",
                    min_students=0,
                    max_students=10000,
                    max_staff=500,
                    price_kobo=paid_price_kobo,
                    currency="NGN",
                    billing_interval="term",
                    description="Paid subscription based on registered students per term (e.g. ₦500 or ₦1,000 per student per term)",
                    features_json='{"qr_generation": true, "sms_alerts": true, "reports": true, "audit_export": true, "custom_branding": true, "priority_support": true, "teacher_screen": true}',
                    is_active=True
                )
                db.add(paid_plan)
                db.flush()
            else:
                if paid_plan.price_kobo != paid_price_kobo or paid_plan.currency != "NGN":
                    paid_plan.price_kobo = paid_price_kobo
                    paid_plan.currency = "NGN"
                    db.flush()

            # 2. Ensure Free Trial plan exists
            trial_plan = db.query(SubscriptionPlan).filter(
                (SubscriptionPlan.code == "FREE_TRIAL") |
                (SubscriptionPlan.name == "Free trial")
            ).first()

            if not trial_plan:
                trial_plan = SubscriptionPlan(
                    name="Free trial",
                    code="FREE_TRIAL",
                    min_students=0,
                    max_students=10000,
                    max_staff=500,
                    price_kobo=0,
                    currency="NGN",
                    billing_interval="term",
                    description="Complimentary trial period for newly onboarded schools with start and end periods",
                    features_json='{"qr_generation": true, "sms_alerts": true, "reports": true, "audit_export": true, "custom_branding": true, "priority_support": true, "teacher_screen": true}',
                    is_active=True
                )
                db.add(trial_plan)
                db.flush()

            # 3. Clean up legacy plans
            legacy_codes = ["STARTER", "PRO", "ENTERPRISE", "CUSTOM"]
            legacy_names = ["Starter", "Professional", "Enterprise", "Custom Package", "Custom Plan"]

            legacy_plans = db.query(SubscriptionPlan).filter(
                (SubscriptionPlan.code.in_(legacy_codes)) | (SubscriptionPlan.name.in_(legacy_names))
            ).all()

            if legacy_plans:
                legacy_ids = [lp.id for lp in legacy_plans]
                # Reassign school subscriptions pointing to legacy plans to paid_plan
                subs = db.query(SchoolSubscription).filter(SchoolSubscription.plan_id.in_(legacy_ids)).all()
                for sub in subs:
                    sub.plan_id = paid_plan.id

                # Reassign payments pointing to legacy plans to paid_plan
                payments = db.query(SubscriptionPayment).filter(SubscriptionPayment.plan_id.in_(legacy_ids)).all()
                for pay in payments:
                    pay.plan_id = paid_plan.id

                db.flush()

                # Delete legacy plans
                for lp in legacy_plans:
                    db.delete(lp)

            db.commit()
        except Exception:
            db.rollback()
        finally:
            db.close()
    except Exception:
        pass

cleanup_legacy_subscription_plans()


def ensure_performance_indexes():
    """Ensure composite indexes exist on high-frequency query columns for fast lookups."""
    index_statements = [
        "CREATE INDEX IF NOT EXISTS idx_students_school_active ON students(school_id, is_active)",
        "CREATE INDEX IF NOT EXISTS idx_students_school_class ON students(school_id, class_group_id)",
        "CREATE INDEX IF NOT EXISTS idx_students_class_active ON students(school_id, class_group_id, is_active)",
        "CREATE INDEX IF NOT EXISTS idx_students_school_names ON students(school_id, last_name, first_name)",
        "CREATE INDEX IF NOT EXISTS idx_users_school_role_active ON users(school_id, role, is_active)",
        "CREATE INDEX IF NOT EXISTS idx_users_school_active ON users(school_id, is_active)",
        "CREATE INDEX IF NOT EXISTS idx_users_school_role_names ON users(school_id, role, last_name, first_name)",
        "CREATE INDEX IF NOT EXISTS idx_school_subs_status_expires ON school_subscriptions(status, expires_at)",
        "CREATE INDEX IF NOT EXISTS idx_arrival_school_date_status ON arrival_records(school_id, arrival_date, status)",
        "CREATE INDEX IF NOT EXISTS idx_arrival_school_date_time ON arrival_records(school_id, arrival_date, arrival_time)",
        "CREATE INDEX IF NOT EXISTS idx_arrival_student_date ON arrival_records(student_id, arrival_date)",
        "CREATE INDEX IF NOT EXISTS idx_arrival_staff ON arrival_records(staff_id)",
        "CREATE INDEX IF NOT EXISTS idx_pickup_school_time ON pickup_records(school_id, pickup_time)",
        "CREATE INDEX IF NOT EXISTS idx_pickup_arrival ON pickup_records(arrival_id)",
        "CREATE INDEX IF NOT EXISTS idx_pickup_student_time ON pickup_records(student_id, pickup_time)",
        "CREATE INDEX IF NOT EXISTS idx_pickup_staff ON pickup_records(staff_id)",
        "CREATE INDEX IF NOT EXISTS idx_qr_passes_school_status ON qr_passes(school_id, status)",
        "CREATE INDEX IF NOT EXISTS idx_qr_passes_school_parent_purpose_status ON qr_passes(school_id, parent_id, purpose, status)",
        "CREATE INDEX IF NOT EXISTS idx_qr_passes_student_parent_status ON qr_passes(student_id, parent_id, status)",
        "CREATE INDEX IF NOT EXISTS idx_qr_passes_expires_status ON qr_passes(status, expires_at)",
        "CREATE INDEX IF NOT EXISTS idx_qr_passes_token_hash ON qr_passes(token_hash)",
        "CREATE INDEX IF NOT EXISTS idx_guardian_requests_school_status ON guardian_requests(school_id, status)",
        "CREATE INDEX IF NOT EXISTS idx_guardian_requests_parent_created ON guardian_requests(parent_user_id, created_at)",
        "CREATE INDEX IF NOT EXISTS idx_gate_alerts_school_status ON gate_alerts(school_id, status)",
        "CREATE INDEX IF NOT EXISTS idx_gate_alerts_school_class_created ON gate_alerts(school_id, class_group_id, created_at)",
        "CREATE INDEX IF NOT EXISTS idx_gate_alerts_school_student_status ON gate_alerts(school_id, student_id, status)",
        "CREATE INDEX IF NOT EXISTS idx_student_guardians_parent_active ON student_guardians(parent_id, is_active)",
        "CREATE INDEX IF NOT EXISTS idx_student_guardians_school_student ON student_guardians(school_id, student_id, is_active)",
        "CREATE INDEX IF NOT EXISTS idx_invoices_school_created ON invoices(school_id, created_at)",
        "CREATE INDEX IF NOT EXISTS idx_invoices_school_status_created ON invoices(school_id, status, created_at)",
        "CREATE INDEX IF NOT EXISTS idx_invoices_status_due ON invoices(status, due_date)",
        "CREATE INDEX IF NOT EXISTS idx_payments_school_status ON subscription_payments(school_id, status)",
        "CREATE INDEX IF NOT EXISTS idx_payments_school_created ON subscription_payments(school_id, created_at)",
        "CREATE INDEX IF NOT EXISTS idx_payments_status_created ON subscription_payments(status, created_at)",
        "CREATE INDEX IF NOT EXISTS idx_audit_school_created ON audit_logs(school_id, created_at)",
        "CREATE INDEX IF NOT EXISTS idx_audit_event_created ON audit_logs(event_type, created_at)",
        "CREATE INDEX IF NOT EXISTS idx_class_groups_school_section ON class_groups(school_id, section_id)",
        "CREATE INDEX IF NOT EXISTS idx_biometric_credentials_user ON biometric_credentials(user_id)",
        "CREATE INDEX IF NOT EXISTS idx_staff_profiles_user ON staff_profiles(user_id)",
        "CREATE INDEX IF NOT EXISTS idx_staff_profiles_assigned_class ON staff_profiles(assigned_class_id)",
        "CREATE INDEX IF NOT EXISTS idx_parent_profiles_user ON parent_profiles(user_id)",
    ]
    try:
        from sqlalchemy import inspect, text
        existing_tables = set(inspect(engine).get_table_names())
        if not existing_tables:
            return
        with engine.connect() as conn:
            for stmt in index_statements:
                try:
                    conn.execute(text(stmt))
                    conn.commit()
                except Exception:
                    conn.rollback()
            if is_sqlite:
                try:
                    conn.execute(text("PRAGMA optimize;"))
                    conn.commit()
                except Exception:
                    conn.rollback()
    except Exception:
        pass

ensure_performance_indexes()


# Dependency to provide a database session in FastAPI routes
def get_db() -> Generator[Session, None, None]:
    """Provide a transactional database session scope."""
    db: Session = SessionLocal()
    try:
        yield db
    finally:
        db.close()
