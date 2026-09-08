from __future__ import annotations

from datetime import datetime, timedelta
from typing import Iterable, Optional


def local_datetime(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is not None:
        return parsed.astimezone().replace(tzinfo=None)
    return parsed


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
    loaded_at: Optional[str],
    last_attempt_at: Optional[datetime],
    retry_minutes: int = 10,
) -> bool:
    due_slot = latest_due_slot(now, refresh_times)
    if due_slot is None:
        return False
    loaded = local_datetime(loaded_at) if loaded_at else None
    if loaded is not None and loaded >= due_slot:
        return False
    return last_attempt_at is None or (
        now - last_attempt_at >= timedelta(minutes=retry_minutes)
    )
