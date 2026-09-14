from __future__ import annotations

import re
from typing import Callable, Dict, List, Optional

from keeper_engine import CatalogEntry, DbApiExecutor, LocalCatalogStore, QualifiedTable
from keeper_engine.identifiers import sql_literal, validate_principal

from .config import ImpalaSettings


_SAFE_DSN = re.compile(r"^[A-Za-z0-9_. ()-]+$")
PREFERRED_DSN = "impala-virtual-prd"
CATALOG_RESULT_COLUMNS = frozenset(
    {
        "table_name",
        "owner",
        "age_days",
        "size_gb",
        "file_format",
        "is_partitioned",
        "stats_state",
        "measured_at",
    }
)


def discover_impala_dsns() -> tuple[str, ...]:
    """Return configured Impala DSNs, excluding vendor sample profiles."""
    try:
        import pyodbc
    except ImportError:
        return ()
    try:
        sources = pyodbc.dataSources()
    except Exception:
        return ()
    candidates = []
    for name, driver in sources.items():
        searchable = "{} {}".format(name, driver).casefold()
        if "impala" not in searchable or "sample" in searchable:
            continue
        if _SAFE_DSN.fullmatch(str(name)):
            candidates.append(str(name))
    return tuple(sorted(set(candidates), key=str.casefold))


def choose_impala_dsn(candidates: tuple[str, ...]) -> str:
    """Choose a DSN only when the automatic decision is unambiguous.

    The corporate production profile always wins.  A sole alternative is also
    safe to select automatically.  When several non-preferred profiles exist,
    return an empty value so the UI requires an explicit user decision instead
    of silently targeting an arbitrary Impala environment.
    """
    for candidate in candidates:
        if candidate.casefold() == PREFERRED_DSN.casefold():
            return candidate
    return candidates[0] if len(candidates) == 1 else ""


def validate_impala_dsn(value: str) -> str:
    candidate = value.strip()
    if not candidate or not _SAFE_DSN.fullmatch(candidate):
        raise ValueError(
            "El nombre del DSN está vacío o contiene caracteres no permitidos"
        )
    return candidate


class OdbcConnectionFactory:
    def __init__(self, settings: ImpalaSettings) -> None:
        self.settings = settings

    def __call__(self):
        dsn = validate_impala_dsn(self.settings.dsn)
        try:
            import pyodbc
        except ImportError as error:
            raise RuntimeError(
                "Falta pyodbc. Instale Keeper con el extra [impala]."
            ) from error
        return pyodbc.connect(
            "DSN={}".format(dsn),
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
        source_dsn: str,
    ) -> None:
        self.executor = executor
        self.store = store
        self.source_table = QualifiedTable.parse(source_table)
        self.source_dsn = validate_impala_dsn(source_dsn)

    def refresh(
        self,
        owner: str,
        progress_sink: Optional[Callable[[int, str], None]] = None,
    ) -> int:
        requested_owner = validate_principal(owner.strip())
        if progress_sink:
            progress_sink(1, "Conectando mediante ODBC")
        try:
            # The Cloudera Impala ODBC driver executes this CTE through
            # SQLExecDirect and does not bind ``?`` markers reliably. Render a
            # validated principal as an escaped SQL literal instead.
            result = self.executor.query(self.snapshot_sql(requested_owner))
            if progress_sink:
                progress_sink(2, "Consulta central recibida")
            columns = self._result_columns(result.columns)
            measurement_values = [
                str(row[columns["measured_at"]]).strip()
                for row in result.rows
                if row[columns["measured_at"]] is not None
            ]
            measured_at = max(measurement_values) if measurement_values else ""
            if not measured_at:
                raise RuntimeError(
                    "La carga central no devolvió una fecha de medición válida"
                )
            entries: List[CatalogEntry] = []
            for row in result.rows:
                raw_table_name = row[columns["table_name"]]
                raw_owner = row[columns["owner"]]
                if raw_table_name is None or raw_owner is None:
                    continue
                table_name = str(raw_table_name).strip()
                row_owner = str(raw_owner).strip()
                if not table_name or not row_owner:
                    continue
                entries.append(
                    CatalogEntry(
                        table_name=table_name,
                        owner=row_owner,
                        age_days=int(row[columns["age_days"]] or 0),
                        size_gb=float(row[columns["size_gb"]] or 0),
                        file_format=str(row[columns["file_format"]] or "").upper(),
                        is_partitioned=self._as_bool(
                            row[columns["is_partitioned"]]
                        ),
                        stats_state=self._stats_state(row[columns["stats_state"]]),
                        measured_at=(
                            str(row[columns["measured_at"]]).strip() or measured_at
                        ),
                    )
                )
            if progress_sink:
                progress_sink(3, "Conciliando snapshot y ajustes locales")
            self.store.replace_snapshot(
                entries,
                measured_at,
                owner=requested_owner,
                allow_empty=True,
                source_dsn=self.source_dsn,
            )
        except Exception as error:
            self.store.record_refresh_failure(
                str(error),
                owner=requested_owner,
                source_dsn=self.source_dsn,
            )
            raise
        if progress_sink:
            progress_sink(4, "Snapshot local confirmado")
        return len(entries)

    def test_source(self, owner: str) -> Dict[str, object]:
        """Validate a candidate source without modifying the local snapshot."""
        requested_owner = validate_principal(owner.strip())
        result = self.executor.query(self.snapshot_sql(requested_owner, row_limit=1))
        columns = self._result_columns(result.columns)
        matched_rows = bool(
            result.rows and result.rows[0][columns["table_name"]] is not None
        )
        measured_at = ""
        if result.rows and result.rows[0][columns["measured_at"]] is not None:
            measured_at = str(result.rows[0][columns["measured_at"]]).strip()
        if not measured_at:
            raise RuntimeError(
                "La tabla central es accesible, pero no contiene una fecha de medición "
                "válida en su carga más reciente"
            )
        return {
            "owner": requested_owner,
            "matched_rows": matched_rows,
            "measured_at": measured_at,
            "columns": tuple(sorted(CATALOG_RESULT_COLUMNS)),
        }

    @staticmethod
    def _result_columns(column_names) -> Dict[str, int]:
        columns = {
            str(name).casefold(): index for index, name in enumerate(column_names)
        }
        missing = CATALOG_RESULT_COLUMNS.difference(columns)
        if missing:
            raise RuntimeError(
                "La consulta de catálogo no devolvió estas columnas: {}".format(
                    ", ".join(sorted(missing))
                )
            )
        return columns

    def snapshot_sql(self, owner: str, row_limit: Optional[int] = None) -> str:
        table = self.source_table.sql
        owner_literal = sql_literal(validate_principal(owner.strip()))
        # Keep the business boundary on the current ingestion period. Within
        # that period, ignore an incomplete daily partition with no measurement
        # date and use the newest published day that is actually consumable.
        # The LIMIT never restricts the user's catalog rows; only test_source
        # adds a final limit.
        statement = f"""
WITH latest_ingestion AS (
    SELECT
        ingestion_year,
        ingestion_month,
        ingestion_day
    FROM {table}
    WHERE ingestion_year = year(now())
      AND ingestion_month = month(now())
    GROUP BY
        ingestion_year,
        ingestion_month,
        ingestion_day
    HAVING MAX(fecha_medicion) IS NOT NULL
    ORDER BY
        ingestion_year DESC,
        ingestion_month DESC,
        ingestion_day DESC
    LIMIT 1
),
latest_partition AS (
    SELECT
        t.zona,
        t.tabla,
        t.autor,
        t.fecha_medicion,
        t.fecha_creacion,
        t.tamano,
        t.formato_parquet,
        t.particiones,
        t.estadisticas_actualizadas
    FROM {table} t
    INNER JOIN latest_ingestion i
        ON t.ingestion_year = i.ingestion_year
       AND t.ingestion_month = i.ingestion_month
       AND t.ingestion_day = i.ingestion_day
    WHERE t.ingestion_year = year(now())
      AND t.ingestion_month = month(now())
),
latest_measurement AS (
    SELECT
        1 AS join_key,
        MAX(fecha_medicion) AS measured_at
    FROM latest_partition
),
catalog_rows AS (
    SELECT
        1 AS join_key,
        concat_ws('.', zona, tabla) AS table_name,
        autor AS owner,
        datediff(fecha_medicion, fecha_creacion) AS age_days,
        round(tamano, 2) AS size_gb,
        CASE WHEN CAST(formato_parquet AS STRING) = '1'
             THEN 'PARQUET' ELSE 'TEXT' END AS file_format,
        particiones AS is_partitioned,
        estadisticas_actualizadas AS stats_state
    FROM latest_partition
    WHERE autor = {owner_literal}
      AND substr(tabla, 1, 9) != '__keeper_'
)
SELECT
    c.table_name,
    c.owner,
    coalesce(c.age_days, CAST(0 AS INT)) AS age_days,
    coalesce(c.size_gb, CAST(0 AS DOUBLE)) AS size_gb,
    coalesce(c.file_format, CAST('' AS STRING)) AS file_format,
    coalesce(c.is_partitioned, CAST(0 AS TINYINT)) AS is_partitioned,
    coalesce(c.stats_state, CAST(0 AS TINYINT)) AS stats_state,
    CAST(m.measured_at AS STRING) AS measured_at
FROM latest_measurement m
LEFT JOIN catalog_rows c
    ON m.join_key = c.join_key
ORDER BY age_days DESC, size_gb DESC
""".strip()
        if row_limit is not None:
            if row_limit < 1:
                raise ValueError("row_limit debe ser mayor que cero")
            statement += "\nLIMIT {}".format(int(row_limit))
        return statement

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
    return executor, ImpalaCatalogSynchronizer(
        executor,
        store,
        settings.source_table,
        settings.dsn,
    )
