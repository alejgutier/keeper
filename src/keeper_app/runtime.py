from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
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
    ImpalaSettings,
    SettingsStore,
    app_data_dir,
    normalize_temporary_database,
    system_computer_name,
    system_username,
)
from .impala import (
    build_impala_services,
    choose_impala_dsn,
    discover_impala_dsns,
    validate_impala_dsn,
)


@dataclass(frozen=True)
class BatchResult:
    table_name: str
    succeeded: bool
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
    ) -> None:
        self.settings_store = settings_store or SettingsStore()
        self.settings = self.settings_store.load()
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
        self.impala_dsns = discover_impala_dsns()
        configured_dsn = self.settings.impala.dsn.strip()
        discovered_by_name = {
            candidate.casefold(): candidate for candidate in self.impala_dsns
        }
        selected_dsn = discovered_by_name.get(configured_dsn.casefold())
        if not selected_dsn:
            # Keep a manually configured DSN only when discovery returned no
            # profiles at all (some managed Windows installations restrict the
            # ODBC registry enumeration).  If profiles were found, select only
            # an unambiguous candidate; multiple non-preferred DSNs require the
            # user to choose one explicitly in Keeper.
            selected_dsn = (
                choose_impala_dsn(self.impala_dsns)
                if self.impala_dsns
                else configured_dsn
            )
        if self.settings.impala.dsn != selected_dsn:
            self.settings.impala.dsn = selected_dsn
            settings_changed = True
        if settings_changed:
            self.settings_store.save(self.settings)
        path = database_path or app_data_dir() / "keeper.db"
        self.catalog = LocalCatalogStore(path)
        self.journal = JobJournal(path)
        self.interrupted_jobs_at_startup = self.journal.mark_running_as_interrupted()

    def update_settings(self, settings: AppSettings) -> None:
        settings.validate()
        self.settings_store.save(settings)
        self.settings = settings

    def select_impala_dsn(self, dsn: str) -> bool:
        """Persist one of the detected DSNs without connecting on the UI thread."""
        candidate = validate_impala_dsn(dsn)
        detected = {
            value.casefold(): value for value in self.impala_dsns
        }
        selected = detected.get(candidate.casefold())
        if selected is None and candidate.casefold() != self.settings.impala.dsn.casefold():
            raise ValueError(
                "El DSN seleccionado ya no está disponible. Abra Configuración para "
                "volver a detectarlo."
            )
        selected = selected or candidate
        if selected == self.settings.impala.dsn:
            return False
        previous = self.settings.impala.dsn
        self.settings.impala.dsn = selected
        try:
            self.settings_store.save(self.settings)
        except Exception:
            self.settings.impala.dsn = previous
            raise
        return True

    def select_temporary_database(self, database: str) -> str:
        """Persist the transient Impala database used by new recreations."""
        selected = normalize_temporary_database(database)
        previous = self.settings.impala.temporary_database
        if selected == previous:
            return selected
        self.settings.impala.temporary_database = selected
        try:
            self.settings_store.save(self.settings)
        except Exception:
            self.settings.impala.temporary_database = previous
            raise
        return selected

    def refresh_catalog(
        self,
        owner: Optional[str] = None,
        progress_sink: Optional[Callable[[int, str], None]] = None,
    ) -> int:
        self._require_impala("sincronizar el catálogo")
        selected_owner = (owner or self.settings.default_owner).strip()
        _, synchronizer = build_impala_services(self.settings.impala, self.catalog)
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
    ) -> str:
        """Execute one queued table operation in its worker thread."""
        self._require_impala("ejecutar operaciones")
        return self._run_one(
            operation,
            entry,
            options or {},
            event_sink,
            cancellation_token,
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
        self._require_impala("ejecutar operaciones")
        options = options or {}
        max_workers = min(
            self.settings.max_parallel_jobs,
            self.operation_parallel_limit(operation),
            len(rows),
        )
        results: List[BatchResult] = []
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futures = {
                pool.submit(self._run_one, operation, entry, options, event_sink, None): entry
                for entry in rows
            }
            for completed, future in enumerate(as_completed(futures), start=1):
                entry = futures[future]
                try:
                    job_id = future.result()
                    result = BatchResult(entry.table_name, True, job_id=job_id)
                except Exception as error:
                    result = BatchResult(entry.table_name, False, error=str(error))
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
        if operation == "recreate":
            return self.settings.max_parallel_recreations
        if operation.startswith("stats_"):
            return self.settings.max_parallel_stats
        return self.settings.max_parallel_light_operations

    def pending_recoveries(
        self,
        *,
        automatic_only: bool = False,
    ) -> List[Dict[str, Any]]:
        return self.journal.recoverable_recreations(
            include_manual=not automatic_only
        )

    def pending_recovery_for_table(
        self,
        table_name: str,
    ) -> Optional[Dict[str, Any]]:
        key = table_name.strip().casefold()
        return next(
            (
                recovery
                for recovery in self.pending_recoveries()
                if str(recovery.get("table_name") or "").casefold() == key
            ),
            None,
        )

    def recover_recreations(
        self,
        event_sink: Optional[Callable] = None,
        *,
        include_manual: bool = True,
    ) -> List[BatchResult]:
        self._require_impala("recuperar recreaciones")
        results: List[BatchResult] = []
        for recovery in self.journal.recoverable_recreations(
            include_manual=include_manual
        ):
            table_name = recovery["table_name"]
            entry = self._catalog_entry(table_name)
            engine = self._engine(entry, event_sink)
            try:
                with engine.executor.session():
                    engine.recover_recreation(recovery["id"])
                results.append(BatchResult(table_name, True, job_id=recovery["id"]))
            except Exception as error:
                job = self.journal.get_job(recovery["id"])
                if job and job["status"] == "rolled_back":
                    results.append(
                        BatchResult(
                            table_name,
                            True,
                            job_id=recovery["id"],
                            error="rollback seguro: {}".format(error),
                        )
                    )
                    continue
                results.append(
                    BatchResult(
                        table_name,
                        False,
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
        self._require_impala("eliminar backups vencidos")
        results: List[BatchResult] = []
        for recovery in self.journal.expired_recreation_backups():
            table_name = recovery["table_name"]
            engine = self._engine(self._catalog_entry(table_name), event_sink)
            try:
                with engine.executor.session():
                    engine.cleanup_recreation_backup(recovery["id"])
                results.append(BatchResult(table_name, True, job_id=recovery["id"]))
            except Exception as error:
                results.append(
                    BatchResult(
                        table_name,
                        False,
                        job_id=recovery["id"],
                        error=str(error),
                    )
                )
        return results

    def _catalog_entry(self, table_name: str) -> CatalogEntry:
        active_dsn = self.settings.impala.dsn
        for owner in self.catalog.owners(active_dsn):
            for entry in self.catalog.list_for_owner(owner, active_dsn):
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
    ):
        executor, _ = build_impala_services(self.settings.impala, self.catalog)
        return MaintenanceEngine(
            executor,
            journal=self.journal,
            catalog=self.catalog,
            event_sink=event_sink,
            actor_user=self.pc_username,
            computer_name=self.computer_name,
            cancellation_token=cancellation_token,
        )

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
    ) -> str:
        table = QualifiedTable.parse(entry.table_name)
        engine = self._engine(entry, event_sink, cancellation_token)
        with engine.executor.session():
            pending_recovery = self.pending_recovery_for_table(entry.table_name)
            if operation == "recreate":
                if pending_recovery:
                    return engine.recover_recreation(str(pending_recovery["id"]))
                return engine.recreate(
                    RecreateRequest(
                        table=table,
                        temporary_database=normalize_temporary_database(
                            self.settings.impala.temporary_database
                        ),
                        target_file_format=options.get("target_file_format"),
                        desired_owner=options.get("desired_owner"),
                        desired_owner_kind=OwnerKind(options.get("owner_kind", "USER")),
                        quality_level=QualityLevel(options.get("quality_level", "strict")),
                        compute_stats_after=bool(options.get("compute_stats_after", True)),
                        backup_retention_hours=self.settings.backup_retention_hours,
                        copy_mode=RecreateMode(options.get("copy_mode", "auto")),
                        estimated_size_gb=float(entry.size_gb or 0.0),
                    )
                )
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
                return engine.purge(PurgeRequest(table, confirmation=table.display))
            if operation == "stats_full":
                return engine.compute_stats(StatsRequest(table, StatsMode.FULL))
            if operation == "stats_incremental":
                return engine.compute_stats(
                    StatsRequest(table, StatsMode.INCREMENTAL_MISSING)
                )
            if operation == "change_owner":
                return engine.change_owner(
                    OwnerChangeRequest(
                        table,
                        str(options["new_owner"]),
                        OwnerKind(options.get("owner_kind", "USER")),
                    )
                )
        raise ValueError("Operación de lote desconocida: {}".format(operation))
