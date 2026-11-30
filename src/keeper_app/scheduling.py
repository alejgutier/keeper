from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Iterable, Mapping, Optional
from zoneinfo import ZoneInfo


# Bogotá no aplica horario de verano. Usar un offset explícito evita depender de la
# zona configurada en Windows y conserva compatibilidad con Python 3.9 sin requerir
# la base externa ``tzdata``.
BOGOTA_TIMEZONE = timezone(timedelta(hours=-5), name="America/Bogota")


def bogota_datetime(value: str, *, assume_utc_for_naive: bool = False) -> datetime:
    """Return an ISO timestamp as a naive wall-clock time in Bogotá.

    Persisted Keeper timestamps include their UTC offset. Some Impala drivers,
    however, return UTC timestamps without one; callers handling those values can
    opt into ``assume_utc_for_naive``. An already offset-aware value is converted
    exactly once, so a ``-05:00`` timestamp is never shifted twice.
    """

    parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        if not assume_utc_for_naive:
            return parsed
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(BOGOTA_TIMEZONE).replace(tzinfo=None)


def format_bogota_timestamp(
    value: str,
    *,
    assume_utc_for_naive: bool = False,
) -> str:
    """Format an ISO timestamp using Keeper's Bogotá display timezone."""

    if not value:
        return ""
    try:
        parsed = bogota_datetime(
            value,
            assume_utc_for_naive=assume_utc_for_naive,
        )
    except (TypeError, ValueError):
        return value.replace("T", " ")[:19]
    return parsed.strftime("%Y-%m-%d %H:%M:%S")


def format_measurement_date(value: str) -> str:
    """Format the source's measurement date without changing its calendar day.

    ``fecha_medicion`` is the business date used by Impala to calculate table
    age. It must not be shifted through a display timezone like Keeper's own
    synchronization timestamps.
    """

    raw = str(value or "").strip()
    if not raw:
        return ""
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return raw.replace("T", " ")[:10]
    return parsed.strftime("%d/%m/%Y")


def catalog_measurement_age_days(value: str, today: date) -> Optional[int]:
    """Compare the central business date with the DSN's local calendar day."""
    try:
        measured = datetime.fromisoformat(value.strip().replace("Z", "+00:00")).date()
    except ValueError:
        return None
    age = (today - measured).days
    return age if age >= 0 else None


def format_timezone_timestamp(
    value: str,
    timezone_name: str,
    *,
    assume_utc_for_naive: bool = False,
) -> str:
    """Format one timestamp in the operational timezone of its DSN profile."""

    if not value:
        return ""
    try:
        parsed = timezone_datetime(
            value,
            timezone_name,
            assume_utc_for_naive=assume_utc_for_naive,
        )
    except (TypeError, ValueError):
        return value.replace("T", " ")[:19]
    return parsed.strftime("%Y-%m-%d %H:%M:%S")


def local_datetime(value: str) -> datetime:
    """Backward-compatible scheduler helper, explicitly based on Bogotá time."""

    return bogota_datetime(value)


def timezone_for_name(name: str):
    normalized = str(name or "America/Bogota").strip()
    if normalized == "America/Bogota":
        return BOGOTA_TIMEZONE
    if normalized == "UTC":
        return timezone.utc
    return ZoneInfo(normalized)


def timezone_datetime(
    value: str,
    timezone_name: str,
    *,
    assume_utc_for_naive: bool = False,
) -> datetime:
    parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        if not assume_utc_for_naive:
            return parsed
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone_for_name(timezone_name)).replace(tzinfo=None)


def latest_due_slot(now: datetime, values: Iterable[str]) -> Optional[datetime]:
    times = []
    for value in values:
        try:
            parsed = datetime.strptime(value, "%H:%M").time()
        except ValueError:
            continue
        times.append(parsed)
    if not times:
        return None
    candidates = [datetime.combine(now.date(), value) for value in times]
    due = [candidate for candidate in candidates if candidate <= now]
    if due:
        return max(due)
    yesterday = now.date() - timedelta(days=1)
    return datetime.combine(yesterday, max(times))


def catalog_refresh_due(
    now: datetime,
    refresh_times: Iterable[str],
    completed_at: Optional[str],
    last_attempt_at: Optional[datetime],
    retry_minutes: int = 10,
    timezone_name: str = "America/Bogota",
) -> bool:
    due_slot = latest_due_slot(now, refresh_times)
    if due_slot is None:
        return False
    completed = (
        timezone_datetime(completed_at, timezone_name) if completed_at else None
    )
    if completed is not None and completed >= due_slot:
        return False
    return last_attempt_at is None or (
        now - last_attempt_at >= timedelta(minutes=retry_minutes)
    )


def catalog_slot_completion_at(refresh: Mapping[str, object]) -> Optional[str]:
    """Return when the latest scheduled catalog slot was successfully attended.

    A valid observation completes the slot even when the source has not published
    a newer measurement. Only an unavailable source keeps the slot pending for a
    retry; in that case the last successfully loaded snapshot remains the most
    recent completion.
    """

    status = str(refresh.get("status") or "").strip().casefold()
    if status and status != "unavailable":
        checked_at = str(refresh.get("checked_at") or "").strip()
        if checked_at:
            return checked_at
    loaded_at = str(refresh.get("loaded_at") or "").strip()
    return loaded_at or None
