from __future__ import annotations

import re
from typing import List

from keeper_engine import CatalogEntry, DbApiExecutor, LocalCatalogStore, QualifiedTable

from .config import ImpalaSettings


_SAFE_DSN = re.compile(r"^[A-Za-z0-9_. ()-]+$")


class OdbcConnectionFactory:
    def __init__(self, settings: ImpalaSettings) -> None:
        self.settings = settings

    def __call__(self):
        if not self.settings.dsn or not _SAFE_DSN.fullmatch(self.settings.dsn):
            raise ValueError("El nombre del DSN está vacío o contiene caracteres no permitidos")
        try:
            import pyodbc
        except ImportError as error:
            raise RuntimeError(
                "Falta pyodbc. Instale Keeper con el extra [impala]."
            ) from error
        return pyodbc.connect(
            "DSN={}".format(self.settings.dsn),
            autocommit=True,
            timeout=self.settings.connection_timeout_seconds,
        )


class ImpalaCatalogSynchronizer:
    """Loads the latest central snapshot and atomically replaces the local copy."""

    def __init__(
        self,
        executor: DbApiExecutor,
        store: LocalCatalogStore,
        source_table: str,
    ) -> None:
        self.executor = executor
        self.store = store
        self.source_table = QualifiedTable.parse(source_table)

    def refresh(self) -> int:
        try:
            result = self.executor.query(self.snapshot_sql())
        except Exception as error:
            self.store.record_refresh_failure(str(error))
            raise
        columns = {name.casefold(): index for index, name in enumerate(result.columns)}
        required = {
            "table_name",
            "owner",
            "age_days",
            "size_gb",
            "file_format",
            "is_partitioned",
            "stats_state",
            "measured_at",
        }
        missing = required.difference(columns)
        if missing:
            raise RuntimeError(
                "La consulta de catálogo no devolvió estas columnas: {}".format(
                    ", ".join(sorted(missing))
                )
            )
        measurement_values = [
            str(row[columns["measured_at"]]).strip()
            for row in result.rows
            if row[columns["measured_at"]] is not None
        ]
        measured_at = (
            max(measurement_values)
            if measurement_values
            else ""
        )
        if not measured_at:
            raise RuntimeError(
                "La carga central no devolvió una fecha de medición; "
                "se conservó el snapshot local"
            )
        entries: List[CatalogEntry] = []
        for row in result.rows:
            table_name = str(row[columns["table_name"]]).strip()
            owner = str(row[columns["owner"]]).strip()
            if not table_name or not owner:
                continue
            entries.append(
                CatalogEntry(
                    table_name=table_name,
                    owner=owner,
                    age_days=int(row[columns["age_days"]] or 0),
                    size_gb=float(row[columns["size_gb"]] or 0),
                    file_format=str(row[columns["file_format"]] or "").upper(),
                    is_partitioned=self._as_bool(row[columns["is_partitioned"]]),
                    stats_state=self._stats_state(row[columns["stats_state"]]),
                    measured_at=(
                        str(row[columns["measured_at"]]).strip() or measured_at
                    ),
                )
            )
        self.store.replace_snapshot(entries, measured_at)
        return len(entries)

    def snapshot_sql(self) -> str:
        table = self.source_table.sql
        return f"""
WITH latest_ingestion AS (
    SELECT ingestion_year, ingestion_month, ingestion_day
    FROM {table}
    GROUP BY ingestion_year, ingestion_month, ingestion_day
    ORDER BY ingestion_year DESC, ingestion_month DESC, ingestion_day DESC
    LIMIT 1
),
latest_measurement AS (
    SELECT MAX(t.fecha_medicion) AS measured_at
    FROM {table} t
    INNER JOIN latest_ingestion i
        ON t.ingestion_year = i.ingestion_year
       AND t.ingestion_month = i.ingestion_month
       AND t.ingestion_day = i.ingestion_day
)
SELECT
    concat_ws('.', t.zona, t.tabla) AS table_name,
    t.autor AS owner,
    datediff(t.fecha_medicion, t.fecha_creacion) AS age_days,
    round(t.tamano, 2) AS size_gb,
    CASE WHEN CAST(t.formato_parquet AS STRING) = '1' THEN 'PARQUET' ELSE 'TEXT' END
        AS file_format,
    t.particiones AS is_partitioned,
    t.estadisticas_actualizadas AS stats_state,
    CAST(t.fecha_medicion AS STRING) AS measured_at
FROM {table} t
INNER JOIN latest_ingestion i
    ON t.ingestion_year = i.ingestion_year
   AND t.ingestion_month = i.ingestion_month
   AND t.ingestion_day = i.ingestion_day
INNER JOIN latest_measurement m
    ON t.fecha_medicion = m.measured_at
ORDER BY age_days DESC, size_gb DESC
""".strip()

    @staticmethod
    def _as_bool(value) -> bool:
        return str(value).strip().casefold() in {"1", "true", "yes", "si", "sí"}

    @staticmethod
    def _stats_state(value) -> str:
        return "current" if ImpalaCatalogSynchronizer._as_bool(value) else "missing"


def build_impala_services(
    settings: ImpalaSettings,
    store: LocalCatalogStore,
) -> tuple[DbApiExecutor, ImpalaCatalogSynchronizer]:
    executor = DbApiExecutor(OdbcConnectionFactory(settings))
    return executor, ImpalaCatalogSynchronizer(executor, store, settings.source_table)
