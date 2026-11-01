"""Database engine, session factory, and SQLite foreign key configuration."""

from typing import Generator
from sqlalchemy import create_engine, event
from sqlalchemy.orm import declarative_base, sessionmaker, Session

from app.config import get_settings

settings = get_settings()

# Configure database engine
# SQLite requires check_same_thread=False for multi-threaded FastAPI workers
connect_args = {"check_same_thread": False} if "sqlite" in settings.DATABASE_URL else {}

engine = create_engine(
    settings.DATABASE_URL,
    connect_args=connect_args,
    echo=settings.DEBUG and not settings.is_production,
    future=True
)

# Enforce SQLite foreign key constraints (SQLite disables them by default)
@event.listens_for(engine, "connect")
def set_sqlite_pragma(dbapi_connection, connection_record):
    if "sqlite" in settings.DATABASE_URL:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON;")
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

                conn.commit()
        except Exception:
            pass

ensure_user_and_guardian_columns()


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

                conn.commit()
        except Exception:
            pass

ensure_user_and_guardian_columns()

# Dependency to provide a database session in FastAPI routes
def get_db() -> Generator[Session, None, None]:
    """Provide a transactional database session scope."""
    db: Session = SessionLocal()
    try:
        yield db
    finally:
        db.close()
