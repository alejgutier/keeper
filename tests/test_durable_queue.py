import sqlite3
import tempfile
import unittest
from pathlib import Path

from keeper_app.queueing import OperationQueue
from keeper_engine import CatalogEntry


def entry(name="datos.tabla"):
    return CatalogEntry(
        name,
        "usuario",
        15,
        2.5,
        "PARQUET",
        True,
        "missing",
        "2026-09-13T10:00:00",
    )


class DurableQueueTests(unittest.TestCase):
    def test_two_processes_cannot_claim_the_same_table(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "keeper.db"
            first = OperationQueue(path, worker_id="pc-a", lease_seconds=60)
            second = OperationQueue(path, worker_id="pc-b", lease_seconds=60)
            queued = first.enqueue(
                "recreate",
                [entry()],
                {
                    "_automatic_recreation": True,
                    "_automatic_slots": {
                        "datos.tabla": "threshold:14:2026-09-13"
                    },
                },
                source_dsn="DSN A",
            )
            self.assertEqual(len(queued.items), 1)
            self.assertEqual(
                queued.items[0].options["_cycle_claim_token"],
                queued.items[0].queue_id,
            )
            self.assertFalse(
                second.enqueue("recreate", [entry()], source_dsn="DSN A").items
            )
            claimed = first.take_available(2, operation_limits={"recreate": 1})
            self.assertEqual(len(claimed), 1)
            self.assertFalse(second.take_available(2))
            first.mark_succeeded(claimed[0].queue_id, "job-1")
            self.assertEqual(first.item(claimed[0].queue_id).status, "succeeded")

    def test_expired_worker_lease_returns_job_to_pending(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "keeper.db"
            first = OperationQueue(path, worker_id="pc-a", lease_seconds=60)
            queued = first.enqueue("stats_full", [entry()], source_dsn="DSN A")
            claimed = first.take_available(1)
            self.assertEqual(len(claimed), 1)
            with sqlite3.connect(str(path)) as connection:
                connection.execute(
                    "UPDATE operation_queue SET lease_until='2000-01-01T00:00:00+00:00' "
                    "WHERE queue_id=?",
                    (queued.items[0].queue_id,),
                )
            second = OperationQueue(path, worker_id="pc-b", lease_seconds=60)
            self.assertEqual(second.requeue_expired(), 1)
            reclaimed = second.take_available(1)
            self.assertEqual(len(reclaimed), 1)
            self.assertEqual(reclaimed[0].worker_id, "pc-b")
            self.assertEqual(reclaimed[0].attempt, 2)

    def test_each_dsn_keeps_its_own_parallel_limit(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "keeper.db"
            queue = OperationQueue(path, worker_id="keeper-app")
            queue.enqueue("recreate", [entry("datos.a1")], source_dsn="DSN A")
            queue.enqueue("recreate", [entry("datos.a2")], source_dsn="DSN A")
            queue.enqueue("recreate", [entry("datos.b1")], source_dsn="DSN B")
            claimed = queue.take_available(
                4,
                operation_limits={"recreate": 4},
                dsn_limits={
                    "dsn a": {"total": 1, "recreate": 1},
                    "dsn b": {"total": 2, "recreate": 2},
                },
            )
            self.assertEqual(
                {(item.source_dsn, item.entry.table_name) for item in claimed},
                {("DSN A", "datos.a1"), ("DSN B", "datos.b1")},
            )

    def test_disabled_or_missing_dsn_stays_pending(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "keeper.db"
            queue = OperationQueue(path, worker_id="keeper-app")
            queued = queue.enqueue(
                "recreate", [entry("datos.bloqueada")], source_dsn="DSN OFF"
            ).items[0]
            self.assertFalse(queue.take_available(2, allowed_dsns=("DSN A",)))
            self.assertEqual(queue.item(queued.queue_id).status, "pending")
            self.assertEqual(
                len(queue.take_available(2, allowed_dsns=("dsn off",))), 1
            )

    def test_catalog_gate_holds_automatic_jobs_by_dsn_and_owner(self):
        with tempfile.TemporaryDirectory() as directory:
            queue = OperationQueue(Path(directory) / "keeper.db")
            automatic = {"_automatic_recreation": True}
            old = queue.enqueue(
                "recreate", [entry("datos.a")], automatic, source_dsn="DSN A"
            ).items[0]
            fresh = queue.enqueue(
                "recreate", [entry("datos.b")], automatic, source_dsn="DSN B"
            ).items[0]
            manual = queue.enqueue(
                "recreate", [entry("datos.manual")], source_dsn="DSN A"
            ).items[0]
            claimed = queue.take_available(
                3, fresh_automatic_scopes={("dsn a", "otro"), ("dsn b", "usuario")}
            )
            self.assertEqual(
                {item.queue_id for item in claimed}, {fresh.queue_id, manual.queue_id}
            )
            self.assertEqual(queue.item(old.queue_id).status, "pending")
            self.assertEqual(
                [item.queue_id for item in queue.take_available(
                    3, fresh_automatic_scopes={("dsn a", "usuario")}
                )],
                [old.queue_id],
            )


if __name__ == "__main__":
    unittest.main()
