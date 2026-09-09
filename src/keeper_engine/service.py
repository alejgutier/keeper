from __future__ import annotations

import uuid
import threading
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional

from .errors import (
    ConfirmationError,
    ManualRecoveryError,
    MetadataError,
    QualityCheckError,
    RecoveryRequiredError,
    UnsupportedTableError,
)
from .executor import QueryExecutor
from .identifiers import quote_identifier, quote_principal, sql_literal, validate_identifier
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
    RecreateState,
    StatsMode,
    TableMetadata,
)
from .quality import DataQualityInspector, QualityReport


EventSink = Callable[[EngineEvent], None]

_TABLE_LOCKS: dict[str, threading.Lock] = {}
_TABLE_LOCKS_GUARD = threading.Lock()

_RECREATE_PROGRESS = {
    "inspect": (1, 8, "Inspeccionando estructura"),
    "preflight": (2, 8, "Validando permisos"),
    "create_working": (3, 8, "Creando tabla temporal"),
    "copy_to_working": (4, 8, "Copiando datos"),
    "validate_working": (5, 8, "Validando calidad"),
    "reuse_working": (5, 8, "Validando calidad"),
    "pre_cutover_guard": (5, 8, "Validando calidad"),
    "recover_validate_working": (5, 8, "Validando calidad"),
    "rename_original_to_backup": (6, 8, "Realizando intercambio"),
    "rename_working_to_original": (6, 8, "Realizando intercambio"),
    "validate_final": (7, 8, "Verificando tabla final"),
    "restore_owner": (8, 8, "Conservando backup"),
    "complete": (8, 8, "Conservando backup"),
}


@dataclass(frozen=True)
class RecreateRequest:
    table: QualifiedTable
    target_file_format: Optional[str] = None
    desired_owner: Optional[str] = None
    desired_owner_kind: OwnerKind = OwnerKind.USER
    quality_level: QualityLevel = QualityLevel.STRICT
    compute_stats_after: bool = True
    backup_retention_hours: int = 48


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


@dataclass(frozen=True)
class StatsRequest:
    table: QualifiedTable
    mode: StatsMode = StatsMode.FULL
    partitions: tuple[PartitionSpec, ...] = ()


@dataclass(frozen=True)
class OwnerChangeRequest:
    table: QualifiedTable
    new_owner: str
    owner_kind: OwnerKind = OwnerKind.USER


class MaintenanceEngine:
    """Own Impala maintenance engine; intentionally independent from the UI."""

    WRITABLE_FILE_FORMATS = {"PARQUET", "TEXT", "TEXTFILE"}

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
        self._recreate_jobs: set[str] = set()

    def recreate(self, request: RecreateRequest) -> str:
        if request.backup_retention_hours < 1:
            raise ValueError("backup_retention_hours must be at least 1")
        job_id = str(uuid.uuid4())
        self._recreate_jobs.add(job_id)
        self._start_job(job_id, Operation.RECREATE, request.table, asdict(request))
        assets = self._recreate_assets(request.table, job_id)
        if self.journal:
            self.journal.register_recreation(
                job_id,
                assets.original.display,
                assets.working.display,
                assets.backup.display,
                assets.quarantine.display,
                RecreateState.PLANNED.value,
            )
        try:
            with self._table_lock(request.table):
                self._execute_recreation(job_id, request, assets)
        except Exception as error:
            self._record_recreate_failure(job_id, request.table, error)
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
        self._recreate_jobs.add(job_id)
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
        try:
            with self._table_lock(request.table):
                self._execute_recreation(job_id, request, assets)
        except Exception as error:
            self._record_recreate_failure(job_id, request.table, error)
            raise
        self._complete_recreation(job_id, request, assets)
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
        with self._table_lock(assets.original):
            present = self._observe_assets(assets)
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
                step,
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
        present = self._observe_assets(assets)
        recovery = self.journal.recreation_for_job(job_id) if self.journal else None
        recovery_state = recovery["state"] if recovery else RecreateState.PLANNED.value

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

        if "original" in present and "backup" not in present:
            metadata = self._call_step(
                job_id,
                request.table,
                "inspect",
                "Inspeccionando estructura, formato, propietario y particiones",
                lambda: self.metadata_reader.read(assets.original),
            )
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
            guard_report = self._call_step(
                job_id,
                request.table,
                "pre_cutover_guard",
                "Repitiendo calidad justo antes del intercambio de nombres",
                lambda: self.quality_inspector.compare(
                    assets.original,
                    assets.working,
                    metadata,
                    request.quality_level,
                ),
            )
            self._emit_quality(
                job_id, request.table, "pre_cutover_guard", guard_report
            )
            self._rename_step(
                job_id,
                request.table,
                "rename_original_to_backup",
                "Conservando la tabla anterior como backup recuperable",
                assets.original,
                assets.backup,
            )
            self._record_recreate_state(job_id, RecreateState.ORIGINAL_BACKED_UP)
            present = self._observe_assets(assets)

        if "backup" in present and "original" not in present:
            if "working" not in present:
                self._record_recreate_state(job_id, RecreateState.ROLLING_BACK)
                self._continue_rollback(job_id, assets, present)
                raise QualityCheckError(
                    "La temporal no estaba disponible; Keeper restauró el backup"
                )
            backup_metadata = self.metadata_reader.read(assets.backup)
            try:
                staged_report = self._call_step(
                    job_id,
                    request.table,
                    "recover_validate_working",
                    "Verificando la temporal contra el backup antes de continuar",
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
            present = self._observe_assets(assets)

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

        backup_metadata = self.metadata_reader.read(assets.backup)
        try:
            final_report = self._call_step(
                job_id,
                request.table,
                "validate_final",
                "Validando la tabla productiva contra el backup inmutable",
                lambda: self.quality_inspector.compare(
                    assets.backup,
                    assets.original,
                    backup_metadata,
                    request.quality_level,
                ),
            )
            self._emit_quality(job_id, request.table, "validate_final", final_report)
        except QualityCheckError:
            self._record_recreate_state(job_id, RecreateState.ROLLING_BACK)
            self._continue_rollback(job_id, assets, self._observe_assets(assets))
            raise
        self._record_recreate_state(job_id, RecreateState.VERIFIED)
        self._restore_owner_and_stats(job_id, request, backup_metadata)

    def _prepare_working(
        self,
        job_id: str,
        request: RecreateRequest,
        assets: RecreateAssets,
        metadata: TableMetadata,
        present: set[str],
    ) -> None:
        if "working" in present:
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
        self._sql_step(
            job_id,
            request.table,
            "copy_to_working",
            self._copy_step_message(metadata),
            self.insert_copy_sql(assets.original, assets.working, metadata),
        )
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
        self._emit_quality(job_id, request.table, "validate_working", report)
        self._record_recreate_state(job_id, RecreateState.STAGED)

    def _restore_owner_and_stats(
        self,
        job_id: str,
        request: RecreateRequest,
        metadata: TableMetadata,
    ) -> None:
        owner = request.desired_owner or metadata.owner
        owner_kind = request.desired_owner_kind if request.desired_owner else metadata.owner_kind
        if owner:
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
            names = self._table_names(source.database)
            source_exists = source.table.casefold() in names
            target_exists = target.table.casefold() in names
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
            names = self._table_names(source.database)
            if source.table.casefold() in names or target.table.casefold() not in names:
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

    def _observe_assets(self, assets: RecreateAssets) -> set[str]:
        names = self._table_names(assets.original.database)
        mapping = {
            "original": assets.original,
            "working": assets.working,
            "backup": assets.backup,
            "quarantine": assets.quarantine,
        }
        return {
            label
            for label, table in mapping.items()
            if table.table.casefold() in names
        }

    def _table_names(self, database: str) -> set[str]:
        result = self.executor.query(f"SHOW TABLES IN {quote_identifier(database)}")
        return {
            str(row[0]).strip().casefold()
            for row in result.rows
            if row and row[0] is not None
        }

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
        aborted = isinstance(error, UnsupportedTableError)
        if self.journal:
            if aborted:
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
            target_file_format=value.get("target_file_format"),
            desired_owner=value.get("desired_owner"),
            desired_owner_kind=OwnerKind(value.get("desired_owner_kind", OwnerKind.USER.value)),
            quality_level=QualityLevel(value.get("quality_level", QualityLevel.STRICT.value)),
            compute_stats_after=bool(value.get("compute_stats_after", True)),
            backup_retention_hours=int(value.get("backup_retention_hours", 48)),
        )

    def purge(self, request: PurgeRequest) -> str:
        if request.confirmation != request.table.display:
            raise ConfirmationError(
                "DROP TABLE PURGE requires the exact fully qualified table name"
            )
        job_id = str(uuid.uuid4())
        self._start_job(job_id, Operation.PURGE, request.table, asdict(request))
        try:
            self._sql_step(
                job_id,
                request.table,
                "drop_purge",
                "Eliminando tabla y archivos sin pasar por la papelera de HDFS",
                f"DROP TABLE {request.table.sql} PURGE",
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
            )
        return job_id

    def compute_stats(self, request: StatsRequest) -> str:
        job_id = str(uuid.uuid4())
        self._start_job(job_id, Operation.COMPUTE_STATS, request.table, asdict(request))
        try:
            metadata = self._call_step(
                job_id,
                request.table,
                "inspect",
                "Inspeccionando particiones y estadísticas",
                lambda: self.metadata_reader.read(request.table),
            )
            statements = self.compute_stats_sql(request, metadata)
            for index, sql in enumerate(statements, start=1):
                self._sql_step(
                    job_id,
                    request.table,
                    f"compute_stats_{index}",
                    "Ejecutando cálculo de estadísticas",
                    sql,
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
            )
        return job_id

    def change_owner(self, request: OwnerChangeRequest) -> str:
        job_id = str(uuid.uuid4())
        self._start_job(job_id, Operation.CHANGE_OWNER, request.table, asdict(request))
        try:
            self._sql_step(
                job_id,
                request.table,
                "change_owner",
                f"Cambiando propietario a {request.new_owner}",
                self.change_owner_sql(
                    request.table,
                    request.new_owner,
                    request.owner_kind,
                ),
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

        expected = {column.name for column in metadata.partition_columns}
        statements: list[str] = []
        for partition in request.partitions:
            actual = set(partition.values)
            if actual != expected:
                raise MetadataError(
                    "Every selected partition must contain all partition keys; "
                    f"expected={sorted(expected)!r}, actual={sorted(actual)!r}"
                )
            spec = ", ".join(
                f"{column.sql}={sql_literal(partition.values[column.name])}"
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
    def _recreate_assets(table: QualifiedTable, job_id: str) -> RecreateAssets:
        token = job_id.replace("-", "")[:10].lower()
        base = table.table[:40]
        return RecreateAssets(
            original=table,
            working=QualifiedTable(table.database, f"__keeper_new_{base}_{token}"),
            backup=QualifiedTable(table.database, f"__keeper_bak_{base}_{token}"),
            quarantine=QualifiedTable(table.database, f"__keeper_bad_{base}_{token}"),
        )

    @staticmethod
    def _table_lock(table: QualifiedTable) -> threading.Lock:
        with _TABLE_LOCKS_GUARD:
            lock = _TABLE_LOCKS.get(table.display)
            if lock is None:
                lock = threading.Lock()
                _TABLE_LOCKS[table.display] = lock
            return lock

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
        if self.journal:
            self.journal.start_step(job_id, step, sql)
        self._emit(job_id, table, step, "INFO", message, {"sql": sql} if sql else {})
        try:
            result = callback()
        except Exception as error:
            if self.journal:
                self.journal.finish_step(job_id, step, str(error))
            self._emit(job_id, table, step, "ERROR", str(error))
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
    ) -> None:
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
        progress = _RECREATE_PROGRESS.get(step)
        if step.startswith("compute_stats_"):
            progress = (8, 8, "Conservando backup")
        if job_id in self._recreate_jobs and progress:
            current, total, label = progress
            event_details.update(
                {
                    "stage_current": current,
                    "stage_total": total,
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
