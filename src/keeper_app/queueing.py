from __future__ import annotations

import threading
import uuid
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple

from keeper_engine import CatalogEntry, timeline_stage_total


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


ACTIVE_STATES = {"pending", "running", "canceling"}
FINAL_STATES = {"succeeded", "failed", "canceled"}


@dataclass
class QueueItem:
    queue_id: str
    batch_id: str
    operation: str
    entry: CatalogEntry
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

    @property
    def progress_percent(self) -> int:
        if self.status == "succeeded":
            return 100
        if self.stage_total <= 0:
            return 0
        # Reaching the last stage means that stage is in progress; it does not
        # mean the operation has been confirmed as successful.  Reserve 100%
        # for ``mark_succeeded`` so every operation reports completion honestly.
        return max(0, min(99, int(self.stage_current * 100 / self.stage_total)))


@dataclass(frozen=True)
class EnqueueResult:
    items: Tuple[QueueItem, ...]
    duplicates: Tuple[str, ...]


class OperationQueue:
    """In-memory execution queue; durable operation state remains in JobJournal."""

    def __init__(self) -> None:
        self._items: List[QueueItem] = []
        self._paused = False
        self._lock = threading.RLock()

    @property
    def paused(self) -> bool:
        with self._lock:
            return self._paused

    def pause(self) -> None:
        with self._lock:
            self._paused = True

    def resume(self) -> None:
        with self._lock:
            self._paused = False

    def enqueue(
        self,
        operation: str,
        entries: Iterable[CatalogEntry],
        options: Optional[Dict[str, Any]] = None,
    ) -> EnqueueResult:
        batch_id = uuid.uuid4().hex[:8]
        added: List[QueueItem] = []
        duplicates: List[str] = []
        with self._lock:
            active_tables = {
                item.entry.table_name.casefold()
                for item in self._items
                if item.status in ACTIVE_STATES
            }
            for entry in entries:
                key = entry.table_name.casefold()
                if key in active_tables:
                    duplicates.append(entry.table_name)
                    continue
                item = QueueItem(
                    queue_id=uuid.uuid4().hex[:12],
                    batch_id=batch_id,
                    operation=operation,
                    entry=entry,
                    options=dict(options or {}),
                    stage_total=timeline_stage_total(operation),
                )
                self._items.append(item)
                added.append(replace(item))
                active_tables.add(key)
        return EnqueueResult(tuple(added), tuple(duplicates))

    def take_available(
        self,
        maximum: int,
        active_count: int,
        operation_limits: Optional[Dict[str, int]] = None,
    ) -> Tuple[QueueItem, ...]:
        capacity = max(0, int(maximum) - int(active_count))
        if capacity == 0:
            return ()
        selected: List[QueueItem] = []
        with self._lock:
            if self._paused:
                return ()
            limits = dict(operation_limits or {})
            active_by_group: Dict[str, int] = {}
            for current in self._items:
                if current.status not in {"running", "canceling"}:
                    continue
                group = self._operation_group(current.operation)
                active_by_group[group] = active_by_group.get(group, 0) + 1
            for item in self._items:
                if item.status != "pending":
                    continue
                group = self._operation_group(item.operation)
                limit = max(1, int(limits.get(group, maximum)))
                if active_by_group.get(group, 0) >= limit:
                    continue
                item.status = "running"
                item.started_at = _now()
                item.stage_label = "Iniciando"
                selected.append(replace(item))
                active_by_group[group] = active_by_group.get(group, 0) + 1
                if len(selected) == capacity:
                    break
        return tuple(selected)

    def bind_event(
        self,
        table_name: str,
        job_id: str,
        stage_current: int,
        stage_total: int,
        stage_label: str,
        timeline_key: str = "",
    ) -> Optional[QueueItem]:
        with self._lock:
            item = self._running_for_table(table_name)
            if item is None:
                return None
            if job_id:
                item.job_id = job_id
            if stage_current:
                item.stage_current = max(item.stage_current, stage_current)
            if stage_total:
                item.stage_total = stage_total
            if stage_label:
                item.stage_label = stage_label
            return replace(item)

    def mark_succeeded(self, queue_id: str, job_id: str = "") -> QueueItem:
        return self._finish(queue_id, "succeeded", job_id=job_id)

    def mark_failed(self, queue_id: str, error: str, job_id: str = "") -> QueueItem:
        return self._finish(queue_id, "failed", job_id=job_id, error=error)

    def _finish(
        self,
        queue_id: str,
        status: str,
        *,
        job_id: str = "",
        error: str = "",
    ) -> QueueItem:
        with self._lock:
            item = self._find(queue_id)
            if item.status not in {"running", "canceling"}:
                raise ValueError("Solo un trabajo en ejecución puede finalizar")
            item.status = status
            item.finished_at = _now()
            item.error = error
            item.job_id = job_id or item.job_id
            if status == "succeeded":
                item.stage_current = item.stage_total
                item.stage_label = "Completado"
            else:
                item.stage_label = "Cancelado" if status == "canceled" else "Falló"
            return replace(item)

    def request_cancel(
        self,
        queue_ids: Optional[Iterable[str]] = None,
    ) -> Tuple[str, ...]:
        """Cancel pending items and mark active ones for cooperative cancellation."""

        selected = set(queue_ids or ())
        cancel_all = queue_ids is None
        running: List[str] = []
        with self._lock:
            for item in self._items:
                if not cancel_all and item.queue_id not in selected:
                    continue
                if item.status == "pending":
                    item.status = "canceled"
                    item.finished_at = _now()
                    item.stage_label = "Cancelado antes de iniciar"
                elif item.status == "running":
                    item.status = "canceling"
                    item.stage_label = "Cancelando en punto seguro"
                    running.append(item.queue_id)
        return tuple(running)

    def mark_canceled(self, queue_id: str, error: str = "") -> QueueItem:
        return self._finish(queue_id, "canceled", error=error)

    def cancel_pending(self, queue_ids: Optional[Iterable[str]] = None) -> int:
        selected = set(queue_ids or ())
        cancel_all = queue_ids is None
        count = 0
        with self._lock:
            for item in self._items:
                if item.status != "pending":
                    continue
                if not cancel_all and item.queue_id not in selected:
                    continue
                item.status = "canceled"
                item.finished_at = _now()
                item.stage_label = "Cancelado antes de iniciar"
                count += 1
        return count

    def retry_failed(self, queue_ids: Optional[Iterable[str]] = None) -> EnqueueResult:
        selected = set(queue_ids or ())
        retry_all = queue_ids is None
        retry_batch_id = uuid.uuid4().hex[:8]
        with self._lock:
            failed = [
                replace(item)
                for item in self._items
                if item.status == "failed"
                and (retry_all or item.queue_id in selected)
            ]
            active_tables = {
                item.entry.table_name.casefold()
                for item in self._items
                if item.status in ACTIVE_STATES
            }
            added: List[QueueItem] = []
            duplicates: List[str] = []
            for original in failed:
                key = original.entry.table_name.casefold()
                if key in active_tables:
                    duplicates.append(original.entry.table_name)
                    continue
                retry = QueueItem(
                    queue_id=uuid.uuid4().hex[:12],
                    batch_id=retry_batch_id,
                    operation=original.operation,
                    entry=original.entry,
                    options=dict(original.options),
                    attempt=original.attempt + 1,
                    retry_of=original.queue_id,
                    stage_total=original.stage_total,
                )
                self._items.append(retry)
                added.append(replace(retry))
                active_tables.add(key)
        return EnqueueResult(tuple(added), tuple(duplicates))

    def snapshot(self) -> Tuple[QueueItem, ...]:
        with self._lock:
            return tuple(replace(item) for item in self._items)

    def item(self, queue_id: str) -> QueueItem:
        with self._lock:
            return replace(self._find(queue_id))

    def counts(self) -> Dict[str, int]:
        result = {status: 0 for status in ACTIVE_STATES | FINAL_STATES}
        with self._lock:
            for item in self._items:
                result[item.status] = result.get(item.status, 0) + 1
        return result

    def _find(self, queue_id: str) -> QueueItem:
        for item in self._items:
            if item.queue_id == queue_id:
                return item
        raise KeyError(queue_id)

    def _running_for_table(self, table_name: str) -> Optional[QueueItem]:
        key = table_name.casefold()
        for item in self._items:
            if item.status in {"running", "canceling"} and item.entry.table_name.casefold() == key:
                return item
        return None

    @staticmethod
    def _operation_group(operation: str) -> str:
        if operation == "recreate":
            return "recreate"
        if operation.startswith("stats_"):
            return "stats"
        return "light"
