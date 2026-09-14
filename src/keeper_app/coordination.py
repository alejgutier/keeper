from __future__ import annotations

import hashlib
import re
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable, Dict, Optional, TypeVar

from keeper_engine import QualifiedTable
from keeper_engine.identifiers import quote_identifier, sql_literal


T = TypeVar("T")


class CoordinationError(RuntimeError):
    """Base error for fail-closed cross-workstation coordination."""


class CycleOwnedElsewhereError(CoordinationError):
    pass


@dataclass(frozen=True)
class CycleClaim:
    acquired: bool
    completed: bool = False
    job_id: str = ""
    owner: str = ""
    computer: str = ""


class ImpalaAutomationCoordinator:
    """Atomic scheduler and cycle claims stored in the profile's temp database.

    Impala does not provide transactional advisory locks. `CREATE TABLE` on a
    deterministic name is nevertheless atomic at catalog level and is already
    the primitive used by Keeper's table lock. Tiny metadata-only marker tables
    therefore provide one winner across PCs without writing user data.
    """

    SCHEDULER_LEASE_SECONDS = 90
    CYCLE_LEASE_SECONDS = 30 * 60
    CYCLE_HEARTBEAT_SECONDS = 5 * 60
    LEDGER_TABLE = "__keeper_automation_ledger"

    def __init__(
        self,
        executor,
        temporary_database: str,
        *,
        instance_id: str,
        actor_user: str,
        computer_name: str,
    ) -> None:
        self.executor = executor
        self.temporary_database = temporary_database
        self.instance_id = instance_id
        self.actor_user = actor_user or "desconocido"
        self.computer_name = computer_name or "desconocido"

    def try_acquire_scheduler(self, profile_identity: str) -> bool:
        marker = self._marker("scheduler", profile_identity)
        now = datetime.now(timezone.utc)
        properties = self._properties(marker) if self._exists(marker) else {}
        if properties.get("keeper.instance_id") == self.instance_id:
            self._renew(
                marker,
                now + timedelta(seconds=self.SCHEDULER_LEASE_SECONDS),
            )
            return True
        if properties and not self._expired(properties, now):
            return False
        if properties:
            self._drop_if_unchanged(marker, properties)
        created = self._try_create(
            marker,
            {
                "keeper.kind": "scheduler",
                "keeper.instance_id": self.instance_id,
                "keeper.actor": self.actor_user,
                "keeper.computer": self.computer_name,
                "keeper.created_at": now.isoformat(),
                "keeper.lease_until": (
                    now + timedelta(seconds=self.SCHEDULER_LEASE_SECONDS)
                ).isoformat(),
            },
        )
        if not created:
            return False
        observed = self._properties(marker)
        return observed.get("keeper.instance_id", self.instance_id) == self.instance_id

    def release_scheduler(self, profile_identity: str) -> None:
        marker = self._marker("scheduler", profile_identity)
        if not self._exists(marker):
            return
        properties = self._properties(marker)
        if properties.get("keeper.instance_id") == self.instance_id:
            self.executor.execute("DROP TABLE IF EXISTS {} PURGE".format(marker.sql))

    def claim_cycle(
        self,
        table_name: str,
        schedule_slot: str,
        claim_token: str,
    ) -> CycleClaim:
        identity = "{}|{}".format(table_name.casefold(), schedule_slot)
        completed_job = self._completed_cycle(identity)
        if completed_job is not None:
            return CycleClaim(False, completed=True, job_id=completed_job)
        marker = self._marker("cycle", identity)
        now = datetime.now(timezone.utc)
        if self._exists(marker):
            properties = self._properties(marker)
            if properties.get("keeper.state") == "succeeded":
                completed_job_id = properties.get("keeper.job_id", "")
                observed_token = properties.get("keeper.claim_token", "")
                if observed_token:
                    try:
                        self._publish_completed_cycle(
                            marker,
                            table_name,
                            schedule_slot,
                            observed_token,
                            completed_job_id,
                        )
                    except Exception:
                        # The succeeded marker itself remains durable proof and
                        # is intentionally retained until ledger publication.
                        pass
                return CycleClaim(
                    False,
                    completed=True,
                    job_id=completed_job_id,
                    owner=properties.get("keeper.actor", ""),
                    computer=properties.get("keeper.computer", ""),
                )
            if properties.get("keeper.claim_token") == claim_token:
                self._renew(
                    marker,
                    now + timedelta(seconds=self.CYCLE_LEASE_SECONDS),
                )
                return CycleClaim(True)
            if properties.get("keeper.state") == "failed":
                # A failure may have left recoverable physical assets known
                # only to the original journal. Another workstation must not
                # reinterpret it as an unattended retry.
                return CycleClaim(
                    False,
                    owner=properties.get("keeper.actor", ""),
                    computer=properties.get("keeper.computer", ""),
                )
            if not self._expired(properties, now):
                return CycleClaim(
                    False,
                    owner=properties.get("keeper.actor", ""),
                    computer=properties.get("keeper.computer", ""),
                )
            self._drop_if_unchanged(marker, properties)
        created = self._try_create(
            marker,
            {
                "keeper.kind": "cycle",
                "keeper.table": table_name,
                "keeper.schedule_slot": schedule_slot,
                "keeper.claim_token": claim_token,
                "keeper.instance_id": self.instance_id,
                "keeper.actor": self.actor_user,
                "keeper.computer": self.computer_name,
                "keeper.state": "claimed",
                "keeper.created_at": now.isoformat(),
                "keeper.lease_until": (
                    now + timedelta(seconds=self.CYCLE_LEASE_SECONDS)
                ).isoformat(),
            },
        )
        if created:
            return CycleClaim(True)
        properties = self._properties(marker)
        return CycleClaim(
            False,
            completed=properties.get("keeper.state") == "succeeded",
            job_id=properties.get("keeper.job_id", ""),
            owner=properties.get("keeper.actor", ""),
            computer=properties.get("keeper.computer", ""),
        )

    def run_claimed_cycle(
        self,
        table_name: str,
        schedule_slot: str,
        claim_token: str,
        operation: Callable[[], T],
    ) -> T:
        claim = self.claim_cycle(table_name, schedule_slot, claim_token)
        if claim.completed:
            return claim.job_id  # type: ignore[return-value]
        if not claim.acquired:
            holder = "{} en {}".format(
                claim.owner or "otro usuario",
                claim.computer or "otro equipo",
            )
            raise CycleOwnedElsewhereError(
                "El ciclo automático {} de {} ya fue adjudicado a {}".format(
                    schedule_slot, table_name, holder
                )
            )
        marker = self._marker(
            "cycle", "{}|{}".format(table_name.casefold(), schedule_slot)
        )
        stop = threading.Event()
        heartbeat = threading.Thread(
            target=self._cycle_heartbeat,
            args=(marker, claim_token, stop),
            name="keeper-cycle-{}".format(claim_token[:8]),
            daemon=True,
        )
        heartbeat.start()
        try:
            result = operation()
        except Exception as error:
            try:
                self._set_cycle_state(
                    marker, claim_token, "failed", error=str(error)
                )
            except Exception:
                # Preserve the engine failure and its local recovery journal.
                # The marker lease and the physical table lock remain the
                # conservative barriers if coordination is temporarily down.
                pass
            raise
        else:
            self._set_cycle_state(
                marker,
                claim_token,
                "succeeded",
                job_id=str(result or ""),
            )
            self._publish_completed_cycle(
                marker,
                table_name,
                schedule_slot,
                claim_token,
                str(result or ""),
            )
            return result
        finally:
            stop.set()
            heartbeat.join(timeout=10)

    def complete_existing_claim(
        self,
        table_name: str,
        schedule_slot: str,
        claim_token: str,
        job_id: str,
    ) -> bool:
        """Publish a local durable success after a former metadata outage."""

        claim = self.claim_cycle(table_name, schedule_slot, claim_token)
        if claim.completed:
            return True
        if not claim.acquired:
            return False
        marker = self._marker(
            "cycle", "{}|{}".format(table_name.casefold(), schedule_slot)
        )
        self._set_cycle_state(
            marker, claim_token, "succeeded", job_id=str(job_id or "")
        )
        self._publish_completed_cycle(
            marker, table_name, schedule_slot, claim_token, str(job_id or "")
        )
        return True

    def _publish_completed_cycle(
        self,
        marker: QualifiedTable,
        table_name: str,
        schedule_slot: str,
        claim_token: str,
        job_id: str,
    ) -> None:
        identity = "{}|{}".format(table_name.casefold(), schedule_slot)
        self._ensure_ledger()
        recorded_at = datetime.now(timezone.utc).isoformat()
        ledger = QualifiedTable(self.temporary_database, self.LEDGER_TABLE)
        self.executor.execute(
            "INSERT INTO {} VALUES ({})".format(
                ledger.sql,
                ", ".join(
                    sql_literal(value)
                    for value in (
                        self._cycle_key(identity),
                        table_name,
                        schedule_slot,
                        "succeeded",
                        claim_token,
                        self.instance_id,
                        self.actor_user,
                        self.computer_name,
                        job_id,
                        recorded_at,
                    )
                ),
            )
        )
        if self._completed_cycle(identity) is None:
            raise CoordinationError(
                "Impala no confirmó el registro central del ciclo completado"
            )
        properties = self._properties(marker, fresh=True)
        if properties.get("keeper.claim_token") == claim_token:
            execute = getattr(self.executor, "execute_fresh", None)
            (execute if callable(execute) else self.executor.execute)(
                "DROP TABLE IF EXISTS {} PURGE".format(marker.sql)
            )

    def _ensure_ledger(self) -> None:
        ledger = QualifiedTable(self.temporary_database, self.LEDGER_TABLE)
        if self._exists(ledger):
            return
        sql = (
            "CREATE TABLE {} ("
            "cycle_key STRING, table_name STRING, schedule_slot STRING, "
            "state STRING, claim_token STRING, instance_id STRING, actor STRING, "
            "computer STRING, job_id STRING, recorded_at STRING"
            ") STORED AS PARQUET"
        ).format(ledger.sql)
        try:
            self.executor.execute(sql)
        except Exception:
            if not self._exists(ledger):
                raise

    def _completed_cycle(self, identity: str) -> Optional[str]:
        self._ensure_ledger()
        ledger = QualifiedTable(self.temporary_database, self.LEDGER_TABLE)
        result = self.executor.query(
            "SELECT job_id FROM {} WHERE cycle_key={} AND state='succeeded' "
            "ORDER BY recorded_at DESC LIMIT 1".format(
                ledger.sql, sql_literal(self._cycle_key(identity))
            )
        )
        if not result.rows:
            return None
        return str(result.rows[0][0] or "")

    @staticmethod
    def _cycle_key(identity: str) -> str:
        return hashlib.sha256(identity.encode("utf-8")).hexdigest()

    def _cycle_heartbeat(
        self,
        marker: QualifiedTable,
        claim_token: str,
        stop: threading.Event,
    ) -> None:
        while not stop.wait(self.CYCLE_HEARTBEAT_SECONDS):
            try:
                properties = self._properties(marker, fresh=True)
                if properties.get("keeper.claim_token") != claim_token:
                    return
                self._renew(
                    marker,
                    datetime.now(timezone.utc)
                    + timedelta(seconds=self.CYCLE_LEASE_SECONDS),
                    fresh=True,
                )
            except Exception:
                # The physical table lock remains the final mutation guard. A
                # temporary metadata outage is retried on the next heartbeat.
                continue

    def _set_cycle_state(
        self,
        marker: QualifiedTable,
        claim_token: str,
        state: str,
        *,
        job_id: str = "",
        error: str = "",
    ) -> None:
        properties = self._properties(marker, fresh=True)
        if properties.get("keeper.claim_token") not in {"", claim_token}:
            raise CoordinationError(
                "Keeper perdió la adjudicación central del ciclo automático"
            )
        now = datetime.now(timezone.utc)
        values = {
            "keeper.state": state,
            "keeper.finished_at": now.isoformat(),
            "keeper.lease_until": now.isoformat(),
        }
        if job_id:
            values["keeper.job_id"] = job_id
        if error:
            values["keeper.error_digest"] = hashlib.sha256(
                error.encode("utf-8", errors="replace")
            ).hexdigest()[:16]
        self._alter_properties(marker, values, fresh=True)

    def _renew(
        self,
        marker: QualifiedTable,
        deadline: datetime,
        *,
        fresh: bool = False,
    ) -> None:
        self._alter_properties(
            marker,
            {
                "keeper.heartbeat_at": datetime.now(timezone.utc).isoformat(),
                "keeper.lease_until": deadline.isoformat(),
            },
            fresh=fresh,
        )

    def _alter_properties(
        self,
        marker: QualifiedTable,
        properties: Dict[str, str],
        *,
        fresh: bool = False,
    ) -> None:
        sql = "ALTER TABLE {} SET TBLPROPERTIES ({})".format(
            marker.sql,
            ", ".join(
                "{}={}".format(sql_literal(key), sql_literal(value))
                for key, value in properties.items()
            ),
        )
        execute = getattr(self.executor, "execute_fresh", None) if fresh else None
        (execute if callable(execute) else self.executor.execute)(sql)

    def _try_create(
        self,
        marker: QualifiedTable,
        properties: Dict[str, str],
    ) -> bool:
        sql = (
            "CREATE TABLE {} (keeper_token STRING) STORED AS PARQUET "
            "TBLPROPERTIES ({})"
        ).format(
            marker.sql,
            ", ".join(
                "{}={}".format(sql_literal(key), sql_literal(value))
                for key, value in properties.items()
            ),
        )
        try:
            self.executor.execute(sql)
        except Exception:
            if self._exists(marker):
                return False
            raise
        return True

    def _drop_if_unchanged(
        self,
        marker: QualifiedTable,
        observed: Dict[str, str],
    ) -> None:
        current = self._properties(marker, fresh=True)
        identity_keys = ("keeper.instance_id", "keeper.claim_token", "keeper.created_at")
        if any(current.get(key) != observed.get(key) for key in identity_keys):
            return
        execute = getattr(self.executor, "execute_fresh", None)
        (execute if callable(execute) else self.executor.execute)(
            "DROP TABLE IF EXISTS {} PURGE".format(marker.sql)
        )

    def _exists(self, marker: QualifiedTable) -> bool:
        query = getattr(self.executor, "query_fresh", None)
        if not callable(query):
            query = self.executor.query
        result = query(
            "SHOW TABLES IN {} LIKE {}".format(
                quote_identifier(marker.database),
                sql_literal(marker.table),
            )
        )
        return any(
            str(value).strip().casefold() == marker.table.casefold()
            for row in result.rows
            for value in row
            if value is not None
        )

    def _properties(
        self,
        marker: QualifiedTable,
        *,
        fresh: bool = False,
    ) -> Dict[str, str]:
        query = getattr(self.executor, "query_fresh", None) if fresh else None
        if not callable(query):
            query = self.executor.query
        properties: Dict[str, str] = {}
        assignment = re.compile(
            r"['\"]?(keeper\.[a-z0-9_.-]+)['\"]?\s*[=:]\s*"
            r"(?:['\"]([^'\"]*)['\"]|([^,\s\)]+))",
            re.IGNORECASE,
        )
        for sql in (
            "SHOW TBLPROPERTIES {}".format(marker.sql),
            "DESCRIBE FORMATTED {}".format(marker.sql),
            "SHOW CREATE TABLE {}".format(marker.sql),
        ):
            try:
                result = query(sql)
            except Exception:
                continue
            for row in result.rows:
                cells = tuple(
                    "" if value is None else str(value).strip() for value in row
                )
                for index, cell in enumerate(cells):
                    key = cell.strip("`'\" ").rstrip(":").casefold()
                    if key.startswith("keeper.") and index + 1 < len(cells):
                        properties[key] = cells[index + 1].strip("'\" ")
                    for match in assignment.finditer(cell):
                        properties[match.group(1).casefold()] = (
                            match.group(2)
                            if match.group(2) is not None
                            else match.group(3)
                        )
            if properties:
                break
        return properties

    @staticmethod
    def _expired(properties: Dict[str, str], now: datetime) -> bool:
        value = properties.get("keeper.lease_until", "")
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return False
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc) <= now

    def _marker(self, kind: str, identity: str) -> QualifiedTable:
        digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:24]
        return QualifiedTable(
            self.temporary_database,
            "__keeper_{}_{}".format(kind, digest),
        )
