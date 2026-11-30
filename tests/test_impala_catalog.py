import tempfile
import unittest
from pathlib import Path

from keeper_app.error_messages import FailureKind, classify_impala_failure
from keeper_app.impala import ImpalaCatalogSynchronizer
from keeper_app.scheduling import format_measurement_date
from keeper_engine import LocalCatalogStore
from keeper_engine.executor import QueryResult


class ImpalaCatalogCompatibilityTests(unittest.TestCase):
    def test_measurement_date_keeps_the_source_calendar_day(self):
        self.assertEqual(
            format_measurement_date("2026-09-14 00:00:00"),
            "14/09/2026",
        )
        self.assertEqual(
            format_measurement_date("2026-09-14T02:00:00Z"),
            "14/09/2026",
        )

    def test_missing_measurement_is_reported_as_a_catalog_problem(self):
        self.assertIs(
            classify_impala_failure(
                "La carga central no devolvió una fecha de medición válida"
            ),
            FailureKind.SOURCE,
        )

    def test_catalog_uses_latest_valid_month_and_day_in_the_current_year(self):
        with tempfile.TemporaryDirectory() as directory:
            store = LocalCatalogStore(Path(directory) / "keeper.db")

            class Executor:
                def query(self, sql):
                    # A partially published daily partition must not shadow the
                    # most recent usable load from the current year.
                    self.sql = sql
                    return QueryResult(
                        columns=(
                            "table_name",
                            "owner",
                            "age_days",
                            "size_gb",
                            "file_format",
                            "is_partitioned",
                            "stats_state",
                            "measured_at",
                        ),
                        rows=((
                            "datos.tabla",
                            "alejgut",
                            12,
                            1.5,
                            "PARQUET",
                            1,
                            1,
                            "2026-09-13 08:00:00",
                        ),),
                    )

            executor = Executor()
            synchronizer = ImpalaCatalogSynchronizer(
                executor,
                store,
                "resultados_riesgos.control_tablas_zonas",
                "impala-cormo-dw",
            )

            self.assertEqual(synchronizer.refresh("alejgut"), 1)
            normalized_sql = " ".join(executor.sql.casefold().split())
            self.assertIn(
                "where ingestion_year = year(now())",
                normalized_sql,
            )
            self.assertNotIn("ingestion_month = month(now())", normalized_sql)
            self.assertIn(
                "having max(fecha_medicion) is not null",
                normalized_sql,
            )
            self.assertIn(
                "order by ingestion_year desc, ingestion_month desc, "
                "ingestion_day desc limit 1",
                normalized_sql,
            )
            entries = store.list_for_owner("alejgut", "impala-cormo-dw")
            self.assertEqual([entry.table_name for entry in entries], ["datos.tabla"])


if __name__ == "__main__":
    unittest.main()
