from __future__ import annotations

import json
import os
import getpass
import platform
import re
import uuid
import threading
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, replace
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


WEEK_OPTIONS = {"first", "penultimate", "last"}
WEEKDAY_OPTIONS = set(range(7))
REMINDER_TRIGGER_OPTIONS = {"threshold", "weekly", "date", "monthly_week"}
AUTOMATIC_RECREATION_TRIGGER_OPTIONS = {"threshold", "date"}
AUTOMATIC_RECREATION_OUTCOME_OPTIONS = {
    "",
    "queued",
    "succeeded",
    "failed",
    "canceled",
    "interrupted",
    "recovery_required",
    "rolled_back",
}
DEFAULT_TEMPORARY_DATABASE = "proceso"
DEFAULT_CATALOG_MAX_AGE_DAYS = 2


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
class DsnOperationalProfile:
    """Execution and scheduling policy bound to exactly one ODBC connection.

    The former top-level Impala and automation values remain as compatibility
    defaults.  New work always resolves this profile first, so switching the
    visible DSN can never borrow another connection's temporary zone, catalog
    source or concurrency policy.
    """

    dsn: str
    enabled: bool = True
    scheduler_enabled: bool = True
    source_table: str = "resultados_riesgos.control_tablas_zonas"
    temporary_database: str = DEFAULT_TEMPORARY_DATABASE
    connection_timeout_seconds: int = 30
    timezone_name: str = "America/Bogota"
    refresh_times: List[str] = field(default_factory=lambda: ["10:00", "15:00"])
    threshold_days: int = 14
    maintenance_window_enabled: bool = False
    maintenance_window_start: str = "20:00"
    maintenance_window_end: str = "05:00"
    maintenance_weekdays: List[int] = field(default_factory=lambda: list(range(7)))
    max_parallel_jobs: int = 2
    max_parallel_recreations: int = 1
    max_parallel_stats: int = 2
    max_parallel_light_operations: int = 4
    catalog_max_age_days: int = DEFAULT_CATALOG_MAX_AGE_DAYS

    def validate(self) -> None:
        self.dsn = str(self.dsn or "").strip()
        if not self.dsn:
            raise ValueError("Cada perfil operativo debe indicar un DSN ODBC")
        if not self.source_table.strip():
            raise ValueError("Cada perfil ODBC debe indicar su tabla central")
        self.temporary_database = normalize_temporary_database(
            self.temporary_database
        )
        self.connection_timeout_seconds = int(self.connection_timeout_seconds)
        if not 5 <= self.connection_timeout_seconds <= 3600:
            raise ValueError("El timeout ODBC debe estar entre 5 y 3600 segundos")
        self.timezone_name = str(self.timezone_name or "").strip()
        if self.timezone_name not in {"America/Bogota", "UTC"}:
            try:
                ZoneInfo(self.timezone_name)
            except (ZoneInfoNotFoundError, ValueError) as error:
                raise ValueError(
                    "La zona horaria del perfil {} no es válida o no está "
                    "instalada en Windows".format(self.dsn)
                ) from error
        self.threshold_days = int(self.threshold_days)
        self.catalog_max_age_days = int(self.catalog_max_age_days)
        if not 0 <= self.catalog_max_age_days <= 365:
            raise ValueError("La vigencia del catálogo debe estar entre 0 y 365 días")
        if not 1 <= self.threshold_days <= 9999:
            raise ValueError(
                "El umbral del perfil {} debe estar entre 1 y 9999 días".format(
                    self.dsn
                )
            )
        normalized_refresh_times = []
        for value in self.refresh_times:
            try:
                normalized_refresh_times.append(
                    datetime.strptime(str(value), "%H:%M").strftime("%H:%M")
                )
            except ValueError as error:
                raise ValueError(
                    "Las actualizaciones del perfil {} deben usar HH:MM".format(
                        self.dsn
                    )
                ) from error
        if not normalized_refresh_times:
            raise ValueError(
                "El perfil {} debe tener al menos una actualización".format(self.dsn)
            )
        if len(normalized_refresh_times) != len(set(normalized_refresh_times)):
            raise ValueError(
                "El perfil {} tiene horas de actualización duplicadas".format(
                    self.dsn
                )
            )
        self.refresh_times = sorted(normalized_refresh_times)
        for label, value in (
            ("inicio", self.maintenance_window_start),
            ("fin", self.maintenance_window_end),
        ):
            try:
                parsed = datetime.strptime(str(value), "%H:%M")
            except ValueError as error:
                raise ValueError(
                    "La hora de {} del perfil {} debe usar HH:MM".format(
                        label, self.dsn
                    )
                ) from error
            if label == "inicio":
                self.maintenance_window_start = parsed.strftime("%H:%M")
            else:
                self.maintenance_window_end = parsed.strftime("%H:%M")
        weekdays = sorted({int(value) for value in self.maintenance_weekdays})
        if not weekdays or any(value not in WEEKDAY_OPTIONS for value in weekdays):
            raise ValueError(
                "La ventana del perfil {} debe incluir al menos un día".format(
                    self.dsn
                )
            )
        self.maintenance_weekdays = weekdays
        for name, value in (
            ("máximo total", self.max_parallel_jobs),
            ("recreaciones", self.max_parallel_recreations),
            ("estadísticas", self.max_parallel_stats),
            ("operaciones livianas", self.max_parallel_light_operations),
        ):
            normalized = int(value)
            if not 1 <= normalized <= 4:
                raise ValueError(
                    "{} del perfil {} debe estar entre 1 y 4".format(
                        name, self.dsn
                    )
                )
        self.max_parallel_jobs = int(self.max_parallel_jobs)
        self.max_parallel_recreations = int(self.max_parallel_recreations)
        self.max_parallel_stats = int(self.max_parallel_stats)
        self.max_parallel_light_operations = int(
            self.max_parallel_light_operations
        )

    def impala_settings(self) -> ImpalaSettings:
        return ImpalaSettings(
            enabled=self.enabled,
            dsn=self.dsn,
            source_table=self.source_table,
            temporary_database=self.temporary_database,
            connection_timeout_seconds=self.connection_timeout_seconds,
        )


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
class AutomaticRecreationCandidate:
    table_name: str
    owner: str
    dsn: str
    trigger_type: str = "threshold"
    target_date: str = ""
    last_enqueued_slot: str = ""
    last_outcome: str = ""
    last_outcome_at: str = ""
    last_job_id: str = ""

    def validate(self) -> None:
        self.table_name = str(self.table_name or "").strip()
        self.owner = str(self.owner or "").strip()
        self.dsn = str(self.dsn or "").strip()
        self.trigger_type = str(self.trigger_type or "threshold").strip().lower()
        self.target_date = str(self.target_date or "").strip()
        self.last_enqueued_slot = str(self.last_enqueued_slot or "").strip()
        self.last_outcome = str(self.last_outcome or "").strip().lower()
        self.last_outcome_at = str(self.last_outcome_at or "").strip()
        self.last_job_id = str(self.last_job_id or "").strip()
        if not self.table_name or not self.owner or not self.dsn:
            raise ValueError(
                "Cada recreación automática debe identificar DSN, usuario y tabla"
            )
        if self.trigger_type not in AUTOMATIC_RECREATION_TRIGGER_OPTIONS:
            raise ValueError("El disparador de recreación automática no es válido")
        if self.last_outcome not in AUTOMATIC_RECREATION_OUTCOME_OPTIONS:
            raise ValueError("El último resultado automático no es válido")
        if self.last_outcome_at:
            datetime.fromisoformat(self.last_outcome_at.replace("Z", "+00:00"))
        if self.trigger_type == "date":
            if not self.target_date:
                raise ValueError("La recreación por fecha requiere una fecha")
            date.fromisoformat(self.target_date)


@dataclass
class AutomaticRecreationSettings:
    enabled: bool = False
    threshold_days: int = 14
    maintenance_window_enabled: bool = False
    maintenance_window_start: str = "20:00"
    maintenance_window_end: str = "05:00"
    maintenance_weekdays: List[int] = field(
        default_factory=lambda: list(range(7))
    )
    candidates: List[AutomaticRecreationCandidate] = field(default_factory=list)

    def validate(self) -> None:
        self.threshold_days = int(self.threshold_days)
        if not 1 <= self.threshold_days <= 9999:
            raise ValueError(
                "El umbral de recreación automática debe estar entre 1 y 9999 días"
            )
        for label, value in (
            ("inicio", self.maintenance_window_start),
            ("fin", self.maintenance_window_end),
        ):
            try:
                parsed = datetime.strptime(str(value), "%H:%M")
            except ValueError as error:
                raise ValueError(
                    "La hora de {} de la ventana automática debe usar HH:MM".format(
                        label
                    )
                ) from error
            normalized = parsed.strftime("%H:%M")
            if label == "inicio":
                self.maintenance_window_start = normalized
            else:
                self.maintenance_window_end = normalized
        weekdays = sorted({int(value) for value in self.maintenance_weekdays})
        if not weekdays or any(value not in WEEKDAY_OPTIONS for value in weekdays):
            raise ValueError(
                "La ventana automática debe incluir al menos un día de la semana"
            )
        self.maintenance_weekdays = weekdays
        seen = set()
        for candidate in self.candidates:
            candidate.validate()
            key = (
                candidate.dsn.casefold(),
                candidate.table_name.casefold(),
            )
            if key in seen:
                raise ValueError(
                    "Hay una tabla duplicada en recreaciones automáticas"
                )
            seen.add(key)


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
    start_with_windows: bool = False
    automatic_recovery: bool = True
    automatic_backup_cleanup: bool = True
    backup_retention_hours: int = 0
    impala: ImpalaSettings = field(default_factory=ImpalaSettings)
    reminders: ReminderSettings = field(default_factory=ReminderSettings)
    automatic_recreation: AutomaticRecreationSettings = field(
        default_factory=AutomaticRecreationSettings
    )
    dsn_profiles: List[DsnOperationalProfile] = field(default_factory=list)

    @property
    def impala_ready(self) -> bool:
        return self.impala.enabled and bool(self.impala.dsn.strip())

    def profile_for_dsn(
        self,
        dsn: str,
        *,
        create: bool = False,
    ) -> Optional[DsnOperationalProfile]:
        key = str(dsn or "").strip().casefold()
        if not key:
            return None
        for profile in self.dsn_profiles:
            if profile.dsn.casefold() == key:
                return profile
        if not create:
            return None
        profile = DsnOperationalProfile(
            dsn=str(dsn).strip(),
            source_table=self.impala.source_table,
            temporary_database=self.impala.temporary_database,
            connection_timeout_seconds=self.impala.connection_timeout_seconds,
            threshold_days=self.automatic_recreation.threshold_days,
            refresh_times=list(self.refresh_times),
            maintenance_window_enabled=(
                self.automatic_recreation.maintenance_window_enabled
            ),
            maintenance_window_start=(
                self.automatic_recreation.maintenance_window_start
            ),
            maintenance_window_end=self.automatic_recreation.maintenance_window_end,
            maintenance_weekdays=list(
                self.automatic_recreation.maintenance_weekdays
            ),
            max_parallel_jobs=self.max_parallel_jobs,
            max_parallel_recreations=self.max_parallel_recreations,
            max_parallel_stats=self.max_parallel_stats,
            max_parallel_light_operations=self.max_parallel_light_operations,
        )
        self.dsn_profiles.append(profile)
        return profile

    def automation_for_dsn(self, dsn: str) -> AutomaticRecreationSettings:
        """Return the effective policy for one connection without sharing state."""

        profile = self.profile_for_dsn(dsn)
        if profile is None:
            return replace(
                self.automatic_recreation,
                candidates=[
                    candidate
                    for candidate in self.automatic_recreation.candidates
                    if candidate.dsn.casefold() == str(dsn).strip().casefold()
                ],
            )
        return AutomaticRecreationSettings(
            enabled=(
                self.automatic_recreation.enabled
                and profile.enabled
                and profile.scheduler_enabled
            ),
            threshold_days=profile.threshold_days,
            maintenance_window_enabled=profile.maintenance_window_enabled,
            maintenance_window_start=profile.maintenance_window_start,
            maintenance_window_end=profile.maintenance_window_end,
            maintenance_weekdays=list(profile.maintenance_weekdays),
            candidates=[
                candidate
                for candidate in self.automatic_recreation.candidates
                if candidate.dsn.casefold() == profile.dsn.casefold()
            ],
        )

    def apply_profile_to_active_impala(self, dsn: str) -> None:
        profile = self.profile_for_dsn(dsn)
        if profile is None:
            raise ValueError(
                "El DSN {} no tiene perfil operativo; créelo en Configuración > Impala"
                .format(dsn)
            )
        self.impala = profile.impala_settings()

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
        self.automatic_recreation.validate()
        seen_profiles = set()
        for profile in self.dsn_profiles:
            profile.validate()
            key = profile.dsn.casefold()
            if key in seen_profiles:
                raise ValueError("Hay perfiles operativos ODBC duplicados")
            seen_profiles.add(key)


class SettingsStore:
    def __init__(self, path: Optional[Path] = None) -> None:
        self.path = path or app_data_dir() / "settings.json"
        self._thread_lock = threading.RLock()

    def load(self) -> AppSettings:
        with self._file_lock():
            return self._load_unlocked()

    def _load_unlocked(self) -> AppSettings:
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
        with self._file_lock():
            self._save_unlocked(settings)

    def _save_unlocked(self, settings: AppSettings) -> None:
        settings.validate()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(
            json.dumps(asdict(settings), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        os.replace(str(temporary), str(self.path))

    def merge_automation_runtime(self, source: AppSettings) -> AppSettings:
        """Persist scheduler outcomes without overwriting concurrent policy edits."""

        runtime_fields = (
            "owner",
            "last_enqueued_slot",
            "last_outcome",
            "last_outcome_at",
            "last_job_id",
        )
        with self._file_lock():
            latest = self._load_unlocked()
            source_by_key = {
                (candidate.dsn.casefold(), candidate.table_name.casefold()): candidate
                for candidate in source.automatic_recreation.candidates
            }
            for candidate in latest.automatic_recreation.candidates:
                incoming = source_by_key.get(
                    (candidate.dsn.casefold(), candidate.table_name.casefold())
                )
                if incoming is None:
                    continue
                # A concurrently edited rule starts a new lifecycle; never copy
                # an outcome from the old rule into it.
                if (
                    candidate.trigger_type != incoming.trigger_type
                    or candidate.target_date != incoming.target_date
                ):
                    continue
                for field_name in runtime_fields:
                    setattr(candidate, field_name, getattr(incoming, field_name))
            self._save_unlocked(latest)
            return latest

    def save_user_settings(
        self,
        settings: AppSettings,
        *,
        reprogrammed_automation_keys=(),
    ) -> AppSettings:
        """Atomically save UI policy while retaining scheduler-owned outcomes.

        Scheduler callbacks and settings dialogs can overlap. A separate load
        followed by save leaves a race in which the dialog can erase a cycle
        result written between those operations. This merge holds the lock for
        the entire read/merge/write transaction.
        """

        runtime_fields = (
            "owner",
            "last_enqueued_slot",
            "last_outcome",
            "last_outcome_at",
            "last_job_id",
        )
        reprogrammed = {
            (str(dsn).casefold(), str(table).casefold())
            for dsn, table in reprogrammed_automation_keys
        }
        with self._file_lock():
            latest = self._load_unlocked()
            latest_by_key = {
                (candidate.dsn.casefold(), candidate.table_name.casefold()): candidate
                for candidate in latest.automatic_recreation.candidates
            }
            for candidate in settings.automatic_recreation.candidates:
                key = (candidate.dsn.casefold(), candidate.table_name.casefold())
                if key in reprogrammed:
                    continue
                current = latest_by_key.get(key)
                if current is None or (
                    current.trigger_type != candidate.trigger_type
                    or current.target_date != candidate.target_date
                ):
                    continue
                for field_name in runtime_fields:
                    setattr(candidate, field_name, getattr(current, field_name))
            self._save_unlocked(settings)
            return settings

    @contextmanager
    def _file_lock(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lock_path = self.path.with_suffix(self.path.suffix + ".lock")
        with self._thread_lock, lock_path.open("a+b") as stream:
            stream.seek(0, os.SEEK_END)
            if stream.tell() == 0:
                stream.write(b"\0")
                stream.flush()
            stream.seek(0)
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(stream.fileno(), msvcrt.LK_LOCK, 1)
            else:
                import fcntl

                fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                stream.seek(0)
                if os.name == "nt":
                    import msvcrt

                    msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(stream.fileno(), fcntl.LOCK_UN)

    @staticmethod
    def _from_mapping(raw: Dict[str, Any]) -> AppSettings:
        impala_raw = raw.get("impala") or {}
        reminder_raw = raw.get("reminders") or {}
        automatic_raw = raw.get("automatic_recreation") or {}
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
        automatic_candidates = []
        automatic_candidate_keys = set()
        for item in automatic_raw.get("candidates") or []:
            if not isinstance(item, dict):
                continue
            candidate = AutomaticRecreationCandidate(
                table_name=str(item.get("table_name", "")),
                owner=str(item.get("owner", "")),
                # Candidate records created before multi-DSN automation inherit
                # the connection that was active in their settings file.
                dsn=str(item.get("dsn") or impala_raw.get("dsn") or ""),
                trigger_type=str(item.get("trigger_type", "threshold")),
                target_date=str(item.get("target_date", "")),
                last_enqueued_slot=str(item.get("last_enqueued_slot", "")),
                last_outcome=str(item.get("last_outcome", "")),
                last_outcome_at=str(item.get("last_outcome_at", "")),
                last_job_id=str(item.get("last_job_id", "")),
            )
            key = (candidate.dsn.casefold(), candidate.table_name.casefold())
            if key in automatic_candidate_keys:
                continue
            automatic_candidate_keys.add(key)
            automatic_candidates.append(candidate)
        profile_defaults = {
            "source_table": str(
                impala_raw.get("source_table")
                or "resultados_riesgos.control_tablas_zonas"
            ),
            "temporary_database": normalize_temporary_database(
                impala_raw.get("temporary_database", DEFAULT_TEMPORARY_DATABASE)
            ),
            "connection_timeout_seconds": int(
                impala_raw.get("connection_timeout_seconds", 30)
            ),
            "refresh_times": list(refresh_times),
            "threshold_days": int(automatic_raw.get("threshold_days", 14)),
            "maintenance_window_enabled": bool(
                automatic_raw.get("maintenance_window_enabled", False)
            ),
            "maintenance_window_start": str(
                automatic_raw.get("maintenance_window_start", "20:00")
            ),
            "maintenance_window_end": str(
                automatic_raw.get("maintenance_window_end", "05:00")
            ),
            "maintenance_weekdays": list(
                automatic_raw.get("maintenance_weekdays") or list(range(7))
            ),
            "max_parallel_jobs": int(raw.get("max_parallel_jobs", 2)),
            "max_parallel_recreations": int(
                raw.get("max_parallel_recreations", 1)
            ),
            "max_parallel_stats": int(raw.get("max_parallel_stats", 2)),
            "max_parallel_light_operations": int(
                raw.get("max_parallel_light_operations", 4)
            ),
        }
        profiles: List[DsnOperationalProfile] = []
        profile_keys = set()
        for item in raw.get("dsn_profiles") or []:
            if not isinstance(item, dict):
                continue
            dsn = str(item.get("dsn") or "").strip()
            if not dsn or dsn.casefold() in profile_keys:
                continue
            profile = DsnOperationalProfile(
                dsn=dsn,
                enabled=bool(item.get("enabled", True)),
                scheduler_enabled=bool(item.get("scheduler_enabled", True)),
                source_table=str(
                    item.get("source_table") or profile_defaults["source_table"]
                ),
                temporary_database=normalize_temporary_database(
                    item.get("temporary_database")
                    or profile_defaults["temporary_database"]
                ),
                connection_timeout_seconds=int(
                    item.get(
                        "connection_timeout_seconds",
                        profile_defaults["connection_timeout_seconds"],
                    )
                ),
                timezone_name=str(item.get("timezone_name") or "America/Bogota"),
                refresh_times=list(
                    item.get("refresh_times") or profile_defaults["refresh_times"]
                ),
                threshold_days=int(
                    item.get("threshold_days", profile_defaults["threshold_days"])
                ),
                catalog_max_age_days=int(
                    item.get("catalog_max_age_days", DEFAULT_CATALOG_MAX_AGE_DAYS)
                ),
                maintenance_window_enabled=bool(
                    item.get(
                        "maintenance_window_enabled",
                        profile_defaults["maintenance_window_enabled"],
                    )
                ),
                maintenance_window_start=str(
                    item.get(
                        "maintenance_window_start",
                        profile_defaults["maintenance_window_start"],
                    )
                ),
                maintenance_window_end=str(
                    item.get(
                        "maintenance_window_end",
                        profile_defaults["maintenance_window_end"],
                    )
                ),
                maintenance_weekdays=list(
                    item.get("maintenance_weekdays")
                    or profile_defaults["maintenance_weekdays"]
                ),
                max_parallel_jobs=int(
                    item.get("max_parallel_jobs", profile_defaults["max_parallel_jobs"])
                ),
                max_parallel_recreations=int(
                    item.get(
                        "max_parallel_recreations",
                        profile_defaults["max_parallel_recreations"],
                    )
                ),
                max_parallel_stats=int(
                    item.get("max_parallel_stats", profile_defaults["max_parallel_stats"])
                ),
                max_parallel_light_operations=int(
                    item.get(
                        "max_parallel_light_operations",
                        profile_defaults["max_parallel_light_operations"],
                    )
                ),
            )
            profiles.append(profile)
            profile_keys.add(dsn.casefold())
        required_dsns = [str(impala_raw.get("dsn") or "").strip()]
        required_dsns.extend(candidate.dsn for candidate in automatic_candidates)
        for dsn in required_dsns:
            if not dsn or dsn.casefold() in profile_keys:
                continue
            profiles.append(DsnOperationalProfile(dsn=dsn, **profile_defaults))
            profile_keys.add(dsn.casefold())
        settings = AppSettings(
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
            start_with_windows=bool(raw.get("start_with_windows", False)),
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
            automatic_recreation=AutomaticRecreationSettings(
                enabled=bool(automatic_raw.get("enabled", False)),
                threshold_days=int(automatic_raw.get("threshold_days", 14)),
                maintenance_window_enabled=bool(
                    automatic_raw.get("maintenance_window_enabled", False)
                ),
                maintenance_window_start=str(
                    automatic_raw.get("maintenance_window_start", "20:00")
                ),
                maintenance_window_end=str(
                    automatic_raw.get("maintenance_window_end", "05:00")
                ),
                maintenance_weekdays=list(
                    automatic_raw.get("maintenance_weekdays") or list(range(7))
                ),
                candidates=automatic_candidates,
            ),
            dsn_profiles=profiles,
        )
        active_profile = settings.profile_for_dsn(settings.impala.dsn)
        if active_profile is not None:
            settings.impala = active_profile.impala_settings()
        return settings
