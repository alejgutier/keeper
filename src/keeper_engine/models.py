from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Mapping, Optional

from .errors import MetadataError
from .identifiers import quote_identifier, validate_identifier


class StringEnum(str, Enum):
    """Python 3.9-compatible equivalent of enum.StrEnum."""

    def __str__(self) -> str:
        return self.value


class Operation(StringEnum):
    RECREATE = "recreate"
    PURGE = "purge"
    COMPUTE_STATS = "compute_stats"
    CHANGE_OWNER = "change_owner"


class JobStatus(StringEnum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    INTERRUPTED = "interrupted"
    RECOVERY_REQUIRED = "recovery_required"
    ROLLED_BACK = "rolled_back"
    CANCELED = "canceled"


class StepStatus(StringEnum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    SKIPPED = "skipped"


class RecreateState(StringEnum):
    PLANNED = "planned"
    STAGING = "staging"
    STAGED = "staged"
    ORIGINAL_BACKED_UP = "original_backed_up"
    CUTOVER = "cutover"
    VERIFIED = "verified"
    ROLLING_BACK = "rolling_back"
    COMPLETED = "completed"
    ROLLED_BACK = "rolled_back"
    MANUAL_REVIEW = "manual_review"
    ABORTED = "aborted"
    DISMISSED = "dismissed"
    BACKUP_REMOVED = "backup_removed"


class StatsMode(StringEnum):
    FULL = "full"
    INCREMENTAL_MISSING = "incremental_missing"
    INCREMENTAL_SELECTED = "incremental_selected"


class OwnerKind(StringEnum):
    USER = "USER"
    ROLE = "ROLE"


class QualityLevel(StringEnum):
    RAPID = "rapid"
    STANDARD = "standard"
    STRICT = "strict"


class RecreateMode(StringEnum):
    """Physical copy strategy used while building the safe candidate table."""

    AUTO = "auto"
    FULL = "full"
    PARTITIONS = "partitions"


@dataclass(frozen=True)
class QualifiedTable:
    database: str
    table: str

    def __post_init__(self) -> None:
        validate_identifier(self.database, label="database name")
        validate_identifier(self.table, label="table name")

    @classmethod
    def parse(cls, value: str) -> "QualifiedTable":
        parts = value.split(".")
        if len(parts) != 2:
            raise MetadataError("Table names must use the form database.table")
        return cls(parts[0], parts[1])

    @property
    def sql(self) -> str:
        return f"{quote_identifier(self.database)}.{quote_identifier(self.table)}"

    @property
    def display(self) -> str:
        return f"{self.database}.{self.table}"


@dataclass(frozen=True)
class Column:
    name: str
    data_type: str
    comment: str = ""
    is_partition_key: bool = False

    def __post_init__(self) -> None:
        validate_identifier(self.name, label="column name")
        if not self.data_type.strip():
            raise MetadataError(f"Column {self.name!r} has no data type")

    @property
    def sql(self) -> str:
        return quote_identifier(self.name)


@dataclass(frozen=True)
class TableMetadata:
    table: QualifiedTable
    columns: tuple[Column, ...]
    create_sql: str
    table_type: str = "MANAGED_TABLE"
    file_format: str = ""
    owner: Optional[str] = None
    owner_kind: OwnerKind = OwnerKind.USER

    def __post_init__(self) -> None:
        if not self.columns:
            raise MetadataError(f"No columns were found for {self.table.display}")
        names = [column.name.lower() for column in self.columns]
        if len(names) != len(set(names)):
            raise MetadataError(f"Duplicate columns found for {self.table.display}")

    @property
    def partition_columns(self) -> tuple[Column, ...]:
        return tuple(column for column in self.columns if column.is_partition_key)

    @property
    def data_columns(self) -> tuple[Column, ...]:
        return tuple(column for column in self.columns if not column.is_partition_key)

    @property
    def is_partitioned(self) -> bool:
        return bool(self.partition_columns)

    @property
    def is_external(self) -> bool:
        value = self.table_type.upper()
        return "EXTERNAL" in value or self.create_sql.lstrip().upper().startswith(
            "CREATE EXTERNAL TABLE"
        )

    @property
    def is_kudu(self) -> bool:
        text = f"{self.file_format} {self.create_sql}".upper()
        return "KUDU" in text

    @property
    def is_view(self) -> bool:
        return self.create_sql.lstrip().upper().startswith("CREATE VIEW")


@dataclass(frozen=True)
class PartitionSpec:
    values: Mapping[str, Any]


@dataclass(frozen=True)
class EngineEvent:
    level: str
    step: str
    message: str
    job_id: Optional[str] = None
    table: Optional[str] = None
    details: Mapping[str, Any] = field(default_factory=dict)
