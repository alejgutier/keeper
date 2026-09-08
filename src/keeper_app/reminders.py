from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import date, datetime
from typing import Iterable, List, Optional

from keeper_engine import CatalogEntry

from .config import ReminderRule, ReminderSettings


@dataclass(frozen=True)
class TableRisk:
    entry: CatalogEntry
    key: str
    label: str
    priority: int


@dataclass(frozen=True)
class ReminderNotification:
    rule: ReminderRule
    risks: tuple[TableRisk, ...]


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

    def candidates(
        self,
        entries: Iterable[CatalogEntry],
        minimum_age_days: Optional[int] = None,
    ) -> List[TableRisk]:
        threshold = (
            self.settings.minimum_age_days
            if minimum_age_days is None
            else minimum_age_days
        )
        return sorted(
            (
                classify_entry(entry)
                for entry in entries
                if entry.age_days >= threshold
            ),
            key=lambda risk: (risk.entry.age_days, risk.entry.size_gb),
            reverse=True,
        )

    def notification_due(
        self,
        now: datetime,
        entries: Iterable[CatalogEntry],
    ) -> List[TableRisk]:
        due = self.due_notifications(now, entries)
        return list(due[0].risks) if due else []

    def due_notifications(
        self,
        now: datetime,
        entries: Iterable[CatalogEntry],
    ) -> List[ReminderNotification]:
        if not self.settings.enabled:
            return []
        if self.settings.muted_until_date == now.date().isoformat():
            return []
        if self.settings.snoozed_until:
            try:
                if now < datetime.fromisoformat(self.settings.snoozed_until):
                    return []
            except ValueError:
                pass
        rows = list(entries)
        notifications: List[ReminderNotification] = []
        for rule in self.settings.rules:
            if not is_active_week(now.date(), rule.week_of_month):
                continue
            if now.weekday() != rule.weekday:
                continue
            scheduled = (rule.notification_hour, rule.notification_minute)
            if (now.hour, now.minute) < scheduled:
                continue
            slot = "{}@{:02d}:{:02d}".format(
                now.date().isoformat(),
                rule.notification_hour,
                rule.notification_minute,
            )
            if rule.last_notified_slot == slot:
                continue
            risks = tuple(self.candidates(rows, rule.minimum_age_days))
            if risks:
                notifications.append(ReminderNotification(rule, risks))
        return notifications
