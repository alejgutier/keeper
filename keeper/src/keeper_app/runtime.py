from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional

from keeper_engine import (
    CatalogEntry,
    JobJournal,
    LocalCatalogStore,
    MaintenanceEngine,
    OwnerChangeRequest,
    OwnerKind,
    PurgeRequest,
    QualifiedTable,
    QualityLevel,
    RecreateRequest,
    StatsMode,
    StatsRequest,
)

from .config import AppSettings, SettingsStore, app_data_dir
from .impala import build_impala_services


@dataclass(frozen=True)
class BatchResult:
    table_name: str
    succeeded: bool
    job_id: str = ""
    error: str = ""


class KeeperRuntime:
    def __init__(
        self,
        settings_store: Optional[SettingsStore] = None,
        database_path: Optional[Path] = None,
    ) -> None:
        self.settings_store = settings_store or SettingsStore()
        self.settings = self.settings_store.load()
        path = database_path or app_data_dir() / "keeper.db"
        self.catalog = LocalCatalogStore(path)
        self.journal = JobJournal(path)
        self.interrupted_jobs_at_startup = self.journal.mark_running_as_interrupted()

    def update_settings(self, settings: AppSettings) -> None:
        settings.validate()
        self.settings_store.save(settings)
        self.settings = settings

    def refresh_catalog(self) -> int:
        if self.settings.offline_mode:
            return self.catalog.count()
        _, synchronizer = build_impala_services(self.settings.impala, self.catalog)
        return synchronizer.refresh()

    def test_connection(self) -> None:
        if self.settings.offline_mode:
            return
        executor, _ = build_impala_services(self.settings.impala, self.catalog)
        executor.query("SELECT 1 AS keeper_connection_test")

    def run_batch(
        self,
        operation: str,
        entries: Iterable[CatalogEntry],
        options: Optional[Dict[str, Any]] = None,
        event_sink: Optional[Callable] = None,
    ) -> List[BatchResult]:
        rows = list(entries)
        if not rows:
            return []
        self._require_impala("ejecutar operaciones")
        options = options or {}
        max_workers = min(self.settings.max_parallel_jobs, len(rows))
        results: List[BatchResult] = []
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futures = {
                pool.submit(self._run_one, operation, entry, options, event_sink): entry
                for entry in rows
            }
            for future in as_completed(futures):
                entry = futures[future]
                try:
                    job_id = future.result()
                    results.append(BatchResult(entry.table_name, True, job_id=job_id))
                except Exception as error:
                    results.append(
                        BatchResult(entry.table_name, False, error=str(error))
                    )
        return sorted(results, key=lambda result: result.table_name.casefold())

    def pending_recoveries(
        self,
        *,
        automatic_only: bool = False,
    ) -> List[Dict[str, Any]]:
        return self.journal.recoverable_recreations(
            include_manual=not automatic_only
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
        for owner in self.catalog.owners():
            for entry in self.catalog.list_for_owner(owner):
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

    def _engine(self, entry: CatalogEntry, event_sink: Optional[Callable]):
        executor, _ = build_impala_services(self.settings.impala, self.catalog)
        return MaintenanceEngine(
            executor,
            journal=self.journal,
            catalog=self.catalog,
            event_sink=event_sink,
        )

    def _require_impala(self, purpose: str) -> None:
        if self.settings.offline_mode:
            raise RuntimeError(
                "Keeper está en modo local de solo lectura; configure y habilite "
                "Impala antes de {}.".format(purpose)
            )

    def _run_one(
        self,
        operation: str,
        entry: CatalogEntry,
        options: Dict[str, Any],
        event_sink: Optional[Callable],
    ) -> str:
        table = QualifiedTable.parse(entry.table_name)
        engine = self._engine(entry, event_sink)
        if operation == "recreate":
            return engine.recreate(
                RecreateRequest(
                    table=table,
                    target_file_format=options.get("target_file_format"),
                    desired_owner=options.get("desired_owner"),
                    desired_owner_kind=OwnerKind(options.get("owner_kind", "USER")),
                    quality_level=QualityLevel(options.get("quality_level", "strict")),
                    compute_stats_after=bool(options.get("compute_stats_after", True)),
                    backup_retention_hours=self.settings.backup_retention_hours,
                )
            )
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
