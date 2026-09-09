from __future__ import annotations

import re
from typing import Any, Optional

from .errors import MetadataError
from .executor import QueryExecutor, QueryResult
from .models import Column, OwnerKind, PartitionSpec, QualifiedTable, TableMetadata


class ImpalaMetadataReader:
    def __init__(self, executor: QueryExecutor) -> None:
        self.executor = executor

    def read(self, table: QualifiedTable) -> TableMetadata:
        describe = self.executor.query(f"DESCRIBE {table.sql}")
        columns = self._parse_columns(describe, table)
        create_sql = self._parse_create_sql(
            self.executor.query(f"SHOW CREATE TABLE {table.sql}"), table
        )
        columns = self._reconcile_partition_columns(columns, create_sql, table)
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

    def owner(self, table: QualifiedTable) -> tuple[Optional[str], OwnerKind]:
        """Read only the ownership fields needed during recreation closure."""

        formatted = self._parse_formatted(
            self.executor.query(f"DESCRIBE FORMATTED {table.sql}")
        )
        owner_kind = (
            OwnerKind.ROLE
            if formatted.get("owner type", "USER").upper() == "ROLE"
            else OwnerKind.USER
        )
        return formatted.get("owner") or None, owner_kind

    def partitions(self, metadata: TableMetadata) -> tuple[PartitionSpec, ...]:
        """Return every concrete partition using Impala's metadata result."""

        if not metadata.is_partitioned:
            return ()
        result = self.executor.query(f"SHOW TABLE STATS {metadata.table.sql}")
        normalized = [column.lower().replace(" ", "_") for column in result.columns]
        partition_names = [column.name.lower() for column in metadata.partition_columns]
        indexes: list[int] = []
        for name in partition_names:
            try:
                indexes.append(normalized.index(name))
            except ValueError as error:
                raise MetadataError(
                    f"SHOW TABLE STATS did not return partition column {name!r}"
                ) from error

        values: list[PartitionSpec] = []
        seen: set[tuple[Any, ...]] = set()
        for row in result.rows:
            partition_values = tuple(row[index] for index in indexes)
            if any(
                str(value).strip().casefold() == "total"
                for value in partition_values
            ):
                continue
            if partition_values in seen:
                continue
            seen.add(partition_values)
            values.append(
                PartitionSpec(
                    {
                        column.name: value
                        for column, value in zip(
                            metadata.partition_columns, partition_values
                        )
                    }
                )
            )
        return tuple(sorted(values, key=lambda item: repr(tuple(item.values.values()))))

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
            marker = lower_name.lstrip("# ").strip()
            if marker.startswith("partition information"):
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

    @classmethod
    def _reconcile_partition_columns(
        cls,
        columns: tuple[Column, ...],
        create_sql: str,
        table: QualifiedTable,
    ) -> tuple[Column, ...]:
        """Use SHOW CREATE TABLE as the authoritative partition contract.

        Some ODBC/Impala combinations alter or omit the visual partition marker
        returned by DESCRIBE.  SHOW CREATE TABLE still carries the ordered
        PARTITIONED BY clause, so it can safely repair those flags before any
        INSERT statement is generated.
        """
        partition_names = cls._partition_names_from_create_sql(create_sql)
        if not partition_names:
            return columns

        by_name = {}
        for column in columns:
            by_name.setdefault(column.name.casefold(), column)
        missing = [name for name in partition_names if name.casefold() not in by_name]
        if missing:
            raise MetadataError(
                "SHOW CREATE TABLE y DESCRIBE no coinciden para {}: faltan las "
                "particiones {}".format(table.display, ", ".join(missing))
            )

        partition_keys = {name.casefold() for name in partition_names}
        data_columns = [
            Column(column.name, column.data_type, column.comment, False)
            for name, column in by_name.items()
            if name not in partition_keys
        ]
        partition_columns = [
            Column(
                by_name[name.casefold()].name,
                by_name[name.casefold()].data_type,
                by_name[name.casefold()].comment,
                True,
            )
            for name in partition_names
        ]
        return tuple(data_columns + partition_columns)

    @classmethod
    def _partition_names_from_create_sql(cls, create_sql: str) -> tuple[str, ...]:
        match = re.search(r"\bPARTITIONED\s+BY\s*\(", create_sql, re.IGNORECASE)
        if not match:
            return ()
        body = cls._balanced_parenthesis_body(create_sql, match.end() - 1)
        names: list[str] = []
        for definition in cls._split_top_level(body):
            identifier = re.match(
                r"\s*(?:`([^`]+)`|([A-Za-z_][A-Za-z0-9_]*))",
                definition,
            )
            if identifier:
                names.append(identifier.group(1) or identifier.group(2))
        return tuple(names)

    @staticmethod
    def _balanced_parenthesis_body(sql: str, opening_index: int) -> str:
        depth = 0
        quote = ""
        for index in range(opening_index, len(sql)):
            character = sql[index]
            if quote:
                if character == quote:
                    quote = ""
                continue
            if character in {"'", '"'}:
                quote = character
            elif character == "(":
                depth += 1
            elif character == ")":
                depth -= 1
                if depth == 0:
                    return sql[opening_index + 1 : index]
        return ""

    @staticmethod
    def _split_top_level(value: str) -> tuple[str, ...]:
        parts: list[str] = []
        start = 0
        depth = 0
        quote = ""
        for index, character in enumerate(value):
            if quote:
                if character == quote:
                    quote = ""
                continue
            if character in {"'", '"'}:
                quote = character
            elif character == "(":
                depth += 1
            elif character == ")":
                depth = max(0, depth - 1)
            elif character == "," and depth == 0:
                parts.append(value[start:index])
                start = index + 1
        parts.append(value[start:])
        return tuple(part for part in parts if part.strip())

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
