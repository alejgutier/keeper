from __future__ import annotations

import threading
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Callable, Iterator, Protocol, Sequence


@dataclass(frozen=True)
class QueryResult:
    columns: tuple[str, ...]
    rows: tuple[tuple[Any, ...], ...]

    @property
    def first_value(self) -> Any:
        if not self.rows or not self.rows[0]:
            return None
        return self.rows[0][0]


class QueryExecutor(Protocol):
    def execute(self, sql: str, parameters: Sequence[Any] = ()) -> None: ...

    def query(self, sql: str, parameters: Sequence[Any] = ()) -> QueryResult: ...


class DbApiExecutor:
    """Thread-safe DB-API adapter with one reusable connection per job session.

    Calls made outside :meth:`session` keep the former short-lived behaviour.
    Inside a session, every metadata query and statement shares the same ODBC
    connection, avoiding repeated authentication/handshake cost without ever
    sharing a connection between worker threads.
    """

    supports_distributed_lock = True

    def __init__(
        self,
        connection_factory: Callable[[], Any],
        *,
        synchronize_ddl: bool = True,
    ) -> None:
        self._connection_factory = connection_factory
        self._synchronize_ddl = synchronize_ddl
        self._local = threading.local()
        self._cursor_lock = threading.RLock()
        self._active_cursors: dict[int, Any] = {}

    @contextmanager
    def session(self) -> Iterator["DbApiExecutor"]:
        """Reuse one connection for all calls made by the current thread."""

        current = getattr(self._local, "connection", None)
        if current is not None:
            self._local.depth = int(getattr(self._local, "depth", 1)) + 1
            try:
                yield self
            finally:
                self._local.depth -= 1
            return

        connection = self._connection_factory()
        self._local.connection = connection
        self._local.depth = 1
        self._local.sync_ddl_configured = False
        try:
            yield self
        finally:
            self._local.connection = None
            self._local.depth = 0
            self._local.sync_ddl_configured = False
            connection.close()

    def cancel_current(self) -> bool:
        """Ask the ODBC driver to cancel every statement active on this adapter."""

        with self._cursor_lock:
            cursors = tuple(self._active_cursors.values())
        requested = False
        for cursor in cursors:
            cancel = getattr(cursor, "cancel", None)
            if not callable(cancel):
                continue
            try:
                cancel()
                requested = True
            except Exception:
                # Cancellation is best effort. The cooperative token still
                # prevents Keeper from starting the next safe stage.
                continue
        return requested

    def _open_connection(self) -> tuple[Any, bool]:
        current = getattr(self._local, "connection", None)
        return (current, False) if current is not None else (self._connection_factory(), True)

    def _configure_sync_ddl(self, connection: Any, cursor: Any, owned: bool) -> None:
        if not self._synchronize_ddl:
            return
        if not owned and bool(getattr(self._local, "sync_ddl_configured", False)):
            return
        cursor.execute("SET SYNC_DDL=1")
        if not owned:
            self._local.sync_ddl_configured = True

    def _register_cursor(self, cursor: Any) -> None:
        with self._cursor_lock:
            self._active_cursors[id(cursor)] = cursor

    def _unregister_cursor(self, cursor: Any) -> None:
        with self._cursor_lock:
            self._active_cursors.pop(id(cursor), None)

    def execute(self, sql: str, parameters: Sequence[Any] = ()) -> None:
        connection, owned = self._open_connection()
        try:
            cursor = connection.cursor()
            self._register_cursor(cursor)
            try:
                self._configure_sync_ddl(connection, cursor, owned)
                cursor.execute(sql, tuple(parameters))
            finally:
                self._unregister_cursor(cursor)
                cursor.close()
        finally:
            if owned:
                connection.close()

    def query(self, sql: str, parameters: Sequence[Any] = ()) -> QueryResult:
        connection, owned = self._open_connection()
        try:
            cursor = connection.cursor()
            self._register_cursor(cursor)
            try:
                cursor.execute(sql, tuple(parameters))
                rows = tuple(tuple(row) for row in cursor.fetchall())
                columns = tuple(item[0] for item in (cursor.description or ()))
                return QueryResult(columns=columns, rows=rows)
            finally:
                self._unregister_cursor(cursor)
                cursor.close()
        finally:
            if owned:
                connection.close()

    def execute_fresh(self, sql: str, parameters: Sequence[Any] = ()) -> None:
        """Execute through an independent connection for lock cleanup/recovery."""

        connection = self._connection_factory()
        try:
            cursor = connection.cursor()
            self._register_cursor(cursor)
            try:
                self._configure_sync_ddl(connection, cursor, True)
                cursor.execute(sql, tuple(parameters))
            finally:
                self._unregister_cursor(cursor)
                cursor.close()
        finally:
            connection.close()

    def query_fresh(
        self,
        sql: str,
        parameters: Sequence[Any] = (),
    ) -> QueryResult:
        """Query through an independent connection to verify ambiguous DDL."""

        connection = self._connection_factory()
        try:
            cursor = connection.cursor()
            self._register_cursor(cursor)
            try:
                cursor.execute(sql, tuple(parameters))
                rows = tuple(tuple(row) for row in cursor.fetchall())
                columns = tuple(item[0] for item in (cursor.description or ()))
                return QueryResult(columns=columns, rows=rows)
            finally:
                self._unregister_cursor(cursor)
                cursor.close()
        finally:
            connection.close()
