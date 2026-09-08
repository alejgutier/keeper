from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import date, datetime
from typing import Iterable, List

from keeper_engine import CatalogEntry

from .config import ReminderSettings


@dataclass(frozen=True)
class TableRisk:
    entry: CatalogEntry
    key: str
    label: str
    priority: int


def classify_entry(entry: CatalogEntry) -> TableRisk:
    if entry.age_days >= 16:
        return TableRisk(entry, "critical", "Crítica", 3)
    if entry.age_days >= 14:
        return TableRisk(entry, "recreate", "Recrear ahora", 2)
    if entry.age_days >= 10:
        return TableRisk(entry, "soon", "Recrear pronto", 1)
    return TableRisk(entry, "healthy", "Saludable", 0)


def week_window(day: date, week_of_month: str) -> tuple[int, int]:
    days = calendar.monthrange(day.year, day.month)[1]
    last_start = days - 6
    if week_of_month == "first":
        return 1, min(7, days)
    if week_of_month == "penultimate":
        return max(1, last_start - 7), last_start - 1
    if week_of_month == "last":
        return last_start, days
    raise ValueError("Unknown week_of_month value")


def is_active_week(day: date, week_of_month: str) -> bool:
    start, end = week_window(day, week_of_month)
    return start <= day.day <= end


class ReminderEvaluator:
    def __init__(self, settings: ReminderSettings) -> None:
        self.settings = settings

    def candidates(self, entries: Iterable[CatalogEntry]) -> List[TableRisk]:
        return sorted(
            (
                classify_entry(entry)
                for entry in entries
                if entry.age_days >= self.settings.minimum_age_days
            ),
            key=lambda risk: (risk.entry.age_days, risk.entry.size_gb),
            reverse=True,
        )

    def notification_due(
        self,
        now: datetime,
        entries: Iterable[CatalogEntry],
    ) -> List[TableRisk]:
        if not self.settings.enabled:
            return []
        if not is_active_week(now.date(), self.settings.week_of_month):
            return []
        scheduled = (self.settings.notification_hour, self.settings.notification_minute)
        if (now.hour, now.minute) < scheduled:
            return []
        if self.settings.last_notified_date == now.date().isoformat():
            return []
        return self.candidates(entries)
