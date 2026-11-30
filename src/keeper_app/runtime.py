from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional

from keeper_engine import (
    CancellationToken,
    CatalogEntry,
    JobJournal,
    LocalCatalogStore,
    MaintenanceEngine,
    OwnerChangeRequest,
    OwnerKind,
    PurgeRequest,
    QualifiedTable,
    QualityLevel,
    RecreateMode,
    RecreateRequest,
    StatsMode,
    StatsRequest,
)

from .config import (
    AppSettings,
    DEFAULT_CATALOG_MAX_AGE_DAYS,
    DsnOperationalProfile,
    ImpalaSettings,
    SettingsStore,
    app_data_dir,
    normalize_temporary_database,
    system_computer_name,
    system_username,
)
from .coordination import ImpalaAutomationCoordinator
from .impala import (
    build_impala_services,
    choose_impala_dsn,
    discover_impala_dsns,
    validate_impala_dsn,
)
from .queueing import OperationQueue
from .scheduling import catalog_measurement_age_days, timezone_for_name


@dataclass(frozen=True)
class BatchResult:
    table_name: str
    succeeded: bool
    source_dsn: str = ""
    job_id: str = ""
    error: str = ""


@dataclass(frozen=True)
class BatchProgress:
    completed: int
    total: int
    table_name: str
    succeeded: bool


class KeeperRuntime:
    def __init__(
        self,
        settings_store: Optional[SettingsStore] = None,
        database_path: Optional[Path] = None,
        *,
        discover_dsns: bool = True,
    ) -> None:
        self.settings_store = settings_store or SettingsStore()
        self.settings = self.settings_store.load()
        pending_automatic_candidates = [
            candidate
            for candidate in self.settings.automatic_recreation.candidates
            if candidate.last_enqueued_slot.startswith("pending:")
        ]
        self.pc_username = system_username()
        self.computer_name = system_computer_name()
        settings_changed = self.settings.default_owner != self.pc_username
        self.settings.default_owner = self.pc_username
        effective_temporary_database = normalize_temporary_database(
            self.settings.impala.temporary_database
        )
        if self.settings.impala.temporary_database != effective_temporary_database:
            self.settings.impala.temporary_database = effective_temporary_database
            settings_changed = True
        self.impala_dsns: tuple[str, ...] = ()
        self.dsn_discovery_complete = False
        discovered_dsns = discover_impala_dsns() if discover_dsns else ()
        if discover_dsns:
            self.dsn_discovery_complete = True
        settings_changed = (
            self._apply_discovered_impala_dsns(discovered_dsns)
            or settings_changed
        )
        if settings_changed:
            self.settings = self.settings_store.save_user_settings(self.settings)
        path = database_path or app_data_dir() / "keeper.db"
        self.database_path = Path(path)
        self.catalog = LocalCatalogStore(path)
        self.journal = JobJournal(path)
        self.operation_queue = OperationQueue(path)
        self.instance_id = self.operation_queue.worker_id
        self.requeued_jobs_at_startup = self.operation_queue.requeue_expired()
        active_job_ids, active_scopes = self.operation_queue.active_job_identity()
        self.interrupted_jobs_at_startup = self.journal.mark_running_as_interrupted(
            active_job_ids,
            active_scopes,
        )
        if pending_automatic_candidates:
            active_queue_items = [
                item
                for item in self.operation_queue.snapshot()
                if item.status in {"pending", "running", "canceling"}
            ]
            for candidate in pending_automatic_candidates:
                slot = candidate.last_enqueued_slot.removeprefix("pending:")
                queued = next(
                    (
                        item
                        for item in active_queue_items
                        if item.source_dsn.casefold() == candidate.dsn.casefold()
                        and item.entry.table_name.casefold()
                        == candidate.table_name.casefold()
                        and str(
                            (item.options.get("_automatic_slots") or {}).get(
                                candidate.table_name.casefold(), ""
                            )
                        )
                        == slot
                    ),
                    None,
                )
                if queued is not None:
                    candidate.last_outcome = "queued"
                    continue
                registered = self.journal.automatic_recreation_for_slot(
                    candidate.table_name,
                    candidate.dsn,
                    slot,
                )
                if registered:
                    candidate.last_enqueued_slot = slot
                    registered_status = str(registered.get("status") or "")
                    candidate.last_outcome = {
                        "pending": "queued",
                        "running": "interrupted",
                    }.get(registered_status, registered_status)
                    candidate.last_outcome_at = str(
                        registered.get("finished_at")
                        or registered.get("created_at")
                        or ""
                    )
                    candidate.last_job_id = str(registered.get("id") or "")
                else:
                    candidate.last_enqueued_slot = ""
                    candidate.last_outcome = ""
                    candidate.last_outcome_at = ""
                    candidate.last_job_id = ""
            self.settings = self.settings_store.merge_automation_runtime(
                self.settings
            )

    def _apply_discovered_impala_dsns(
        self,
        candidates: Iterable[str],
    ) -> bool:
        """Reconcile detected connections without silently changing environments."""

        normalized_by_name: Dict[str, str] = {}
        for value in candidates:
            try:
                candidate = validate_impala_dsn(str(value))
            except ValueError:
                continue
            normalized_by_name.setdefault(candidate.casefold(), candidate)
        self.impala_dsns = tuple(
            sorted(normalized_by_name.values(), key=str.casefold)
        )
        settings_changed = False
        configured_dsn = self.settings.impala.dsn.strip()
        discovered_by_name = {
            candidate.casefold(): candidate for candidate in self.impala_dsns
        }
        if configured_dsn:
            # A configured environment is never replaced merely because this
            # Windows account discovers a different System/User DSN set.
            # Jobs for an unavailable DSN remain visibly blocked.
            selected_dsn = discovered_by_name.get(
                configured_dsn.casefold(), configured_dsn
            )
        else:
            # First run also gets an explicit profile, so work is always bound
            # to one connection even before the settings dialog is opened.
            selected_dsn = choose_impala_dsn(self.impala_dsns)
            if selected_dsn:
                self.settings.profile_for_dsn(selected_dsn, create=True)
                settings_changed = True
        if selected_dsn:
            profile = self.settings.profile_for_dsn(selected_dsn)
            if profile is not None:
                if profile.dsn != selected_dsn:
                    profile.dsn = selected_dsn
                    settings_changed = True
                active = profile.impala_settings()
                if self.settings.impala != active:
                    self.settings.impala = active
                    settings_changed = True
        elif self.settings.impala.dsn:
            self.settings.impala.dsn = ""
            settings_changed = True
        return settings_changed

    def complete_impala_dsn_discovery(self, candidates: Iterable[str]) -> None:
        """Publish background ODBC discovery atomically on the UI thread."""

        settings_changed = self._apply_discovered_impala_dsns(candidates)
        self.dsn_discovery_complete = True
        if settings_changed:
            self.settings = self.settings_store.save_user_settings(self.settings)

    def update_settings(
        self,
        settings: AppSettings,
        *,
        preserve_automation_runtime: bool = True,
        reprogrammed_automation_keys=(),
    ) -> None:
        settings.validate()
        self.settings = (
            self.settings_store.save_user_settings(
                settings,
                reprogrammed_automation_keys=reprogrammed_automation_keys,
            )
            if preserve_automation_runtime
            else settings
        )
        if not preserve_automation_runtime:
            self.settings_store.save(settings)

    def select_impala_dsn(self, dsn: str) -> bool:
        """Persist one detected DSN without forcing a settings-dialog detour.

        A newly discovered connection receives conservative product defaults,
        never a copy of the active connection's paths or scheduling limits.
        The catalog refresh that follows this call performs the real connection
        and source-table validation away from the UI thread.
        """
        candidate = validate_impala_dsn(dsn)
        detected = {value.casefold(): value for value in self.impala_dsns}
        selected = detected.get(candidate.casefold())
        known_automation_dsns = {
            value.dsn.casefold()
            for value in self.settings.automatic_recreation.candidates
        }
        known_automation_dsns.update(
            profile.dsn.casefold() for profile in self.settings.dsn_profiles
        )
        if (
            selected is None
            and detected
            and candidate.casefold() != self.settings.impala.dsn.casefold()
        ):
            raise ValueError(
                "El DSN seleccionado ya no está disponible. Abra Configuración para "
                "volver a detectarlo."
            )
        if (
            selected is None
            and not detected
            and candidate.casefold() not in known_automation_dsns
            and candidate.casefold() != self.settings.impala.dsn.casefold()
        ):
            raise ValueError(
                "El DSN no pudo verificarse mediante ODBC y no pertenece a una "
                "automatización guardada."
            )
        selected = selected or candidate
        if selected.casefold() == self.settings.impala.dsn.casefold():
            return False
        created_profile: Optional[DsnOperationalProfile] = None
        if self.settings.profile_for_dsn(selected) is None:
            if selected.casefold() not in detected:
                raise ValueError(
                    "El DSN {} no está disponible y tampoco tiene un perfil "
                    "operativo guardado.".format(selected)
                )
            # Deliberately instantiate clean defaults here. Using
            # profile_for_dsn(create=True) would clone the currently active
            # profile and could leak a catalog or temporary zone across DSNs.
            created_profile = DsnOperationalProfile(dsn=selected)
            self.settings.dsn_profiles.append(created_profile)
        previous_impala = self.settings.impala
        self.settings.apply_profile_to_active_impala(selected)
        try:
            self.settings = self.settings_store.save_user_settings(self.settings)
        except Exception:
            self.settings.impala = previous_impala
            if created_profile is not None:
                self.settings.dsn_profiles = [
                    profile
                    for profile in self.settings.dsn_profiles
                    if profile is not created_profile
                ]
            raise
        return True

    def select_temporary_database(self, database: str) -> str:
        """Persist the transient Impala database used by new recreations."""
        selected = normalize_temporary_database(database)
        previous = self.settings.impala.temporary_database
        if selected == previous:
            return selected
        self.settings.impala.temporary_database = selected
        profile = self.settings.profile_for_dsn(self.settings.impala.dsn)
        if profile is None:
            self.settings.impala.temporary_database = previous
            raise RuntimeError(
                "El DSN activo no tiene perfil operativo; configure la zona "
                "temporal desde Configuración > Impala"
            )
        previous_profile_value = profile.temporary_database if profile else previous
        if profile is not None:
            profile.temporary_database = selected
        try:
            self.settings = self.settings_store.save_user_settings(self.settings)
        except Exception:
            self.settings.impala.temporary_database = previous
            if profile is not None:
                profile.temporary_database = previous_profile_value
            raise
        return selected

    def refresh_catalog(
        self,
        owner: Optional[str] = None,
        progress_sink: Optional[Callable[[int, str], None]] = None,
        *,
        source_dsn: str = "",
    ) -> int:
        scoped_settings = self.impala_settings_for_dsn(source_dsn)
        selected_owner = (owner or self.settings.default_owner).strip()
        _, synchronizer = build_impala_services(scoped_settings, self.catalog)
        return synchronizer.refresh(selected_owner, progress_sink=progress_sink)

    def test_connection(self) -> None:
        self._require_impala("probar la conexión")
        executor, _ = build_impala_services(self.settings.impala, self.catalog)
        executor.query("SELECT 1 AS keeper_connection_test")

    def test_catalog_source(
        self,
        settings: ImpalaSettings,
        owner: Optional[str] = None,
    ) -> Dict[str, object]:
        """Test a candidate DSN/source without persisting it or touching the snapshot."""
        selected_owner = (owner or self.settings.default_owner).strip()
        _, synchronizer = build_impala_services(settings, self.catalog)
        return synchronizer.test_source(selected_owner)

    def run_operation(
        self,
        operation: str,
        entry: CatalogEntry,
        options: Optional[Dict[str, Any]] = None,
        event_sink: Optional[Callable] = None,
        cancellation_token: Optional[CancellationToken] = None,
        *,
        source_dsn: str = "",
    ) -> str:
        """Execute one queued table operation in its worker thread."""
        immutable_dsn = self._operation_dsn(source_dsn, options or {})
        self.impala_settings_for_dsn(immutable_dsn)
        return self._run_one(
            operation,
            entry,
            options or {},
            event_sink,
            cancellation_token,
            immutable_dsn,
        )

    def run_batch(
        self,
        operation: str,
        entries: Iterable[CatalogEntry],
        options: Optional[Dict[str, Any]] = None,
        event_sink: Optional[Callable] = None,
        progress_sink: Optional[Callable[[BatchProgress], None]] = None,
    ) -> List[BatchResult]:
        rows = list(entries)
        if not rows:
            return []
        options = options or {}
        immutable_dsn = self._operation_dsn("", options)
        self.impala_settings_for_dsn(immutable_dsn)
        max_workers = min(
            self.settings.max_parallel_jobs,
            self.operation_parallel_limit(operation),
            len(rows),
        )
        results: List[BatchResult] = []
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futures = {
                pool.submit(
                    self._run_one,
                    operation,
                    entry,
                    options,
                    event_sink,
                    None,
                    immutable_dsn,
                ): entry
                for entry in rows
            }
            for completed, future in enumerate(as_completed(futures), start=1):
                entry = futures[future]
                try:
                    job_id = future.result()
                    result = BatchResult(
                        entry.table_name,
                        True,
                        source_dsn=immutable_dsn,
                        job_id=job_id,
                    )
                except Exception as error:
                    result = BatchResult(
                        entry.table_name,
                        False,
                        source_dsn=immutable_dsn,
                        error=str(error),
                    )
                results.append(result)
                if progress_sink:
                    progress_sink(
                        BatchProgress(
                            completed=completed,
                            total=len(rows),
                            table_name=entry.table_name,
                            succeeded=result.succeeded,
                        )
                    )
        return sorted(results, key=lambda result: result.table_name.casefold())

    def operation_parallel_limit(self, operation: str) -> int:
        profile = self.settings.profile_for_dsn(self.settings.impala.dsn)
        if operation == "recreate":
            return (
                profile.max_parallel_recreations
                if profile is not None
                else self.settings.max_parallel_recreations
            )
        if operation.startswith("stats_"):
            return (
                profile.max_parallel_stats
                if profile is not None
                else self.settings.max_parallel_stats
            )
        return (
            profile.max_parallel_light_operations
            if profile is not None
            else self.settings.max_parallel_light_operations
        )

    def queue_limits_by_dsn(self) -> Dict[str, Dict[str, int]]:
        return {
            profile.dsn.casefold(): {
                "total": profile.max_parallel_jobs,
                "recreate": profile.max_parallel_recreations,
                "stats": profile.max_parallel_stats,
                "light": profile.max_parallel_light_operations,
            }
            for profile in self.settings.dsn_profiles
            if profile.enabled
        }

    def dispatchable_dsns(self) -> tuple[str, ...]:
        """Return exact configured connections safe for new queue claims."""

        return tuple(
            profile.dsn
            for profile in self.settings.dsn_profiles
            if profile.enabled and self.dsn_is_available(profile.dsn)
        )

    def catalog_measurement_age(
        self, source_dsn: str, measured_at: str
    ) -> tuple[Optional[int], int]:
        profile = self.settings.profile_for_dsn(source_dsn)
        zone = profile.timezone_name if profile else "America/Bogota"
        limit = profile.catalog_max_age_days if profile else DEFAULT_CATALOG_MAX_AGE_DAYS
        today = datetime.now(timezone_for_name(zone)).date()
        return catalog_measurement_age_days(measured_at, today), limit

    def automatic_catalog_issue(self, owner: str, source_dsn: str) -> str:
        refresh = self.catalog.last_refresh(owner, source_dsn) or {}
        if (
            not source_dsn
            or str(refresh.get("snapshot_dsn") or "").casefold() != source_dsn.casefold()
            or refresh.get("status") == "unavailable"
        ):
            return "Catálogo sin validar para el usuario y DSN del trabajo"
        return self.catalog_measurement_issue(
            source_dsn, str(refresh.get("measured_at") or "")
        )

    def catalog_measurement_issue(self, source_dsn: str, measured_at: str) -> str:
        age, limit = self.catalog_measurement_age(source_dsn, measured_at)
        if age is None:
            return "Fecha de medición sin validar"
        if age > limit:
            return "Medición atrasada · {} días (límite: {})".format(age, limit)
        return ""

    def pending_recoveries(
        self,
        *,
        automatic_only: bool = False,
        source_dsn: str = "",
    ) -> List[Dict[str, Any]]:
        values = self.journal.recoverable_recreations(
            include_manual=not automatic_only
        )
        expected_dsn = source_dsn.strip().casefold()
        if not expected_dsn:
            return values
        return [
            value
            for value in values
            if not str((value.get("request") or {}).get("source_dsn") or "").strip()
            or str((value.get("request") or {}).get("source_dsn") or "")
            .strip()
            .casefold()
            == expected_dsn
        ]

    def dismiss_pending_recoveries(
        self,
        job_ids: Iterable[str],
    ) -> List[Dict[str, Any]]:
        """Archive recoveries the user explicitly identified as obsolete."""

        requested = {str(value).strip() for value in job_ids if str(value).strip()}
        recoveries = [
            recovery
            for recovery in self.pending_recoveries()
            if str(recovery.get("id") or "") in requested
        ]
        if not recoveries:
            return []
        dismissed = set(
            self.journal.dismiss_recoverable_recreations(
                str(recovery.get("id") or "") for recovery in recoveries
            )
        )
        return [
            recovery
            for recovery in recoveries
            if str(recovery.get("id") or "") in dismissed
        ]

    def pending_recovery_for_table(
        self,
        table_name: str,
        source_dsn: str,
    ) -> Optional[Dict[str, Any]]:
        key = table_name.strip().casefold()
        dsn_key = source_dsn.strip().casefold()
        return next(
            (
                recovery
                for recovery in self.pending_recoveries()
                if str(recovery.get("table_name") or "").casefold() == key
                and (
                    not str(
                        (recovery.get("request") or {}).get("source_dsn") or ""
                    ).strip()
                    or str(
                        (recovery.get("request") or {}).get("source_dsn") or ""
                    )
                    .strip()
                    .casefold()
                    == dsn_key
                )
            ),
            None,
        )

    def recover_recreations(
        self,
        event_sink: Optional[Callable] = None,
        *,
        include_manual: bool = True,
        job_ids: Optional[Iterable[str]] = None,
    ) -> List[BatchResult]:
        requested = set(job_ids) if job_ids is not None else None
        results: List[BatchResult] = []
        for recovery in self.journal.recoverable_recreations(
            include_manual=include_manual
        ):
            if requested is not None and recovery["id"] not in requested:
                continue
            table_name = recovery["table_name"]
            source_dsn = str(
                (recovery.get("request") or {}).get("source_dsn") or ""
            ).strip()
            try:
                if not source_dsn:
                    raise RuntimeError(
                        "La recuperación no registra el DSN original; Keeper no arriesgará otra conexión"
                    )
                entry = self._catalog_entry(table_name, source_dsn)
                engine = self._engine(entry, event_sink, source_dsn=source_dsn)
                with engine.executor.session():
                    engine.recover_recreation(recovery["id"])
                results.append(
                    BatchResult(
                        table_name,
                        True,
                        source_dsn=source_dsn,
                        job_id=recovery["id"],
                    )
                )
            except Exception as error:
                job = self.journal.get_job(recovery["id"])
                if job and job["status"] == "rolled_back":
                    results.append(
                        BatchResult(
                            table_name,
                            True,
                            source_dsn=source_dsn,
                            job_id=recovery["id"],
                            error="rollback seguro: {}".format(error),
                        )
                    )
                    continue
                results.append(
                    BatchResult(
                        table_name,
                        False,
                        source_dsn=source_dsn,
                        job_id=recovery["id"],
                        error=str(error),
                    )
                )
        return results

    def expired_backups(self) -> List[Dict[str, Any]]:
        return self.journal.expired_recreation_backups()

    def cleanup_expired_backups(
        self,
        event_sink: Optional[Callable] = None,
    ) -> List[BatchResult]:
        results: List[BatchResult] = []
        for recovery in self.journal.expired_recreation_backups():
            table_name = recovery["table_name"]
            source_dsn = str(
                (recovery.get("request") or {}).get("source_dsn") or ""
            ).strip()
            try:
                if not source_dsn:
                    raise RuntimeError(
                        "El backup no registra el DSN original; Keeper no arriesgará otra conexión"
                    )
                engine = self._engine(
                    self._catalog_entry(table_name, source_dsn),
                    event_sink,
                    source_dsn=source_dsn,
                )
                with engine.executor.session():
                    engine.cleanup_recreation_backup(recovery["id"])
                results.append(
                    BatchResult(
                        table_name,
                        True,
                        source_dsn=source_dsn,
                        job_id=recovery["id"],
                    )
                )
            except Exception as error:
                results.append(
                    BatchResult(
                        table_name,
                        False,
                        source_dsn=source_dsn,
                        job_id=recovery["id"],
                        error=str(error),
                    )
                )
        return results

    def _catalog_entry(self, table_name: str, source_dsn: str) -> CatalogEntry:
        for owner in self.catalog.owners(source_dsn):
            for entry in self.catalog.list_for_owner(owner, source_dsn):
                if entry.table_name.casefold() == table_name.casefold():
                    return entry
        return CatalogEntry(
            table_name=table_name,
            owner=self.settings.default_owner,
            age_days=0,
            size_gb=0.0,
            file_format="PARQUET",
            is_partitioned=True,
            stats_state="missing",
            measured_at="",
        )

    def _engine(
        self,
        entry: CatalogEntry,
        event_sink: Optional[Callable],
        cancellation_token: Optional[CancellationToken] = None,
        *,
        source_dsn: str,
    ):
        executor, _ = build_impala_services(
            self.impala_settings_for_dsn(source_dsn), self.catalog
        )
        return MaintenanceEngine(
            executor,
            journal=self.journal,
            catalog=self.catalog,
            event_sink=event_sink,
            actor_user=self.pc_username,
            computer_name=self.computer_name,
            cancellation_token=cancellation_token,
            source_dsn=source_dsn,
        )

    @staticmethod
    def _operation_dsn(source_dsn: str, options: Dict[str, Any]) -> str:
        value = str(
            source_dsn
            or options.get("_source_dsn")
            or options.get("_automatic_dsn")
            or ""
        ).strip()
        if not value:
            raise RuntimeError(
                "El trabajo no tiene un DSN ODBC capturado; Keeper bloqueó la ejecución"
            )
        return validate_impala_dsn(value)

    def impala_settings_for_dsn(self, source_dsn: str = "") -> ImpalaSettings:
        """Build settings for exactly one DSN; never fall back to another profile."""
        requested = validate_impala_dsn(
            (source_dsn or self.settings.impala.dsn).strip()
        )
        detected = {value.casefold(): value for value in self.impala_dsns}
        if detected and requested.casefold() not in detected:
            raise RuntimeError(
                "El DSN ODBC {} no está disponible; el trabajo quedó bloqueado y no usará otra conexión"
                .format(requested)
            )
        exact_name = detected.get(requested.casefold(), requested)
        profile = self.settings.profile_for_dsn(requested)
        if profile is None:
            raise RuntimeError(
                "El DSN ODBC {} no tiene un perfil operativo; Keeper no heredará "
                "la configuración de otra conexión".format(requested)
            )
        if not profile.enabled:
            raise RuntimeError(
                "El perfil operativo del DSN {} está desactivado".format(requested)
            )
        return replace(profile.impala_settings(), enabled=True, dsn=exact_name)

    def dsn_is_available(self, source_dsn: str) -> bool:
        if not self.dsn_discovery_complete:
            return False
        try:
            self.impala_settings_for_dsn(source_dsn)
        except (RuntimeError, ValueError):
            return False
        return True

    def automation_coordinator(
        self,
        source_dsn: str,
        executor=None,
    ) -> ImpalaAutomationCoordinator:
        settings = self.impala_settings_for_dsn(source_dsn)
        if executor is None:
            executor, _ = build_impala_services(settings, self.catalog)
        return ImpalaAutomationCoordinator(
            executor,
            settings.temporary_database,
            instance_id=self.instance_id,
            actor_user=self.pc_username,
            computer_name=self.computer_name,
        )

    def try_acquire_automation_leadership(self, source_dsn: str) -> bool:
        settings = self.impala_settings_for_dsn(source_dsn)
        coordinator = self.automation_coordinator(source_dsn)
        identity = "{}|{}".format(
            source_dsn.casefold(), settings.source_table.casefold()
        )
        return coordinator.try_acquire_scheduler(identity)

    def _require_impala(self, purpose: str) -> None:
        if not self.settings.impala_ready:
            raise RuntimeError(
                "Keeper no encontró un DSN ODBC de Impala. Configure uno antes de {}."
                .format(purpose)
            )

    def _run_one(
        self,
        operation: str,
        entry: CatalogEntry,
        options: Dict[str, Any],
        event_sink: Optional[Callable],
        cancellation_token: Optional[CancellationToken],
        source_dsn: str,
    ) -> str:
        table = QualifiedTable.parse(entry.table_name)
        engine = self._engine(
            entry,
            event_sink,
            cancellation_token,
            source_dsn=source_dsn,
        )
        with engine.executor.session():
            pending_recovery = self.pending_recovery_for_table(
                entry.table_name, source_dsn
            )
            if pending_recovery and not str(
                (pending_recovery.get("request") or {}).get("source_dsn") or ""
            ).strip():
                raise RuntimeError(
                    "Existe una recuperación antigua sin DSN registrado para esta tabla; "
                    "Keeper bloqueó la operación para no arriesgar otra conexión"
                )
            if operation == "recreate":
                request = RecreateRequest(
                        table=table,
                        temporary_database=normalize_temporary_database(
                            options.get("_temporary_database")
                            or self.impala_settings_for_dsn(
                                source_dsn
                            ).temporary_database
                        ),
                        target_file_format=options.get("target_file_format"),
                        desired_owner=options.get("desired_owner"),
                        desired_owner_kind=OwnerKind(options.get("owner_kind", "USER")),
                        quality_level=QualityLevel(options.get("quality_level", "strict")),
                        compute_stats_after=bool(options.get("compute_stats_after", True)),
                        backup_retention_hours=self.settings.backup_retention_hours,
                        copy_mode=RecreateMode(options.get("copy_mode", "auto")),
                        estimated_size_gb=float(entry.size_gb or 0.0),
                        request_source=(
                            "automatic"
                            if options.get("_automatic_recreation")
                            else "manual"
                        ),
                        schedule_slot=str(
                            (options.get("_automatic_slots") or {}).get(
                                entry.table_name.casefold(), ""
                            )
                        ),
                        source_dsn=source_dsn,
                    )
                if options.get("_automatic_recreation"):
                    schedule_slot = request.schedule_slot.strip()
                    claim_token = str(
                        options.get("_cycle_claim_token") or ""
                    ).strip()
                    if not schedule_slot or not claim_token:
                        raise RuntimeError(
                            "La recreación automática no tiene ciclo y token central; "
                            "Keeper bloqueó la ejecución"
                        )
                    coordinator = self.automation_coordinator(
                        source_dsn, engine.executor
                    )
                    registered = self.journal.automatic_recreation_for_slot(
                        table.display, source_dsn, schedule_slot
                    )
                    if registered and str(registered.get("status") or "") == "succeeded":
                        registered_job_id = str(registered.get("id") or "")
                        try:
                            coordinator.complete_existing_claim(
                                table.display,
                                schedule_slot,
                                claim_token,
                                registered_job_id,
                            )
                        except Exception:
                            # The local journal is already durable proof that
                            # rerunning would be unsafe. Coordination will be
                            # retried by the next duplicate claimant.
                            pass
                        return registered_job_id
                    cycle_operation = (
                        (
                            lambda: engine.recover_recreation(
                                str(pending_recovery["id"])
                            )
                        )
                        if pending_recovery
                        else (lambda: engine.recreate(request))
                    )
                    return coordinator.run_claimed_cycle(
                        table.display,
                        schedule_slot,
                        claim_token,
                        cycle_operation,
                    )
                if pending_recovery:
                    return engine.recover_recreation(str(pending_recovery["id"]))
                return engine.recreate(request)
            discard_jobs = options.get("_discard_recovery_jobs") or {}
            discard_job_id = discard_jobs.get(entry.table_name.casefold())
            if pending_recovery:
                if str(discard_job_id or "") != str(pending_recovery["id"]):
                    raise RuntimeError(
                        "La tabla tiene una recreación pendiente. Reanúdela con el botón "
                        "Recrear o autorice el cierre seguro de la temporal incompleta."
                    )
                engine.abandon_recreation(str(pending_recovery["id"]))
            if operation == "purge":
                return engine.purge(
                    PurgeRequest(
                        table,
                        confirmation=table.display,
                        source_dsn=source_dsn,
                    )
                )
            if operation == "stats_full":
                return engine.compute_stats(
                    StatsRequest(table, StatsMode.FULL, source_dsn=source_dsn)
                )
            if operation == "stats_incremental":
                return engine.compute_stats(
                    StatsRequest(
                        table,
                        StatsMode.INCREMENTAL_MISSING,
                        source_dsn=source_dsn,
                    )
                )
            if operation == "change_owner":
                return engine.change_owner(
                    OwnerChangeRequest(
                        table,
                        str(options["new_owner"]),
                        OwnerKind(options.get("owner_kind", "USER")),
                        source_dsn=source_dsn,
                    )
                )
        raise ValueError("Operación de lote desconocida: {}".format(operation))
