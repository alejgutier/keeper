import json
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from keeper_app.config import SettingsStore
from keeper_app.runtime import KeeperRuntime
from keeper_engine import CatalogEntry


class DsnProfileMigrationTests(unittest.TestCase):
    def test_windows_startup_preference_round_trips(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            store = SettingsStore(path)
            settings = store.load()
            self.assertFalse(settings.start_with_windows)
            settings.start_with_windows = True
            store.save(settings)
            self.assertTrue(store.load().start_with_windows)

    def test_legacy_settings_create_independent_profiles(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            path.write_text(
                json.dumps(
                    {
                        "impala": {
                            "dsn": "Impala A",
                            "source_table": "control.catalogo",
                            "temporary_database": "tmp_a",
                            "connection_timeout_seconds": 45,
                        },
                        "refresh_times": ["10:00", "15:00"],
                        "automatic_recreation": {
                            "enabled": True,
                            "threshold_days": 14,
                            "candidates": [
                                {
                                    "table_name": "datos.tabla",
                                    "owner": "usuario",
                                    "dsn": "Impala B",
                                }
                            ],
                        },
                    }
                ),
                encoding="utf-8",
            )
            settings = SettingsStore(path).load()
            profile_a = settings.profile_for_dsn("impala a")
            profile_b = settings.profile_for_dsn("IMPALA B")
            self.assertIsNotNone(profile_a)
            self.assertIsNotNone(profile_b)
            self.assertEqual(profile_a.temporary_database, "tmp_a")
            profile_b.temporary_database = "tmp_b"
            profile_b.threshold_days = 30
            SettingsStore(path).save(settings)

            loaded = SettingsStore(path).load()
            self.assertEqual(
                loaded.profile_for_dsn("Impala B").temporary_database,
                "tmp_b",
            )
            self.assertEqual(
                loaded.automation_for_dsn("Impala B").threshold_days, 30
            )
            self.assertEqual(
                loaded.automation_for_dsn("Impala A").threshold_days, 14
            )

    def test_runtime_outcome_merge_preserves_new_profile_configuration(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            store = SettingsStore(path)
            settings = store.load()
            settings.impala.dsn = "Impala A"
            settings.profile_for_dsn("Impala A", create=True)
            from keeper_app.config import AutomaticRecreationCandidate

            settings.automatic_recreation.candidates = [
                AutomaticRecreationCandidate("datos.tabla", "user", "Impala A")
            ]
            store.save(settings)

            scheduler_copy = store.load()
            ui_copy = store.load()
            ui_copy.profile_for_dsn("Impala A").temporary_database = "tmp_new"
            store.save(ui_copy)
            scheduler_candidate = scheduler_copy.automatic_recreation.candidates[0]
            scheduler_candidate.last_enqueued_slot = "threshold:14:2026-09-13"
            scheduler_candidate.last_outcome = "succeeded"
            merged = store.merge_automation_runtime(scheduler_copy)
            self.assertEqual(
                merged.profile_for_dsn("Impala A").temporary_database,
                "tmp_new",
            )
            self.assertEqual(
                merged.automatic_recreation.candidates[0].last_outcome,
                "succeeded",
            )

            stale_ui = store.load()
            scheduler_copy = store.load()
            scheduler_candidate = scheduler_copy.automatic_recreation.candidates[0]
            scheduler_candidate.last_outcome = "failed"
            scheduler_candidate.last_outcome_at = "2026-09-13T12:00:00"
            store.merge_automation_runtime(scheduler_copy)
            stale_ui.profile_for_dsn("Impala A").threshold_days = 21
            store.save_user_settings(stale_ui)
            loaded = store.load()
            self.assertEqual(
                loaded.profile_for_dsn("Impala A").threshold_days,
                21,
            )
            self.assertEqual(
                loaded.automatic_recreation.candidates[0].last_outcome,
                "failed",
            )

    def test_runtime_resolves_exact_profile_without_global_fallback(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            store = SettingsStore(root / "settings.json")
            settings = store.load()
            settings.impala.dsn = "Impala A"
            first = settings.profile_for_dsn("Impala A", create=True)
            second = settings.profile_for_dsn("Impala B", create=True)
            first.temporary_database = "tmp_a"
            first.source_table = "control.catalogo_a"
            second.temporary_database = "tmp_b"
            second.source_table = "control.catalogo_b"
            store.save(settings)
            runtime = KeeperRuntime(store, root / "keeper.db")
            self.assertEqual(
                runtime.impala_settings_for_dsn("Impala A").temporary_database,
                "tmp_a",
            )
            self.assertEqual(
                runtime.impala_settings_for_dsn("Impala B").source_table,
                "control.catalogo_b",
            )

    def test_startup_never_switches_a_configured_profile_silently(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            store = SettingsStore(root / "settings.json")
            settings = store.load()
            settings.impala.dsn = "Impala A"
            settings.profile_for_dsn("Impala A", create=True)
            store.save(settings)
            with patch(
                "keeper_app.runtime.discover_impala_dsns",
                return_value=("Impala B",),
            ):
                runtime = KeeperRuntime(store, root / "keeper.db")
            self.assertEqual(runtime.settings.impala.dsn, "Impala A")
            self.assertIsNone(runtime.settings.profile_for_dsn("Impala B"))
            self.assertFalse(runtime.dsn_is_available("Impala A"))

    def test_deferred_startup_does_not_block_on_odbc_discovery(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            store = SettingsStore(root / "settings.json")
            settings = store.load()
            settings.impala.dsn = "Impala A"
            settings.profile_for_dsn("Impala A", create=True)
            store.save(settings)

            with patch("keeper_app.runtime.discover_impala_dsns") as discover:
                runtime = KeeperRuntime(
                    store,
                    root / "keeper.db",
                    discover_dsns=False,
                )

            discover.assert_not_called()
            self.assertFalse(runtime.dsn_discovery_complete)
            self.assertFalse(runtime.dsn_is_available("Impala A"))

            runtime.complete_impala_dsn_discovery(("Impala A", "Impala B"))

            self.assertTrue(runtime.dsn_discovery_complete)
            self.assertEqual(runtime.impala_dsns, ("Impala A", "Impala B"))
            self.assertTrue(runtime.dsn_is_available("Impala A"))
            self.assertEqual(runtime.settings.impala.dsn, "Impala A")
            self.assertIsNone(runtime.settings.profile_for_dsn("Impala B"))

    def test_deferred_discovery_selects_a_single_dsn_on_first_run(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            store = SettingsStore(root / "settings.json")
            runtime = KeeperRuntime(
                store,
                root / "keeper.db",
                discover_dsns=False,
            )

            runtime.complete_impala_dsn_discovery(("Impala B",))

            self.assertEqual(runtime.settings.impala.dsn, "Impala B")
            self.assertIsNotNone(runtime.settings.profile_for_dsn("Impala B"))
            self.assertEqual(store.load().impala.dsn, "Impala B")

    def test_quick_switch_creates_an_isolated_profile_for_a_detected_dsn(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            store = SettingsStore(root / "settings.json")
            settings = store.load()
            settings.impala.dsn = "Impala A"
            settings.impala.source_table = "control.catalogo_a"
            settings.impala.temporary_database = "tmp_a"
            settings.automatic_recreation.threshold_days = 30
            first = settings.profile_for_dsn("Impala A", create=True)
            first.source_table = "control.catalogo_a"
            first.temporary_database = "tmp_a"
            first.threshold_days = 30
            store.save(settings)

            with patch(
                "keeper_app.runtime.discover_impala_dsns",
                return_value=("Impala A", "Impala B"),
            ):
                runtime = KeeperRuntime(store, root / "keeper.db")

            self.assertTrue(runtime.select_impala_dsn("impala b"))
            second = runtime.settings.profile_for_dsn("Impala B")
            self.assertIsNotNone(second)
            self.assertEqual(runtime.settings.impala.dsn, "Impala B")
            self.assertEqual(
                second.source_table,
                "resultados_riesgos.control_tablas_zonas",
            )
            self.assertEqual(second.temporary_database, "proceso")
            self.assertEqual(second.threshold_days, 14)
            self.assertEqual(
                runtime.settings.profile_for_dsn("Impala A").temporary_database,
                "tmp_a",
            )
            self.assertEqual(
                store.load().profile_for_dsn("Impala B").temporary_database,
                "proceso",
            )

    def test_quick_switch_still_rejects_an_undetected_dsn(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            store = SettingsStore(root / "settings.json")
            settings = store.load()
            settings.impala.dsn = "Impala A"
            settings.profile_for_dsn("Impala A", create=True)
            store.save(settings)

            with patch(
                "keeper_app.runtime.discover_impala_dsns",
                return_value=("Impala A", "Impala B"),
            ):
                runtime = KeeperRuntime(store, root / "keeper.db")

            with self.assertRaisesRegex(ValueError, "no está disponible"):
                runtime.select_impala_dsn("Impala C")
            self.assertIsNone(runtime.settings.profile_for_dsn("Impala C"))

    def test_automatic_recreation_executes_the_claimed_callable(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            store = SettingsStore(root / "settings.json")
            settings = store.load()
            settings.impala.dsn = "Impala A"
            settings.profile_for_dsn("Impala A", create=True)
            store.save(settings)
            runtime = KeeperRuntime(store, root / "keeper.db")

            class FakeExecutor:
                @contextmanager
                def session(self):
                    yield self

            class FakeEngine:
                def __init__(self):
                    self.executor = FakeExecutor()
                    self.calls = 0

                def recreate(self, _request):
                    self.calls += 1
                    return "job-automatic"

            class FakeCoordinator:
                @staticmethod
                def run_claimed_cycle(_table, _slot, _token, operation):
                    result = operation()
                    if callable(result):
                        raise AssertionError("se devolvió una lambda sin ejecutarla")
                    return result

            engine = FakeEngine()
            runtime._engine = lambda *_args, **_kwargs: engine
            runtime.automation_coordinator = (
                lambda *_args, **_kwargs: FakeCoordinator()
            )
            entry = CatalogEntry(
                "datos.tabla",
                "usuario",
                15,
                2.5,
                "PARQUET",
                True,
                "missing",
                "2026-09-13T10:00:00",
            )
            job_id = runtime.run_operation(
                "recreate",
                entry,
                {
                    "_automatic_recreation": True,
                    "_cycle_claim_token": "queue-1",
                    "_automatic_slots": {
                        "datos.tabla": "threshold:14:2026-09-13"
                    },
                    "_source_dsn": "Impala A",
                },
                source_dsn="Impala A",
            )
            self.assertEqual(job_id, "job-automatic")
            self.assertEqual(engine.calls, 1)


if __name__ == "__main__":
    unittest.main()
