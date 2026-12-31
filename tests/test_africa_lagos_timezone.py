"""Automated tests verifying consistent Africa/Lagos (WAT, UTC+1) timezone behavior."""

from datetime import date, datetime, timedelta, timezone
from fastapi.testclient import TestClient

from app.database import SessionLocal
from app.models.attendance import ArrivalRecord, ArrivalStatus, PickupRecord, PickupVerificationOutcome
from app.models.audit import AuditLog
from app.models.student import Student
from app.models.user import User, UserRole
from app.services.platform_service import PlatformService
from app.templating import templates
from app.timezone import (
    LAGOS_TZ_NAME,
    ensure_utc,
    format_lagos,
    lagos_day_start_utc,
    now_lagos,
    to_lagos,
    today_lagos,
)


def test_timezone_helpers_convert_utc_and_naive_datetimes_to_wat():
    """Verify naive and aware UTC datetimes convert accurately to Africa/Lagos (UTC+1)."""
    assert LAGOS_TZ_NAME == "Africa/Lagos"

    # 23:30 UTC on May 1 is 00:30 WAT on May 2 in Africa/Lagos
    naive_utc = datetime(2026, 5, 1, 23, 30, 0)
    aware_utc = ensure_utc(naive_utc)
    assert aware_utc is not None
    assert aware_utc.tzinfo == timezone.utc

    lagos_dt = to_lagos(naive_utc)
    assert lagos_dt is not None
    assert lagos_dt.utcoffset() == timedelta(hours=1)
    assert lagos_dt.year == 2026
    assert lagos_dt.month == 5
    assert lagos_dt.day == 2
    assert lagos_dt.hour == 0
    assert lagos_dt.minute == 30

    assert format_lagos(naive_utc, "%Y-%m-%d %H:%M:%S") == "2026-05-02 00:30:00"
    assert format_lagos(datetime(2026, 5, 1, 14, 15, 0, tzinfo=timezone.utc), "%I:%M %p") == "03:15 PM"
    assert format_lagos(None, "%I:%M %p") == "-"

    # Lagos midnight (2026-05-02 00:00:00 WAT) corresponds to 2026-05-01 23:00:00 UTC
    assert lagos_day_start_utc(date(2026, 5, 2)) == datetime(2026, 5, 1, 23, 0, 0, tzinfo=timezone.utc)
    assert now_lagos().utcoffset() == timedelta(hours=1)
    assert today_lagos() == now_lagos().date()


def test_jinja_templating_registers_lagos_filters_and_globals():
    """Verify the shared Jinja2 environment configures Africa/Lagos filters and globals."""
    assert "lagos_time" in templates.env.filters
    assert "to_lagos" in templates.env.filters
    assert templates.env.globals["APP_TIMEZONE"] == "Africa/Lagos"
    assert templates.env.globals["APP_TIMEZONE_LABEL"] == "Africa/Lagos (WAT, UTC+1)"

    rendered = templates.env.from_string("{{ dt | lagos_time('%H:%M') }}").render(
        dt=datetime(2026, 5, 1, 8, 45, 0, tzinfo=timezone.utc)
    )
    assert rendered == "09:45"


def test_platform_settings_and_audit_export_use_africa_lagos(client: TestClient):
    """Verify platform timing configuration and audit CSV export reflect Africa/Lagos."""
    settings = PlatformService.get_platform_settings()
    assert settings.get("timezone") == "Africa/Lagos"

    login_resp = client.post(
        "/auth/login",
        json={"email": "superadmin@schoolpickup.local", "password": "Password123!"},
    )
    assert login_resp.status_code == 200

    settings_page = client.get("/platform/settings")
    assert settings_page.status_code == 200
    assert "Africa/Lagos (WAT, UTC+1)" in settings_page.text

    settings_json = client.get("/platform/settings?format=json")
    assert settings_json.status_code == 200
    assert settings_json.json().get("timezone") == "Africa/Lagos"

    db = SessionLocal()
    created_log_id = None
    try:
        log = AuditLog(
            school_id=None,
            actor_user_id=None,
            event_type="TZ_TEST_EVENT",
            target_type="SYSTEM",
            target_id="1",
            ip_address="127.0.0.1",
            created_at=datetime(2026, 6, 10, 23, 45, 0, tzinfo=timezone.utc),  # 2026-06-11 00:45:00 WAT
        )
        db.add(log)
        db.commit()
        created_log_id = log.id

        audit_csv = PlatformService.export_audit_logs_csv(db, event_filter="TZ_TEST_EVENT")
        assert "Timestamp (Africa/Lagos)" in audit_csv
        assert "2026-06-11 00:45:00" in audit_csv
    finally:
        if created_log_id:
            db.query(AuditLog).filter(AuditLog.id == created_log_id).delete()
            db.commit()
        db.close()


def test_reports_render_and_export_in_africa_lagos(client: TestClient):
    """Verify attendance and pickup CSV exports shift stored UTC timestamps to Africa/Lagos (WAT)."""
    login_resp = client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"},
    )
    assert login_resp.status_code == 200

    target_date = date(2026, 1, 15)
    utc_arrival = datetime(2026, 1, 15, 7, 25, 0, tzinfo=timezone.utc)  # 08:25:00 WAT
    utc_pickup = datetime(2026, 1, 15, 14, 10, 0, tzinfo=timezone.utc)  # 15:10:00 WAT

    db = SessionLocal()
    created_arrival_id = None
    created_pickup_id = None
    try:
        student = db.query(Student).filter(Student.school_id == 1).first()
        staff_user = db.query(User).filter(User.school_id == 1, User.role == UserRole.STAFF.value).first()
        assert student is not None
        assert staff_user is not None

        arrival = ArrivalRecord(
            school_id=1,
            student_id=student.id,
            arrival_date=target_date,
            arrival_time=utc_arrival,
            staff_id=staff_user.id,
            status=ArrivalStatus.PICKED_UP.value,
        )
        db.add(arrival)
        db.flush()
        created_arrival_id = arrival.id

        pickup = PickupRecord(
            school_id=1,
            student_id=student.id,
            arrival_id=arrival.id,
            pickup_time=utc_pickup,
            staff_id=staff_user.id,
            verification_outcome=PickupVerificationOutcome.VERIFIED_GUARDIAN.value,
        )
        db.add(pickup)
        db.commit()
        created_pickup_id = pickup.id

        att_csv = client.get(
            f"/admin/reports/attendance/export/csv?start_date={target_date.isoformat()}&end_date={target_date.isoformat()}"
        )
        assert att_csv.status_code == 200
        assert "Arrival Time (Africa/Lagos)" in att_csv.text
        assert "08:25:00" in att_csv.text

        att_html = client.get(
            f"/admin/reports/attendance?start_date={target_date.isoformat()}&end_date={target_date.isoformat()}"
        )
        assert att_html.status_code == 200
        assert "08:25:00" in att_html.text

        pickup_csv = client.get(
            f"/admin/reports/pickups/export/csv?start_date={target_date.isoformat()}&end_date={target_date.isoformat()}"
        )
        assert pickup_csv.status_code == 200
        assert "Pickup Time (Africa/Lagos)" in pickup_csv.text
        assert "15:10:00" in pickup_csv.text

        pickup_html = client.get(
            f"/admin/reports/pickups?start_date={target_date.isoformat()}&end_date={target_date.isoformat()}"
        )
        assert pickup_html.status_code == 200
        assert "15:10:00" in pickup_html.text
    finally:
        if created_pickup_id:
            db.query(PickupRecord).filter(PickupRecord.id == created_pickup_id).delete()
        if created_arrival_id:
            db.query(ArrivalRecord).filter(ArrivalRecord.id == created_arrival_id).delete()
        db.commit()
        db.close()
