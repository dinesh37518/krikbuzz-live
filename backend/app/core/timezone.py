"""Shared India Standard Time (Asia/Kolkata, UTC+05:30) conversion helpers.

Storage invariant:
- Provider timestamps and database columns remain UTC / timezone-aware.
- Presentation, today-matching, and Indian calendar date-range filters convert
  explicitly through this module (no scattered manual +5:30 offsets).
"""

from datetime import datetime, timedelta, timezone, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DEFAULT_TIMEZONE_NAME = "Asia/Kolkata"


def _load_ist() -> tzinfo:
    try:
        return ZoneInfo(DEFAULT_TIMEZONE_NAME)
    except ZoneInfoNotFoundError:
        # Windows Python distributions without tzdata fall back cleanly to fixed IST (+05:30);
        # India Standard Time does not observe Daylight Saving Time.
        return timezone(timedelta(hours=5, minutes=30), name="IST")


IST: tzinfo = _load_ist()


def ensure_utc(dt: datetime) -> datetime:
    """Ensure a datetime is timezone-aware UTC."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def to_ist(dt: datetime) -> datetime:
    """Convert any datetime (naive treated as UTC) into Asia/Kolkata."""
    return ensure_utc(dt).astimezone(IST)


def ist_date_iso(dt: datetime) -> str:
    """Return the Indian calendar date ('YYYY-MM-DD') for a UTC/aware timestamp."""
    return to_ist(dt).date().isoformat()


def ist_today_iso(now: datetime | None = None) -> str:
    """Return today's Indian calendar date ('YYYY-MM-DD')."""
    ref = now or datetime.now(timezone.utc)
    return ist_date_iso(ref)


def is_ist_today(dt: datetime | None, *, now: datetime | None = None) -> bool:
    """Return True when dt falls on the current Asia/Kolkata calendar date."""
    if dt is None:
        return False
    return ist_date_iso(dt) == ist_today_iso(now)
