from __future__ import annotations

import json
import os
import sqlite3
import threading
import uuid
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple, Union

from keeper_engine import CatalogEntry, timeline_stage_total


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _lease_deadline(seconds: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat()


ACTIVE_STATES = {"pending", "running", "canceling"}
FINAL_STATES = {"succeeded", "failed", "canceled"}


@dataclass
class QueueItem:
    queue_id: str
    batch_id: str
    operation: str
    entry: CatalogEntry
    source_dsn: str
    options: Dict[str, Any]
    status: str = "pending"
    enqueued_at: str = field(default_factory=_now)
    started_at: str = ""
    finished_at: str = ""
    job_id: str = ""
    error: str = ""
    attempt: int = 1
    retry_of: str = ""
    stage_current: int = 0
    stage_total: int = 0
    stage_label: str = "En espera"
    worker_id: str = ""
    lease_until: str = ""

    @property
    def progress_percent(self) -> int:
        if self.status == "succeeded":
            return 100
        if self.stage_total <= 0:
            return 0
        return max(0, min(99, int(self.stage_current * 100 / self.stage_total)))


@dataclass(frozen=True)
class EnqueueResult:
    items: Tuple[QueueItem, ...]
    duplicates: Tuple[str, ...]


class OperationQueue:
    """Durable multi-process queue with atomic claims and renewable leases.

    Only the Keeper instance that atomically changes a pending row to running
    owns it. If the app closes unexpectedly, its expired lease returns to
    pending and the next app launch resumes from the durable recreation journal
    instead of starting blindly.
    """

    DEFAULT_LEASE_SECONDS = 15 * 60

    def __init__(
        self,
        database_path: Optional[Union[str, Path]] = None,
        *,
        worker_id: str = "",
        lease_seconds: int = DEFAULT_LEASE_SECONDS,
    ) -> None:
        self.path = str(database_path) if database_path is not None else ":memory:"
        self.worker_id = worker_id or "{}:{}:{}".format(
            os.environ.get("COMPUTERNAME") or os.environ.get("HOSTNAME") or "keeper",
            os.getpid(),
            uuid.uuid4().hex[:8],
        )
        self.lease_seconds = max(60, int(lease_seconds))
        self._lock = threading.RLock()
        self._connection = sqlite3.connect(
            self.path,
            timeout=30,
            check_same_thread=False,
        )
        self._connection.row_factory = sqlite3.Row
        self._connection.execute("PRAGMA journal_mode=WAL")
        self._connection.execute("PRAGMA busy_timeout=30000")
        self._initialize()

    def close(self) -> None:
        with self._lock:
            self._connection.close()

    def _initialize(self) -> None:
        with self._lock, self._connection:
            self._connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS operation_queue (
                    queue_id TEXT PRIMARY KEY,
                    batch_id TEXT NOT NULL,
                    operation TEXT NOT NULL,
                    table_name TEXT NOT NULL,
                    source_dsn TEXT NOT NULL,
                    entry_json TEXT NOT NULL,
                    options_json TEXT NOT NULL,
                    status TEXT NOT NULL,
                    enqueued_at TEXT NOT NULL,
                    started_at TEXT,
                    finished_at TEXT,
                    job_id TEXT NOT NULL DEFAULT '',
                    error TEXT NOT NULL DEFAULT '',
                    attempt INTEGER NOT NULL DEFAULT 1,
                    retry_of TEXT NOT NULL DEFAULT '',
                    stage_current INTEGER NOT NULL DEFAULT 0,
                    stage_total INTEGER NOT NULL DEFAULT 0,
                    stage_label TEXT NOT NULL DEFAULT 'En espera',
                    worker_id TEXT NOT NULL DEFAULT '',
                    lease_until TEXT,
                    updated_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_operation_queue_dispatch
                    ON operation_queue(status, enqueued_at);
                CREATE INDEX IF NOT EXISTS idx_operation_queue_worker
                    ON operation_queue(worker_id, status, lease_until);
                CREATE UNIQUE INDEX IF NOT EXISTS uq_operation_queue_active_table
                    ON operation_queue(source_dsn COLLATE NOCASE,
                                       table_name COLLATE NOCASE)
                    WHERE status IN ('pending', 'running', 'canceling');

                CREATE TABLE IF NOT EXISTS operation_queue_control (
                    id INTEGER PRIMARY KEY CHECK (id=1),
                    paused INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL
                );
                INSERT OR IGNORE INTO operation_queue_control(id, paused, updated_at)
                VALUES (1, 0, CURRENT_TIMESTAMP);

                """
            )

    @property
    def paused(self) -> bool:
        with self._lock:
            row = self._connection.execute(
                "SELECT paused FROM operation_queue_control WHERE id=1"
            ).fetchone()
            return bool(row and row[0])

    def pause(self) -> None:
        self._set_paused(True)

    def resume(self) -> None:
        self._set_paused(False)

    def _set_paused(self, paused: bool) -> None:
        with self._lock, self._connection:
            self._connection.execute(
                "UPDATE operation_queue_control SET paused=?, updated_at=? WHERE id=1",
                (int(paused), _now()),
            )

    def enqueue(
        self,
        operation: str,
        entries: Iterable[CatalogEntry],
        options: Optional[Dict[str, Any]] = None,
        *,
        source_dsn: str = "",
    ) -> EnqueueResult:
        queued_options = dict(options or {})
        immutable_dsn = str(
            source_dsn
            or queued_options.get("_source_dsn")
            or queued_options.get("_automatic_dsn")
            or ""
        ).strip()
        if not immutable_dsn:
            raise ValueError(
                "Cada trabajo debe quedar ligado a un DSN ODBC antes de entrar en la cola"
            )
        queued_options["_source_dsn"] = immutable_dsn
        batch_id = uuid.uuid4().hex[:8]
        added: List[QueueItem] = []
        duplicates: List[str] = []
        with self._lock, self._connection:
            for entry in entries:
                queue_id = uuid.uuid4().hex[:12]
                item_options = dict(queued_options)
                if item_options.get("_automatic_recreation"):
                    item_options.setdefault("_cycle_claim_token", queue_id)
                item = QueueItem(
                    queue_id=queue_id,
                    batch_id=batch_id,
                    operation=operation,
                    entry=entry,
                    source_dsn=immutable_dsn,
                    options=item_options,
                    stage_total=timeline_stage_total(operation),
                    stage_label=(
                        "En espera · automática"
                        if item_options.get("_automatic_recreation")
                        else "En espera"
                    ),
                )
                try:
                    self._insert(item)
                except sqlite3.IntegrityError:
                    duplicates.append(entry.table_name)
                    continue
                added.append(replace(item, options=dict(item.options)))
        return EnqueueResult(tuple(added), tuple(duplicates))

    def _insert(self, item: QueueItem) -> None:
        self._connection.execute(
            """
            INSERT INTO operation_queue(
                queue_id, batch_id, operation, table_name, source_dsn,
                entry_json, options_json, status, enqueued_at, started_at,
                finished_at, job_id, error, attempt, retry_of, stage_current,
                stage_total, stage_label, worker_id, lease_until, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                item.queue_id,
                item.batch_id,
                item.operation,
                item.entry.table_name,
                item.source_dsn,
                json.dumps(asdict(item.entry), ensure_ascii=False, default=str),
                json.dumps(item.options, ensure_ascii=False, default=str),
                item.status,
                item.enqueued_at,
                item.started_at or None,
                item.finished_at or None,
                item.job_id,
                item.error,
                item.attempt,
                item.retry_of,
                item.stage_current,
                item.stage_total,
                item.stage_label,
                item.worker_id,
                item.lease_until or None,
                _now(),
            ),
        )

    def take_available(
        self,
        maximum: int,
        active_count: int = 0,
        operation_limits: Optional[Dict[str, int]] = None,
        dsn_limits: Optional[Mapping[str, Mapping[str, int]]] = None,
        allowed_dsns: Optional[Iterable[str]] = None,
        fresh_automatic_scopes: Optional[set[tuple[str, str]]] = None,
    ) -> Tuple[QueueItem, ...]:
        del active_count  # persisted running rows are the cross-process authority
        maximum = max(1, int(maximum))
        selected: List[QueueItem] = []
        with self._lock:
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                paused = self._connection.execute(
                    "SELECT paused FROM operation_queue_control WHERE id=1"
                ).fetchone()
                if paused and bool(paused[0]):
                    self._connection.commit()
                    return ()
                self._requeue_expired_locked()
                running_rows = self._connection.execute(
                    "SELECT operation, source_dsn FROM operation_queue "
                    "WHERE status IN ('running', 'canceling')"
                ).fetchall()
                if len(running_rows) >= maximum:
                    self._connection.commit()
                    return ()
                limits = dict(operation_limits or {})
                allowed_dsn_keys = (
                    {str(value).casefold() for value in allowed_dsns}
                    if allowed_dsns is not None
                    else None
                )
                active_by_group: Dict[str, int] = {}
                active_by_dsn: Dict[str, int] = {}
                active_by_dsn_group: Dict[tuple[str, str], int] = {}
                for row in running_rows:
                    group = self._operation_group(str(row["operation"]))
                    dsn_key = str(row["source_dsn"]).casefold()
                    active_by_group[group] = active_by_group.get(group, 0) + 1
                    active_by_dsn[dsn_key] = active_by_dsn.get(dsn_key, 0) + 1
                    pair = (dsn_key, group)
                    active_by_dsn_group[pair] = active_by_dsn_group.get(pair, 0) + 1
                pending = self._connection.execute(
                    "SELECT * FROM operation_queue WHERE status='pending' "
                    "ORDER BY enqueued_at, queue_id"
                ).fetchall()
                for row in pending:
                    if len(running_rows) + len(selected) >= maximum:
                        break
                    operation = str(row["operation"])
                    group = self._operation_group(operation)
                    dsn_key = str(row["source_dsn"]).casefold()
                    if (
                        allowed_dsn_keys is not None
                        and dsn_key not in allowed_dsn_keys
                    ):
                        continue
                    profile_limits = dict((dsn_limits or {}).get(dsn_key, {}))
                    group_limit = max(
                        1,
                        int(profile_limits.get(group, limits.get(group, maximum))),
                    )
                    dsn_total_limit = max(
                        1, int(profile_limits.get("total", maximum))
                    )
                    if active_by_group.get(group, 0) >= int(
                        limits.get(group, maximum)
                    ):
                        continue
                    if active_by_dsn.get(dsn_key, 0) >= dsn_total_limit:
                        continue
                    if active_by_dsn_group.get((dsn_key, group), 0) >= group_limit:
                        continue
                    if fresh_automatic_scopes is not None and operation == "recreate":
                        item = self._from_row(row)
                        if item.options.get("_automatic_recreation") and (
                            dsn_key, item.entry.owner.casefold()
                        ) not in fresh_automatic_scopes:
                            continue
                    started_at = _now()
                    lease_until = _lease_deadline(self.lease_seconds)
                    cursor = self._connection.execute(
                        """
                        UPDATE operation_queue
                        SET status='running', started_at=?, finished_at=NULL,
                            worker_id=?, lease_until=?, stage_label='Iniciando',
                            updated_at=?
                        WHERE queue_id=? AND status='pending'
                        """,
                        (
                            started_at,
                            self.worker_id,
                            lease_until,
                            started_at,
                            row["queue_id"],
                        ),
                    )
                    if cursor.rowcount != 1:
                        continue
                    claimed = self._connection.execute(
                        "SELECT * FROM operation_queue WHERE queue_id=?",
                        (row["queue_id"],),
                    ).fetchone()
                    if claimed is None:
                        continue
                    selected.append(self._from_row(claimed))
                    active_by_group[group] = active_by_group.get(group, 0) + 1
                    active_by_dsn[dsn_key] = active_by_dsn.get(dsn_key, 0) + 1
                    pair = (dsn_key, group)
                    active_by_dsn_group[pair] = active_by_dsn_group.get(pair, 0) + 1
                self._connection.commit()
            except Exception:
                self._connection.rollback()
                raise
        return tuple(selected)

    def _requeue_expired_locked(self) -> int:
        now = _now()
        cursor = self._connection.execute(
            """
            UPDATE operation_queue
            SET status='pending', worker_id='', lease_until=NULL,
                started_at=NULL, attempt=attempt+1,
                stage_label='Recuperado tras interrupción del ejecutor',
                updated_at=?
            WHERE status IN ('running', 'canceling')
              AND lease_until IS NOT NULL AND lease_until < ?
            """,
            (now, now),
        )
        return cursor.rowcount

    def requeue_expired(self) -> int:
        with self._lock:
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                changed = self._requeue_expired_locked()
                self._connection.commit()
                return changed
            except Exception:
                self._connection.rollback()
                raise

    def renew_lease(self, queue_id: str) -> bool:
        with self._lock, self._connection:
            cursor = self._connection.execute(
                """
                UPDATE operation_queue SET lease_until=?, updated_at=?
                WHERE queue_id=? AND worker_id=?
                  AND status IN ('running', 'canceling')
                """,
                (
                    _lease_deadline(self.lease_seconds),
                    _now(),
                    queue_id,
                    self.worker_id,
                ),
            )
            return cursor.rowcount == 1

    def renew_owned_leases(self) -> int:
        with self._lock, self._connection:
            cursor = self._connection.execute(
                """
                UPDATE operation_queue SET lease_until=?, updated_at=?
                WHERE worker_id=? AND status IN ('running', 'canceling')
                """,
                (_lease_deadline(self.lease_seconds), _now(), self.worker_id),
            )
            return cursor.rowcount

    def bind_event(
        self,
        table_name: str,
        source_dsn: str,
        job_id: str,
        stage_current: int,
        stage_total: int,
        stage_label: str,
        timeline_key: str = "",
    ) -> Optional[QueueItem]:
        del timeline_key
        with self._lock, self._connection:
            row = self._running_for_table(table_name, source_dsn)
            if row is None:
                return None
            current = self._from_row(row)
            self._connection.execute(
                """
                UPDATE operation_queue SET job_id=?, stage_current=?,
                    stage_total=?, stage_label=?, lease_until=?, updated_at=?
                WHERE queue_id=? AND worker_id=?
                """,
                (
                    job_id or current.job_id,
                    max(current.stage_current, int(stage_current or 0)),
                    int(stage_total or current.stage_total),
                    stage_label or current.stage_label,
                    _lease_deadline(self.lease_seconds),
                    _now(),
                    current.queue_id,
                    self.worker_id,
                ),
            )
            return self.item(current.queue_id)

    def mark_succeeded(self, queue_id: str, job_id: str = "") -> QueueItem:
        return self._finish(queue_id, "succeeded", job_id=job_id)

    def mark_failed(self, queue_id: str, error: str, job_id: str = "") -> QueueItem:
        return self._finish(queue_id, "failed", job_id=job_id, error=error)

    def mark_canceled(self, queue_id: str, error: str = "") -> QueueItem:
        return self._finish(queue_id, "canceled", error=error)

    def _finish(
        self,
        queue_id: str,
        status: str,
        *,
        job_id: str = "",
        error: str = "",
    ) -> QueueItem:
        with self._lock, self._connection:
            item = self.item(queue_id)
            if item.status not in {"running", "canceling"}:
                raise ValueError("Solo un trabajo en ejecución puede finalizar")
            if item.worker_id != self.worker_id:
                raise ValueError("El trabajo pertenece a otro ejecutor")
            finished_at = _now()
            label = (
                "Completado"
                if status == "succeeded"
                else ("Cancelado" if status == "canceled" else "Falló")
            )
            current = item.stage_total if status == "succeeded" else item.stage_current
            self._connection.execute(
                """
                UPDATE operation_queue
                SET status=?, finished_at=?, error=?, job_id=?,
                    stage_current=?, stage_label=?, worker_id='',
                    lease_until=NULL, updated_at=?
                WHERE queue_id=? AND worker_id=?
                """,
                (
                    status,
                    finished_at,
                    error,
                    job_id or item.job_id,
                    current,
                    label,
                    finished_at,
                    queue_id,
                    self.worker_id,
                ),
            )
            return self.item(queue_id)

    def request_cancel(
        self,
        queue_ids: Optional[Iterable[str]] = None,
    ) -> Tuple[str, ...]:
        selected = tuple(queue_ids or ())
        if queue_ids is not None and not selected:
            return ()
        where = "" if queue_ids is None else " AND queue_id IN ({})".format(
            ",".join("?" for _ in selected)
        )
        params = list(selected)
        running: List[str] = []
        with self._lock, self._connection:
            rows = self._connection.execute(
                "SELECT queue_id, status FROM operation_queue "
                "WHERE status IN ('pending', 'running')" + where,
                params,
            ).fetchall()
            timestamp = _now()
            for row in rows:
                queue_id = str(row["queue_id"])
                if row["status"] == "pending":
                    self._connection.execute(
                        """
                        UPDATE operation_queue SET status='canceled', finished_at=?,
                            stage_label='Cancelado antes de iniciar', updated_at=?
                        WHERE queue_id=? AND status='pending'
                        """,
                        (timestamp, timestamp, queue_id),
                    )
                else:
                    self._connection.execute(
                        """
                        UPDATE operation_queue SET status='canceling',
                            stage_label='Cancelando en punto seguro', updated_at=?
                        WHERE queue_id=? AND status='running'
                        """,
                        (timestamp, queue_id),
                    )
                    running.append(queue_id)
        return tuple(running)

    def cancel_pending(self, queue_ids: Optional[Iterable[str]] = None) -> int:
        before = self.counts().get("canceled", 0)
        self.request_cancel(queue_ids)
        return self.counts().get("canceled", 0) - before

    def retry_failed(self, queue_ids: Optional[Iterable[str]] = None) -> EnqueueResult:
        selected = set(queue_ids or ())
        retry_all = queue_ids is None
        failed = [
            item
            for item in self.snapshot()
            if item.status == "failed" and (retry_all or item.queue_id in selected)
        ]
        retry_batch_id = uuid.uuid4().hex[:8]
        added: List[QueueItem] = []
        duplicates: List[str] = []
        with self._lock, self._connection:
            for original in failed:
                retry = QueueItem(
                    queue_id=uuid.uuid4().hex[:12],
                    batch_id=retry_batch_id,
                    operation=original.operation,
                    entry=original.entry,
                    source_dsn=original.source_dsn,
                    options=dict(original.options),
                    attempt=original.attempt + 1,
                    retry_of=original.queue_id,
                    stage_total=original.stage_total,
                )
                try:
                    self._insert(retry)
                except sqlite3.IntegrityError:
                    duplicates.append(original.entry.table_name)
                    continue
                added.append(retry)
        return EnqueueResult(tuple(added), tuple(duplicates))

    def snapshot(self) -> Tuple[QueueItem, ...]:
        with self._lock:
            rows = self._connection.execute(
                "SELECT * FROM operation_queue ORDER BY enqueued_at, queue_id"
            ).fetchall()
            return tuple(self._from_row(row) for row in rows)

    def item(self, queue_id: str) -> QueueItem:
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM operation_queue WHERE queue_id=?", (queue_id,)
            ).fetchone()
            if row is None:
                raise KeyError(queue_id)
            return self._from_row(row)

    def counts(self) -> Dict[str, int]:
        result = {status: 0 for status in ACTIVE_STATES | FINAL_STATES}
        with self._lock:
            rows = self._connection.execute(
                "SELECT status, COUNT(*) FROM operation_queue GROUP BY status"
            ).fetchall()
            for status, count in rows:
                result[str(status)] = int(count)
        return result

    def active_job_identity(self) -> tuple[set[str], set[tuple[str, str]]]:
        """Return durable engine ids and table scopes currently held by a worker."""

        with self._lock:
            rows = self._connection.execute(
                """
                SELECT job_id, source_dsn, table_name FROM operation_queue
                WHERE status IN ('running', 'canceling')
                  AND lease_until IS NOT NULL AND lease_until >= ?
                """,
                (_now(),),
            ).fetchall()
        return (
            {str(row["job_id"]) for row in rows if str(row["job_id"] or "")},
            {
                (
                    str(row["source_dsn"] or "").casefold(),
                    str(row["table_name"] or "").casefold(),
                )
                for row in rows
            },
        )

    def cancellation_requested(self, queue_id: str) -> bool:
        try:
            return self.item(queue_id).status == "canceling"
        except KeyError:
            return True

    def _running_for_table(
        self,
        table_name: str,
        source_dsn: str,
    ) -> Optional[sqlite3.Row]:
        return self._connection.execute(
            """
            SELECT * FROM operation_queue
            WHERE source_dsn=? COLLATE NOCASE AND table_name=? COLLATE NOCASE
              AND status IN ('running', 'canceling') AND worker_id=?
            ORDER BY started_at LIMIT 1
            """,
            (source_dsn, table_name, self.worker_id),
        ).fetchone()

    @staticmethod
    def _from_row(row: sqlite3.Row) -> QueueItem:
        entry_raw = json.loads(row["entry_json"])
        entry = CatalogEntry(
            **{
                key: entry_raw.get(key)
                for key in CatalogEntry.__dataclass_fields__
            }
        )
        return QueueItem(
            queue_id=str(row["queue_id"]),
            batch_id=str(row["batch_id"]),
            operation=str(row["operation"]),
            entry=entry,
            source_dsn=str(row["source_dsn"]),
            options=dict(json.loads(row["options_json"])),
            status=str(row["status"]),
            enqueued_at=str(row["enqueued_at"] or ""),
            started_at=str(row["started_at"] or ""),
            finished_at=str(row["finished_at"] or ""),
            job_id=str(row["job_id"] or ""),
            error=str(row["error"] or ""),
            attempt=int(row["attempt"] or 1),
            retry_of=str(row["retry_of"] or ""),
            stage_current=int(row["stage_current"] or 0),
            stage_total=int(row["stage_total"] or 0),
            stage_label=str(row["stage_label"] or ""),
            worker_id=str(row["worker_id"] or ""),
            lease_until=str(row["lease_until"] or ""),
        )

    @staticmethod
    def _operation_group(operation: str) -> str:
        if operation == "recreate":
            return "recreate"
        if operation.startswith("stats_"):
            return "stats"
        return "light"
