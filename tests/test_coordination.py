import re
import unittest
from datetime import datetime, timedelta, timezone

from keeper_app.coordination import (
    CycleOwnedElsewhereError,
    ImpalaAutomationCoordinator,
)
from keeper_engine import QueryResult


class FakeImpalaExecutor:
    def __init__(self):
        self.tables = {}
        self.ledger_rows = []

    @staticmethod
    def _name(sql):
        match = re.search(r"`([^`]+)`\.`([^`]+)`", sql)
        if not match:
            raise AssertionError(sql)
        return "{}.{}".format(match.group(1), match.group(2))

    @staticmethod
    def _properties(sql):
        return {
            key: value.replace("''", "'")
            for key, value in re.findall(
                r"'([^']+)'\s*=\s*'((?:''|[^'])*)'", sql
            )
        }

    def execute(self, sql, parameters=()):
        del parameters
        name = self._name(sql)
        if sql.startswith("CREATE TABLE"):
            if name in self.tables:
                raise RuntimeError("already exists")
            self.tables[name] = self._properties(sql)
        elif sql.startswith("ALTER TABLE"):
            self.tables[name].update(self._properties(sql))
        elif sql.startswith("DROP TABLE"):
            self.tables.pop(name, None)
        elif sql.startswith("INSERT INTO"):
            values = [
                value.replace("''", "'")
                for value in re.findall(r"'((?:''|[^'])*)'", sql)
            ]
            self.ledger_rows.append(values)
        else:
            raise AssertionError(sql)

    execute_fresh = execute

    def query(self, sql, parameters=()):
        del parameters
        if sql.startswith("SELECT job_id"):
            cycle_key = re.search(r"cycle_key='([^']+)'", sql).group(1)
            rows = [row for row in self.ledger_rows if row[0] == cycle_key and row[3] == "succeeded"]
            return QueryResult(("job_id",), ((rows[-1][8],),) if rows else ())
        if sql.startswith("SHOW TABLES"):
            database = re.search(r"IN `([^`]+)`", sql).group(1)
            table = re.search(r"LIKE '([^']+)'", sql).group(1)
            name = "{}.{}".format(database, table)
            rows = ((table,),) if name in self.tables else ()
            return QueryResult(("name",), rows)
        name = self._name(sql)
        if name not in self.tables:
            raise RuntimeError("missing")
        if sql.startswith("SHOW TBLPROPERTIES"):
            return QueryResult(
                ("key", "value"), tuple(self.tables[name].items())
            )
        return QueryResult((), ())

    query_fresh = query


def coordinator(executor, instance):
    return ImpalaAutomationCoordinator(
        executor,
        "proceso",
        instance_id=instance,
        actor_user=instance,
        computer_name=instance,
    )


class CoordinationTests(unittest.TestCase):
    def test_scheduler_has_one_live_owner_and_can_fail_over(self):
        executor = FakeImpalaExecutor()
        first = coordinator(executor, "pc-a")
        second = coordinator(executor, "pc-b")
        self.assertTrue(first.try_acquire_scheduler("DSN|catalogo"))
        self.assertFalse(second.try_acquire_scheduler("DSN|catalogo"))
        marker = next(
            name for name in executor.tables if "__keeper_scheduler_" in name
        )
        executor.tables[marker]["keeper.lease_until"] = (
            datetime.now(timezone.utc) - timedelta(seconds=1)
        ).isoformat()
        self.assertTrue(second.try_acquire_scheduler("DSN|catalogo"))

    def test_completed_cycle_is_idempotent_across_computers(self):
        executor = FakeImpalaExecutor()
        first = coordinator(executor, "pc-a")
        second = coordinator(executor, "pc-b")
        calls = []
        result = first.run_claimed_cycle(
            "datos.tabla",
            "threshold:14:2026-09-13",
            "token-a",
            lambda: calls.append("executed") or "job-1",
        )
        self.assertEqual(result, "job-1")
        duplicate = second.run_claimed_cycle(
            "datos.tabla",
            "threshold:14:2026-09-13",
            "token-b",
            lambda: calls.append("duplicated") or "job-2",
        )
        self.assertEqual(duplicate, "job-1")
        self.assertEqual(calls, ["executed"])

    def test_live_cycle_rejects_a_second_owner(self):
        executor = FakeImpalaExecutor()
        first = coordinator(executor, "pc-a")
        second = coordinator(executor, "pc-b")
        self.assertTrue(
            first.claim_cycle("datos.tabla", "date:2026-09-13", "token-a").acquired
        )
        with self.assertRaises(CycleOwnedElsewhereError):
            second.run_claimed_cycle(
                "datos.tabla",
                "date:2026-09-13",
                "token-b",
                lambda: "job-2",
            )

    def test_failed_cycle_can_only_be_retried_with_original_token(self):
        executor = FakeImpalaExecutor()
        first = coordinator(executor, "pc-a")
        second = coordinator(executor, "pc-b")
        with self.assertRaisesRegex(RuntimeError, "copy failed"):
            first.run_claimed_cycle(
                "datos.tabla",
                "date:2026-09-14",
                "token-a",
                lambda: (_ for _ in ()).throw(RuntimeError("copy failed")),
            )
        with self.assertRaises(CycleOwnedElsewhereError):
            second.run_claimed_cycle(
                "datos.tabla",
                "date:2026-09-14",
                "token-b",
                lambda: "job-2",
            )
        self.assertEqual(
            first.run_claimed_cycle(
                "datos.tabla",
                "date:2026-09-14",
                "token-a",
                lambda: "job-1",
            ),
            "job-1",
        )


if __name__ == "__main__":
    unittest.main()
