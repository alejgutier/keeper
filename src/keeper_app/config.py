from __future__ import annotations

import json
import os
import getpass
import platform
import re
import uuid
from dataclasses import asdict, dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Optional


WEEK_OPTIONS = {"first", "penultimate", "last"}
WEEKDAY_OPTIONS = set(range(7))
REMINDER_TRIGGER_OPTIONS = {"threshold", "weekly", "date", "monthly_week"}
DEFAULT_TEMPORARY_DATABASE = "proceso"


def normalize_temporary_database(value: object) -> str:
    """Return Keeper's effective, safe Impala database for transient objects."""
    candidate = str(value or "").strip() or DEFAULT_TEMPORARY_DATABASE
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", candidate):
        raise ValueError(
            "La zona temporal debe ser un nombre de base de datos válido de Impala"
        )
    return candidate


def system_username() -> str:
    """Return the signed-in PC account used as Keeper's initial catalog owner."""
    preferred_keys = ("USERNAME", "USER", "LOGNAME")
    for key in preferred_keys:
        value = os.environ.get(key, "").strip()
        if value:
            return value
    try:
        value = getpass.getuser().strip()
    except (ImportError, KeyError, OSError):
        value = ""
    return value or "usuario"


def system_computer_name() -> str:
    """Return a stable workstation label for audit records."""
    for key in ("COMPUTERNAME", "HOSTNAME"):
        value = os.environ.get(key, "").strip()
        if value:
            return value
    value = platform.node().strip()
    return value or "equipo"


def app_data_dir() -> Path:
    configured = os.environ.get("KEEPER_DATA_DIR")
    if configured:
        root = Path(configured).expanduser()
    elif os.name == "nt":
        root = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "Keeper"
    else:
        root = Path.home() / ".keeper"
    root.mkdir(parents=True, exist_ok=True)
    return root


@dataclass
class ImpalaSettings:
    enabled: bool = True
    dsn: str = ""
    source_table: str = "resultados_riesgos.control_tablas_zonas"
    # Keeper never leaves transient recreation objects in the productive zone.
    temporary_database: str = DEFAULT_TEMPORARY_DATABASE
    connection_timeout_seconds: int = 30


@dataclass
class ReminderRule:
    rule_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    trigger_type: str = "threshold"
    week_of_month: str = "last"
    weekday: int = 0
    notification_date: str = ""
    minimum_age_days: int = 14
    follow_risk_window: bool = True
    notification_hour: int = 9
    notification_minute: int = 0
    last_notified_slot: str = ""

    def validate(self) -> None:
        if self.trigger_type not in REMINDER_TRIGGER_OPTIONS:
            raise ValueError(
                "trigger_type must be threshold, weekly, date or monthly_week"
            )
        if self.trigger_type == "monthly_week" and self.week_of_month not in WEEK_OPTIONS:
            raise ValueError("week_of_month must be first, penultimate or last")
        if self.trigger_type in {"weekly", "monthly_week"} and self.weekday not in WEEKDAY_OPTIONS:
            raise ValueError("weekday must be between 0 and 6")
        if self.trigger_type == "date":
            try:
                date.fromisoformat(self.notification_date)
            except ValueError as error:
                raise ValueError("notification_date must use YYYY-MM-DD") from error
        if self.minimum_age_days < 0:
            raise ValueError("minimum_age_days cannot be negative")
        if not 0 <= self.notification_hour <= 23:
            raise ValueError("notification_hour must be between 0 and 23")
        if not 0 <= self.notification_minute <= 59:
            raise ValueError("notification_minute must be between 0 and 59")


@dataclass
class ReminderSettings:
    enabled: bool = True
    rules: List[ReminderRule] = field(default_factory=lambda: [ReminderRule()])
    snoozed_until: str = ""
    muted_until_date: str = ""

    def validate(self) -> None:
        if not self.rules:
            raise ValueError("Debe configurar al menos un recordatorio")
        identifiers = [rule.rule_id for rule in self.rules]
        if len(identifiers) != len(set(identifiers)):
            raise ValueError("Los recordatorios contienen identificadores duplicados")
        for rule in self.rules:
            rule.validate()

    @property
    def minimum_age_days(self) -> int:
        return min(rule.minimum_age_days for rule in self.rules)


@dataclass
class AppSettings:
    default_owner: str = field(default_factory=system_username)
    max_parallel_jobs: int = 2
    max_parallel_recreations: int = 1
    max_parallel_stats: int = 2
    max_parallel_light_operations: int = 4
    risk_window_start_day: int = 14
    risk_window_end_day: int = 15
    refresh_times: List[str] = field(default_factory=lambda: ["10:00", "15:00"])
    minimize_to_tray: bool = True
    automatic_recovery: bool = True
    automatic_backup_cleanup: bool = True
    backup_retention_hours: int = 0
    impala: ImpalaSettings = field(default_factory=ImpalaSettings)
    reminders: ReminderSettings = field(default_factory=ReminderSettings)

    @property
    def impala_ready(self) -> bool:
        return self.impala.enabled and bool(self.impala.dsn.strip())

    def validate(self) -> None:
        if not 1 <= self.max_parallel_jobs <= 4:
            raise ValueError("max_parallel_jobs must be between 1 and 4")
        for name, value in (
            ("max_parallel_recreations", self.max_parallel_recreations),
            ("max_parallel_stats", self.max_parallel_stats),
            ("max_parallel_light_operations", self.max_parallel_light_operations),
        ):
            if not 1 <= value <= 4:
                raise ValueError("{} must be between 1 and 4".format(name))
        if not 0 <= self.backup_retention_hours <= 720:
            raise ValueError("backup_retention_hours must be between 0 and 720")
        if not 1 <= self.risk_window_start_day <= 365:
            raise ValueError("El día inicial de riesgo debe estar entre 1 y 365")
        if not self.risk_window_start_day <= self.risk_window_end_day <= 365:
            raise ValueError(
                "El día final de riesgo debe ser igual o mayor al inicial y no superar 365"
            )
        if not self.refresh_times:
            raise ValueError("Debe configurar al menos una hora de actualización")
        if len(self.refresh_times) != len(set(self.refresh_times)):
            raise ValueError("Las horas de actualización no deben estar duplicadas")
        for value in self.refresh_times:
            parts = value.split(":")
            if len(parts) != 2 or not parts[0].isdigit() or not parts[1].isdigit():
                raise ValueError("refresh_times values must use HH:MM")
            if not 0 <= int(parts[0]) <= 23 or not 0 <= int(parts[1]) <= 59:
                raise ValueError("refresh_times contains an invalid time")
        if not self.impala.source_table.strip():
            raise ValueError("Debe indicar la tabla central de Impala")
        self.impala.temporary_database = normalize_temporary_database(
            self.impala.temporary_database
        )
        self.reminders.validate()


class SettingsStore:
    def __init__(self, path: Optional[Path] = None) -> None:
        self.path = path or app_data_dir() / "settings.json"

    def load(self) -> AppSettings:
        if not self.path.exists():
            return AppSettings()
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            settings = self._from_mapping(raw)
            settings.validate()
            return settings
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            backup = self.path.with_suffix(".invalid.json")
            try:
                self.path.replace(backup)
            except OSError:
                pass
            return AppSettings()

    def save(self, settings: AppSettings) -> None:
        settings.validate()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(
            json.dumps(asdict(settings), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        os.replace(str(temporary), str(self.path))

    @staticmethod
    def _from_mapping(raw: Dict[str, Any]) -> AppSettings:
        impala_raw = raw.get("impala") or {}
        reminder_raw = raw.get("reminders") or {}
        rules_raw = reminder_raw.get("rules")
        if rules_raw:
            reminder_rules = []
            for item in rules_raw:
                trigger_type = str(item.get("trigger_type") or "")
                if not trigger_type:
                    untouched_old_default = (
                        str(item.get("week_of_month", "last")) == "last"
                        and int(item.get("weekday", 0)) == 0
                        and int(item.get("minimum_age_days", 14)) == 14
                        and int(item.get("notification_hour", 9)) == 9
                        and int(item.get("notification_minute", 0)) == 0
                    )
                    trigger_type = (
                        "threshold" if untouched_old_default else "monthly_week"
                    )
                reminder_rules.append(
                    ReminderRule(
                        rule_id=str(item.get("rule_id") or uuid.uuid4().hex[:12]),
                        trigger_type=trigger_type,
                        week_of_month=str(item.get("week_of_month", "last")),
                        weekday=int(item.get("weekday", 0)),
                        notification_date=str(item.get("notification_date", "")),
                        minimum_age_days=int(item.get("minimum_age_days", 14)),
                        follow_risk_window=bool(
                            item.get(
                                "follow_risk_window",
                                trigger_type == "threshold",
                            )
                        ),
                        notification_hour=int(item.get("notification_hour", 9)),
                        notification_minute=int(item.get("notification_minute", 0)),
                        last_notified_slot=str(item.get("last_notified_slot", "")),
                    )
                )
        else:
            untouched_old_default = (
                str(reminder_raw.get("week_of_month", "last")) == "last"
                and int(reminder_raw.get("weekday", 0)) == 0
                and int(reminder_raw.get("minimum_age_days", 14)) == 14
                and int(reminder_raw.get("notification_hour", 9)) == 9
                and int(reminder_raw.get("notification_minute", 0)) == 0
            )
            reminder_rules = [
                ReminderRule(
                    trigger_type=(
                        "threshold" if untouched_old_default else "monthly_week"
                    ),
                    week_of_month=str(reminder_raw.get("week_of_month", "last")),
                    weekday=int(reminder_raw.get("weekday", 0)),
                    notification_date="",
                    minimum_age_days=int(reminder_raw.get("minimum_age_days", 14)),
                    follow_risk_window=untouched_old_default,
                    notification_hour=int(reminder_raw.get("notification_hour", 9)),
                    notification_minute=int(reminder_raw.get("notification_minute", 0)),
                    last_notified_slot=str(
                        reminder_raw.get("last_notified_slot")
                        or reminder_raw.get("last_notified_date", "")
                    ),
                )
            ]
        refresh_times = list(raw.get("refresh_times") or ["10:00", "15:00"])
        # Migrate Keeper's former untouched defaults to the two actual catalog
        # publication windows. User-defined values are preserved.
        if refresh_times == ["07:15", "19:15"]:
            refresh_times = ["10:00", "15:00"]
        return AppSettings(
            default_owner=str(raw.get("default_owner") or system_username()),
            max_parallel_jobs=int(raw.get("max_parallel_jobs", 2)),
            max_parallel_recreations=int(
                raw.get("max_parallel_recreations", 1)
            ),
            max_parallel_stats=int(raw.get("max_parallel_stats", 2)),
            max_parallel_light_operations=int(
                raw.get("max_parallel_light_operations", 4)
            ),
            risk_window_start_day=int(raw.get("risk_window_start_day", 14)),
            risk_window_end_day=int(raw.get("risk_window_end_day", 15)),
            refresh_times=refresh_times,
            minimize_to_tray=bool(raw.get("minimize_to_tray", True)),
            automatic_recovery=bool(raw.get("automatic_recovery", True)),
            automatic_backup_cleanup=bool(
                raw.get("automatic_backup_cleanup", True)
            ),
            # 48 hours was Keeper's former hard-coded default. Migrate that
            # untouched value to the new no-persistent-backup policy.
            backup_retention_hours=(
                0
                if int(raw.get("backup_retention_hours", 0)) == 48
                else int(raw.get("backup_retention_hours", 0))
            ),
            impala=ImpalaSettings(
                enabled=True,
                dsn=str(impala_raw.get("dsn", "")),
                source_table=str(
                    impala_raw.get("source_table")
                    or "resultados_riesgos.control_tablas_zonas"
                ),
                temporary_database=normalize_temporary_database(
                    impala_raw.get(
                        "temporary_database",
                        DEFAULT_TEMPORARY_DATABASE,
                    )
                ),
                connection_timeout_seconds=int(
                    impala_raw.get("connection_timeout_seconds", 30)
                ),
            ),
            reminders=ReminderSettings(
                enabled=bool(reminder_raw.get("enabled", True)),
                rules=reminder_rules,
                snoozed_until=str(reminder_raw.get("snoozed_until", "")),
                muted_until_date=str(reminder_raw.get("muted_until_date", "")),
            ),
        )
