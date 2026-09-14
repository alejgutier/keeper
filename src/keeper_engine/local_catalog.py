from __future__ import annotations

import json
import sqlite3
from hashlib import sha256
from dataclasses import asdict, dataclass, replace
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional, Union

from .identifiers import validate_principal


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_timestamp(value: str) -> Optional[datetime]:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


@dataclass(frozen=True)
class CatalogEntry:
    table_name: str
    owner: str
    age_days: int
    size_gb: float
    file_format: str
    is_partitioned: bool
    stats_state: str
    measured_at: str
    local_state: Optional[str] = None


class LocalCatalogStore:
    """Last valid Impala snapshot plus local changes awaiting confirmation."""

    def __init__(self, path: Union[str, Path]) -> None:
        self.path = str(path)
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=30)
        connection.execute("PRAGMA journal_mode=WAL")
        connection.row_factory = sqlite3.Row
        return connection

    def _initialize(self) -> None:
        with self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS catalog_refresh (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    measured_at TEXT NOT NULL,
                    loaded_at TEXT NOT NULL,
                    checked_at TEXT,
                    status TEXT NOT NULL DEFAULT 'initialized',
                    row_count INTEGER NOT NULL DEFAULT 0,
                    snapshot_hash TEXT,
                    last_error TEXT
                );
                """
            )
            refresh_columns = {
                row[1]
                for row in connection.execute("PRAGMA table_info(catalog_refresh)")
            }
            for column, definition in {
                "checked_at": "TEXT",
                "status": "TEXT NOT NULL DEFAULT 'initialized'",
                "row_count": "INTEGER NOT NULL DEFAULT 0",
                "snapshot_hash": "TEXT",
                "last_error": "TEXT",
            }.items():
                if column not in refresh_columns:
                    connection.execute(
                        "ALTER TABLE catalog_refresh ADD COLUMN {} {}".format(
                            column, definition
                        )
                    )

            snapshot_exists = self._table_exists(connection, "catalog_snapshot")
            if snapshot_exists:
                # Normalize every legacy generation before the one-time rebuild.
                overlay_columns = {
                    row[1]
                    for row in connection.execute("PRAGMA table_info(catalog_overlay)")
                }
                if "base_measured_at" not in overlay_columns:
                    connection.execute(
                        "ALTER TABLE catalog_overlay ADD COLUMN base_measured_at TEXT"
                    )
                connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS catalog_user_refresh (
                        owner TEXT PRIMARY KEY COLLATE NOCASE,
                        measured_at TEXT NOT NULL,
                        loaded_at TEXT NOT NULL,
                        checked_at TEXT,
                        snapshot_dsn TEXT NOT NULL DEFAULT '',
                        checked_dsn TEXT NOT NULL DEFAULT '',
                        status TEXT NOT NULL DEFAULT 'initialized',
                        row_count INTEGER NOT NULL DEFAULT 0,
                        snapshot_hash TEXT,
                        last_error TEXT
                    )
                    """
                )
                user_refresh_columns = {
                    row[1]
                    for row in connection.execute(
                        "PRAGMA table_info(catalog_user_refresh)"
                    )
                }
                for column, definition in {
                    "checked_at": "TEXT",
                    "snapshot_dsn": "TEXT NOT NULL DEFAULT ''",
                    "checked_dsn": "TEXT NOT NULL DEFAULT ''",
                    "status": "TEXT NOT NULL DEFAULT 'initialized'",
                    "row_count": "INTEGER NOT NULL DEFAULT 0",
                    "snapshot_hash": "TEXT",
                    "last_error": "TEXT",
                }.items():
                    if column not in user_refresh_columns:
                        connection.execute(
                            "ALTER TABLE catalog_user_refresh ADD COLUMN {} {}".format(
                                column, definition
                            )
                        )
                connection.execute(
                    """
                    INSERT OR IGNORE INTO catalog_user_refresh(
                        owner, measured_at, loaded_at, checked_at,
                        snapshot_dsn, checked_dsn, status,
                        row_count, snapshot_hash, last_error
                    )
                    SELECT s.owner, r.measured_at, r.loaded_at, r.checked_at,
                           '', '', r.status, COUNT(*), NULL, r.last_error
                    FROM catalog_snapshot s
                    CROSS JOIN catalog_refresh r
                    WHERE r.id=1
                    GROUP BY s.owner, r.measured_at, r.loaded_at, r.checked_at,
                             r.status, r.last_error
                    """
                )
                if not self._multidsn_schema_ready(connection):
                    self._migrate_multidsn_schema(connection)

            self._create_multidsn_schema(connection)
            connection.execute(
                """
                UPDATE catalog_overlay
                SET base_measured_at=(SELECT measured_at FROM catalog_refresh WHERE id=1)
                WHERE base_measured_at IS NULL
                """
            )

    @staticmethod
    def _table_exists(connection: sqlite3.Connection, table_name: str) -> bool:
        return bool(
            connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                (table_name,),
            ).fetchone()
        )

    @staticmethod
    def _primary_key_columns(
        connection: sqlite3.Connection, table_name: str
    ) -> tuple[str, ...]:
        rows = connection.execute("PRAGMA table_info({})".format(table_name)).fetchall()
        return tuple(
            row[1]
            for row in sorted((row for row in rows if int(row[5] or 0)), key=lambda row: row[5])
        )

    def _multidsn_schema_ready(self, connection: sqlite3.Connection) -> bool:
        return (
            self._primary_key_columns(connection, "catalog_snapshot")
            == ("source_dsn", "table_name")
            and self._primary_key_columns(connection, "catalog_overlay")
            == ("source_dsn", "table_name")
            and self._primary_key_columns(connection, "catalog_user_refresh")
            == ("source_dsn", "owner")
        )

    @staticmethod
    def _create_multidsn_schema(connection: sqlite3.Connection) -> None:
        connection.execute(
            """
                CREATE TABLE IF NOT EXISTS catalog_snapshot (
                    source_dsn TEXT NOT NULL COLLATE NOCASE,
                    table_name TEXT NOT NULL COLLATE NOCASE,
                    owner TEXT NOT NULL,
                    age_days INTEGER NOT NULL,
                    size_gb REAL NOT NULL,
                    file_format TEXT NOT NULL,
                    is_partitioned INTEGER NOT NULL,
                    stats_state TEXT NOT NULL,
                    measured_at TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    PRIMARY KEY (source_dsn, table_name)
                )
            """
        )
        connection.execute(
            """
                CREATE TABLE IF NOT EXISTS catalog_overlay (
                    source_dsn TEXT NOT NULL COLLATE NOCASE,
                    table_name TEXT NOT NULL COLLATE NOCASE,
                    operation TEXT NOT NULL,
                    applied_at TEXT NOT NULL,
                    base_measured_at TEXT,
                    changes_json TEXT NOT NULL,
                    state TEXT NOT NULL,
                    PRIMARY KEY (source_dsn, table_name)
                )
            """
        )
        connection.execute(
            """
                CREATE TABLE IF NOT EXISTS catalog_user_refresh (
                    source_dsn TEXT NOT NULL COLLATE NOCASE,
                    owner TEXT NOT NULL COLLATE NOCASE,
                    measured_at TEXT NOT NULL,
                    loaded_at TEXT NOT NULL,
                    checked_at TEXT,
                    snapshot_dsn TEXT NOT NULL DEFAULT '',
                    checked_dsn TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'initialized',
                    row_count INTEGER NOT NULL DEFAULT 0,
                    snapshot_hash TEXT,
                    last_error TEXT,
                    PRIMARY KEY (source_dsn, owner)
                )
            """
        )
        connection.execute(
            """
                CREATE INDEX IF NOT EXISTS idx_catalog_snapshot_owner
                    ON catalog_snapshot(source_dsn, owner COLLATE NOCASE)
            """
        )
        connection.execute(
            """
                CREATE INDEX IF NOT EXISTS idx_catalog_overlay_operation
                    ON catalog_overlay(source_dsn, operation)
            """
        )

    def _migrate_multidsn_schema(self, connection: sqlite3.Connection) -> None:
        """Upgrade the former global table-name keys without losing snapshots."""
        connection.execute("DROP INDEX IF EXISTS idx_catalog_snapshot_owner")
        connection.execute("DROP INDEX IF EXISTS idx_catalog_overlay_operation")
        connection.execute(
            "ALTER TABLE catalog_snapshot RENAME TO catalog_snapshot_legacy"
        )
        connection.execute(
            "ALTER TABLE catalog_overlay RENAME TO catalog_overlay_legacy"
        )
        connection.execute(
            "ALTER TABLE catalog_user_refresh RENAME TO catalog_user_refresh_legacy"
        )
        self._create_multidsn_schema(connection)
        connection.execute(
            """
            INSERT INTO catalog_user_refresh(
                source_dsn, owner, measured_at, loaded_at, checked_at,
                snapshot_dsn, checked_dsn, status, row_count,
                snapshot_hash, last_error
            )
            SELECT COALESCE(NULLIF(snapshot_dsn, ''), NULLIF(checked_dsn, ''), ''),
                   owner, measured_at, loaded_at, checked_at,
                   snapshot_dsn, checked_dsn, status, row_count,
                   snapshot_hash, last_error
            FROM catalog_user_refresh_legacy
            """
        )
        connection.execute(
            """
            INSERT INTO catalog_snapshot(
                source_dsn, table_name, owner, age_days, size_gb, file_format,
                is_partitioned, stats_state, measured_at, payload_json
            )
            SELECT COALESCE((
                       SELECT r.source_dsn FROM catalog_user_refresh r
                       WHERE r.owner=s.owner COLLATE NOCASE LIMIT 1
                   ), ''),
                   s.table_name, s.owner, s.age_days, s.size_gb, s.file_format,
                   s.is_partitioned, s.stats_state, s.measured_at, s.payload_json
            FROM catalog_snapshot_legacy s
            """
        )
        connection.execute(
            """
            INSERT INTO catalog_overlay(
                source_dsn, table_name, operation, applied_at,
                base_measured_at, changes_json, state
            )
            SELECT COALESCE((
                       SELECT s.source_dsn FROM catalog_snapshot s
                       WHERE s.table_name=o.table_name COLLATE NOCASE LIMIT 1
                   ), ''),
                   o.table_name, o.operation, o.applied_at,
                   o.base_measured_at, o.changes_json, o.state
            FROM catalog_overlay_legacy o
            """
        )
        connection.execute("DROP TABLE catalog_snapshot_legacy")
        connection.execute("DROP TABLE catalog_overlay_legacy")
        connection.execute("DROP TABLE catalog_user_refresh_legacy")

    def replace_snapshot(
        self,
        entries: Iterable[CatalogEntry],
        measured_at: str,
        *,
        owner: Optional[str] = None,
        allow_empty: bool = False,
        source_dsn: str = "",
    ) -> str:
        rows = list(entries)
        if owner is None:
            owners = sorted({entry.owner for entry in rows}, key=str.casefold)
            if len(owners) > 1:
                statuses = [
                    self.replace_snapshot(
                        [
                            entry
                            for entry in rows
                            if entry.owner.casefold() == scoped_owner.casefold()
                        ],
                        measured_at,
                        owner=scoped_owner,
                        allow_empty=allow_empty,
                        source_dsn=source_dsn,
                    )
                    for scoped_owner in owners
                ]
                return "advanced" if "advanced" in statuses else statuses[-1]
            if not rows:
                if self.count() > 0:
                    raise ValueError(
                        "La carga central llegó vacía; se conservó el último snapshot válido"
                    )
                raise ValueError("Una carga vacía debe indicar el usuario del snapshot")
        scope_owner = (owner or (rows[0].owner if rows else "")).strip()
        validate_principal(scope_owner)
        scope_dsn = source_dsn.strip()
        if not scope_dsn:
            raise ValueError("El snapshot debe indicar el DSN ODBC que lo originó")
        if any(entry.owner.casefold() != scope_owner.casefold() for entry in rows):
            raise ValueError("El snapshot contiene tablas de más de un usuario")
        snapshot_time = _parse_timestamp(measured_at)
        if snapshot_time is None:
            raise ValueError("El snapshot no tiene una fecha de medición válida")
        names = [entry.table_name.casefold() for entry in rows]
        if len(names) != len(set(names)):
            raise ValueError("El snapshot contiene tablas duplicadas")
        entry_times = {_parse_timestamp(entry.measured_at) for entry in rows}
        if None in entry_times or any(value != snapshot_time for value in entry_times):
            raise ValueError(
                "El snapshot mezcla más de una carga central; no se reemplazó la copia local"
            )
        if not rows and self.count(scope_owner, scope_dsn) > 0 and not allow_empty:
            raise ValueError(
                "La carga central llegó vacía; se conservó el último snapshot válido"
            )
        snapshot_hash = self._snapshot_hash(rows)
        checked_at = _now()
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            previous = connection.execute(
                """
                SELECT measured_at, snapshot_hash, snapshot_dsn
                FROM catalog_user_refresh
                WHERE source_dsn=? COLLATE NOCASE
                  AND owner=? COLLATE NOCASE
                """,
                (scope_dsn, scope_owner),
            ).fetchone()
            same_source = bool(
                previous
                and str(previous["snapshot_dsn"] or "").casefold()
                == scope_dsn.casefold()
            )
            if previous and same_source:
                previous_time = _parse_timestamp(previous["measured_at"])
                if previous_time and snapshot_time < previous_time:
                    connection.execute(
                        """
                        UPDATE catalog_user_refresh
                        SET checked_at=?, checked_dsn=?,
                            status='rejected_stale', last_error=NULL
                        WHERE source_dsn=? COLLATE NOCASE
                          AND owner=? COLLATE NOCASE
                        """,
                        (checked_at, scope_dsn, scope_dsn, scope_owner),
                    )
                    return "rejected_stale"
                if previous_time == snapshot_time:
                    previous_hash = previous["snapshot_hash"]
                    if (
                        previous_hash
                        and previous_hash != snapshot_hash
                        and not (allow_empty and not rows)
                    ):
                        connection.execute(
                            """
                            UPDATE catalog_user_refresh
                            SET checked_at=?, checked_dsn=?,
                                status='rejected_mutation', last_error=NULL
                            WHERE source_dsn=? COLLATE NOCASE
                              AND owner=? COLLATE NOCASE
                            """,
                            (checked_at, scope_dsn, scope_dsn, scope_owner),
                        )
                        return "rejected_mutation"
                    if previous_hash == snapshot_hash:
                        connection.execute(
                            """
                            UPDATE catalog_user_refresh
                            SET checked_at=?, checked_dsn=?, status='unchanged',
                                snapshot_hash=COALESCE(snapshot_hash, ?), last_error=NULL
                            WHERE source_dsn=? COLLATE NOCASE
                              AND owner=? COLLATE NOCASE
                            """,
                            (
                                checked_at,
                                scope_dsn,
                                snapshot_hash,
                                scope_dsn,
                                scope_owner,
                            ),
                        )
                        return "unchanged"
            connection.execute(
                "DELETE FROM catalog_snapshot "
                "WHERE source_dsn=? COLLATE NOCASE AND owner=? COLLATE NOCASE",
                (scope_dsn, scope_owner),
            )
            if rows:
                connection.executemany(
                    "DELETE FROM catalog_snapshot "
                    "WHERE source_dsn=? COLLATE NOCASE AND table_name=? COLLATE NOCASE",
                    [(scope_dsn, entry.table_name) for entry in rows],
                )
            connection.executemany(
                """
                INSERT INTO catalog_snapshot(
                    source_dsn, table_name, owner, age_days, size_gb, file_format, is_partitioned,
                    stats_state, measured_at, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        scope_dsn,
                        entry.table_name,
                        entry.owner,
                        entry.age_days,
                        entry.size_gb,
                        entry.file_format,
                        int(entry.is_partitioned),
                        entry.stats_state,
                        entry.measured_at,
                        json.dumps(asdict(entry), ensure_ascii=False),
                    )
                    for entry in rows
                ],
            )
            connection.execute(
                """
                INSERT INTO catalog_user_refresh(
                    source_dsn, owner, measured_at, loaded_at, checked_at,
                    snapshot_dsn, checked_dsn, status, row_count, snapshot_hash, last_error
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)
                ON CONFLICT(source_dsn, owner) DO UPDATE SET
                    measured_at=excluded.measured_at,
                    loaded_at=excluded.loaded_at,
                    checked_at=excluded.checked_at,
                    snapshot_dsn=excluded.snapshot_dsn,
                    checked_dsn=excluded.checked_dsn,
                    status=excluded.status,
                    row_count=excluded.row_count,
                    snapshot_hash=excluded.snapshot_hash,
                    last_error=NULL
                """,
                (
                    scope_dsn,
                    scope_owner,
                    measured_at,
                    checked_at,
                    checked_at,
                    scope_dsn,
                    scope_dsn,
                    "empty" if not rows else ("advanced" if previous else "initialized"),
                    len(rows),
                    snapshot_hash,
                ),
            )
            self._reconcile_overlays(
                connection, measured_at, scope_owner, scope_dsn
            )
        if not rows:
            return "empty"
        return "advanced" if previous else "initialized"

    def record_refresh_failure(
        self,
        error: str,
        *,
        owner: str,
        source_dsn: str,
    ) -> None:
        """Persist an unavailable source without replacing the last valid snapshot."""
        validate_principal(owner)
        checked_dsn = source_dsn.strip()
        checked_at = _now()
        with self._connect() as connection:
            previous = connection.execute(
                "SELECT owner FROM catalog_user_refresh "
                "WHERE source_dsn=? COLLATE NOCASE AND owner=? COLLATE NOCASE",
                (checked_dsn, owner),
            ).fetchone()
            if previous:
                connection.execute(
                    """
                    UPDATE catalog_user_refresh
                    SET checked_at=?, checked_dsn=?, status='unavailable', last_error=?
                    WHERE source_dsn=? COLLATE NOCASE
                      AND owner=? COLLATE NOCASE
                    """,
                    (
                        checked_at,
                        checked_dsn,
                        error[:4000],
                        checked_dsn,
                        owner,
                    ),
                )
                return
            connection.execute(
                """
                INSERT INTO catalog_user_refresh(
                    source_dsn, owner, measured_at, loaded_at, checked_at,
                    snapshot_dsn, checked_dsn, status, row_count,
                    snapshot_hash, last_error
                ) VALUES (?, ?, '', '', ?, '', ?, 'unavailable', 0, NULL, ?)
                """,
                (checked_dsn, owner, checked_at, checked_dsn, error[:4000]),
            )

    @staticmethod
    def _snapshot_hash(rows: Iterable[CatalogEntry]) -> str:
        payload = [
            asdict(entry)
            for entry in sorted(rows, key=lambda value: value.table_name.casefold())
        ]
        encoded = json.dumps(
            payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
        return sha256(encoded).hexdigest()

    def _reconcile_overlays(
        self,
        connection: sqlite3.Connection,
        measured_at: str,
        owner: str,
        source_dsn: str,
    ) -> None:
        """Confirm changes only after a central load newer than their base snapshot."""
        snapshot_time = _parse_timestamp(measured_at)
        if snapshot_time is None:
            return
        overlays = connection.execute(
            "SELECT * FROM catalog_overlay WHERE source_dsn=? COLLATE NOCASE",
            (source_dsn,),
        ).fetchall()
        comparable_fields = {
            "owner",
            "age_days",
            "size_gb",
            "file_format",
            "is_partitioned",
            "stats_state",
        }
        for overlay in overlays:
            changes = json.loads(overlay["changes_json"])
            scope_owner = str(changes.get("_scope_owner") or "")
            destination_owner = (
                str(changes.get("owner") or "")
                if overlay["operation"] == "change_owner"
                else ""
            )
            if (
                scope_owner
                and scope_owner.casefold() != owner.casefold()
                and destination_owner.casefold() != owner.casefold()
            ):
                continue
            base_time = _parse_timestamp(overlay["base_measured_at"] or "")
            if base_time is None or snapshot_time <= base_time:
                continue
            snapshot = connection.execute(
                "SELECT * FROM catalog_snapshot "
                "WHERE source_dsn=? COLLATE NOCASE AND table_name=? COLLATE NOCASE",
                (source_dsn, overlay["table_name"]),
            ).fetchone()
            if overlay["operation"] == "purge":
                if snapshot is None:
                    connection.execute(
                        "DELETE FROM catalog_overlay "
                        "WHERE source_dsn=? COLLATE NOCASE AND table_name=? COLLATE NOCASE",
                        (source_dsn, overlay["table_name"]),
                    )
                else:
                    connection.execute(
                        "UPDATE catalog_overlay SET state='conflict' "
                        "WHERE source_dsn=? COLLATE NOCASE AND table_name=? COLLATE NOCASE",
                        (source_dsn, overlay["table_name"]),
                    )
                continue
            if overlay["operation"] == "change_owner" and snapshot is None:
                connection.execute(
                    "DELETE FROM catalog_overlay "
                    "WHERE source_dsn=? COLLATE NOCASE AND table_name=? COLLATE NOCASE",
                    (source_dsn, overlay["table_name"]),
                )
                continue
            if snapshot is None:
                connection.execute(
                    "UPDATE catalog_overlay SET state='conflict' "
                    "WHERE source_dsn=? COLLATE NOCASE AND table_name=? COLLATE NOCASE",
                    (source_dsn, overlay["table_name"]),
                )
                continue
            expected = {
                key: value for key, value in changes.items() if key in comparable_fields
            }
            anchor = changes.get("_age_anchor_date")
            if anchor and "age_days" in expected:
                try:
                    expected["age_days"] = max(
                        0, (snapshot_time.date() - date.fromisoformat(anchor)).days
                    )
                except ValueError:
                    pass
            if expected and all(snapshot[key] == value for key, value in expected.items()):
                connection.execute(
                    "DELETE FROM catalog_overlay "
                    "WHERE source_dsn=? COLLATE NOCASE AND table_name=? COLLATE NOCASE",
                    (source_dsn, overlay["table_name"]),
                )
            elif expected:
                connection.execute(
                    "UPDATE catalog_overlay SET state='conflict' "
                    "WHERE source_dsn=? COLLATE NOCASE AND table_name=? COLLATE NOCASE",
                    (source_dsn, overlay["table_name"]),
                )

    def record_local_change(
        self,
        table_name: str,
        operation: str,
        changes: Mapping[str, Any],
        *,
        source_dsn: str,
    ) -> None:
        scope_dsn = source_dsn.strip()
        if not scope_dsn:
            raise ValueError("El cambio local debe indicar su DSN ODBC")
        applied_at = _now()
        with self._connect() as connection:
            snapshot = connection.execute(
                "SELECT owner FROM catalog_snapshot "
                "WHERE source_dsn=? COLLATE NOCASE AND table_name=? COLLATE NOCASE",
                (scope_dsn, table_name),
            ).fetchone()
            scope_owner = snapshot["owner"] if snapshot else ""
            existing = connection.execute(
                "SELECT * FROM catalog_overlay "
                "WHERE source_dsn=? COLLATE NOCASE AND table_name=? COLLATE NOCASE",
                (scope_dsn, table_name),
            ).fetchone()
            current_refresh = connection.execute(
                """
                SELECT measured_at FROM catalog_user_refresh
                WHERE source_dsn=? COLLATE NOCASE
                  AND owner=? COLLATE NOCASE
                """,
                (scope_dsn, scope_owner),
            ).fetchone()
            incoming = dict(changes)
            if scope_owner:
                incoming["_scope_owner"] = scope_owner
            if operation == "recreate":
                incoming["_age_anchor_date"] = date.today().isoformat()
            if existing and operation != "purge" and existing["operation"] != "purge":
                merged = json.loads(existing["changes_json"])
                merged.update(incoming)
                base_measured_at = existing["base_measured_at"]
            else:
                merged = incoming
                base_measured_at = (
                    current_refresh["measured_at"] if current_refresh else None
                )
            connection.execute(
                """
                INSERT INTO catalog_overlay(
                    source_dsn, table_name, operation, applied_at, base_measured_at,
                    changes_json, state
                ) VALUES (?, ?, ?, ?, ?, ?, 'pending_confirmation')
                ON CONFLICT(source_dsn, table_name) DO UPDATE SET
                    operation=excluded.operation,
                    applied_at=excluded.applied_at,
                    base_measured_at=excluded.base_measured_at,
                    changes_json=excluded.changes_json,
                    state=excluded.state
                """,
                (
                    scope_dsn,
                    table_name,
                    operation,
                    applied_at,
                    base_measured_at,
                    json.dumps(merged, ensure_ascii=False),
                ),
            )

    def confirm_local_change(self, table_name: str, source_dsn: str) -> None:
        with self._connect() as connection:
            connection.execute(
                "DELETE FROM catalog_overlay "
                "WHERE source_dsn=? COLLATE NOCASE AND table_name=? COLLATE NOCASE",
                (source_dsn.strip(), table_name),
            )

    def keep_local_change(self, table_name: str, source_dsn: str) -> None:
        """Rebase a conflicting overlay onto the current central snapshot."""
        scope_dsn = source_dsn.strip()
        with self._connect() as connection:
            overlay = connection.execute(
                "SELECT changes_json FROM catalog_overlay "
                "WHERE source_dsn=? COLLATE NOCASE AND table_name=? COLLATE NOCASE",
                (scope_dsn, table_name),
            ).fetchone()
            changes = json.loads(overlay["changes_json"]) if overlay else {}
            scope_owner = str(changes.get("_scope_owner") or "")
            refresh = connection.execute(
                """
                SELECT measured_at FROM catalog_user_refresh
                WHERE source_dsn=? COLLATE NOCASE
                  AND owner=? COLLATE NOCASE
                """,
                (scope_dsn, scope_owner),
            ).fetchone()
            if refresh is None:
                raise ValueError("No existe un snapshot central para resolver el conflicto")
            cursor = connection.execute(
                """
                UPDATE catalog_overlay
                SET state='pending_confirmation', base_measured_at=?
                WHERE source_dsn=? COLLATE NOCASE
                  AND table_name=? COLLATE NOCASE AND state='conflict'
                """,
                (refresh["measured_at"], scope_dsn, table_name),
            )
            if cursor.rowcount != 1:
                raise ValueError("La tabla no tiene un conflicto local pendiente")

    def snapshot_is_available(self, owner: str, source_dsn: str) -> bool:
        """Return whether the visible snapshot belongs to this owner and DSN.

        A failed check against the same DSN intentionally hides the retained
        rows.  They remain on disk for recovery, but Keeper never presents
        them as if the failed connection had returned them.
        """
        validate_principal(owner)
        expected_dsn = source_dsn.strip().casefold()
        if not expected_dsn:
            return False
        refresh = self.last_refresh(owner, source_dsn)
        if not refresh:
            return False
        snapshot_dsn = str(refresh.get("snapshot_dsn") or "").strip().casefold()
        checked_dsn = str(refresh.get("checked_dsn") or "").strip().casefold()
        if snapshot_dsn != expected_dsn:
            return False
        return not (
            refresh.get("status") == "unavailable" and checked_dsn == expected_dsn
        )

    def list_for_owner(
        self,
        owner: str,
        source_dsn: Optional[str] = None,
    ) -> list[CatalogEntry]:
        validate_principal(owner)
        if source_dsn is not None and not self.snapshot_is_available(
            owner, source_dsn
        ):
            return []
        with self._connect() as connection:
            if source_dsn is None:
                rows = connection.execute(
                    """
                    SELECT s.*, o.operation, o.changes_json, o.state,
                           o.applied_at
                    FROM catalog_snapshot s
                    LEFT JOIN catalog_overlay o
                      ON o.source_dsn=s.source_dsn
                     AND o.table_name=s.table_name
                    WHERE s.owner=? COLLATE NOCASE OR o.operation='change_owner'
                    ORDER BY s.age_days DESC, s.size_gb DESC
                    """,
                    (owner,),
                ).fetchall()
            else:
                rows = connection.execute(
                    """
                    SELECT s.*, o.operation, o.changes_json, o.state,
                           o.applied_at
                    FROM catalog_snapshot s
                    LEFT JOIN catalog_overlay o
                      ON o.source_dsn=s.source_dsn
                     AND o.table_name=s.table_name
                    WHERE s.source_dsn=? COLLATE NOCASE
                      AND (s.owner=? COLLATE NOCASE OR o.operation='change_owner')
                    ORDER BY s.age_days DESC, s.size_gb DESC
                    """,
                    (source_dsn, owner),
                ).fetchall()

        result: list[CatalogEntry] = []
        for row in rows:
            entry = CatalogEntry(
                table_name=row["table_name"],
                owner=row["owner"],
                age_days=row["age_days"],
                size_gb=row["size_gb"],
                file_format=row["file_format"],
                is_partitioned=bool(row["is_partitioned"]),
                stats_state=row["stats_state"],
                measured_at=row["measured_at"],
            )
            if row["operation"] == "purge" and row["state"] != "conflict":
                continue
            if row["changes_json"]:
                changes = json.loads(row["changes_json"])
                allowed = {
                    key: value
                    for key, value in changes.items()
                    if key in CatalogEntry.__dataclass_fields__
                    and key not in {"table_name", "local_state"}
                }
                anchor = changes.get("_age_anchor_date")
                if anchor and "age_days" in allowed:
                    try:
                        allowed["age_days"] = max(
                            0,
                            int(allowed["age_days"])
                            + (date.today() - date.fromisoformat(anchor)).days,
                        )
                    except ValueError:
                        pass
                entry = replace(entry, **allowed, local_state=row["state"])
            if entry.owner.casefold() == owner.casefold():
                result.append(entry)
        return result

    def owners(self, source_dsn: Optional[str] = None) -> tuple[str, ...]:
        """Values for Keeper's 'view tables for user' selector."""
        with self._connect() as connection:
            if source_dsn is None:
                rows = connection.execute(
                    "SELECT DISTINCT owner FROM catalog_snapshot ORDER BY lower(owner)"
                ).fetchall()
            else:
                rows = connection.execute(
                    """
                    SELECT DISTINCT s.owner
                    FROM catalog_snapshot s
                    INNER JOIN catalog_user_refresh r
                        ON r.source_dsn=s.source_dsn
                       AND r.owner=s.owner COLLATE NOCASE
                    WHERE lower(s.source_dsn)=lower(?)
                      AND NOT (
                          r.status='unavailable'
                          AND lower(r.checked_dsn)=lower(?)
                      )
                    ORDER BY lower(s.owner)
                    """,
                    (source_dsn.strip(), source_dsn.strip()),
                ).fetchall()
            if source_dsn is None:
                overlays = connection.execute(
                    "SELECT source_dsn, changes_json FROM catalog_overlay "
                    "WHERE operation='change_owner'"
                ).fetchall()
            else:
                overlays = connection.execute(
                    "SELECT source_dsn, changes_json FROM catalog_overlay "
                    "WHERE operation='change_owner' AND source_dsn=? COLLATE NOCASE",
                    (source_dsn.strip(),),
                ).fetchall()
        owners = {row["owner"] for row in rows}
        for overlay in overlays:
            changes = json.loads(overlay["changes_json"])
            owner = changes.get("owner")
            scope_owner = str(changes.get("_scope_owner") or "")
            if owner and (
                source_dsn is None
                or any(
                    value.casefold() == scope_owner.casefold() for value in owners
                )
            ):
                owners.add(owner)
        return tuple(sorted(owners, key=str.casefold))

    def count(
        self,
        owner: Optional[str] = None,
        source_dsn: Optional[str] = None,
    ) -> int:
        if owner and source_dsn is not None and not self.snapshot_is_available(
            owner, source_dsn
        ):
            return 0
        with self._connect() as connection:
            if owner:
                row = connection.execute(
                    """
                    SELECT COUNT(*) AS total FROM catalog_snapshot
                    WHERE owner=? COLLATE NOCASE
                      AND (? IS NULL OR source_dsn=? COLLATE NOCASE)
                    """,
                    (owner, source_dsn, source_dsn),
                ).fetchone()
            else:
                if source_dsn is None:
                    row = connection.execute(
                        "SELECT COUNT(*) AS total FROM catalog_snapshot"
                    ).fetchone()
                else:
                    row = connection.execute(
                        """
                        SELECT COUNT(*) AS total
                        FROM catalog_snapshot s
                        INNER JOIN catalog_user_refresh r
                            ON r.source_dsn=s.source_dsn
                           AND r.owner=s.owner COLLATE NOCASE
                        WHERE lower(s.source_dsn)=lower(?)
                          AND NOT (
                              r.status='unavailable'
                              AND lower(r.checked_dsn)=lower(?)
                          )
                        """,
                        (source_dsn.strip(), source_dsn.strip()),
                    ).fetchone()
        return int(row["total"])

    def last_refresh(
        self,
        owner: Optional[str] = None,
        source_dsn: Optional[str] = None,
    ) -> Optional[dict]:
        with self._connect() as connection:
            if owner and source_dsn is not None:
                row = connection.execute(
                    """
                    SELECT source_dsn, measured_at, loaded_at, checked_at,
                           snapshot_dsn, checked_dsn,
                           status, row_count, last_error
                    FROM catalog_user_refresh
                    WHERE source_dsn=? COLLATE NOCASE
                      AND owner=? COLLATE NOCASE
                    """,
                    (source_dsn.strip(), owner),
                ).fetchone()
            elif owner:
                row = connection.execute(
                    """
                    SELECT source_dsn, measured_at, loaded_at, checked_at,
                           snapshot_dsn, checked_dsn,
                           status, row_count, last_error
                    FROM catalog_user_refresh WHERE owner=? COLLATE NOCASE
                    ORDER BY checked_at DESC LIMIT 1
                    """,
                    (owner,),
                ).fetchone()
            elif source_dsn is not None:
                row = connection.execute(
                    """
                    SELECT source_dsn, measured_at, loaded_at, checked_at,
                           snapshot_dsn, checked_dsn,
                           status, row_count, last_error
                    FROM catalog_user_refresh
                    WHERE source_dsn=? COLLATE NOCASE
                    ORDER BY checked_at DESC LIMIT 1
                    """,
                    (source_dsn.strip(),),
                ).fetchone()
            else:
                row = connection.execute(
                    """
                    SELECT source_dsn, measured_at, loaded_at, checked_at,
                           snapshot_dsn, checked_dsn,
                           status, row_count, last_error
                    FROM catalog_user_refresh ORDER BY checked_at DESC LIMIT 1
                    """
                ).fetchone()
        return dict(row) if row else None

    def pending_changes(self, source_dsn: Optional[str] = None) -> list[dict[str, Any]]:
        with self._connect() as connection:
            if source_dsn is None:
                rows = connection.execute(
                    "SELECT * FROM catalog_overlay ORDER BY applied_at"
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT * FROM catalog_overlay "
                    "WHERE source_dsn=? COLLATE NOCASE ORDER BY applied_at",
                    (source_dsn.strip(),),
                ).fetchall()
        return [
            {
                "source_dsn": row["source_dsn"],
                "table_name": row["table_name"],
                "operation": row["operation"],
                "applied_at": row["applied_at"],
                "base_measured_at": row["base_measured_at"],
                "changes": json.loads(row["changes_json"]),
                "state": row["state"],
            }
            for row in rows
        ]
