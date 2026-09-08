from __future__ import annotations

import json
import os
import getpass
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional


WEEK_OPTIONS = {"first", "penultimate", "last"}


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
    enabled: bool = False
    dsn: str = ""
    source_table: str = ""
    connection_timeout_seconds: int = 30


@dataclass
class ReminderSettings:
    enabled: bool = True
    week_of_month: str = "last"
    minimum_age_days: int = 14
    notification_hour: int = 9
    notification_minute: int = 0
    last_notified_date: str = ""

    def validate(self) -> None:
        if self.week_of_month not in WEEK_OPTIONS:
            raise ValueError("week_of_month must be first, penultimate or last")
        if self.minimum_age_days < 0:
            raise ValueError("minimum_age_days cannot be negative")
        if not 0 <= self.notification_hour <= 23:
            raise ValueError("notification_hour must be between 0 and 23")
        if not 0 <= self.notification_minute <= 59:
            raise ValueError("notification_minute must be between 0 and 59")


@dataclass
class AppSettings:
    mode: str = "offline"
    default_owner: str = field(default_factory=system_username)
    max_parallel_jobs: int = 2
    refresh_times: List[str] = field(default_factory=lambda: ["07:15", "19:15"])
    minimize_to_tray: bool = True
    automatic_recovery: bool = True
    automatic_backup_cleanup: bool = True
    backup_retention_hours: int = 48
    impala: ImpalaSettings = field(default_factory=ImpalaSettings)
    reminders: ReminderSettings = field(default_factory=ReminderSettings)

    @property
    def offline_mode(self) -> bool:
        return self.mode != "impala" or not self.impala.enabled

    def validate(self) -> None:
        if self.mode not in {"offline", "impala"}:
            raise ValueError("mode must be offline or impala")
        if not 1 <= self.max_parallel_jobs <= 4:
            raise ValueError("max_parallel_jobs must be between 1 and 4")
        if not 1 <= self.backup_retention_hours <= 720:
            raise ValueError("backup_retention_hours must be between 1 and 720")
        for value in self.refresh_times:
            parts = value.split(":")
            if len(parts) != 2 or not parts[0].isdigit() or not parts[1].isdigit():
                raise ValueError("refresh_times values must use HH:MM")
            if not 0 <= int(parts[0]) <= 23 or not 0 <= int(parts[1]) <= 59:
                raise ValueError("refresh_times contains an invalid time")
        if self.mode == "impala" and self.impala.enabled:
            if not self.impala.dsn.strip():
                raise ValueError("Debe indicar el DSN de Impala")
            if not self.impala.source_table.strip():
                raise ValueError("Debe indicar la tabla central de Impala")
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
        stored_mode = str(raw.get("mode", "offline"))
        if stored_mode == "demo":
            stored_mode = "offline"
        return AppSettings(
            mode=stored_mode,
            default_owner=str(raw.get("default_owner") or system_username()),
            max_parallel_jobs=int(raw.get("max_parallel_jobs", 2)),
            refresh_times=list(raw.get("refresh_times") or ["07:15", "19:15"]),
            minimize_to_tray=bool(raw.get("minimize_to_tray", True)),
            automatic_recovery=bool(raw.get("automatic_recovery", True)),
            automatic_backup_cleanup=bool(
                raw.get("automatic_backup_cleanup", True)
            ),
            backup_retention_hours=int(raw.get("backup_retention_hours", 48)),
            impala=ImpalaSettings(
                enabled=bool(impala_raw.get("enabled", False)),
                dsn=str(impala_raw.get("dsn", "")),
                source_table=str(
                    impala_raw.get("source_table", "")
                ),
                connection_timeout_seconds=int(
                    impala_raw.get("connection_timeout_seconds", 30)
                ),
            ),
            reminders=ReminderSettings(
                enabled=bool(reminder_raw.get("enabled", True)),
                week_of_month=str(reminder_raw.get("week_of_month", "last")),
                minimum_age_days=int(reminder_raw.get("minimum_age_days", 14)),
                notification_hour=int(reminder_raw.get("notification_hour", 9)),
                notification_minute=int(reminder_raw.get("notification_minute", 0)),
                last_notified_date=str(reminder_raw.get("last_notified_date", "")),
            ),
        )
