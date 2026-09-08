from __future__ import annotations

import re
from typing import Any

from .errors import MetadataError
from .executor import QueryExecutor, QueryResult
from .models import Column, OwnerKind, QualifiedTable, TableMetadata


class ImpalaMetadataReader:
    def __init__(self, executor: QueryExecutor) -> None:
        self.executor = executor

    def read(self, table: QualifiedTable) -> TableMetadata:
        describe = self.executor.query(f"DESCRIBE {table.sql}")
        columns = self._parse_columns(describe, table)
        create_sql = self._parse_create_sql(
            self.executor.query(f"SHOW CREATE TABLE {table.sql}"), table
        )
        formatted = self._parse_formatted(
            self.executor.query(f"DESCRIBE FORMATTED {table.sql}")
        )
        file_format = self._file_format(create_sql, formatted)
        owner_kind_value = formatted.get("owner type", "USER").upper()
        owner_kind = OwnerKind.ROLE if owner_kind_value == "ROLE" else OwnerKind.USER
        return TableMetadata(
            table=table,
            columns=columns,
            create_sql=create_sql,
            table_type=formatted.get("table type", "MANAGED_TABLE"),
            file_format=file_format,
            owner=formatted.get("owner") or None,
            owner_kind=owner_kind,
        )

    @staticmethod
    def _parse_columns(result: QueryResult, table: QualifiedTable) -> tuple[Column, ...]:
        columns: list[Column] = []
        partition_section = False
        seen: set[tuple[str, bool]] = set()
        for row in result.rows:
            if not row:
                continue
            raw_name = "" if row[0] is None else str(row[0]).strip()
            lower_name = raw_name.lower()
            if lower_name.startswith("# partition information"):
                partition_section = True
                continue
            if not raw_name or raw_name.startswith("#"):
                continue
            if len(row) < 2 or row[1] is None:
                continue
            data_type = str(row[1]).strip()
            if not data_type or data_type.lower() in {"data_type", "type"}:
                continue
            key = (raw_name.lower(), partition_section)
            if key in seen:
                continue
            seen.add(key)
            columns.append(
                Column(
                    name=raw_name,
                    data_type=data_type,
                    comment="" if len(row) < 3 or row[2] is None else str(row[2]).strip(),
                    is_partition_key=partition_section,
                )
            )
        if not columns:
            raise MetadataError(f"DESCRIBE returned no usable columns for {table.display}")
        return tuple(columns)

    @staticmethod
    def _parse_create_sql(result: QueryResult, table: QualifiedTable) -> str:
        lines = [str(row[0]) for row in result.rows if row and row[0] is not None]
        sql = "\n".join(lines).strip()
        if not sql:
            raise MetadataError(f"SHOW CREATE TABLE returned no DDL for {table.display}")
        return sql

    @staticmethod
    def _parse_formatted(result: QueryResult) -> dict[str, str]:
        values: dict[str, str] = {}
        for row in result.rows:
            if not row or row[0] is None:
                continue
            key = str(row[0]).strip().rstrip(":").lower()
            if not key or key.startswith("#") or len(row) < 2 or row[1] is None:
                continue
            value = str(row[1]).strip()
            if value:
                values[key] = value
        return values

    @staticmethod
    def _file_format(create_sql: str, formatted: dict[str, str]) -> str:
        match = re.search(r"\bSTORED\s+AS\s+(\w+)", create_sql, re.IGNORECASE)
        if match:
            return match.group(1).upper()
        input_format = formatted.get("inputformat", "")
        for candidate in ("PARQUET", "TEXT", "ORC", "AVRO", "KUDU", "RCFILE"):
            if candidate in input_format.upper():
                return candidate
        return ""

    def missing_incremental_partitions(
        self,
        metadata: TableMetadata,
    ) -> tuple[dict[str, Any], ...]:
        if not metadata.is_partitioned:
            return ()
        result = self.executor.query(f"SHOW TABLE STATS {metadata.table.sql}")
        normalized = [column.lower().replace(" ", "_") for column in result.columns]
        try:
            incremental_index = normalized.index("incremental_stats")
        except ValueError:
            return ()

        partition_names = [column.name.lower() for column in metadata.partition_columns]
        indexes: list[int] = []
        for name in partition_names:
            try:
                indexes.append(normalized.index(name))
            except ValueError as error:
                raise MetadataError(
                    f"SHOW TABLE STATS did not return partition column {name!r}"
                ) from error

        missing: list[dict[str, Any]] = []
        for row in result.rows:
            flag = str(row[incremental_index]).strip().lower()
            if flag not in {"false", "0", "no", "-1", "null", "none"}:
                continue
            values = {name: row[index] for name, index in zip(partition_names, indexes)}
            if any(str(value).strip().lower() == "total" for value in values.values()):
                continue
            missing.append(values)
        return tuple(missing)

