import tempfile
import unittest
from pathlib import Path

from keeper_app.config import SettingsStore
from keeper_app.runtime import KeeperRuntime
from keeper_engine import JobJournal
from keeper_engine.models import JobStatus, Operation, RecreateState


class JournalLeaseTests(unittest.TestCase):
    def test_dismissal_requires_a_job_id_and_respects_the_original_dsn(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            runtime = KeeperRuntime(
                SettingsStore(root / "settings.json"), root / "keeper.db",
                discover_dsns=False,
            )
            for job_id, dsn in (("recover-a", "DSN A"), ("recover-b", "DSN B")):
                runtime.journal.start_job(
                    job_id, Operation.RECREATE, "datos.tabla", {"source_dsn": dsn}
                )
                runtime.journal.register_recreation(
                    job_id, "datos.tabla", "tmp.nueva", "tmp.backup", "tmp.cuarentena",
                    RecreateState.STAGING.value,
                )
                runtime.journal.finish_job(
                    job_id, "Interrumpido", status=JobStatus.RECOVERY_REQUIRED
                )
            self.assertEqual(runtime.dismiss_pending_recoveries(()), [])
            self.assertEqual(
                [item["id"] for item in runtime.dismiss_pending_recoveries(("recover-a",))],
                ["recover-a"],
            )
            self.assertEqual(
                [item["id"] for item in runtime.pending_recoveries()], ["recover-b"]
            )

    def test_live_queue_scope_is_not_marked_interrupted_by_second_process(self):
        with tempfile.TemporaryDirectory() as directory:
            journal = JobJournal(Path(directory) / "keeper.db")
            journal.start_job(
                "job-live",
                Operation.RECREATE,
                "datos.tabla",
                {"source_dsn": "DSN A"},
            )
            journal.start_job(
                "job-orphan",
                Operation.RECREATE,
                "datos.otra",
                {"source_dsn": "DSN A"},
            )
            changed = journal.mark_running_as_interrupted(
                active_scopes={("dsn a", "datos.tabla")}
            )
            self.assertEqual(changed, 1)
            self.assertEqual(journal.get_job("job-live")["status"], "running")
            self.assertEqual(
                journal.get_job("job-orphan")["status"], "interrupted"
            )

    def test_dismissed_recovery_is_audited_and_no_longer_retried(self):
        with tempfile.TemporaryDirectory() as directory:
            journal = JobJournal(Path(directory) / "keeper.db")
            journal.start_job(
                "job-obsolete",
                Operation.RECREATE,
                "datos.tabla",
                {"source_dsn": "DSN A"},
            )
            journal.register_recreation(
                "job-obsolete",
                "datos.tabla",
                "datos.__keeper_work",
                "datos.__keeper_backup",
                "datos.__keeper_quarantine",
                RecreateState.STAGING.value,
            )
            journal.finish_job(
                "job-obsolete",
                "interrumpido",
                status=JobStatus.RECOVERY_REQUIRED,
            )

            dismissed = journal.dismiss_recoverable_recreations(
                ("job-obsolete",)
            )

            self.assertEqual(dismissed, ("job-obsolete",))
            self.assertEqual(journal.recoverable_recreations(), [])
            self.assertEqual(
                journal.get_job("job-obsolete")["status"], "canceled"
            )
            self.assertEqual(
                journal.recreation_for_job("job-obsolete")["state"],
                "dismissed",
            )
            logs = journal.logs_for_job("job-obsolete")
            self.assertEqual(logs[-1]["step"], "recovery_dismissed")


if __name__ == "__main__":
    unittest.main()
