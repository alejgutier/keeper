import unittest
from datetime import date, datetime

from keeper_app.scheduling import (
    catalog_measurement_age_days,
    catalog_refresh_due,
    catalog_slot_completion_at,
)


class CatalogSchedulingTests(unittest.TestCase):
    def test_catalog_age_uses_measurement_day_and_rejects_invalid_dates(self):
        today = date(2026, 11, 30)
        self.assertEqual(catalog_measurement_age_days("2026-11-28T01:00:00Z", today), 2)
        self.assertIsNone(catalog_measurement_age_days("2026-12-01", today))
        self.assertIsNone(catalog_measurement_age_days("", today))

    def test_unchanged_catalog_completes_the_scheduled_slot(self):
        refresh = {
            "status": "unchanged",
            "loaded_at": "2026-09-13T15:00:00-05:00",
            "checked_at": "2026-09-14T15:00:30-05:00",
        }

        self.assertFalse(
            catalog_refresh_due(
                datetime(2026, 9, 14, 15, 11),
                ["10:00", "15:00"],
                catalog_slot_completion_at(refresh),
                datetime(2026, 9, 14, 15, 0, 30),
            )
        )

    def test_real_catalog_failure_retries_after_the_backoff(self):
        refresh = {
            "status": "unavailable",
            "loaded_at": "2026-09-13T15:00:00-05:00",
            "checked_at": "2026-09-14T15:00:30-05:00",
        }
        completed_at = catalog_slot_completion_at(refresh)

        self.assertFalse(
            catalog_refresh_due(
                datetime(2026, 9, 14, 15, 9),
                ["10:00", "15:00"],
                completed_at,
                datetime(2026, 9, 14, 15, 0, 30),
            )
        )
        self.assertTrue(
            catalog_refresh_due(
                datetime(2026, 9, 14, 15, 11),
                ["10:00", "15:00"],
                completed_at,
                datetime(2026, 9, 14, 15, 0, 30),
            )
        )

    def test_successful_check_does_not_hide_the_next_scheduled_slot(self):
        self.assertTrue(
            catalog_refresh_due(
                datetime(2026, 9, 15, 10, 0),
                ["10:00", "15:00"],
                "2026-09-14T15:00:30-05:00",
                datetime(2026, 9, 14, 15, 0, 30),
            )
        )


if __name__ == "__main__":
    unittest.main()
