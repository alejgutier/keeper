from __future__ import annotations

import uuid
import threading
import hashlib
import json
import re
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional

from .errors import (
    ConfirmationError,
    ManualRecoveryError,
    MetadataError,
    OperationCancelledError,
    QualityCheckError,
    RecoveryRequiredError,
    UnsupportedTableError,
    TableLockedError,
)
from .cancellation import CancellationToken
from .executor import QueryExecutor
from .identifiers import (
    quote_identifier,
    quote_principal,
    sql_literal,
    sql_typed_literal,
    validate_identifier,
)
from .journal import JobJournal
from .local_catalog import LocalCatalogStore
from .metadata import ImpalaMetadataReader
from .models import (
    EngineEvent,
    JobStatus,
    Operation,
    OwnerKind,
    PartitionSpec,
    QualifiedTable,
    QualityLevel,
    RecreateMode,
    RecreateState,
    StatsMode,
    TableMetadata,
)
from .quality import DataQualityInspector, QualityReport
from .progress import timeline_stage_total


EventSink = Callable[[EngineEvent], None]

_TABLE_LOCKS: dict[str, threading.Lock] = {}
_TABLE_LOCKS_GUARD = threading.Lock()

_TIMELINE_PROGRESS = {
    "recreate": {
        "inspect": (1, "Inspeccionando estructura"),
        "preflight": (2, "Validando permisos"),
        "create_working": (3, "Creando tabla temporal"),
        "copy_plan": (4, "Planificando copia"),
        "copy_to_working": (4, "Copiando datos"),
        "validate_working": (5, "Validando calidad"),
        "reuse_working": (5, "Validando calidad"),
        "recover_validate_working": (5, "Validando calidad"),
        "rename_original_to_backup": (6, "Realizando intercambio"),
        "rename_working_to_original": (6, "Realizando intercambio"),
        "validate_final": (7, "Verificando tabla final"),
        "restore_owner": (8, "Finalizando operación"),
        "remove_transient_backup": (8, "Finalizando operación"),
        "complete": (8, "Finalizando operación"),
        "cleanup_retained_backup": (8, "Cerrando retención"),
    },
    "stats_full": {
        "inspect": (1, "Inspeccionando tabla"),
        "compute_stats": (2, "Calculando estadísticas"),
        "complete_stats": (3, "Confirmando resultado"),
    },
    "stats_incremental": {
        "inspect": (1, "Inspeccionando tabla"),
        "resolve_stats_scope": (2, "Identificando particiones"),
        "compute_stats": (3, "Calculando estadísticas"),
        "complete_stats": (4, "Confirmando resultado"),
    },
    "purge": {
        "validate_purge": (1, "Validando solicitud"),
        "drop_purge": (2, "Ejecutando DROP PURGE"),
        "confirm_purge": (3, "Confirmando eliminación"),
    },
    "change_owner": {
        "validate_owner": (1, "Validando propietario"),
        "change_owner": (2, "Aplicando ALTER OWNER"),
        "confirm_owner": (3, "Confirmando cambio"),
    },
    "backup_cleanup": {
        "cleanup_check": (1, "Validando estado productivo"),
        "cleanup_retained_backup": (2, "Eliminando backup vencido"),
        "confirm_backup_cleanup": (3, "Confirmando limpieza"),
    },
}


@dataclass(frozen=True)
class RecreateRequest:
    table: QualifiedTable
    temporary_database: Optional[str] = None
    target_file_format: Optional[str] = None
    desired_owner: Optional[str] = None
    desired_owner_kind: OwnerKind = OwnerKind.USER
    quality_level: QualityLevel = QualityLevel.STRICT
    compute_stats_after: bool = True
    backup_retention_hours: int = 0
    copy_mode: RecreateMode = RecreateMode.AUTO
    estimated_size_gb: float = 0.0
    request_source: str = "manual"
    schedule_slot: str = ""
    source_dsn: str = ""


@dataclass(frozen=True)
class RecreateAssets:
    original: QualifiedTable
    working: QualifiedTable
    backup: QualifiedTable
    quarantine: QualifiedTable


@dataclass(frozen=True)
class PurgeRequest:
    table: QualifiedTable
    confirmation: str
    source_dsn: str = ""


@dataclass(frozen=True)
class StatsRequest:
    table: QualifiedTable
    mode: StatsMode = StatsMode.FULL
    partitions: tuple[PartitionSpec, ...] = ()
    source_dsn: str = ""


@dataclass(frozen=True)
class OwnerChangeRequest:
    table: QualifiedTable
    new_owner: str
    owner_kind: OwnerKind = OwnerKind.USER
    source_dsn: str = ""


class MaintenanceEngine:
    """Own Impala maintenance engine; intentionally independent from the UI."""

    WRITABLE_FILE_FORMATS = {"PARQUET", "TEXT", "TEXTFILE"}
    AUTO_PARTITION_SIZE_GB = 20.0
    AUTO_PARTITION_COUNT = 64
    PARTITION_BATCH_TARGET_GB = 2.0
    PARTITION_BATCH_MAX_ITEMS = 32
    # A recreation normally holds the lock for the whole physical copy. One
    # small metadata heartbeat every ten minutes keeps that lease observable
    # across PCs without adding traffic to the data path.
    LOCK_HEARTBEAT_SECONDS = 600
    LOCK_STALE_AFTER_SECONDS = 1800
    LOCK_HEARTBEAT_JOIN_SECONDS = 10

    def __init__(
        self,
        executor: QueryExecutor,
        *,
        metadata_reader: Optional[ImpalaMetadataReader] = None,
        quality_inspector: Optional[DataQualityInspector] = None,
        journal: Optional[JobJournal] = None,
        catalog: Optional[LocalCatalogStore] = None,
        event_sink: Optional[EventSink] = None,
        actor_user: str = "",
        computer_name: str = "",
        cancellation_token: Optional[CancellationToken] = None,
        source_dsn: str = "",
    ) -> None:
        self.executor = executor
        self.metadata_reader = metadata_reader or ImpalaMetadataReader(executor)
        self.quality_inspector = quality_inspector or DataQualityInspector(
            executor, self.metadata_reader
        )
        self.journal = journal
        self.catalog = catalog
        self.event_sink = event_sink or (lambda event: None)
        self.actor_user = actor_user
        self.computer_name = computer_name
        self.source_dsn = source_dsn.strip()
        self.cancellation_token = cancellation_token or CancellationToken()
        self._job_timelines: dict[str, str] = {}
        self._critical_phase = False
        self._lock_heartbeat_stop = threading.Event()
        self._lock_heartbeat_thread: Optional[threading.Thread] = None
        self._distributed_lock_lost_reason = ""
        # Local proof of locks acquired atomically by this engine instance.
        # Impala ODBC drivers do not all expose SHOW TBLPROPERTIES with the
        # same result shape, so lock ownership must not depend on immediately
        # reading back metadata that Keeper just wrote successfully.
        self._owned_distributed_locks: dict[str, str] = {}
        cancel_current = getattr(self.executor, "cancel_current", None)
        if callable(cancel_current):
            self.cancellation_token.register(self._cancel_active_sql)

    def recreate(self, request: RecreateRequest) -> str:
        if request.backup_retention_hours < 0:
            raise ValueError("backup_retention_hours cannot be negative")
        job_id = str(uuid.uuid4())
        self._start_job(
            job_id,
            Operation.RECREATE,
            request.table,
            asdict(request),
            timeline_key="recreate",
        )
        assets = self._recreate_assets(
            request.table,
            job_id,
            temporary_database=request.temporary_database,
        )
        try:
            self._validate_temporary_database(job_id, request.table, assets)
        except Exception as error:
            self._finish_job(job_id, error=str(error))
            raise
        if self.journal:
            self.journal.register_recreation(
                job_id,
                assets.original.display,
                assets.working.display,
                assets.backup.display,
                assets.quarantine.display,
                RecreateState.PLANNED.value,
            )
        lock_acquired = False
        release_lock = False
        operation_error: Optional[Exception] = None
        try:
            with self._table_lock(request.table):
                self._acquire_distributed_lock(job_id, request.table)
                lock_acquired = True
                self._execute_recreation(job_id, request, assets)
                release_lock = True
        except Exception as error:
            operation_error = error
            self._record_recreate_failure(job_id, request.table, error)
            recovery = self.journal.recreation_for_job(job_id) if self.journal else None
            release_lock = bool(
                lock_acquired
                and recovery
                and recovery["state"]
                in {RecreateState.ABORTED.value, RecreateState.ROLLED_BACK.value}
            )
            raise
        finally:
            heartbeat_stopped = self._stop_distributed_lock_heartbeat()
            if release_lock:
                try:
                    if not heartbeat_stopped:
                        raise TableLockedError(
                            "El trabajo terminó, pero no fue posible detener la señal "
                            "de vida del candado; se conserva para recuperación segura"
                        )
                    self._release_distributed_lock(job_id, request.table)
                except Exception as lock_error:
                    if operation_error is None:
                        self._record_recreate_failure(
                            job_id, request.table, lock_error
                        )
                    raise
        self._complete_recreation(job_id, request, assets)
        return job_id

    def recover_recreation(self, job_id: str) -> str:
        if not self.journal:
            raise RecoveryRequiredError("La recuperación requiere una bitácora persistente")
        job = self.journal.get_job(job_id)
        recovery = self.journal.recreation_for_job(job_id)
        if not job or not recovery or job["operation"] != Operation.RECREATE.value:
            raise RecoveryRequiredError("No existe un plan de recreación recuperable")
        request = self._request_from_mapping(job["request"])
        self._job_timelines[job_id] = "recreate"
        assets = RecreateAssets(
            QualifiedTable.parse(recovery["original_table"]),
            QualifiedTable.parse(recovery["working_table"]),
            QualifiedTable.parse(recovery["backup_table"]),
            QualifiedTable.parse(recovery["quarantine_table"]),
        )
        self.journal.resume_job(job_id)
        self._emit(
            job_id,
            request.table,
            "recovery",
            "WARNING",
            "Reconectando y observando el estado real de Impala antes de continuar",
        )
        lock_acquired = False
        release_lock = False
        operation_error: Optional[Exception] = None
        try:
            with self._table_lock(request.table):
                self._acquire_distributed_lock(job_id, request.table)
                lock_acquired = True
                self._execute_recreation(job_id, request, assets)
                release_lock = True
        except Exception as error:
            operation_error = error
            self._record_recreate_failure(job_id, request.table, error)
            current = self.journal.recreation_for_job(job_id)
            release_lock = bool(
                lock_acquired
                and current
                and current["state"]
                in {RecreateState.ABORTED.value, RecreateState.ROLLED_BACK.value}
            )
            raise
        finally:
            heartbeat_stopped = self._stop_distributed_lock_heartbeat()
            if release_lock:
                try:
                    if not heartbeat_stopped:
                        raise TableLockedError(
                            "La recuperación terminó, pero no fue posible detener la "
                            "señal de vida del candado; se conserva para revisión"
                        )
                    self._release_distributed_lock(job_id, request.table)
                except Exception as lock_error:
                    if operation_error is None:
                        self._record_recreate_failure(
                            job_id, request.table, lock_error
                        )
                    raise
        self._complete_recreation(job_id, request, assets)
        return job_id

    def abandon_recreation(self, job_id: str) -> str:
        """Close a pre-cutover recovery without touching the productive table.

        This is intentionally limited to states where the original table has not
        been renamed.  It gives the desktop app a safe way to run a different
        operation after a failed staging/copy attempt, while preserving the more
        conservative recovery path once cutover has started.
        """

        if not self.journal:
            raise RecoveryRequiredError(
                "Descartar un intento requiere una bitácora persistente"
            )
        job = self.journal.get_job(job_id)
        recovery = self.journal.recreation_for_job(job_id)
        if not job or not recovery or job["operation"] != Operation.RECREATE.value:
            raise RecoveryRequiredError("No existe un plan de recreación recuperable")
        safe_states = {
            RecreateState.PLANNED.value,
            RecreateState.STAGING.value,
            RecreateState.STAGED.value,
        }
        if recovery["state"] not in safe_states:
            raise RecoveryRequiredError(
                "La recreación ya alcanzó el intercambio productivo; debe reanudarse "
                "para confirmar o restaurar la tabla"
            )

        request = self._request_from_mapping(job["request"])
        assets = RecreateAssets(
            QualifiedTable.parse(recovery["original_table"]),
            QualifiedTable.parse(recovery["working_table"]),
            QualifiedTable.parse(recovery["backup_table"]),
            QualifiedTable.parse(recovery["quarantine_table"]),
        )
        self._job_timelines[job_id] = "recreate"
        self._emit(
            job_id,
            request.table,
            "discard_incomplete_working",
            "WARNING",
            "Cerrando la recreación pausada antes de ejecutar otra operación",
        )
        lock_acquired = False
        release_lock = False
        try:
            with self._table_lock(request.table):
                self._acquire_distributed_lock(job_id, request.table)
                lock_acquired = True
                present = self._observe_assets(assets, fresh=True)
                if (
                    "original" not in present
                    or "backup" in present
                    or "quarantine" in present
                ):
                    self._manual_review(
                        job_id,
                        "Keeper no descarta el intento porque el estado de los nombres "
                        "indica que el intercambio pudo haber comenzado",
                    )

                if "working" in present:
                    step = "discard_incomplete_working"
                    sql = "DROP TABLE {} PURGE".format(assets.working.sql)
                    self.journal.start_step(job_id, step, sql)
                    self._emit(
                        job_id,
                        request.table,
                        step,
                        "INFO",
                        "Eliminando únicamente la tabla temporal incompleta",
                        {"sql": sql, "working_table": assets.working.display},
                    )
                    execution_error: Optional[Exception] = None
                    try:
                        self.executor.execute(sql)
                    except Exception as error:
                        execution_error = error
                    try:
                        present = self._observe_assets(assets, fresh=True)
                        if "working" in present:
                            if execution_error:
                                raise execution_error
                            raise RecoveryRequiredError(
                                "Impala todavía publica la tabla temporal incompleta"
                            )
                    except Exception as error:
                        self.journal.finish_step(job_id, step, str(error))
                        self._emit(job_id, request.table, step, "ERROR", str(error))
                        raise
                    self.journal.finish_step(job_id, step)
                    self._emit(
                        job_id,
                        request.table,
                        step,
                        "WARNING" if execution_error else "SUCCESS",
                        "Tabla temporal incompleta eliminada; la productiva permaneció intacta",
                    )

                reason = (
                    "Intento previo descartado antes del intercambio; "
                    "la tabla productiva permaneció intacta"
                )
                self._record_recreate_state(
                    job_id,
                    RecreateState.ABORTED,
                    error=reason,
                )
                self.journal.finish_job(
                    job_id,
                    reason,
                    status=JobStatus.FAILED,
                )
                release_lock = True
                self._emit(
                    job_id,
                    request.table,
                    "discard_complete",
                    "SUCCESS",
                    "Recuperación anterior cerrada de forma segura",
                )
        finally:
            heartbeat_stopped = self._stop_distributed_lock_heartbeat()
            if lock_acquired and release_lock:
                if not heartbeat_stopped:
                    raise TableLockedError(
                        "El intento se cerró, pero no fue posible detener la señal de "
                        "vida del candado"
                    )
                self._release_distributed_lock(job_id, request.table)
        return job_id

    def cleanup_recreation_backup(self, job_id: str) -> str:
        if not self.journal:
            raise RecoveryRequiredError("La limpieza requiere una bitácora persistente")
        recovery = self.journal.recreation_for_job(job_id)
        if not recovery or recovery["state"] != RecreateState.COMPLETED.value:
            raise RecoveryRequiredError("El trabajo no tiene un backup vencido y verificable")
        retained_until = recovery.get("retained_until")
        try:
            retention_end = datetime.fromisoformat(
                str(retained_until).replace("Z", "+00:00")
            )
        except (TypeError, ValueError) as error:
            raise RecoveryRequiredError(
                "El backup no tiene una fecha de retención válida"
            ) from error
        if retention_end.tzinfo is None:
            retention_end = retention_end.replace(tzinfo=timezone.utc)
        if retention_end > datetime.now(timezone.utc):
            raise RecoveryRequiredError("El backup todavía está dentro de su retención")
        assets = RecreateAssets(
            QualifiedTable.parse(recovery["original_table"]),
            QualifiedTable.parse(recovery["working_table"]),
            QualifiedTable.parse(recovery["backup_table"]),
            QualifiedTable.parse(recovery["quarantine_table"]),
        )
        self._job_timelines[job_id] = "backup_cleanup"
        with self._table_lock(assets.original):
            present = self._call_step(
                job_id,
                assets.original,
                "cleanup_check",
                "Validando que la tabla productiva esté estable",
                lambda: (
                    self._assert_no_distributed_recreation(
                        assets.original, job_id=job_id
                    ),
                    self._observe_assets(assets),
                )[1],
            )
            if "original" not in present or "working" in present:
                raise RecoveryRequiredError(
                    "No se limpia el backup porque el estado productivo no es estable"
                )
            if "backup" not in present:
                self._record_recreate_state(job_id, RecreateState.BACKUP_REMOVED)
                return job_id
            sql = f"DROP TABLE {assets.backup.sql} PURGE"
            step = "cleanup_retained_backup"
            if self.journal:
                self.journal.start_step(job_id, step, sql)
            self._emit(
                job_id,
                assets.original,
                step,
                "INFO",
                "Eliminando el backup después de cumplir su retención",
                {"sql": sql},
            )
            execution_error: Optional[Exception] = None
            try:
                self.executor.execute(sql)
            except Exception as error:
                execution_error = error
            try:
                present = self._observe_assets(assets)
                if "backup" in present:
                    if execution_error:
                        raise execution_error
                    raise RecoveryRequiredError(
                        "Impala todavía muestra el backup después de la limpieza"
                    )
            except Exception as error:
                self.journal.finish_step(job_id, step, str(error))
                self._emit(job_id, assets.original, step, "ERROR", str(error))
                raise
            self.journal.finish_step(job_id, step)
            self._record_recreate_state(job_id, RecreateState.BACKUP_REMOVED)
            self._emit(
                job_id,
                assets.original,
                "confirm_backup_cleanup",
                "SUCCESS",
                "Backup vencido eliminado; la tabla productiva permanece activa",
            )
        return job_id

    def _execute_recreation(
        self,
        job_id: str,
        request: RecreateRequest,
        assets: RecreateAssets,
    ) -> None:
        self._check_cancelled()
        present = self._observe_assets(assets)
        recovery = self.journal.recreation_for_job(job_id) if self.journal else None
        recovery_state = recovery["state"] if recovery else RecreateState.PLANNED.value
        # True only when this invocation created/reused and validated the
        # candidate. A resumed process must validate it again against backup.
        staged_verified_here = False
        source_metadata: Optional[TableMetadata] = None

        if recovery_state == RecreateState.ROLLING_BACK.value:
            self._continue_rollback(job_id, assets, present)
            raise QualityCheckError(
                "La recreación no superó calidad; Keeper restauró la tabla anterior"
            )

        if present == {"original", "backup", "working"} or (
            "quarantine" in present and "backup" in present and "working" in present
        ):
            self._manual_review(
                job_id,
                "Se observaron simultáneamente original, temporal y backup",
            )

        if "original" not in present and "backup" not in present:
            self._manual_review(
                job_id,
                "No están disponibles ni la tabla original ni su backup Keeper",
            )

        if (
            recovery_state
            in {RecreateState.VERIFIED.value, RecreateState.BACKUP_REMOVED.value}
            and present == {"original"}
        ):
            # The process may have stopped just after DROP PURGE succeeded but
            # before the journal was updated. The productive table was already
            # verified, so starting a new physical copy would be wasteful.
            self._record_recreate_state(job_id, RecreateState.BACKUP_REMOVED)
            return

        if "original" in present and "backup" not in present:
            metadata = self._call_step(
                job_id,
                request.table,
                "inspect",
                "Inspeccionando estructura, formato, propietario y particiones",
                lambda: self.metadata_reader.read(assets.original),
            )
            source_metadata = metadata
            self._call_step(
                job_id,
                request.table,
                "preflight",
                "Validando condiciones previas y permisos requeridos",
                lambda: self._validate_recreate_support(
                    metadata, request.target_file_format
                ),
            )
            self._prepare_working(job_id, request, assets, metadata, present)
            staged_verified_here = True
            present.add("working")
            self._check_cancelled()
            # Once cutover begins, Keeper must finish activation/rollback as one
            # indivisible safety phase. A late cancel is honored by the next job.
            self._critical_phase = True
            self._rename_step(
                job_id,
                request.table,
                "rename_original_to_backup",
                "Conservando la tabla anterior como backup recuperable",
                assets.original,
                assets.backup,
            )
            self._record_recreate_state(job_id, RecreateState.ORIGINAL_BACKED_UP)
            # _rename_step already confirms both names in Impala; update the
            # observed set locally instead of issuing a redundant SHOW TABLES.
            present.discard("original")
            present.add("backup")

        if "backup" in present and "original" not in present:
            self._critical_phase = True
            if "working" not in present:
                self._record_recreate_state(job_id, RecreateState.ROLLING_BACK)
                self._continue_rollback(job_id, assets, present)
                raise QualityCheckError(
                    "La temporal no estaba disponible; Keeper restauró el backup"
                )
            backup_metadata = source_metadata or self.metadata_reader.read(assets.backup)
            if not staged_verified_here:
                try:
                    staged_report = self._call_step(
                        job_id,
                        request.table,
                        "recover_validate_working",
                        "Verificando la temporal recuperada contra la tabla anterior",
                        lambda: self.quality_inspector.compare(
                            assets.backup,
                            assets.working,
                            backup_metadata,
                            request.quality_level,
                        ),
                    )
                    self._emit_quality(
                        job_id, request.table, "recover_validate_working", staged_report
                    )
                except QualityCheckError:
                    self._record_recreate_state(job_id, RecreateState.ROLLING_BACK)
                    self._continue_rollback(job_id, assets, self._observe_assets(assets))
                    raise
            self._rename_step(
                job_id,
                request.table,
                "rename_working_to_original",
                "Activando la copia validada con el nombre productivo",
                assets.working,
                assets.original,
            )
            self._record_recreate_state(job_id, RecreateState.CUTOVER)
            present.discard("working")
            present.add("original")

        if "original" not in present or "backup" not in present:
            self._manual_review(
                job_id,
                "El intercambio no terminó en el estado esperado original + backup",
            )
        if "working" in present:
            self._manual_review(
                job_id,
                "La temporal continúa visible después del intercambio",
            )

        backup_metadata = source_metadata or self.metadata_reader.read(assets.backup)
        try:
            final_report = self._call_step(
                job_id,
                request.table,
                "validate_final",
                "Confirmando estructura y cantidad después del intercambio",
                lambda: self.quality_inspector.compare(
                    assets.backup,
                    assets.original,
                    backup_metadata,
                    QualityLevel.RAPID,
                ),
            )
            self._emit_quality(job_id, request.table, "validate_final", final_report)
        except QualityCheckError:
            self._record_recreate_state(job_id, RecreateState.ROLLING_BACK)
            self._continue_rollback(job_id, assets, self._observe_assets(assets))
            raise
        self._record_recreate_state(job_id, RecreateState.VERIFIED)
        self._restore_owner_and_stats(job_id, request, backup_metadata)
        if request.backup_retention_hours == 0:
            self._remove_transient_backup(job_id, assets)

    def _remove_transient_backup(
        self,
        job_id: str,
        assets: RecreateAssets,
    ) -> None:
        """Remove the old table only after the productive candidate is verified."""
        step = "remove_transient_backup"
        sql = "DROP TABLE {} PURGE".format(assets.backup.sql)
        if self.journal:
            self.journal.start_step(job_id, step, sql)
        self._emit(
            job_id,
            assets.original,
            step,
            "INFO",
            "Eliminando la copia anterior después de validar la tabla productiva",
            {"sql": sql},
        )
        execution_error: Optional[Exception] = None
        try:
            self.executor.execute(sql)
        except Exception as error:
            execution_error = error
        try:
            present = self._observe_assets(assets)
            if "original" not in present or "working" in present:
                raise RecoveryRequiredError(
                    "No se elimina el backup porque el estado productivo no es estable"
                )
            if "backup" in present:
                if execution_error:
                    raise execution_error
                raise RecoveryRequiredError(
                    "Impala todavía muestra la copia anterior después de eliminarla"
                )
        except Exception as error:
            if self.journal:
                self.journal.finish_step(job_id, step, str(error))
            self._emit(job_id, assets.original, step, "ERROR", str(error))
            raise
        if self.journal:
            self.journal.finish_step(job_id, step)
        self._record_recreate_state(job_id, RecreateState.BACKUP_REMOVED)
        self._emit(
            job_id,
            assets.original,
            step,
            "SUCCESS" if execution_error is None else "WARNING",
            "Copia anterior eliminada; no queda un backup persistente",
        )

    def _prepare_working(
        self,
        job_id: str,
        request: RecreateRequest,
        assets: RecreateAssets,
        metadata: TableMetadata,
        present: set[str],
    ) -> None:
        partitions, copy_mode = self._copy_plan(job_id, request, metadata)
        if "working" in present and copy_mode is not RecreateMode.PARTITIONS:
            try:
                report = self.quality_inspector.compare(
                    assets.original,
                    assets.working,
                    metadata,
                    request.quality_level,
                )
                self._emit_quality(job_id, request.table, "reuse_working", report)
                self._record_recreate_state(job_id, RecreateState.STAGED)
                return
            except QualityCheckError:
                self._sql_step(
                    job_id,
                    request.table,
                    "discard_incomplete_working",
                    "Descartando únicamente la temporal incompleta",
                    f"DROP TABLE IF EXISTS {assets.working.sql} PURGE",
                )

        self._record_recreate_state(job_id, RecreateState.STAGING)
        if "working" not in present:
            self._sql_step(
                job_id,
                request.table,
                "create_working",
                "Creando tabla de trabajo aislada",
                self.create_like_sql(
                    assets.original,
                    assets.working,
                    request.target_file_format,
                ),
            )
        if copy_mode is RecreateMode.PARTITIONS:
            self._copy_partitions(
                job_id,
                request,
                assets,
                metadata,
                partitions,
            )
        else:
            self._sql_step(
                job_id,
                request.table,
                "copy_to_working",
                self._copy_step_message(metadata),
                self.insert_copy_sql(assets.original, assets.working, metadata),
            )
        try:
            report = self._call_step(
                job_id,
                request.table,
                "validate_working",
                "Validando esquema, registros y particiones de la copia",
                lambda: self.quality_inspector.compare(
                    assets.original,
                    assets.working,
                    metadata,
                    request.quality_level,
                ),
            )
        except QualityCheckError:
            if self.journal and copy_mode is RecreateMode.PARTITIONS:
                self.journal.reset_recreation_partitions(job_id)
            raise
        self._emit_quality(job_id, request.table, "validate_working", report)
        self._record_recreate_state(job_id, RecreateState.STAGED)

    def _copy_plan(
        self,
        job_id: str,
        request: RecreateRequest,
        metadata: TableMetadata,
    ) -> tuple[tuple[PartitionSpec, ...], RecreateMode]:
        requested = request.copy_mode
        if not metadata.is_partitioned:
            message = "La tabla no tiene particiones; se usará una copia completa"
            if requested is not RecreateMode.PARTITIONS:
                message = "Estrategia completa seleccionada; la tabla no tiene particiones"
            self._emit(
                job_id,
                request.table,
                "copy_plan",
                "INFO",
                message,
                {
                    "copy_mode": RecreateMode.FULL.value,
                    "requested_copy_mode": requested.value,
                    "partition_count": 0,
                    "estimated_size_gb": request.estimated_size_gb,
                },
            )
            return (), RecreateMode.FULL
        if requested is RecreateMode.FULL:
            self._emit(
                job_id,
                request.table,
                "copy_plan",
                "INFO",
                "Estrategia completa seleccionada; se usará una inserción dinámica",
                {
                    "copy_mode": RecreateMode.FULL.value,
                    "requested_copy_mode": requested.value,
                    "estimated_size_gb": request.estimated_size_gb,
                },
            )
            return (), RecreateMode.FULL

        partition_reader = getattr(self.metadata_reader, "partitions", None)
        if not callable(partition_reader):
            if requested is RecreateMode.PARTITIONS:
                raise MetadataError(
                    "El lector de metadatos no permite enumerar las particiones"
                )
            return (), RecreateMode.FULL
        try:
            partitions = tuple(partition_reader(metadata))
        except Exception as error:
            if requested is RecreateMode.PARTITIONS:
                raise
            self._emit(
                job_id,
                request.table,
                "copy_plan",
                "WARNING",
                "No fue posible enumerar particiones; la estrategia automática "
                "continuará con una copia completa",
                {
                    "copy_mode": RecreateMode.FULL.value,
                    "requested_copy_mode": requested.value,
                    "estimated_size_gb": request.estimated_size_gb,
                    "partition_error": str(error),
                },
            )
            return (), RecreateMode.FULL
        if requested is RecreateMode.PARTITIONS:
            selected = RecreateMode.PARTITIONS
        else:
            selected = (
                RecreateMode.PARTITIONS
                if request.estimated_size_gb >= self.AUTO_PARTITION_SIZE_GB
                or len(partitions) >= self.AUTO_PARTITION_COUNT
                else RecreateMode.FULL
            )
        self._emit(
            job_id,
            request.table,
            "copy_plan",
            "INFO",
            "Estrategia {} seleccionada para {:.2f} GB y {} partición(es)".format(
                "por particiones" if selected is RecreateMode.PARTITIONS else "completa",
                request.estimated_size_gb,
                len(partitions),
            ),
            {
                "copy_mode": selected.value,
                "requested_copy_mode": requested.value,
                "partition_count": len(partitions),
                "estimated_size_gb": request.estimated_size_gb,
            },
        )
        return partitions, selected

    def _copy_partitions(
        self,
        job_id: str,
        request: RecreateRequest,
        assets: RecreateAssets,
        metadata: TableMetadata,
        partitions: tuple[PartitionSpec, ...],
    ) -> None:
        manifest = [
            (self._partition_key(metadata, partition), partition.values)
            for partition in partitions
        ]
        if self.journal:
            self.journal.register_recreation_partitions(job_id, manifest)
            completed = self.journal.completed_recreation_partition_keys(job_id)
        else:
            completed = set()
        total = len(partitions)
        if total == 0:
            self._emit(
                job_id,
                request.table,
                "copy_partition_empty",
                "SUCCESS",
                "La tabla particionada está vacía; no hay datos que copiar",
                {
                    "batch_current": 0,
                    "batch_total": 0,
                    "stage_label_override": "Copia · tabla vacía",
                },
            )
            return

        validator = getattr(self.quality_inspector, "compare_partition", None)
        batch_validator = getattr(self.quality_inspector, "compare_partitions", None)
        if not callable(validator) and not callable(batch_validator):
            raise QualityCheckError(
                "El control de calidad no permite validar copias por partición"
            )
        batch_size = self._adaptive_partition_batch_size(
            request.estimated_size_gb,
            total,
        )
        batches = [
            partitions[index : index + batch_size]
            for index in range(0, total, batch_size)
        ]
        self._emit(
            job_id,
            request.table,
            "copy_partition_batch_plan",
            "INFO",
            "{} partición(es) organizadas en {} lote(s) adaptativos de hasta {}".format(
                total, len(batches), batch_size
            ),
            {
                "partition_count": total,
                "partition_batch_size": batch_size,
                "partition_batch_count": len(batches),
            },
        )
        copied_before = 0
        for batch_index, batch in enumerate(batches, start=1):
            self._check_cancelled()
            pending = tuple(
                partition
                for partition in batch
                if self._partition_key(metadata, partition) not in completed
            )
            details = {
                "batch_current": batch_index,
                "batch_total": len(batches),
                "partition_batch_size": len(pending),
                "stage_label_override": "Copia · lote {}/{}".format(
                    batch_index, len(batches)
                ),
            }
            if not pending:
                self._emit(
                    job_id,
                    request.table,
                    "copy_partition_batch_skip_{}".format(batch_index),
                    "SUCCESS",
                    "Lote {}/{} ya validado; se conservan sus checkpoints".format(
                        batch_index, len(batches)
                    ),
                    details,
                )
                copied_before += len(batch)
                continue
            pending_keys = [
                self._partition_key(metadata, partition) for partition in pending
            ]
            if self.journal:
                for partition_key in pending_keys:
                    self.journal.start_recreation_partition(job_id, partition_key)
            try:
                for offset, partition in enumerate(pending, start=1):
                    self._check_cancelled()
                    absolute = copied_before + offset
                    partition_key = self._partition_key(metadata, partition)
                    label = self._partition_label(metadata, partition)
                    self._sql_step(
                        job_id,
                        request.table,
                        "copy_partition_{}".format(partition_key),
                        "Copiando partición {}/{} ({})".format(
                            absolute, total, label
                        ),
                        self.partition_copy_sql(
                            assets.original,
                            assets.working,
                            metadata,
                            partition,
                        ),
                    )
                validation_step = "validate_partition_batch_{}".format(batch_index)
                if callable(batch_validator):
                    report = batch_validator(
                        assets.original,
                        assets.working,
                        metadata,
                        pending,
                        QualityLevel.RAPID,
                    )
                    self._emit_quality(
                        job_id, request.table, validation_step, report
                    )
                else:
                    for partition in pending:
                        report = validator(
                            assets.original,
                            assets.working,
                            metadata,
                            partition,
                            QualityLevel.RAPID,
                        )
                        self._emit_quality(
                            job_id, request.table, validation_step, report
                        )
            except Exception as error:
                if self.journal:
                    for partition_key in pending_keys:
                        self.journal.finish_recreation_partition(
                            job_id, partition_key, str(error)
                        )
                raise
            if self.journal:
                for partition_key in pending_keys:
                    self.journal.finish_recreation_partition(job_id, partition_key)
            self._emit(
                job_id,
                request.table,
                "copy_partition_batch_{}".format(batch_index),
                "SUCCESS",
                "Lote {}/{} validado: {} partición(es) listas".format(
                    batch_index, len(batches), len(pending)
                ),
                details,
            )
            copied_before += len(batch)

    @classmethod
    def _adaptive_partition_batch_size(
        cls,
        estimated_size_gb: float,
        partition_count: int,
    ) -> int:
        if partition_count <= 1:
            return 1
        average_size = max(float(estimated_size_gb), 0.0) / partition_count
        if average_size <= 0:
            return min(cls.PARTITION_BATCH_MAX_ITEMS, partition_count)
        estimated_items = int(cls.PARTITION_BATCH_TARGET_GB / average_size)
        return max(
            1,
            min(cls.PARTITION_BATCH_MAX_ITEMS, partition_count, estimated_items),
        )

    def _restore_owner_and_stats(
        self,
        job_id: str,
        request: RecreateRequest,
        metadata: TableMetadata,
    ) -> None:
        owner = request.desired_owner or metadata.owner
        owner_kind = (
            request.desired_owner_kind
            if request.desired_owner
            else metadata.owner_kind
        )
        if owner:
            owner_reader = getattr(self.metadata_reader, "owner", None)
            if callable(owner_reader):
                current_owner, current_kind = owner_reader(request.table)
            else:
                current_metadata = self.metadata_reader.read(request.table)
                current_owner = current_metadata.owner
                current_kind = current_metadata.owner_kind
            if (
                current_owner
                and current_owner.casefold() == owner.casefold()
                and current_kind == owner_kind
            ):
                self._emit(
                    job_id,
                    request.table,
                    "restore_owner",
                    "SUCCESS",
                    "El propietario ya es {}; no se requiere ALTER OWNER".format(owner),
                    {"owner": owner, "changed": False},
                )
            else:
                self._sql_step(
                    job_id,
                    request.table,
                    "restore_owner",
                    f"Asignando propietario {owner}",
                    self.change_owner_sql(request.table, owner, owner_kind),
                )
        if request.compute_stats_after:
            mode = StatsMode.INCREMENTAL_MISSING if metadata.is_partitioned else StatsMode.FULL
            for index, sql in enumerate(
                self.compute_stats_sql(StatsRequest(request.table, mode), metadata),
                start=1,
            ):
                self._sql_step(
                    job_id,
                    request.table,
                    f"compute_stats_{index}",
                    "Calculando estadísticas de la tabla productiva",
                    sql,
                )

    def _continue_rollback(
        self,
        job_id: str,
        assets: RecreateAssets,
        present: set[str],
    ) -> None:
        if "backup" not in present:
            if "original" in present:
                self._record_recreate_state(job_id, RecreateState.ROLLED_BACK)
                return
            self._manual_review(job_id, "No existe el backup necesario para rollback")
        candidate = None
        if "original" in present:
            candidate = assets.original
        elif "working" in present:
            candidate = assets.working
        if candidate:
            if "quarantine" in present:
                self._manual_review(
                    job_id,
                    "Ya existe una tabla en cuarentena; no se sobrescribirá",
                )
            self._rename_step(
                job_id,
                assets.original,
                "quarantine_failed_candidate",
                "Aislando la copia que no superó calidad",
                candidate,
                assets.quarantine,
            )
        self._rename_step(
            job_id,
            assets.original,
            "restore_backup",
            "Restaurando el backup con el nombre productivo",
            assets.backup,
            assets.original,
        )
        present = self._observe_assets(assets)
        if "original" not in present or "backup" in present:
            self._manual_review(job_id, "No se pudo confirmar la restauración del backup")
        self._record_recreate_state(job_id, RecreateState.ROLLED_BACK)

    def _rename_step(
        self,
        job_id: str,
        table: QualifiedTable,
        step: str,
        message: str,
        source: QualifiedTable,
        target: QualifiedTable,
    ) -> None:
        sql = f"ALTER TABLE {source.sql} RENAME TO {target.sql}"
        if self.journal:
            self.journal.start_step(job_id, step, sql)
        self._emit(job_id, table, step, "INFO", message, {"sql": sql})
        try:
            source_exists = self._table_exists(source)
            target_exists = self._table_exists(target)
            if not source_exists and target_exists:
                if self.journal:
                    self.journal.finish_step(job_id, step)
                self._emit(
                    job_id,
                    table,
                    step,
                    "WARNING",
                    "Impala ya refleja el resultado esperado; no se repite la sentencia",
                )
                return
            if source_exists == target_exists:
                raise ManualRecoveryError(
                    "El renombre exige origen existente y destino ausente; "
                    f"origen={source_exists}, destino={target_exists}"
                )
            execution_error: Optional[Exception] = None
            try:
                self.executor.execute(sql)
            except Exception as error:
                execution_error = error
            source_exists = self._table_exists(source)
            target_exists = self._table_exists(target)
            if source_exists or not target_exists:
                if execution_error:
                    raise execution_error
                raise RecoveryRequiredError(
                    "Impala no confirmó el estado esperado después del renombre"
                )
        except Exception as error:
            if self.journal:
                self.journal.finish_step(job_id, step, str(error))
            self._emit(job_id, table, step, "ERROR", str(error))
            raise
        if self.journal:
            self.journal.finish_step(job_id, step)
        level = "WARNING" if execution_error else "SUCCESS"
        suffix = " (confirmado tras una respuesta ambigua)" if execution_error else ""
        self._emit(job_id, table, step, level, f"{message}: completado{suffix}")

    def _observe_assets(
        self,
        assets: RecreateAssets,
        *,
        fresh: bool = False,
    ) -> set[str]:
        mapping = {
            "original": assets.original,
            "working": assets.working,
            "backup": assets.backup,
            "quarantine": assets.quarantine,
        }
        databases = {
            table.database
            for table in mapping.values()
        }
        names_by_database = {
            database.casefold(): self._table_names(
                database,
                fresh=fresh,
            )
            for database in databases
        }
        return {
            label
            for label, table in mapping.items()
            if table.table.casefold() in names_by_database[table.database.casefold()]
        }

    def _table_exists(self, table: QualifiedTable, *, fresh: bool = False) -> bool:
        return table.table.casefold() in self._table_names(
            table.database,
            fresh=fresh,
        )

    def _table_names(self, database: str, *, fresh: bool = False) -> set[str]:
        query = (
            getattr(self.executor, "query_fresh", None)
            if fresh
            else self.executor.query
        )
        if not callable(query):
            query = self.executor.query
        result = query(f"SHOW TABLES IN {quote_identifier(database)}")
        return {
            str(row[0]).strip().casefold()
            for row in result.rows
            if row and row[0] is not None
        }

    def _assert_table_absent(self, table: QualifiedTable) -> None:
        if table.table.casefold() in self._table_names(table.database):
            raise RecoveryRequiredError(
                "Impala todavía publica la tabla después de DROP TABLE PURGE"
            )

    def _manual_review(self, job_id: str, message: str) -> None:
        self._record_recreate_state(
            job_id,
            RecreateState.MANUAL_REVIEW,
            error=message,
        )
        raise ManualRecoveryError(message)

    def _record_recreate_state(
        self,
        job_id: str,
        state: RecreateState,
        *,
        retained_until: Optional[str] = None,
        error: Optional[str] = None,
    ) -> None:
        if self.journal:
            self.journal.update_recreation(
                job_id,
                state.value,
                retained_until=retained_until,
                error=error,
            )

    def _record_recreate_failure(
        self,
        job_id: str,
        table: QualifiedTable,
        error: Exception,
    ) -> None:
        recovery = self.journal.recreation_for_job(job_id) if self.journal else None
        rolled_back = bool(
            recovery and recovery["state"] == RecreateState.ROLLED_BACK.value
        )
        canceled = isinstance(error, OperationCancelledError)
        aborted = isinstance(error, (UnsupportedTableError, TableLockedError))
        if self.journal:
            if canceled:
                self.journal.update_recreation(
                    job_id,
                    RecreateState.MANUAL_REVIEW.value,
                    error=str(error),
                )
            elif aborted:
                self.journal.update_recreation(
                    job_id,
                    RecreateState.ABORTED.value,
                    error=str(error),
                )
            elif not rolled_back and recovery:
                self.journal.update_recreation(
                    job_id,
                    recovery["state"],
                    error=str(error),
                )
            self.journal.finish_job(
                job_id,
                str(error),
                status=(
                    JobStatus.ROLLED_BACK
                    if rolled_back
                    else JobStatus.FAILED
                    if aborted
                    else JobStatus.RECOVERY_REQUIRED
                ),
            )
        message = (
            "Recreación revertida: la tabla anterior vuelve a estar activa"
            if rolled_back
            else "Recreación cancelada: no se reanudará automáticamente"
            if canceled
            else "Recreación rechazada antes del corte; la original permanece intacta"
            if aborted
            else "Recreación pausada: los activos se conservaron y Keeper podrá reanudarla"
        )
        self._emit(job_id, table, "error", "FAILED", f"{message}: {error}")

    def _complete_recreation(
        self,
        job_id: str,
        request: RecreateRequest,
        assets: RecreateAssets,
    ) -> None:
        if request.backup_retention_hours == 0:
            self._finish_job(job_id)
            if self.catalog:
                self.catalog.record_local_change(
                    request.table.display,
                    Operation.RECREATE.value,
                    {
                        "age_days": 0,
                        "stats_state": (
                            "current" if request.compute_stats_after else "missing"
                        ),
                    },
                    source_dsn=request.source_dsn or self.source_dsn,
                )
            self._emit(
                job_id,
                request.table,
                "complete",
                "SUCCESS",
                "Recreación validada y finalizada sin backup persistente",
            )
            return
        retained_until = (
            datetime.now(timezone.utc) + timedelta(hours=request.backup_retention_hours)
        ).isoformat()
        self._record_recreate_state(
            job_id,
            RecreateState.COMPLETED,
            retained_until=retained_until,
        )
        self._finish_job(job_id)
        if self.catalog:
            self.catalog.record_local_change(
                request.table.display,
                Operation.RECREATE.value,
                {
                    "age_days": 0,
                    "stats_state": "current" if request.compute_stats_after else "missing",
                },
                source_dsn=request.source_dsn or self.source_dsn,
            )
        self._emit(
            job_id,
            request.table,
            "complete",
            "SUCCESS",
            "Recreación validada; backup {} retenido hasta {}".format(
                assets.backup.display,
                retained_until.replace("T", " ")[:19],
            ),
        )

    @staticmethod
    def _request_from_mapping(value: dict) -> RecreateRequest:
        table_value = value.get("table")
        if isinstance(table_value, dict):
            table = QualifiedTable(str(table_value["database"]), str(table_value["table"]))
        else:
            table = QualifiedTable.parse(str(table_value))
        return RecreateRequest(
            table=table,
            temporary_database=value.get("temporary_database"),
            target_file_format=value.get("target_file_format"),
            desired_owner=value.get("desired_owner"),
            desired_owner_kind=OwnerKind(value.get("desired_owner_kind", OwnerKind.USER.value)),
            quality_level=QualityLevel(value.get("quality_level", QualityLevel.STRICT.value)),
            compute_stats_after=bool(value.get("compute_stats_after", True)),
            backup_retention_hours=int(value.get("backup_retention_hours", 0)),
            copy_mode=RecreateMode(
                value.get("copy_mode", RecreateMode.AUTO.value)
            ),
            estimated_size_gb=float(value.get("estimated_size_gb", 0.0)),
            request_source=str(value.get("request_source", "manual")),
            schedule_slot=str(value.get("schedule_slot", "")),
            source_dsn=str(value.get("source_dsn", "")),
        )

    def purge(self, request: PurgeRequest) -> str:
        if request.confirmation != request.table.display:
            raise ConfirmationError(
                "DROP TABLE PURGE requires the exact fully qualified table name"
            )
        job_id = str(uuid.uuid4())
        self._start_job(
            job_id,
            Operation.PURGE,
            request.table,
            asdict(request),
            timeline_key="purge",
        )
        try:
            self._call_step(
                job_id,
                request.table,
                "validate_purge",
                "Validando nombre completo y confirmación de depuración",
                lambda: self._assert_no_distributed_recreation(
                    request.table, job_id=job_id
                ),
            )
            self._sql_step(
                job_id,
                request.table,
                "drop_purge",
                "Eliminando tabla y archivos sin pasar por la papelera de HDFS",
                f"DROP TABLE {request.table.sql} PURGE",
            )
            self._call_step(
                job_id,
                request.table,
                "confirm_purge",
                "Confirmando que la tabla ya no está publicada en Impala",
                lambda: self._assert_table_absent(request.table),
            )
        except Exception as error:
            self._finish_job(job_id, error=str(error))
            raise
        self._finish_job(job_id)
        if self.catalog:
            self.catalog.record_local_change(
                request.table.display,
                Operation.PURGE.value,
                {},
                source_dsn=request.source_dsn or self.source_dsn,
            )
        return job_id

    def compute_stats(self, request: StatsRequest) -> str:
        job_id = str(uuid.uuid4())
        timeline_key = (
            "stats_full"
            if request.mode is StatsMode.FULL
            else "stats_incremental"
        )
        self._start_job(
            job_id,
            Operation.COMPUTE_STATS,
            request.table,
            asdict(request),
            timeline_key=timeline_key,
        )
        try:
            metadata = self._call_step(
                job_id,
                request.table,
                "inspect",
                "Inspeccionando particiones y estadísticas",
                lambda: self._read_metadata_if_unlocked(
                    request.table, job_id=job_id
                ),
            )
            if timeline_key == "stats_incremental" and not metadata.is_partitioned:
                timeline_key = "stats_full"
                self._job_timelines[job_id] = timeline_key
                self._emit(
                    job_id,
                    request.table,
                    "inspect",
                    "INFO",
                    "La tabla no está particionada; se aplicará compute stats completo",
                )
            if timeline_key == "stats_incremental":
                statements = self._call_step(
                    job_id,
                    request.table,
                    "resolve_stats_scope",
                    "Determinando el alcance incremental sobre las particiones",
                    lambda: self.compute_stats_sql(request, metadata),
                )
            else:
                statements = self.compute_stats_sql(request, metadata)
            for index, sql in enumerate(statements, start=1):
                self._sql_step(
                    job_id,
                    request.table,
                    f"compute_stats_{index}",
                    "Ejecutando cálculo de estadísticas",
                    sql,
                )
            self._emit(
                job_id,
                request.table,
                "complete_stats",
                "SUCCESS",
                "Impala confirmó la actualización de estadísticas",
            )
        except Exception as error:
            self._finish_job(job_id, error=str(error))
            raise
        self._finish_job(job_id)
        if self.catalog:
            self.catalog.record_local_change(
                request.table.display,
                Operation.COMPUTE_STATS.value,
                {"stats_state": "current"},
                source_dsn=request.source_dsn or self.source_dsn,
            )
        return job_id

    def change_owner(self, request: OwnerChangeRequest) -> str:
        job_id = str(uuid.uuid4())
        owner_sql = self.change_owner_sql(
            request.table,
            request.new_owner,
            request.owner_kind,
        )
        self._start_job(
            job_id,
            Operation.CHANGE_OWNER,
            request.table,
            asdict(request),
            timeline_key="change_owner",
        )
        try:
            self._call_step(
                job_id,
                request.table,
                "validate_owner",
                "Validando tabla, propietario y política de ownership",
                lambda: self._assert_no_distributed_recreation(
                    request.table, job_id=job_id
                ),
            )
            self._sql_step(
                job_id,
                request.table,
                "change_owner",
                f"Cambiando propietario a {request.new_owner}",
                owner_sql,
            )
            self._call_step(
                job_id,
                request.table,
                "confirm_owner",
                "Confirmando la aplicación sincronizada del nuevo propietario",
                lambda: None,
            )
        except Exception as error:
            self._finish_job(job_id, error=str(error))
            raise
        self._finish_job(job_id)
        if self.catalog:
            self.catalog.record_local_change(
                request.table.display,
                Operation.CHANGE_OWNER.value,
                {"owner": request.new_owner},
                source_dsn=request.source_dsn or self.source_dsn,
            )
        return job_id

    @staticmethod
    def create_like_sql(
        source: QualifiedTable,
        target: QualifiedTable,
        target_file_format: Optional[str] = None,
    ) -> str:
        sql = f"CREATE TABLE {target.sql} LIKE {source.sql}"
        if target_file_format:
            file_format = validate_identifier(
                target_file_format.upper(), label="file format"
            )
            sql += f" STORED AS {file_format}"
        return sql

    @staticmethod
    def insert_copy_sql(
        source: QualifiedTable,
        target: QualifiedTable,
        metadata: TableMetadata,
    ) -> str:
        # Impala resolves dynamic partition values from the final SELECT columns.
        # Build both groups independently so even unusual DESCRIBE ordering cannot
        # move a partition key into the data-column section.
        data_columns = ", ".join(column.sql for column in metadata.data_columns)
        partition_columns = ", ".join(
            column.sql for column in metadata.partition_columns
        )
        if metadata.is_partitioned:
            select_columns = ", ".join(
                column.sql
                for column in metadata.data_columns + metadata.partition_columns
            )
            return (
                f"INSERT INTO TABLE {target.sql} PARTITION ({partition_columns}) "
                f"SELECT {select_columns} FROM {source.sql}"
            )
        return f"INSERT INTO TABLE {target.sql} SELECT {data_columns} FROM {source.sql}"

    @staticmethod
    def partition_copy_sql(
        source: QualifiedTable,
        target: QualifiedTable,
        metadata: TableMetadata,
        partition: PartitionSpec,
    ) -> str:
        supplied = {
            str(name).casefold(): value for name, value in partition.values.items()
        }
        expected = {column.name.casefold() for column in metadata.partition_columns}
        if not metadata.is_partitioned or set(supplied) != expected:
            raise MetadataError(
                "La partición no coincide con las columnas de la tabla"
            )
        partition_values = []
        predicates = []
        for column in metadata.partition_columns:
            value = supplied[column.name.casefold()]
            literal = sql_typed_literal(value, column.data_type)
            partition_values.append("{}={}".format(column.sql, literal))
            predicates.append(
                "{} IS NULL".format(column.sql)
                if value is None
                else "{}={}".format(column.sql, literal)
            )
        data_columns = ", ".join(column.sql for column in metadata.data_columns)
        return (
            "INSERT OVERWRITE TABLE {} PARTITION ({}) SELECT {} FROM {} WHERE {}".format(
                target.sql,
                ", ".join(partition_values),
                data_columns,
                source.sql,
                " AND ".join(predicates),
            )
        )

    @staticmethod
    def _partition_key(metadata: TableMetadata, partition: PartitionSpec) -> str:
        supplied = {
            str(name).casefold(): value for name, value in partition.values.items()
        }
        values = {
            column.name: supplied[column.name.casefold()]
            for column in metadata.partition_columns
        }
        payload = json.dumps(values, sort_keys=True, default=str, separators=(",", ":"))
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]

    @staticmethod
    def _partition_label(metadata: TableMetadata, partition: PartitionSpec) -> str:
        supplied = {
            str(name).casefold(): value for name, value in partition.values.items()
        }
        return ", ".join(
            "{}={}".format(column.name, supplied[column.name.casefold()])
            for column in metadata.partition_columns
        )

    @staticmethod
    def _copy_step_message(metadata: TableMetadata) -> str:
        if not metadata.is_partitioned:
            return "Copiando datos a la tabla candidata"
        keys = ", ".join(column.name for column in metadata.partition_columns)
        return "Copiando datos con particionado dinámico ({})".format(keys)

    @staticmethod
    def change_owner_sql(
        table: QualifiedTable,
        owner: str,
        owner_kind: OwnerKind,
    ) -> str:
        return f"ALTER TABLE {table.sql} SET OWNER {owner_kind.value} {quote_principal(owner)}"

    @staticmethod
    def compute_stats_sql(
        request: StatsRequest,
        metadata: TableMetadata,
    ) -> tuple[str, ...]:
        if request.mode is StatsMode.FULL or not metadata.is_partitioned:
            return (f"COMPUTE STATS {request.table.sql}",)
        if request.mode is StatsMode.INCREMENTAL_MISSING:
            return (f"COMPUTE INCREMENTAL STATS {request.table.sql}",)
        if not request.partitions:
            raise MetadataError("Selected incremental stats requires at least one partition")

        expected = {column.name.casefold() for column in metadata.partition_columns}
        statements: list[str] = []
        for partition in request.partitions:
            supplied = {
                str(name).casefold(): value
                for name, value in partition.values.items()
            }
            actual = set(supplied)
            if actual != expected:
                raise MetadataError(
                    "Every selected partition must contain all partition keys; "
                    f"expected={sorted(expected)!r}, actual={sorted(actual)!r}"
                )
            spec = ", ".join(
                "{}={}".format(
                    column.sql,
                    sql_typed_literal(
                        supplied[column.name.casefold()],
                        column.data_type,
                    ),
                )
                for column in metadata.partition_columns
            )
            statements.append(
                f"COMPUTE INCREMENTAL STATS {request.table.sql} PARTITION ({spec})"
            )
        return tuple(statements)

    def _validate_recreate_support(
        self,
        metadata: TableMetadata,
        target_file_format: Optional[str],
    ) -> None:
        if metadata.is_view:
            raise UnsupportedTableError("Views cannot be recreated as tables")
        if metadata.is_kudu:
            raise UnsupportedTableError("Kudu tables need a Kudu-specific recreation plan")
        file_format = (target_file_format or metadata.file_format).upper()
        if file_format and file_format not in self.WRITABLE_FILE_FORMATS:
            raise UnsupportedTableError(
                f"Keeper no puede copiar datos al formato de Impala {file_format}"
            )

    @staticmethod
    def _recreate_assets(
        table: QualifiedTable,
        job_id: str,
        *,
        temporary_database: Optional[str] = None,
    ) -> RecreateAssets:
        token = job_id.replace("-", "")[:10].lower()
        base = table.table[:40]
        work_database = validate_identifier(
            (temporary_database or "proceso").strip() or "proceso",
            label="temporary database",
        )
        return RecreateAssets(
            original=table,
            working=QualifiedTable(work_database, f"__keeper_new_{base}_{token}"),
            backup=QualifiedTable(work_database, f"__keeper_bak_{base}_{token}"),
            quarantine=QualifiedTable(work_database, f"__keeper_bad_{base}_{token}"),
        )

    def _validate_temporary_database(
        self,
        job_id: str,
        table: QualifiedTable,
        assets: RecreateAssets,
    ) -> None:
        temporary_database = assets.working.database
        if temporary_database.casefold() == table.database.casefold():
            message = (
                "La zona temporal debe ser diferente de la zona productiva {}"
                .format(table.database)
            )
            self._emit(
                job_id,
                table,
                "validate_workspace",
                "ERROR",
                message,
                {"temporary_database": temporary_database},
            )
            raise UnsupportedTableError(message)
        try:
            self._table_names(temporary_database, fresh=True)
        except Exception as error:
            message = (
                "Keeper no puede usar la zona temporal {}. Verifique que exista y "
                "que el usuario del DSN tenga permisos para consultar y crear tablas allí."
                .format(temporary_database)
            )
            self._emit(
                job_id,
                table,
                "validate_workspace",
                "ERROR",
                message,
                {
                    "temporary_database": temporary_database,
                    "technical_error": str(error),
                },
            )
            raise UnsupportedTableError(message) from error
        self._emit(
            job_id,
            table,
            "validate_workspace",
            "SUCCESS",
            "Zona temporal disponible: {}".format(temporary_database),
            {"temporary_database": temporary_database},
        )

    def _table_lock(self, table: QualifiedTable) -> threading.Lock:
        key = "{}\0{}".format(
            self.source_dsn.casefold(), table.display.casefold()
        )
        with _TABLE_LOCKS_GUARD:
            lock = _TABLE_LOCKS.get(key)
            if lock is None:
                lock = threading.Lock()
                _TABLE_LOCKS[key] = lock
            return lock

    @staticmethod
    def _distributed_lock_table(table: QualifiedTable) -> QualifiedTable:
        digest = hashlib.sha256(table.display.casefold().encode("utf-8")).hexdigest()[:20]
        return QualifiedTable(table.database, "__keeper_lock_{}".format(digest))

    def _acquire_distributed_lock(
        self,
        job_id: str,
        table: QualifiedTable,
    ) -> None:
        """Acquire an Impala-visible mutex before a recreation mutates names."""

        if not bool(getattr(self.executor, "supports_distributed_lock", False)):
            return
        self._check_cancelled()
        lock_table = self._distributed_lock_table(table)
        for attempt in range(2):
            execution_error: Optional[Exception] = None
            reused = False
            created = False
            if self._distributed_lock_exists(lock_table, fresh=True):
                observed = self._read_distributed_lock(lock_table, fresh=True)
                reused = observed.get("keeper.job_id") == job_id
            else:
                now = datetime.now(timezone.utc)
                properties = {
                    "keeper.job_id": job_id,
                    "keeper.table": table.display,
                    "keeper.actor": self.actor_user or "desconocido",
                    "keeper.computer": self.computer_name or "desconocido",
                    "keeper.created_at": now.isoformat(),
                    "keeper.heartbeat_at": now.isoformat(),
                    "keeper.lease_until": (
                        now + timedelta(seconds=self.LOCK_STALE_AFTER_SECONDS)
                    ).isoformat(),
                }
                property_sql = ", ".join(
                    "{}={}".format(sql_literal(key), sql_literal(value))
                    for key, value in properties.items()
                )
                sql = (
                    "CREATE TABLE {} (keeper_token STRING) STORED AS PARQUET "
                    "TBLPROPERTIES ({})"
                ).format(lock_table.sql, property_sql)
                try:
                    self.executor.execute(sql)
                except Exception as error:
                    execution_error = error
                    # Another workstation can win between SHOW TABLES and
                    # CREATE TABLE. Read the winner before deciding whether
                    # this is a conflict or a transient execution error.
                    if not self._distributed_lock_exists(lock_table, fresh=True):
                        raise
                    observed = self._read_distributed_lock(lock_table, fresh=True)
                else:
                    # CREATE TABLE on the deterministic name is the atomic
                    # lock acquisition. Trust that success instead of making
                    # ownership depend on an ODBC-specific result layout.
                    if not self._distributed_lock_exists(lock_table, fresh=True):
                        raise TableLockedError(
                            "Impala aceptó el candado, pero no confirmó su publicación"
                        )
                    observed = properties
                    created = True

            if observed.get("keeper.job_id") == job_id:
                self._owned_distributed_locks[lock_table.display] = job_id
                self._start_distributed_lock_heartbeat(job_id, table, lock_table)
                self._emit(
                    job_id,
                    table,
                    "distributed_lock",
                    "WARNING" if reused or execution_error is not None else "SUCCESS",
                    (
                        "Bloqueo distribuido recuperado por el mismo trabajo"
                        if reused or execution_error is not None
                        else "Bloqueo distribuido adquirido; ningún otro Keeper "
                        "recreará esta tabla"
                    ),
                    {
                        "lock_table": lock_table.display,
                        "lease_minutes": self.LOCK_STALE_AFTER_SECONDS // 60,
                        "atomic_create": created,
                    },
                )
                return

            if attempt == 0 and self._reclaim_stale_distributed_lock(
                job_id,
                table,
                lock_table,
                observed,
            ):
                continue
            raise self._distributed_lock_conflict(table, observed) from execution_error

        raise TableLockedError(
            "No fue posible adquirir el candado distribuido después de recuperar el huérfano"
        )

    def _reclaim_stale_distributed_lock(
        self,
        requesting_job_id: str,
        table: QualifiedTable,
        lock_table: QualifiedTable,
        observed: dict[str, str],
    ) -> bool:
        """Remove an expired lock only when no recreation assets ever appeared."""

        stale = self._distributed_lock_is_stale(observed)
        locally_finished = self._distributed_lock_job_finished_locally(observed)
        if not stale and not locally_finished:
            return False
        holder_job_id = observed.get("keeper.job_id", "").strip()
        if not holder_job_id:
            raise TableLockedError(
                "Se encontró un candado vencido sin identidad; Keeper no lo eliminará "
                "automáticamente"
            )
        if observed.get("keeper.table", table.display).casefold() != table.display.casefold():
            raise TableLockedError(
                "El candado vencido no coincide con la tabla solicitada; requiere revisión"
            )

        recovery = (
            self.journal.recreation_for_job(holder_job_id)
            if self.journal
            else None
        )
        if recovery:
            abandoned_assets = RecreateAssets(
                QualifiedTable.parse(recovery["original_table"]),
                QualifiedTable.parse(recovery["working_table"]),
                QualifiedTable.parse(recovery["backup_table"]),
                QualifiedTable.parse(recovery["quarantine_table"]),
            )
        else:
            abandoned_assets = self._recreate_assets(table, holder_job_id)
        present = self._observe_assets(abandoned_assets, fresh=True)
        if present != {"original"}:
            age = self._distributed_lock_age_minutes(observed)
            raise TableLockedError(
                "{} tiene un candado vencido de {} en {} ({} min), pero existen "
                "activos de una recreación inconclusa: {}. Keeper no los eliminará; "
                "si el trabajo aparece en Historial use Recuperar ahora; de lo "
                "contrario solicite revisión del administrador de Impala."
                .format(
                    table.display,
                    observed.get("keeper.actor", "otro usuario"),
                    observed.get("keeper.computer", "otro equipo"),
                    age,
                    ", ".join(sorted(present)) or "tabla original ausente",
                )
            )

        # Re-read immediately before DROP. This closes the race where the owner
        # renews the lease while another workstation is inspecting the assets.
        latest = self._read_distributed_lock(lock_table, fresh=True)
        if latest.get("keeper.job_id") != holder_job_id:
            return False
        if not (
            self._distributed_lock_is_stale(latest)
            or self._distributed_lock_job_finished_locally(latest)
        ):
            return False
        execute = getattr(self.executor, "execute_fresh", None)
        if not callable(execute):
            execute = self.executor.execute
        execute("DROP TABLE {} PURGE".format(lock_table.sql))
        if self._distributed_lock_exists(lock_table, fresh=True):
            raise TableLockedError(
                "Impala no confirmó la eliminación del candado huérfano"
            )
        self._emit(
            requesting_job_id,
            table,
            "orphan_lock_reclaimed",
            "WARNING",
            (
                "Candado de un trabajo local finalizado y sin activos parciales: "
                "liberado de forma segura"
                if locally_finished and not stale
                else "Candado huérfano vencido y sin activos parciales: "
                "liberado de forma segura"
            ),
            {
                "previous_job_id": holder_job_id,
                "previous_actor": observed.get("keeper.actor", ""),
                "previous_computer": observed.get("keeper.computer", ""),
                "age_minutes": self._distributed_lock_age_minutes(observed),
            },
        )
        return True

    def _distributed_lock_job_finished_locally(
        self,
        observed: dict[str, str],
    ) -> bool:
        """Recognize this PC's inactive job without shortening live leases.

        A failed or interrupted job can stop before it creates any recreation
        asset.  The caller still verifies that only the original table exists
        before reclaiming its lock, so recovery-required work with partial
        assets remains protected.
        """

        if not self.journal:
            return False
        holder_job_id = observed.get("keeper.job_id", "").strip()
        holder_computer = observed.get("keeper.computer", "").strip().casefold()
        current_computer = (self.computer_name or "").strip().casefold()
        if not holder_job_id or not current_computer or holder_computer != current_computer:
            return False
        job = self.journal.get_job(holder_job_id)
        if not job:
            return False
        return str(job.get("status", "")) in {
            JobStatus.SUCCEEDED.value,
            JobStatus.FAILED.value,
            JobStatus.INTERRUPTED.value,
            JobStatus.RECOVERY_REQUIRED.value,
            JobStatus.ROLLED_BACK.value,
            JobStatus.CANCELED.value,
        }

    @classmethod
    def _distributed_lock_is_stale(
        cls,
        observed: dict[str, str],
        *,
        now: Optional[datetime] = None,
    ) -> bool:
        current = now or datetime.now(timezone.utc)
        lease_until = cls._parse_lock_timestamp(observed.get("keeper.lease_until", ""))
        if lease_until is not None:
            return current >= lease_until
        heartbeat = cls._parse_lock_timestamp(
            observed.get("keeper.heartbeat_at", "")
            or observed.get("keeper.created_at", "")
        )
        return bool(
            heartbeat is not None
            and (current - heartbeat).total_seconds() >= cls.LOCK_STALE_AFTER_SECONDS
        )

    @classmethod
    def _distributed_lock_age_minutes(cls, observed: dict[str, str]) -> int:
        heartbeat = cls._parse_lock_timestamp(
            observed.get("keeper.heartbeat_at", "")
            or observed.get("keeper.created_at", "")
        )
        if heartbeat is None:
            return 0
        return max(
            0,
            int((datetime.now(timezone.utc) - heartbeat).total_seconds() // 60),
        )

    @staticmethod
    def _parse_lock_timestamp(value: str) -> Optional[datetime]:
        if not value:
            return None
        try:
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError:
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)

    @staticmethod
    def _distributed_lock_conflict(
        table: QualifiedTable,
        observed: dict[str, str],
    ) -> TableLockedError:
        if not observed.get("keeper.job_id"):
            return TableLockedError(
                "{} tiene un candado de Keeper cuya identidad no pudo leerse. "
                "Keeper no lo elimina a ciegas; revise el detalle técnico o espere "
                "la recuperación automática.".format(table.display)
            )
        owner = observed.get("keeper.actor", "otro usuario")
        computer = observed.get("keeper.computer", "otro equipo")
        holder = observed.get("keeper.job_id", "desconocido")[:8]
        return TableLockedError(
            "{} ya está bloqueada por {} en {} (trabajo {})".format(
                table.display, owner, computer, holder
            )
        )

    def _read_distributed_lock(
        self,
        lock_table: QualifiedTable,
        *,
        fresh: bool = False,
    ) -> dict[str, str]:
        properties: dict[str, str] = {}
        query = (
            getattr(self.executor, "query_fresh", None)
            if fresh
            else self.executor.query
        )
        if not callable(query):
            query = self.executor.query
        # Different Cloudera/Impala ODBC versions expose table properties as
        # key/value rows, DESCRIBE parameters, or only inside SHOW CREATE.
        # Read all supported representations and merge the Keeper keys.
        for sql in (
            "SHOW TBLPROPERTIES {}".format(lock_table.sql),
            "DESCRIBE FORMATTED {}".format(lock_table.sql),
            "SHOW CREATE TABLE {}".format(lock_table.sql),
        ):
            try:
                result = query(sql)
            except Exception:
                continue
            properties.update(self._parse_distributed_lock_rows(result.rows))
            if properties.get("keeper.job_id"):
                break
        return properties

    @staticmethod
    def _parse_distributed_lock_rows(rows) -> dict[str, str]:
        properties: dict[str, str] = {}
        assignment = re.compile(
            r"['\"]?(keeper\.[a-z0-9_.-]+)['\"]?\s*[=:]\s*"
            r"(?:['\"]([^'\"]*)['\"]|([^,\s\)]+))",
            re.IGNORECASE,
        )
        for row in rows:
            cells = tuple("" if value is None else str(value).strip() for value in row)
            for index, cell in enumerate(cells):
                key = cell.strip("`'\" ").rstrip(":").casefold()
                if key.startswith("keeper.") and index + 1 < len(cells):
                    properties[key] = cells[index + 1].strip("'\" ")
                for match in assignment.finditer(cell):
                    properties[match.group(1).casefold()] = (
                        match.group(2) if match.group(2) is not None else match.group(3)
                    )
        return properties

    def _start_distributed_lock_heartbeat(
        self,
        job_id: str,
        table: QualifiedTable,
        lock_table: QualifiedTable,
    ) -> None:
        """Renew the cross-PC lease without sharing the job's ODBC connection."""

        self._lock_heartbeat_stop.clear()
        self._distributed_lock_lost_reason = ""

        def heartbeat() -> None:
            warning_emitted = False
            while not self._lock_heartbeat_stop.wait(self.LOCK_HEARTBEAT_SECONDS):
                try:
                    observed = self._read_distributed_lock(lock_table, fresh=True)
                    locally_owned = (
                        self._owned_distributed_locks.get(lock_table.display) == job_id
                    )
                    if observed.get("keeper.job_id") not in {job_id, ""} or (
                        not observed and not locally_owned
                    ):
                        reason = (
                            "Keeper perdió la propiedad del candado distribuido de {}"
                            .format(table.display)
                        )
                        self._distributed_lock_lost_reason = reason
                        self._cancel_active_sql()
                        self._emit(
                            job_id,
                            table,
                            "distributed_lock_lost",
                            "ERROR",
                            reason,
                        )
                        return
                    now = datetime.now(timezone.utc)
                    property_sql = ", ".join(
                        (
                            "{}={}".format(
                                sql_literal("keeper.heartbeat_at"),
                                sql_literal(now.isoformat()),
                            ),
                            "{}={}".format(
                                sql_literal("keeper.lease_until"),
                                sql_literal(
                                    (
                                        now
                                        + timedelta(
                                            seconds=self.LOCK_STALE_AFTER_SECONDS
                                        )
                                    ).isoformat()
                                ),
                            ),
                        )
                    )
                    execute = getattr(self.executor, "execute_fresh", None)
                    if not callable(execute):
                        execute = self.executor.execute
                    execute(
                        "ALTER TABLE {} SET TBLPROPERTIES ({})".format(
                            lock_table.sql,
                            property_sql,
                        )
                    )
                    if warning_emitted:
                        self._emit(
                            job_id,
                            table,
                            "distributed_lock_heartbeat",
                            "SUCCESS",
                            "Se restableció la señal de vida del candado distribuido",
                        )
                        warning_emitted = False
                except Exception as error:
                    if not warning_emitted:
                        self._emit(
                            job_id,
                            table,
                            "distributed_lock_heartbeat",
                            "WARNING",
                            "No fue posible renovar temporalmente el candado; Keeper "
                            "volverá a intentarlo",
                            {"error": str(error)},
                        )
                        warning_emitted = True

        thread = threading.Thread(
            target=heartbeat,
            name="keeper-lock-{}".format(job_id[:8]),
            daemon=True,
        )
        self._lock_heartbeat_thread = thread
        thread.start()

    def _stop_distributed_lock_heartbeat(self) -> bool:
        thread = self._lock_heartbeat_thread
        if thread is None:
            return True
        self._lock_heartbeat_stop.set()
        if thread is not threading.current_thread():
            thread.join(timeout=self.LOCK_HEARTBEAT_JOIN_SECONDS)
        stopped = not thread.is_alive()
        if stopped:
            self._lock_heartbeat_thread = None
        return stopped

    def _distributed_lock_exists(
        self,
        lock_table: QualifiedTable,
        *,
        fresh: bool = False,
    ) -> bool:
        """Check lock presence without provoking an expected missing-table error."""

        query = (
            getattr(self.executor, "query_fresh", None)
            if fresh
            else self.executor.query
        )
        if not callable(query):
            query = self.executor.query
        result = query(
            "SHOW TABLES IN {} LIKE {}".format(
                quote_identifier(lock_table.database),
                sql_literal(lock_table.table),
            )
        )
        return any(
            row
            and row[0] is not None
            and str(row[0]).strip().casefold() == lock_table.table.casefold()
            for row in result.rows
        )

    def _assert_no_distributed_recreation(
        self,
        table: QualifiedTable,
        *,
        job_id: str = "",
    ) -> None:
        if not bool(getattr(self.executor, "supports_distributed_lock", False)):
            return
        lock_table = self._distributed_lock_table(table)
        if not self._distributed_lock_exists(lock_table):
            return
        observed = self._read_distributed_lock(lock_table)
        if not observed:
            raise TableLockedError(
                "{} tiene un bloqueo de recreación que no se pudo identificar".format(
                    table.display
                )
            )
        if self._reclaim_stale_distributed_lock(
            job_id or "orphan-check",
            table,
            lock_table,
            observed,
        ):
            return
        raise self._distributed_lock_conflict(table, observed)

    def _read_metadata_if_unlocked(
        self,
        table: QualifiedTable,
        *,
        job_id: str = "",
    ) -> TableMetadata:
        self._assert_no_distributed_recreation(table, job_id=job_id)
        return self.metadata_reader.read(table)

    def _release_distributed_lock(
        self,
        job_id: str,
        table: QualifiedTable,
    ) -> None:
        if not bool(getattr(self.executor, "supports_distributed_lock", False)):
            return
        lock_table = self._distributed_lock_table(table)
        locally_owned = self._owned_distributed_locks.get(lock_table.display) == job_id
        if not self._distributed_lock_exists(lock_table, fresh=True):
            self._owned_distributed_locks.pop(lock_table.display, None)
            return
        observed = self._read_distributed_lock(lock_table, fresh=True)
        observed_job_id = observed.get("keeper.job_id", "")
        if observed_job_id and observed_job_id != job_id:
            raise TableLockedError(
                "Keeper no elimina un bloqueo distribuido que pertenece a otro trabajo"
            )
        if not observed_job_id and not locally_owned:
            raise TableLockedError(
                "Keeper no elimina un candado sin identidad que no adquirió esta instancia"
            )
        execution_error: Optional[Exception] = None
        try:
            execute = getattr(self.executor, "execute_fresh", None)
            if not callable(execute):
                execute = self.executor.execute
            execute("DROP TABLE {} PURGE".format(lock_table.sql))
        except Exception as error:
            execution_error = error
        try:
            lock_still_exists = self._distributed_lock_exists(
                lock_table, fresh=True
            )
        except Exception as error:
            raise TableLockedError(
                "No fue posible confirmar la liberación del bloqueo distribuido"
            ) from error
        if lock_still_exists:
            raise TableLockedError(
                "La operación terminó, pero Impala no confirmó la liberación del bloqueo"
            ) from execution_error
        self._owned_distributed_locks.pop(lock_table.display, None)
        self._emit(
            job_id,
            table,
            "distributed_unlock",
            "SUCCESS" if execution_error is None else "WARNING",
            "Bloqueo distribuido liberado",
        )

    def _cancel_active_sql(self) -> None:
        if self._critical_phase:
            return
        cancel = getattr(self.executor, "cancel_current", None)
        if callable(cancel):
            cancel()

    def _check_cancelled(self) -> None:
        if self._distributed_lock_lost_reason and not self._critical_phase:
            raise TableLockedError(self._distributed_lock_lost_reason)
        if not self._critical_phase:
            self.cancellation_token.raise_if_cancelled()

    def _sql_step(
        self,
        job_id: str,
        table: QualifiedTable,
        step: str,
        message: str,
        sql: str,
    ) -> None:
        self._call_step(
            job_id,
            table,
            step,
            message,
            lambda: self.executor.execute(sql),
            sql=sql,
        )

    def _call_step(
        self,
        job_id: str,
        table: QualifiedTable,
        step: str,
        message: str,
        callback: Callable[[], object],
        *,
        sql: Optional[str] = None,
    ):
        self._check_cancelled()
        if self.journal:
            self.journal.start_step(job_id, step, sql)
        self._emit(job_id, table, step, "INFO", message, {"sql": sql} if sql else {})
        try:
            result = callback()
        except Exception as error:
            if self.journal:
                self.journal.finish_step(job_id, step, str(error))
            self._emit(job_id, table, step, "ERROR", str(error))
            if self.cancellation_token.cancelled and not self._critical_phase:
                raise OperationCancelledError(
                    "La ejecución fue cancelada; no se iniciaron más etapas"
                ) from error
            raise
        if self.journal:
            self.journal.finish_step(job_id, step)
        self._emit(job_id, table, step, "SUCCESS", f"{message}: completado")
        return result

    def _start_job(
        self,
        job_id: str,
        operation: Operation,
        table: QualifiedTable,
        request: dict,
        *,
        timeline_key: str,
    ) -> None:
        self._job_timelines[job_id] = timeline_key
        if self.journal:
            self.journal.start_job(
                job_id,
                operation,
                table.display,
                request,
                actor_user=self.actor_user,
                computer_name=self.computer_name,
            )
        self._emit(job_id, table, "start", "INFO", f"Iniciando {operation.value}")

    def _finish_job(self, job_id: str, error: Optional[str] = None) -> None:
        if self.journal:
            self.journal.finish_job(job_id, error)

    def _emit(
        self,
        job_id: str,
        table: QualifiedTable,
        step: str,
        level: str,
        message: str,
        details: Optional[dict] = None,
    ) -> None:
        event_details = dict(details or {})
        if self.source_dsn:
            event_details.setdefault("source_dsn", self.source_dsn)
        timeline_key = self._job_timelines.get(job_id, "")
        if timeline_key:
            event_details["timeline_key"] = timeline_key
        progress_key = step
        if step.startswith("compute_stats_"):
            progress_key = (
                "restore_owner" if timeline_key == "recreate" else "compute_stats"
            )
        elif step.startswith("copy_partition_"):
            progress_key = "copy_to_working"
        progress = _TIMELINE_PROGRESS.get(timeline_key, {}).get(progress_key)
        if progress:
            current, label = progress
            label = str(event_details.pop("stage_label_override", "") or label)
            event_details.update(
                {
                    "stage_current": current,
                    "stage_total": timeline_stage_total(timeline_key),
                    "stage_label": label,
                }
            )
        event = EngineEvent(
            level=level,
            step=step,
            message=message,
            job_id=job_id,
            table=table.display,
            details=event_details,
        )
        self.event_sink(event)
        if self.journal:
            self.journal.log(job_id, level, step, message, event_details)

    def _emit_quality(
        self,
        job_id: str,
        table: QualifiedTable,
        step: str,
        report: QualityReport,
    ) -> None:
        self._emit(
            job_id,
            table,
            step,
            "SUCCESS",
            "Control de calidad aprobado",
            {
                check.name: {"expected": check.expected, "actual": check.actual}
                for check in report.checks
            },
        )
