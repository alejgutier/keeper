from __future__ import annotations

import json
import sqlite3
import threading
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional, Union

from .models import JobStatus, Operation, StepStatus


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _elapsed_seconds(started_at: Optional[str], finished_at: str) -> float:
    if not started_at:
        return 0.0
    try:
        started = datetime.fromisoformat(started_at)
        finished = datetime.fromisoformat(finished_at)
    except (TypeError, ValueError):
        return 0.0
    if started.tzinfo is None:
        started = started.replace(tzinfo=timezone.utc)
    if finished.tzinfo is None:
        finished = finished.replace(tzinfo=timezone.utc)
    return max(0.0, (finished - started).total_seconds())


class JobJournal:
    """Durable execution journal used by the terminal and recovery screens."""

    def __init__(self, path: Union[str, Path]) -> None:
        self.path = str(path)
        self._lock = threading.RLock()
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=30)
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA foreign_keys=ON")
        return connection

    def _initialize(self) -> None:
        with self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY,
                    operation TEXT NOT NULL,
                    table_name TEXT NOT NULL,
                    source_dsn TEXT NOT NULL DEFAULT '',
                    actor_user TEXT NOT NULL DEFAULT '',
                    computer_name TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL,
                    request_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    started_at TEXT,
                    finished_at TEXT,
                    duration_seconds REAL NOT NULL DEFAULT 0,
                    error TEXT
                );

                CREATE TABLE IF NOT EXISTS job_steps (
                    job_id TEXT NOT NULL,
                    step_key TEXT NOT NULL,
                    status TEXT NOT NULL,
                    sql_text TEXT,
                    started_at TEXT,
                    finished_at TEXT,
                    error TEXT,
                    PRIMARY KEY (job_id, step_key),
                    FOREIGN KEY (job_id) REFERENCES jobs(id)
                );

                CREATE TABLE IF NOT EXISTS terminal_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    job_id TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    level TEXT NOT NULL,
                    step_key TEXT NOT NULL,
                    message TEXT NOT NULL,
                    details_json TEXT NOT NULL,
                    FOREIGN KEY (job_id) REFERENCES jobs(id)
                );

                CREATE INDEX IF NOT EXISTS idx_terminal_logs_job
                    ON terminal_logs(job_id, id);

                CREATE TABLE IF NOT EXISTS recreation_recovery (
                    job_id TEXT PRIMARY KEY,
                    original_table TEXT NOT NULL,
                    working_table TEXT NOT NULL,
                    backup_table TEXT NOT NULL,
                    quarantine_table TEXT NOT NULL,
                    state TEXT NOT NULL,
                    retained_until TEXT,
                    recovery_error TEXT,
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY (job_id) REFERENCES jobs(id)
                );

                CREATE INDEX IF NOT EXISTS idx_recreation_recovery_state
                    ON recreation_recovery(state, retained_until);

                CREATE TABLE IF NOT EXISTS recreation_partitions (
                    job_id TEXT NOT NULL,
                    partition_key TEXT NOT NULL,
                    values_json TEXT NOT NULL,
                    status TEXT NOT NULL,
                    error TEXT,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (job_id, partition_key),
                    FOREIGN KEY (job_id) REFERENCES jobs(id)
                );

                CREATE INDEX IF NOT EXISTS idx_recreation_partitions_status
                    ON recreation_partitions(job_id, status);
                """
            )
            job_columns = {
                row[1] for row in connection.execute("PRAGMA table_info(jobs)")
            }
            if "actor_user" not in job_columns:
                connection.execute(
                    "ALTER TABLE jobs ADD COLUMN actor_user TEXT NOT NULL DEFAULT ''"
                )
            if "source_dsn" not in job_columns:
                connection.execute(
                    "ALTER TABLE jobs ADD COLUMN source_dsn TEXT NOT NULL DEFAULT ''"
                )
                legacy_rows = connection.execute(
                    "SELECT id, request_json FROM jobs"
                ).fetchall()
                updates = []
                for job_id, request_json in legacy_rows:
                    try:
                        request = json.loads(request_json)
                    except (TypeError, ValueError, json.JSONDecodeError):
                        continue
                    source_dsn = str(request.get("source_dsn") or "").strip()
                    if source_dsn:
                        updates.append((source_dsn, job_id))
                connection.executemany(
                    "UPDATE jobs SET source_dsn=? WHERE id=?", updates
                )
            if "computer_name" not in job_columns:
                connection.execute(
                    "ALTER TABLE jobs ADD COLUMN computer_name TEXT NOT NULL DEFAULT ''"
                )
            if "duration_seconds" not in job_columns:
                connection.execute(
                    "ALTER TABLE jobs ADD COLUMN duration_seconds REAL NOT NULL DEFAULT 0"
                )
                rows = connection.execute(
                    "SELECT id, started_at, finished_at FROM jobs "
                    "WHERE started_at IS NOT NULL AND finished_at IS NOT NULL"
                ).fetchall()
                connection.executemany(
                    "UPDATE jobs SET duration_seconds=? WHERE id=?",
                    (
                        (_elapsed_seconds(row[1], row[2]), row[0])
                        for row in rows
                    ),
                )
            connection.execute("DROP INDEX IF EXISTS idx_jobs_filters")
            connection.execute(
                "CREATE INDEX idx_jobs_filters "
                "ON jobs(source_dsn, actor_user, computer_name, operation, status, created_at)"
            )

    def start_job(
        self,
        job_id: str,
        operation: Operation,
        table_name: str,
        request: Mapping[str, Any],
        *,
        actor_user: str = "",
        computer_name: str = "",
    ) -> None:
        timestamp = _now()
        with self._lock, self._connect() as connection:
            connection.execute(
                """
                INSERT INTO jobs(
                    id, operation, table_name, source_dsn, actor_user, computer_name,
                    status, request_json, created_at, started_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    job_id,
                    operation.value,
                    table_name,
                    str(request.get("source_dsn") or "").strip(),
                    actor_user,
                    computer_name,
                    JobStatus.RUNNING.value,
                    json.dumps(request, ensure_ascii=False, default=str),
                    timestamp,
                    timestamp,
                ),
            )

    def start_step(self, job_id: str, step_key: str, sql: Optional[str] = None) -> None:
        with self._lock, self._connect() as connection:
            connection.execute(
                """
                INSERT INTO job_steps(job_id, step_key, status, sql_text, started_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(job_id, step_key) DO UPDATE SET
                    status=excluded.status,
                    sql_text=excluded.sql_text,
                    started_at=excluded.started_at,
                    finished_at=NULL,
                    error=NULL
                """,
                (job_id, step_key, StepStatus.RUNNING.value, sql, _now()),
            )

    def finish_step(self, job_id: str, step_key: str, error: Optional[str] = None) -> None:
        status = StepStatus.FAILED if error else StepStatus.SUCCEEDED
        with self._lock, self._connect() as connection:
            connection.execute(
                """
                UPDATE job_steps
                SET status=?, finished_at=?, error=?
                WHERE job_id=? AND step_key=?
                """,
                (status.value, _now(), error, job_id, step_key),
            )

    def log(
        self,
        job_id: str,
        level: str,
        step_key: str,
        message: str,
        details: Optional[Mapping[str, Any]] = None,
    ) -> None:
        with self._lock, self._connect() as connection:
            connection.execute(
                """
                INSERT INTO terminal_logs(
                    job_id, created_at, level, step_key, message, details_json
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    job_id,
                    _now(),
                    level,
                    step_key,
                    message,
                    json.dumps(details or {}, ensure_ascii=False, default=str),
                ),
            )

    def finish_job(
        self,
        job_id: str,
        error: Optional[str] = None,
        *,
        status: Optional[JobStatus] = None,
    ) -> None:
        final_status = status or (JobStatus.FAILED if error else JobStatus.SUCCEEDED)
        finished_at = _now()
        with self._lock, self._connect() as connection:
            row = connection.execute(
                "SELECT status, started_at, duration_seconds FROM jobs WHERE id=?",
                (job_id,),
            ).fetchone()
            if row is None:
                return
            accumulated = float(row[2] or 0.0)
            if row[0] == JobStatus.RUNNING.value:
                accumulated += _elapsed_seconds(row[1], finished_at)
            connection.execute(
                "UPDATE jobs SET status=?, finished_at=?, duration_seconds=?, error=? "
                "WHERE id=?",
                (final_status.value, finished_at, accumulated, error, job_id),
            )

    def resume_job(self, job_id: str) -> None:
        with self._lock, self._connect() as connection:
            connection.execute(
                """
                UPDATE jobs SET status=?, started_at=?, finished_at=NULL, error=NULL
                WHERE id=?
                """,
                (JobStatus.RUNNING.value, _now(), job_id),
            )

    def register_recreation(
        self,
        job_id: str,
        original_table: str,
        working_table: str,
        backup_table: str,
        quarantine_table: str,
        state: str,
    ) -> None:
        with self._lock, self._connect() as connection:
            connection.execute(
                """
                INSERT INTO recreation_recovery(
                    job_id, original_table, working_table, backup_table,
                    quarantine_table, state, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(job_id) DO UPDATE SET
                    original_table=excluded.original_table,
                    working_table=excluded.working_table,
                    backup_table=excluded.backup_table,
                    quarantine_table=excluded.quarantine_table,
                    state=excluded.state,
                    updated_at=excluded.updated_at
                """,
                (
                    job_id,
                    original_table,
                    working_table,
                    backup_table,
                    quarantine_table,
                    state,
                    _now(),
                ),
            )

    def update_recreation(
        self,
        job_id: str,
        state: str,
        *,
        retained_until: Optional[str] = None,
        error: Optional[str] = None,
    ) -> None:
        with self._lock, self._connect() as connection:
            connection.execute(
                """
                UPDATE recreation_recovery
                SET state=?, retained_until=COALESCE(?, retained_until),
                    recovery_error=?, updated_at=?
                WHERE job_id=?
                """,
                (state, retained_until, error, _now(), job_id),
            )

    def recreation_for_job(self, job_id: str) -> Optional[dict[str, Any]]:
        with self._connect() as connection:
            connection.row_factory = sqlite3.Row
            row = connection.execute(
                "SELECT * FROM recreation_recovery WHERE job_id=?",
                (job_id,),
            ).fetchone()
        return dict(row) if row else None

    def register_recreation_partitions(
        self,
        job_id: str,
        partitions: list[tuple[str, Mapping[str, Any]]],
    ) -> None:
        """Persist the partition manifest without erasing completed checkpoints."""

        timestamp = _now()
        rows = [
            (
                job_id,
                partition_key,
                json.dumps(values, ensure_ascii=False, default=str, sort_keys=True),
                StepStatus.PENDING.value,
                timestamp,
            )
            for partition_key, values in partitions
        ]
        if not rows:
            return
        with self._lock, self._connect() as connection:
            connection.executemany(
                """
                INSERT INTO recreation_partitions(
                    job_id, partition_key, values_json, status, updated_at
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(job_id, partition_key) DO NOTHING
                """,
                rows,
            )

    def start_recreation_partition(self, job_id: str, partition_key: str) -> None:
        with self._lock, self._connect() as connection:
            connection.execute(
                """
                UPDATE recreation_partitions
                SET status=?, error=NULL, updated_at=?
                WHERE job_id=? AND partition_key=?
                """,
                (StepStatus.RUNNING.value, _now(), job_id, partition_key),
            )

    def finish_recreation_partition(
        self,
        job_id: str,
        partition_key: str,
        error: Optional[str] = None,
    ) -> None:
        status = StepStatus.FAILED if error else StepStatus.SUCCEEDED
        with self._lock, self._connect() as connection:
            connection.execute(
                """
                UPDATE recreation_partitions
                SET status=?, error=?, updated_at=?
                WHERE job_id=? AND partition_key=?
                """,
                (status.value, error, _now(), job_id, partition_key),
            )

    def completed_recreation_partition_keys(self, job_id: str) -> set[str]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT partition_key FROM recreation_partitions
                WHERE job_id=? AND status=?
                """,
                (job_id, StepStatus.SUCCEEDED.value),
            ).fetchall()
        return {str(row[0]) for row in rows}

    def reset_recreation_partitions(self, job_id: str) -> None:
        """Force a clean replay when the final aggregate validation fails."""

        with self._lock, self._connect() as connection:
            connection.execute(
                """
                UPDATE recreation_partitions
                SET status=?, error=NULL, updated_at=?
                WHERE job_id=?
                """,
                (StepStatus.PENDING.value, _now(), job_id),
            )

    def recreation_partitions(self, job_id: str) -> list[dict[str, Any]]:
        with self._connect() as connection:
            connection.row_factory = sqlite3.Row
            rows = connection.execute(
                """
                SELECT partition_key, values_json, status, error, updated_at
                FROM recreation_partitions WHERE job_id=? ORDER BY partition_key
                """,
                (job_id,),
            ).fetchall()
        values: list[dict[str, Any]] = []
        for row in rows:
            value = dict(row)
            value["values"] = json.loads(value.pop("values_json"))
            values.append(value)
        return values

    def recoverable_recreations(
        self,
        *,
        include_manual: bool = True,
    ) -> list[dict[str, Any]]:
        with self._connect() as connection:
            connection.row_factory = sqlite3.Row
            rows = connection.execute(
                """
                SELECT j.id, j.table_name, j.status, j.request_json,
                       r.original_table, r.working_table, r.backup_table,
                       r.quarantine_table, r.state, r.recovery_error, r.updated_at
                FROM jobs j
                INNER JOIN recreation_recovery r ON r.job_id = j.id
                WHERE j.operation=? AND j.status IN (?, ?)
                      AND r.state NOT IN (?, ?, ?, ?)
                ORDER BY j.created_at
                """,
                (
                    Operation.RECREATE.value,
                    JobStatus.INTERRUPTED.value,
                    JobStatus.RECOVERY_REQUIRED.value,
                    "completed",
                    "rolled_back",
                    "aborted",
                    "dismissed",
                ),
            ).fetchall()
        values = []
        for row in rows:
            value = dict(row)
            value["request"] = json.loads(value.pop("request_json"))
            if not include_manual and value["state"] == "manual_review":
                continue
            values.append(value)
        return values

    def dismiss_recoverable_recreations(
        self,
        job_ids: Iterable[str] = (),
    ) -> tuple[str, ...]:
        """Cancel selected local recovery records without executing Impala SQL.

        This deliberately archives only jobs already marked interrupted or as
        requiring recovery. Physical assets are left untouched and the action
        remains visible in the audit log.
        """

        requested = {str(value).strip() for value in job_ids if str(value).strip()}
        timestamp = _now()
        reason = (
            "Recuperación descartada por el usuario; no se ejecutó ninguna "
            "acción en Impala"
        )
        with self._lock, self._connect() as connection:
            rows = connection.execute(
                """
                SELECT j.id
                FROM jobs j
                INNER JOIN recreation_recovery r ON r.job_id = j.id
                WHERE j.operation=? AND j.status IN (?, ?)
                      AND r.state NOT IN (?, ?, ?, ?)
                ORDER BY j.created_at
                """,
                (
                    Operation.RECREATE.value,
                    JobStatus.INTERRUPTED.value,
                    JobStatus.RECOVERY_REQUIRED.value,
                    "completed",
                    "rolled_back",
                    "aborted",
                    "dismissed",
                ),
            ).fetchall()
            selected = tuple(
                str(row[0])
                for row in rows
                if not requested or str(row[0]) in requested
            )
            if not selected:
                return ()
            connection.executemany(
                """
                UPDATE recreation_recovery
                SET state=?, recovery_error=?, updated_at=?
                WHERE job_id=?
                """,
                (
                    ("dismissed", reason, timestamp, job_id)
                    for job_id in selected
                ),
            )
            connection.executemany(
                """
                UPDATE jobs
                SET status=?, finished_at=?, error=?
                WHERE id=?
                """,
                (
                    (JobStatus.CANCELED.value, timestamp, reason, job_id)
                    for job_id in selected
                ),
            )
            connection.executemany(
                """
                INSERT INTO terminal_logs(
                    job_id, created_at, level, step_key, message, details_json
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    (
                        job_id,
                        timestamp,
                        "WARNING",
                        "recovery_dismissed",
                        reason,
                        json.dumps(
                            {"action": "user_dismissed_recovery"},
                            ensure_ascii=False,
                        ),
                    )
                    for job_id in selected
                ),
            )
        return selected

    def get_job(self, job_id: str) -> Optional[dict[str, Any]]:
        with self._connect() as connection:
            connection.row_factory = sqlite3.Row
            row = connection.execute(
                "SELECT * FROM jobs WHERE id=?",
                (job_id,),
            ).fetchone()
        if not row:
            return None
        value = dict(row)
        value["request"] = json.loads(value.pop("request_json"))
        return value

    def automatic_recreation_for_slot(
        self,
        table_name: str,
        source_dsn: str,
        schedule_slot: str,
    ) -> Optional[dict[str, Any]]:
        """Return durable proof that one automatic due cycle reached the engine."""
        if not schedule_slot:
            return None
        with self._connect() as connection:
            connection.row_factory = sqlite3.Row
            rows = connection.execute(
                """
                SELECT * FROM jobs
                WHERE operation=? AND table_name=? COLLATE NOCASE
                  AND source_dsn=? COLLATE NOCASE
                ORDER BY created_at DESC LIMIT 50
                """,
                (Operation.RECREATE.value, table_name, source_dsn.strip()),
            ).fetchall()
        expected_dsn = source_dsn.strip().casefold()
        for row in rows:
            value = dict(row)
            request = json.loads(value.pop("request_json"))
            if request.get("request_source") != "automatic":
                continue
            if str(request.get("schedule_slot") or "") != schedule_slot:
                continue
            if str(request.get("source_dsn") or "").strip().casefold() != expected_dsn:
                continue
            value["request"] = request
            return value
        return None

    def latest_automatic_recreations(
        self,
        source_dsn: str,
        limit: int = 2000,
    ) -> dict[str, dict[str, Any]]:
        """Return the latest auditable automatic recreation for each table."""
        with self._connect() as connection:
            connection.row_factory = sqlite3.Row
            rows = connection.execute(
                """
                SELECT * FROM jobs
                WHERE operation=? AND source_dsn=? COLLATE NOCASE
                ORDER BY created_at DESC LIMIT ?
                """,
                (
                    Operation.RECREATE.value,
                    source_dsn.strip(),
                    max(1, int(limit)),
                ),
            ).fetchall()
        expected_dsn = source_dsn.strip().casefold()
        latest: dict[str, dict[str, Any]] = {}
        for row in rows:
            value = dict(row)
            request = json.loads(value.pop("request_json"))
            if request.get("request_source") != "automatic":
                continue
            if str(request.get("source_dsn") or "").strip().casefold() != expected_dsn:
                continue
            key = str(value.get("table_name") or "").casefold()
            if not key or key in latest:
                continue
            value["request"] = request
            latest[key] = value
        return latest

    def expired_recreation_backups(
        self,
        now: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        cutoff = now or _now()
        with self._connect() as connection:
            connection.row_factory = sqlite3.Row
            rows = connection.execute(
                """
                SELECT j.id, j.table_name, j.request_json,
                       r.original_table, r.working_table,
                       r.backup_table, r.quarantine_table, r.state,
                       r.retained_until
                FROM jobs j
                INNER JOIN recreation_recovery r ON r.job_id = j.id
                WHERE j.operation=? AND j.status=? AND r.state=?
                      AND r.retained_until IS NOT NULL AND r.retained_until<=?
                ORDER BY r.retained_until
                """,
                (
                    Operation.RECREATE.value,
                    JobStatus.SUCCEEDED.value,
                    "completed",
                    cutoff,
                ),
            ).fetchall()
        values = []
        for row in rows:
            value = dict(row)
            value["request"] = json.loads(value.pop("request_json"))
            values.append(value)
        return values

    def mark_running_as_interrupted(
        self,
        active_job_ids=(),
        active_scopes=(),
    ) -> int:
        """Close only jobs that are not protected by a live queue lease."""

        finished_at = _now()
        protected_ids = {str(value) for value in active_job_ids if str(value)}
        protected_scopes = {
            (str(dsn).casefold(), str(table).casefold())
            for dsn, table in active_scopes
        }
        with self._lock, self._connect() as connection:
            rows = connection.execute(
                "SELECT id, source_dsn, table_name, started_at, duration_seconds "
                "FROM jobs WHERE status=?",
                (JobStatus.RUNNING.value,),
            ).fetchall()
            interrupted = [
                row
                for row in rows
                if row[0] not in protected_ids
                and (str(row[1]).casefold(), str(row[2]).casefold())
                not in protected_scopes
            ]
            connection.executemany(
                "UPDATE jobs SET status=?, finished_at=?, duration_seconds=? WHERE id=?",
                (
                    (
                        JobStatus.INTERRUPTED.value,
                        finished_at,
                        float(row[4] or 0.0)
                        + _elapsed_seconds(row[3], finished_at),
                        row[0],
                    )
                    for row in interrupted
                ),
            )
            return len(interrupted)

    def logs_for_job(self, job_id: str) -> list[dict[str, Any]]:
        with self._connect() as connection:
            connection.row_factory = sqlite3.Row
            rows = connection.execute(
                """
                SELECT created_at, level, step_key, message, details_json
                FROM terminal_logs WHERE job_id=? ORDER BY id
                """,
                (job_id,),
            ).fetchall()
        return [
            {
                "created_at": row["created_at"],
                "level": row["level"],
                "step": row["step_key"],
                "message": row["message"],
                "details": json.loads(row["details_json"]),
            }
            for row in rows
        ]

    def list_jobs(
        self,
        limit: int = 250,
        *,
        actor_user: str = "",
        computer_name: str = "",
        operation: str = "",
        status: str = "",
        source_dsn: str = "",
        table_query: str = "",
        date_from: str = "",
        date_to: str = "",
        job_id: str = "",
    ) -> list[dict[str, Any]]:
        filters = []
        parameters: list[Any] = []
        if job_id:
            filters.append("id=?")
            parameters.append(job_id)
        if actor_user:
            filters.append("actor_user=? COLLATE NOCASE")
            parameters.append(actor_user)
        if computer_name:
            filters.append("computer_name=? COLLATE NOCASE")
            parameters.append(computer_name)
        if operation:
            filters.append("operation=?")
            parameters.append(operation)
        if status:
            filters.append("status=?")
            parameters.append(status)
        if source_dsn:
            filters.append("source_dsn=? COLLATE NOCASE")
            parameters.append(source_dsn)
        if table_query:
            filters.append("table_name LIKE ? COLLATE NOCASE")
            parameters.append("%{}%".format(table_query))
        if date_from:
            date.fromisoformat(date_from)
            filters.append("created_at>=?")
            parameters.append(date_from)
        if date_to:
            upper = date.fromisoformat(date_to) + timedelta(days=1)
            filters.append("created_at<?")
            parameters.append(upper.isoformat())
        where = " WHERE " + " AND ".join(filters) if filters else ""
        parameters.append(max(1, int(limit)))
        with self._connect() as connection:
            connection.row_factory = sqlite3.Row
            rows = connection.execute(
                "SELECT id, operation, table_name, source_dsn, actor_user, computer_name, "
                "status, created_at, started_at, finished_at, duration_seconds, error "
                "FROM jobs{} ORDER BY created_at DESC LIMIT ?".format(where),
                tuple(parameters),
            ).fetchall()
        return [dict(row) for row in rows]

    def filter_values(self, column: str) -> tuple[str, ...]:
        allowed = {
            "source_dsn",
            "actor_user",
            "computer_name",
            "operation",
            "status",
        }
        if column not in allowed:
            raise ValueError("Filtro de historial no permitido")
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT DISTINCT {} FROM jobs WHERE {}<>'' "
                "ORDER BY {} COLLATE NOCASE".format(column, column, column)
            ).fetchall()
        return tuple(str(row[0]) for row in rows)

    def recent_logs(self, limit: int = 500) -> list[dict[str, Any]]:
        with self._connect() as connection:
            connection.row_factory = sqlite3.Row
            rows = connection.execute(
                """
                SELECT job_id, created_at, level, step_key, message, details_json
                FROM terminal_logs ORDER BY id DESC LIMIT ?
                """,
                (max(1, int(limit)),),
            ).fetchall()
        return [
            {
                "job_id": row["job_id"],
                "created_at": row["created_at"],
                "level": row["level"],
                "step": row["step_key"],
                "message": row["message"],
                "details": json.loads(row["details_json"]),
            }
            for row in reversed(rows)
        ]
