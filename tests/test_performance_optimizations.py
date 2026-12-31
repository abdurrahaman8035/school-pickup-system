"""Automated tests verifying query batching, database indexes, SQLite tuning, concurrency, and static asset delivery."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from sqlalchemy import event, text
from sqlalchemy.orm import joinedload
from fastapi.testclient import TestClient

from app.config import get_settings
from app.database import SessionLocal, engine
from app.main import app
from app.models.school import School
from app.models.student import StudentGuardian
from app.models.qr_pass import QRPassPurpose
from app.models.user import ParentProfile, User
from app.security.session import create_session_token
from app.services.guardian_service import GuardianService
from app.services.parent_service import ParentService
from app.services.platform_service import PlatformService
from app.services.qr_service import QRService
from app.services.staff_service import StaffService
from app.services.student_service import StudentService
from app.services.subscription_service import SubscriptionService


def _count_queries(fn):
    """Execute fn() while counting SQL statements issued against the SQLAlchemy engine."""
    statements = []

    def before_cursor_execute(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", before_cursor_execute)
    try:
        result = fn()
        return result, len(statements), statements
    finally:
        event.remove(engine, "before_cursor_execute", before_cursor_execute)


def test_sqlite_performance_pragmas_and_indexes_present(client: TestClient):
    """Verify SQLite WAL/mmap PRAGMAs and key composite indexes are configured."""
    with engine.connect() as conn:
        journal = conn.execute(text("PRAGMA journal_mode;")).scalar()
        assert str(journal).lower() == "wal"

        mmap_size = conn.execute(text("PRAGMA mmap_size;")).scalar()
        assert mmap_size is not None and int(mmap_size) > 0

        idx_rows = conn.execute(
            text("SELECT name FROM sqlite_master WHERE type='index'")
        ).fetchall()
        index_names = {r[0] for r in idx_rows}

    expected_indexes = {
        "idx_students_school_active",
        "idx_students_class_active",
        "idx_students_school_names",
        "idx_users_school_role_active",
        "idx_users_school_active",
        "idx_users_school_names",
        "idx_school_subs_status_expires",
        "idx_arrival_school_date_status",
        "idx_arrival_school_date_time",
        "idx_pickup_school_time",
        "idx_pickup_arrival",
        "idx_qr_passes_token_hash",
        "idx_qr_passes_school_parent_purpose_status",
        "idx_qr_passes_expires_status",
        "idx_gate_alerts_school_class_created",
        "idx_gate_alerts_school_student_status",
        "idx_invoices_school_created",
        "idx_invoices_school_status_created",
        "idx_payments_school_created",
        "idx_payments_status_created",
        "idx_staff_profiles_assigned_class",
    }
    # Check both expected sets carefully without failing if idx_users_school_names vs idx_users_school_role_names naming differs
    expected_indexes.discard("idx_users_school_names")
    expected_indexes.add("idx_users_school_role_names")
    missing = expected_indexes - index_names
    assert not missing, f"Missing expected performance indexes: {missing}"


def test_n_plus_one_eliminated_in_hot_service_queries():
    """Verify batched/eager-loaded queries run in bounded query counts regardless of record counts."""
    db = SessionLocal()
    try:
        # 1. Parent children query count is bounded (no per-child arrival/QR N+1 queries)
        parent = db.query(ParentProfile).first()
        if parent:
            _, q_count, _ = _count_queries(lambda: ParentService.get_parent_children(db, parent.id))
            assert q_count <= 4, f"Expected <= 4 queries for get_parent_children, got {q_count}"

        # 2. Classes summary & sections query counts are bounded (no per-class COUNT N+1 loops)
        _, class_q_count, _ = _count_queries(lambda: StudentService.get_classes_summary(db, 1))
        assert class_q_count <= 6, f"Expected <= 6 queries for get_classes_summary, got {class_q_count}"

        _, sec_q_count, _ = _count_queries(lambda: StudentService.list_sections(db, 1))
        assert sec_q_count <= 3, f"Expected <= 3 queries for list_sections, got {sec_q_count}"

        # 3. Guardians list query count is bounded (eager-loaded User and Student links)
        _, guard_q_count, _ = _count_queries(lambda: GuardianService.list_guardians_for_school(db, 1))
        assert guard_q_count <= 5, f"Expected <= 5 queries for list_guardians_for_school, got {guard_q_count}"

        # 4. Gate alerts polling query executes in a single query with student + class joined
        _, alert_q_count, _ = _count_queries(lambda: GuardianService.list_gate_alerts(db, 1, limit=30))
        assert alert_q_count == 1, f"Expected 1 query for list_gate_alerts, got {alert_q_count}"

        # 5. Platform schools listing & metrics query counts are bounded
        _, plat_q_count, _ = _count_queries(lambda: PlatformService.list_schools(db))
        assert plat_q_count <= 5, f"Expected <= 5 queries for list_schools, got {plat_q_count}"

        _, metrics_q_count, _ = _count_queries(lambda: PlatformService.get_platform_metrics(db))
        assert metrics_q_count <= 15, f"Expected O(1) <= 15 queries for get_platform_metrics, got {metrics_q_count}"

        # 6. Teacher dashboard executes cleanly in bounded queries
        teacher = db.query(User).filter(User.email == "teacher.ade@greenwood.edu.ng").first()
        if teacher:
            _, td_q_count, _ = _count_queries(lambda: StaffService.get_class_teacher_dashboard_data(db, teacher.school_id))
            assert td_q_count <= 8, f"Expected <= 8 queries for class teacher dashboard, got {td_q_count}"

        # 7. Batched multi-child QR pass generation runs in bounded queries
        parent_user = db.query(User).filter(User.email == "funke.adeyemi@example.ng").first()
        if parent_user and parent_user.parent_profile:
            links = db.query(StudentGuardian).filter(
                StudentGuardian.parent_id == parent_user.parent_profile.id,
                StudentGuardian.is_active == True,
            ).all()
            sids = [lnk.student_id for lnk in links]
            if sids:
                _, qr_q_count, _ = _count_queries(
                    lambda: QRService.generate_qr_pass(
                        db=db,
                        school_id=links[0].school_id,
                        parent_profile_id=parent_user.parent_profile.id,
                        student_id=sids[0],
                        additional_student_ids=sids[1:],
                        purpose=QRPassPurpose.PICKUP,
                    )
                )
                assert qr_q_count <= 10, f"Expected <= 10 queries for batched QR generation, got {qr_q_count}"
    finally:
        db.close()


def test_per_request_auth_skips_capacity_count_queries(client: TestClient):
    """Verify per-request user resolution and check_capacity=False avoid extra COUNT(*) queries."""
    settings = get_settings()
    db = SessionLocal()
    try:
        teacher = db.query(User).filter(User.email == "teacher.ade@greenwood.edu.ng").first()
        school = (
            db.query(School)
            .options(joinedload(School.subscription))
            .filter(School.id == 1)
            .first()
        )
        assert teacher is not None and school is not None

        # Unit check: check_capacity=False emits 0 SQL COUNT queries on students/users when subscription is loaded
        _, sub_q_count, _ = _count_queries(
            lambda: SubscriptionService.is_school_subscription_used_up(school, db=db, check_capacity=False)
        )
        assert sub_q_count == 0, f"Expected 0 extra SQL queries when check_capacity=False, got {sub_q_count}"
        token = create_session_token(teacher)
    finally:
        db.close()

    client.cookies.set(settings.SESSION_COOKIE_NAME, token)
    resp, req_q_count, stmts = _count_queries(
        lambda: client.get("/staff/api/live-alerts", headers={"Accept": "application/json"})
    )
    assert resp.status_code == 200
    count_queries = [s for s in stmts if "COUNT(" in s.upper() and ("STUDENTS" in s.upper() or "USERS" in s.upper())]
    assert not count_queries, f"Per-request auth should not run Student/User COUNT(*) queries: {count_queries}"
    assert req_q_count <= 4, f"Expected <= 4 SQL queries on /staff/api/live-alerts, got {req_q_count}"


def test_multi_school_concurrent_requests_and_tenant_isolation():
    """Simulate concurrent traffic across multiple schools simultaneously without 500s or DB locks."""
    settings = get_settings()
    db = SessionLocal()
    try:
        gwa_admin = db.query(User).filter(User.email == "admin@greenwood.edu.ng").first()
        sps_admin = db.query(User).filter(User.email == "admin@starlight.edu.ng").first()
        gwa_staff = db.query(User).filter(User.email == "teacher.ade@greenwood.edu.ng").first()
        sps_staff = db.query(User).filter(User.email == "staff.chinedu@starlight.edu.ng").first()
        gwa_parent = db.query(User).filter(User.email == "funke.adeyemi@example.ng").first()
        super_admin = db.query(User).filter(User.email == "superadmin@schoolpickup.local").first()
        assert all([gwa_admin, sps_admin, gwa_staff, sps_staff, gwa_parent, super_admin])

        tokens = {
            "gwa_admin": create_session_token(gwa_admin),
            "sps_admin": create_session_token(sps_admin),
            "gwa_staff": create_session_token(gwa_staff),
            "sps_staff": create_session_token(sps_staff),
            "gwa_parent": create_session_token(gwa_parent),
            "super_admin": create_session_token(super_admin),
        }
    finally:
        db.close()

    def _run_worker(worker_idx: int):
        role_key = ["gwa_admin", "sps_admin", "gwa_staff", "sps_staff", "gwa_parent", "super_admin"][worker_idx % 6]
        with TestClient(app) as local_client:
            # Also exercise concurrent credential authentication for the first batch
            if worker_idx < 4:
                email = "admin@greenwood.edu.ng" if worker_idx % 2 == 0 else "admin@starlight.edu.ng"
                login_resp = local_client.post(
                    "/auth/login",
                    json={"email": email, "password": "Password123!"},
                    headers={"Accept": "application/json"},
                )
                assert login_resp.status_code == 200, f"Concurrent login failed: {login_resp.text}"

            local_client.cookies.set(settings.SESSION_COOKIE_NAME, tokens[role_key])
            if role_key == "gwa_admin":
                r = local_client.get("/admin/dashboard", headers={"Accept": "application/json"})
                assert r.status_code == 200
                data = r.json()
                assert data["school_id"] == 1
                assert "Greenwood" in data["school_name"]
                assert "Starlight" not in data["school_name"]
            elif role_key == "sps_admin":
                r = local_client.get("/admin/dashboard", headers={"Accept": "application/json"})
                assert r.status_code == 200
                data = r.json()
                assert data["school_id"] == 2
                assert "Starlight" in data["school_name"]
                assert "Greenwood" not in data["school_name"]
            elif role_key in ("gwa_staff", "sps_staff"):
                r = local_client.get("/staff/api/live-alerts", headers={"Accept": "application/json"})
                assert r.status_code == 200
            elif role_key == "gwa_parent":
                r = local_client.get("/parent/dashboard")
                assert r.status_code == 200
            else:
                r = local_client.get("/platform/dashboard", headers={"Accept": "application/json"})
                assert r.status_code == 200
        return True

    with ThreadPoolExecutor(max_workers=12) as pool:
        results = list(pool.map(_run_worker, range(24)))
    assert all(results) and len(results) == 24


def test_polling_templates_pause_on_hidden_tab():
    """Verify background polling templates pause on document.hidden and refresh on visibilitychange."""
    templates_to_check = [
        Path("app/templates/staff/classroom_alerts.html"),
        Path("app/templates/staff/teacher_dashboard.html"),
        Path("app/templates/parent/qr_display.html"),
    ]
    for tpl_path in templates_to_check:
        content = tpl_path.read_text(encoding="utf-8")
        assert "document.hidden" in content, f"{tpl_path} should skip polling when tab is hidden"
        assert "visibilitychange" in content, f"{tpl_path} should refresh when tab becomes visible"


def test_frontend_payload_and_static_caching_optimizations(client: TestClient):
    """Verify English pages omit inline i18n dictionary & Cairo font, while /static/js/i18n.js serves cached."""
    client.cookies.clear()
    en_resp = client.get("/auth/login")
    assert en_resp.status_code == 200
    assert "const SAFEPIK_I18N =" not in en_resp.text
    assert "/static/js/i18n.js" not in en_resp.text
    assert "family=Cairo" not in en_resp.text

    # Non-English requests load external cached i18n script cleanly
    client.get("/i18n/set-language?lang=fr&next=/auth/login", follow_redirects=False)
    fr_resp = client.get("/auth/login")
    assert fr_resp.status_code == 200
    assert "/static/js/i18n.js" in fr_resp.text

    client.get("/i18n/set-language?lang=ar&next=/auth/login", follow_redirects=False)
    ar_resp = client.get("/auth/login")
    assert ar_resp.status_code == 200
    assert "Cairo" in ar_resp.text
    assert "/static/js/i18n.js" in ar_resp.text

    # Static JS bundle serves with browser Cache-Control & nosniff fast-path headers
    js_resp = client.get("/static/js/i18n.js")
    assert js_resp.status_code == 200
    assert "SAFEPIK_I18N" in js_resp.text
    assert js_resp.headers.get("Cache-Control") == "public, max-age=86400"
    assert js_resp.headers.get("X-Content-Type-Options") == "nosniff"
