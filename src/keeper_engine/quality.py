from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .errors import QualityCheckError
from .executor import QueryExecutor
from .identifiers import sql_typed_literal
from .metadata import ImpalaMetadataReader
from .models import PartitionSpec, QualifiedTable, QualityLevel, TableMetadata


@dataclass(frozen=True)
class QualityCheck:
    name: str
    passed: bool
    expected: Any
    actual: Any


@dataclass(frozen=True)
class QualityReport:
    source: str
    target: str
    checks: tuple[QualityCheck, ...]

    @property
    def passed(self) -> bool:
        return all(check.passed for check in self.checks)

    def ensure_passed(self) -> None:
        if self.passed:
            return
        failures = "; ".join(
            f"{check.name}: expected={check.expected!r}, actual={check.actual!r}"
            for check in self.checks
            if not check.passed
        )
        raise QualityCheckError(
            f"Quality validation failed for {self.source} -> {self.target}: {failures}"
        )


class DataQualityInspector:
    def __init__(
        self,
        executor: QueryExecutor,
        metadata_reader: ImpalaMetadataReader,
    ) -> None:
        self.executor = executor
        self.metadata_reader = metadata_reader

    def compare(
        self,
        source: QualifiedTable,
        target: QualifiedTable,
        source_metadata: TableMetadata,
        level: QualityLevel = QualityLevel.STRICT,
    ) -> QualityReport:
        target_metadata = self.metadata_reader.read(target)
        checks: list[QualityCheck] = []

        source_schema = self._schema_signature(source_metadata)
        target_schema = self._schema_signature(target_metadata)
        checks.append(
            QualityCheck(
                name="schema",
                passed=source_schema == target_schema,
                expected=source_schema,
                actual=target_schema,
            )
        )

        if level is QualityLevel.STRICT:
            source_fingerprint = self._content_fingerprint(source, source_metadata)
            target_fingerprint = self._content_fingerprint(target, target_metadata)
            # The first value of the strict fingerprint is COUNT(*). Reusing it
            # avoids two additional full-table scans without weakening quality.
            source_count = int(source_fingerprint[0])
            target_count = int(target_fingerprint[0])
            checks.append(
                QualityCheck(
                    name="row_count",
                    passed=source_count == target_count,
                    expected=source_count,
                    actual=target_count,
                )
            )
            checks.append(
                QualityCheck(
                    name="content_fingerprint",
                    passed=source_fingerprint == target_fingerprint,
                    expected=source_fingerprint,
                    actual=target_fingerprint,
                )
            )
        else:
            source_count = self._row_count(source)
            target_count = self._row_count(target)
            checks.append(
                QualityCheck(
                    name="row_count",
                    passed=source_count == target_count,
                    expected=source_count,
                    actual=target_count,
                )
            )

        if source_metadata.is_partitioned and level in {
            QualityLevel.STANDARD,
            QualityLevel.STRICT,
        }:
            source_partitions = self._partition_profile(
                source,
                source_metadata,
                include_counts=level is QualityLevel.STRICT,
            )
            target_partitions = self._partition_profile(
                target,
                target_metadata,
                include_counts=level is QualityLevel.STRICT,
            )
            checks.append(
                QualityCheck(
                    name=(
                        "partition_row_counts"
                        if level is QualityLevel.STRICT
                        else "partition_values"
                    ),
                    passed=source_partitions == target_partitions,
                    expected=source_partitions,
                    actual=target_partitions,
                )
            )

        report = QualityReport(source.display, target.display, tuple(checks))
        report.ensure_passed()
        return report

    def compare_partition(
        self,
        source: QualifiedTable,
        target: QualifiedTable,
        metadata: TableMetadata,
        partition: PartitionSpec,
        level: QualityLevel = QualityLevel.STRICT,
    ) -> QualityReport:
        """Validate one isolated candidate partition before checkpointing it."""

        where = self.partition_predicate(metadata, partition)
        checks: list[QualityCheck] = []
        if level is QualityLevel.STRICT:
            source_fingerprint = self._content_fingerprint(
                source, metadata, where=where
            )
            target_fingerprint = self._content_fingerprint(
                target, metadata, where=where
            )
            checks.extend(
                (
                    QualityCheck(
                        "row_count",
                        source_fingerprint[0] == target_fingerprint[0],
                        source_fingerprint[0],
                        target_fingerprint[0],
                    ),
                    QualityCheck(
                        "content_fingerprint",
                        source_fingerprint == target_fingerprint,
                        source_fingerprint,
                        target_fingerprint,
                    ),
                )
            )
        else:
            source_count = self._row_count(source, where=where)
            target_count = self._row_count(target, where=where)
            checks.append(
                QualityCheck(
                    "row_count",
                    source_count == target_count,
                    source_count,
                    target_count,
                )
            )
        report = QualityReport(source.display, target.display, tuple(checks))
        report.ensure_passed()
        return report

    def compare_partitions(
        self,
        source: QualifiedTable,
        target: QualifiedTable,
        metadata: TableMetadata,
        partitions: tuple[PartitionSpec, ...],
        level: QualityLevel = QualityLevel.RAPID,
    ) -> QualityReport:
        """Validate a small partition group with only two aggregate queries."""

        if not partitions:
            raise QualityCheckError("Partition batch cannot be empty")
        where = " OR ".join(
            "({})".format(self.partition_predicate(metadata, partition))
            for partition in partitions
        )
        if level is QualityLevel.STRICT:
            source_value = self._content_fingerprint(source, metadata, where=where)
            target_value = self._content_fingerprint(target, metadata, where=where)
            checks = (
                QualityCheck(
                    "row_count",
                    source_value[0] == target_value[0],
                    source_value[0],
                    target_value[0],
                ),
                QualityCheck(
                    "content_fingerprint",
                    source_value == target_value,
                    source_value,
                    target_value,
                ),
            )
        else:
            source_value = self._row_count(source, where=where)
            target_value = self._row_count(target, where=where)
            checks = (
                QualityCheck(
                    "row_count",
                    source_value == target_value,
                    source_value,
                    target_value,
                ),
            )
        report = QualityReport(source.display, target.display, checks)
        report.ensure_passed()
        return report

    @staticmethod
    def partition_predicate(
        metadata: TableMetadata,
        partition: PartitionSpec,
    ) -> str:
        supplied = {str(name).casefold(): value for name, value in partition.values.items()}
        expected = {column.name.casefold() for column in metadata.partition_columns}
        if set(supplied) != expected:
            raise QualityCheckError(
                "Partition keys do not match the table contract: expected={}, actual={}".format(
                    sorted(expected), sorted(supplied)
                )
            )
        predicates = []
        for column in metadata.partition_columns:
            value = supplied[column.name.casefold()]
            predicates.append(
                "{} IS NULL".format(column.sql)
                if value is None
                else "{}={}".format(
                    column.sql,
                    sql_typed_literal(value, column.data_type),
                )
            )
        return " AND ".join(predicates)

    @staticmethod
    def _schema_signature(metadata: TableMetadata) -> tuple[tuple[str, str, bool], ...]:
        return tuple(
            (
                column.name.lower(),
                " ".join(column.data_type.lower().split()),
                column.is_partition_key,
            )
            for column in metadata.columns
        )

    def _row_count(self, table: QualifiedTable, *, where: str = "") -> int:
        sql = f"SELECT COUNT(*) AS row_count FROM {table.sql}"
        if where:
            sql += f" WHERE {where}"
        result = self.executor.query(sql)
        value = result.first_value
        if value is None:
            raise QualityCheckError(f"COUNT(*) returned no value for {table.display}")
        return int(value)

    def _content_fingerprint(
        self,
        table: QualifiedTable,
        metadata: TableMetadata,
        *,
        where: str = "",
    ) -> tuple[Any, ...]:
        complex_columns = [
            column.name
            for column in metadata.columns
            if column.data_type.strip().upper().startswith(("ARRAY", "MAP", "STRUCT"))
        ]
        if complex_columns:
            raise QualityCheckError(
                "Strict content validation does not support complex columns: {}".format(
                    ", ".join(complex_columns)
                )
            )
        expressions = ["COUNT(*) AS keeper_rows"]
        for index, column in enumerate(metadata.columns, start=1):
            value_hash = f"FNV_HASH({column.sql})"
            expressions.extend(
                (
                    f"COUNT({column.sql}) AS keeper_nn_{index}",
                    f"MIN({value_hash}) AS keeper_min_{index}",
                    f"MAX({value_hash}) AS keeper_max_{index}",
                    "SUM(CAST({} AS DECIMAL(38,0))) AS keeper_sum_{}".format(
                        value_hash,
                        index,
                    ),
                )
            )
        sql = "SELECT {} FROM {}".format(", ".join(expressions), table.sql)
        if where:
            sql += " WHERE " + where
        result = self.executor.query(sql)
        if len(result.rows) != 1:
            raise QualityCheckError(
                "Content fingerprint returned an invalid result for {}".format(
                    table.display
                )
            )
        return tuple(result.rows[0])

    def _partition_profile(
        self,
        table: QualifiedTable,
        metadata: TableMetadata,
        *,
        include_counts: bool,
    ) -> tuple[tuple[Any, ...], ...]:
        columns = ", ".join(column.sql for column in metadata.partition_columns)
        if include_counts:
            sql = (
                f"SELECT {columns}, COUNT(*) AS row_count FROM {table.sql} "
                f"GROUP BY {columns}"
            )
        else:
            sql = f"SELECT DISTINCT {columns} FROM {table.sql}"
        rows = self.executor.query(sql).rows
        return tuple(sorted(rows, key=repr))
