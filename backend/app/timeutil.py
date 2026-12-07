"""Time helpers. Internally everything is UTC; Toronto local time is used only for GTFS service-day
arithmetic, calendar features (hour of day, day of week), and display."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

UTC = timezone.utc
TORONTO = ZoneInfo("America/Toronto")


def utcnow() -> datetime:
    return datetime.now(UTC)


def from_epoch(ts: int | float) -> datetime:
    return datetime.fromtimestamp(ts, UTC)


def to_local(dt: datetime) -> datetime:
    return dt.astimezone(TORONTO)


def parse_gtfs_time(value: str) -> int:
    """'25:13:07' -> seconds. GTFS times may exceed 24h for trips running past midnight."""
    h, m, s = value.strip().split(":")
    return int(h) * 3600 + int(m) * 60 + int(s)


def service_day_origin(service_date: date) -> datetime:
    """GTFS defines stop times relative to 'noon minus 12 hours' local time (correct across DST)."""
    noon = datetime.combine(service_date, time(12), tzinfo=TORONTO).astimezone(UTC)
    return noon - timedelta(hours=12)


def service_time_to_utc(service_date: date, secs: float) -> datetime:
    return service_day_origin(service_date) + timedelta(seconds=float(secs))


def infer_service_date(first_departure_secs: float, observed_at: datetime) -> date:
    """Pick the service date whose scheduled trip start is closest to the observation.

    The realtime feed does not include start_date, and a trip_id runs on many days. Trips last at
    most a few hours, so the closest candidate among yesterday/today/tomorrow is unambiguous.
    """
    local_day = to_local(observed_at).date()
    candidates = [local_day - timedelta(days=1), local_day, local_day + timedelta(days=1)]
    return min(
        candidates,
        key=lambda d: abs((service_time_to_utc(d, first_departure_secs) - observed_at).total_seconds()),
    )


def day_type(local_dt: datetime) -> str:
    wd = local_dt.weekday()
    return "saturday" if wd == 5 else "sunday" if wd == 6 else "weekday"
