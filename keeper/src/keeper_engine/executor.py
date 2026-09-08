from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Protocol, Sequence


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
    """Small DB-API adapter; a fresh connection can be supplied for every call."""

    def __init__(
        self,
        connection_factory: Callable[[], Any],
        *,
        synchronize_ddl: bool = True,
    ) -> None:
        self._connection_factory = connection_factory
        self._synchronize_ddl = synchronize_ddl

    def execute(self, sql: str, parameters: Sequence[Any] = ()) -> None:
        connection = self._connection_factory()
        try:
            cursor = connection.cursor()
            try:
                if self._synchronize_ddl:
                    cursor.execute("SET SYNC_DDL=1")
                cursor.execute(sql, tuple(parameters))
            finally:
                cursor.close()
        finally:
            connection.close()

    def query(self, sql: str, parameters: Sequence[Any] = ()) -> QueryResult:
        connection = self._connection_factory()
        try:
            cursor = connection.cursor()
            try:
                cursor.execute(sql, tuple(parameters))
                rows = tuple(tuple(row) for row in cursor.fetchall())
                columns = tuple(item[0] for item in (cursor.description or ()))
                return QueryResult(columns=columns, rows=rows)
            finally:
                cursor.close()
        finally:
            connection.close()
