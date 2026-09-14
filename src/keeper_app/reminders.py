from __future__ import annotations

import calendar
import hashlib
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
    slot: str
    minimum_age_days: int


def classify_entry(
    entry: CatalogEntry,
    risk_window_start: int = 14,
    risk_window_end: int = 15,
) -> TableRisk:
    if risk_window_end < risk_window_start:
        raise ValueError("risk_window_end cannot be lower than risk_window_start")
    if entry.age_days > risk_window_end:
        return TableRisk(entry, "critical", "Crítica", 3)
    if entry.age_days >= risk_window_start:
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
    def __init__(
        self,
        settings: ReminderSettings,
        risk_window_start: int = 14,
        risk_window_end: int = 15,
    ) -> None:
        self.settings = settings
        self.risk_window_start = risk_window_start
        self.risk_window_end = risk_window_end

    def candidates(
        self,
        entries: Iterable[CatalogEntry],
        minimum_age_days: Optional[int] = None,
    ) -> List[TableRisk]:
        threshold = self._minimum_threshold() if minimum_age_days is None else minimum_age_days
        return sorted(
            (
                classify_entry(
                    entry,
                    self.risk_window_start,
                    self.risk_window_end,
                )
                for entry in entries
                if entry.age_days >= threshold
            ),
            key=lambda risk: (risk.entry.age_days, risk.entry.size_gb),
            reverse=True,
        )

    def watch_candidates(self, entries: Iterable[CatalogEntry]) -> List[TableRisk]:
        """Return only tables that currently belong in the risk watchlist.

        Reminder rules may intentionally use a lower age for scheduled notices,
        but that must not keep recently recreated tables in Vigilancia. The
        watchlist starts at Keeper's early-warning band (10 days), or at the
        configured risk threshold when it is lower.
        """

        return self.candidates(
            entries,
            minimum_age_days=min(10, self.risk_window_start),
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
            if not self._rule_is_due(rule, now):
                continue
            threshold = self._threshold_for_rule(rule)
            risks = tuple(self.candidates(rows, threshold))
            if risks:
                slot = self._slot(rule, now, risks, threshold)
                if rule.last_notified_slot == slot:
                    continue
                notifications.append(
                    ReminderNotification(rule, risks, slot, threshold)
                )
        return notifications

    def _minimum_threshold(self) -> int:
        if not self.settings.rules:
            return self.risk_window_start
        return min(self._threshold_for_rule(rule) for rule in self.settings.rules)

    def _threshold_for_rule(self, rule: ReminderRule) -> int:
        if rule.trigger_type == "threshold" or rule.follow_risk_window:
            return self.risk_window_start
        return rule.minimum_age_days

    @staticmethod
    def _scheduled_time_reached(rule: ReminderRule, now: datetime) -> bool:
        return (now.hour, now.minute) >= (
            rule.notification_hour,
            rule.notification_minute,
        )

    def _rule_is_due(self, rule: ReminderRule, now: datetime) -> bool:
        if rule.trigger_type == "threshold":
            # Evaluated immediately after each catalog observation and on the
            # background timer; the slot prevents repeated notifications.
            return True
        if rule.trigger_type == "date":
            return (
                rule.notification_date == now.date().isoformat()
                and self._scheduled_time_reached(rule, now)
            )
        if rule.trigger_type == "weekly":
            return (
                now.weekday() == rule.weekday
                and self._scheduled_time_reached(rule, now)
            )
        if rule.trigger_type == "monthly_week":
            return (
                is_active_week(now.date(), rule.week_of_month)
                and now.weekday() == rule.weekday
                and self._scheduled_time_reached(rule, now)
            )
        return False

    @staticmethod
    def _slot(
        rule: ReminderRule,
        now: datetime,
        risks: tuple[TableRisk, ...],
        threshold: int,
    ) -> str:
        if rule.trigger_type == "threshold":
            signature = "|".join(
                "{}:{}".format(
                    risk.entry.owner,
                    risk.entry.table_name,
                )
                for risk in risks
            )
            digest = hashlib.sha256(signature.encode("utf-8")).hexdigest()[:12]
            return "threshold:{}:{}:{}".format(
                now.date().isoformat(), threshold, digest
            )
        return "{}@{:02d}:{:02d}".format(
            now.date().isoformat(),
            rule.notification_hour,
            rule.notification_minute,
        )
