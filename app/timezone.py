"""Centralized Africa/Lagos (WAT, UTC+1) timezone utilities for consistent timing across the application."""

from datetime import date, datetime, timedelta, timezone, tzinfo
from typing import Optional, Union
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.config import get_settings

settings = get_settings()

LAGOS_TZ_NAME: str = settings.DEFAULT_TIMEZONE or "Africa/Lagos"
_WAT_OFFSET = timezone(timedelta(hours=1), name="WAT")


def get_lagos_tz() -> tzinfo:
    """
    Return the Africa/Lagos timezone object.
    Uses ZoneInfo('Africa/Lagos') when system/tzdata timezone tables are available,
    and falls back to fixed UTC+01:00 (WAT) since Nigeria observes no Daylight Saving Time.
    """
    try:
        return ZoneInfo(LAGOS_TZ_NAME)
    except (ZoneInfoNotFoundError, KeyError):
        if LAGOS_TZ_NAME == "Africa/Lagos":
            return _WAT_OFFSET
        return _WAT_OFFSET


LAGOS_TZ: tzinfo = get_lagos_tz()


def ensure_utc(dt: Optional[datetime]) -> Optional[datetime]:
    """Ensure a datetime object is timezone-aware in UTC."""
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def now_lagos() -> datetime:
    """Return the current timezone-aware datetime in Africa/Lagos (WAT)."""
    return datetime.now(timezone.utc).astimezone(get_lagos_tz())


def today_lagos() -> date:
    """Return today's calendar date in Africa/Lagos (WAT)."""
    return now_lagos().date()


def to_lagos(dt: Optional[datetime]) -> Optional[datetime]:
    """
    Convert a datetime (naive assumed UTC, or timezone-aware) to Africa/Lagos (WAT).
    Plain date instances are returned as-is.
    """
    if dt is None:
        return None
    if isinstance(dt, date) and not isinstance(dt, datetime):
        return dt
    utc_dt = ensure_utc(dt)
    return utc_dt.astimezone(get_lagos_tz())


def format_lagos(
    dt: Optional[Union[datetime, date]],
    fmt: str = "%I:%M %p",
    fallback: str = "-",
) -> str:
    """
    Format a datetime in Africa/Lagos (WAT) using strftime, or format a plain date directly.
    Returns fallback if dt is None.
    """
    if dt is None:
        return fallback
    if isinstance(dt, datetime):
        local_dt = to_lagos(dt)
        return local_dt.strftime(fmt) if local_dt else fallback
    if isinstance(dt, date):
        return dt.strftime(fmt)
    return str(dt)


def lagos_day_start_utc(target_date: Optional[date] = None) -> datetime:
    """Return the UTC timestamp corresponding to 00:00:00 Africa/Lagos for target_date (default: today in Lagos)."""
    d = target_date or today_lagos()
    local_midnight = datetime.combine(d, datetime.min.time(), tzinfo=get_lagos_tz())
    return local_midnight.astimezone(timezone.utc)
