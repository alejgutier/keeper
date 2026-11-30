import unittest

from keeper_app.config import ReminderRule, ReminderSettings
from keeper_app.reminders import ReminderEvaluator
from keeper_engine import CatalogEntry


def _entry(name: str, age_days: int) -> CatalogEntry:
    return CatalogEntry(
        table_name="datos.{}".format(name),
        owner="usuario",
        age_days=age_days,
        size_gb=1.0,
        file_format="PARQUET",
        is_partitioned=True,
        stats_state="current",
        measured_at="2026-09-14",
    )


class ReminderWatchTests(unittest.TestCase):
    def test_watchlist_ignores_low_age_from_scheduled_reminder_rules(self):
        settings = ReminderSettings(
            rules=[
                ReminderRule(
                    trigger_type="weekly",
                    follow_risk_window=False,
                    minimum_age_days=1,
                )
            ]
        )
        evaluator = ReminderEvaluator(settings, 14, 15)

        visible = evaluator.watch_candidates(
            (_entry("gestionada", 4), _entry("proxima", 10), _entry("riesgo", 14))
        )

        self.assertEqual(
            [risk.entry.table_name for risk in visible],
            ["datos.riesgo", "datos.proxima"],
        )

    def test_watchlist_respects_a_risk_threshold_below_ten_days(self):
        evaluator = ReminderEvaluator(ReminderSettings(), 7, 8)

        visible = evaluator.watch_candidates(
            (_entry("sana", 6), _entry("riesgo", 7))
        )

        self.assertEqual(
            [risk.entry.table_name for risk in visible],
            ["datos.riesgo"],
        )


if __name__ == "__main__":
    unittest.main()
