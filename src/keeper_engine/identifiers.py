from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from datetime import date, datetime
from typing import Any

from .errors import InvalidIdentifierError


_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_PRINCIPAL = re.compile(r"^[A-Za-z_][A-Za-z0-9_.@-]*$")


def validate_identifier(value: str, *, label: str = "identifier") -> str:
    if not _IDENTIFIER.fullmatch(value):
        raise InvalidIdentifierError(f"Invalid {label}: {value!r}")
    return value


def validate_principal(value: str) -> str:
    if not _PRINCIPAL.fullmatch(value):
        raise InvalidIdentifierError(f"Invalid Impala principal: {value!r}")
    return value


def quote_identifier(value: str) -> str:
    return f"`{validate_identifier(value)}`"


def quote_principal(value: str) -> str:
    return f"`{validate_principal(value)}`"


def sql_literal(value: Any) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, (date, datetime)):
        return "'" + value.isoformat().replace("'", "''") + "'"
    if isinstance(value, str):
        return "'" + value.replace("'", "''") + "'"
    raise TypeError(f"Unsupported SQL literal type: {type(value).__name__}")


def sql_typed_literal(value: Any, data_type: str) -> str:
    """Render a literal according to the Impala column type.

    ODBC commonly returns partition values as strings, even when the Impala
    partition column is numeric.  Quoting those values changes their type and
    makes INSERT/WHERE partition clauses fail.  This helper keeps strings
    quoted while rendering numeric and boolean partitions with their real SQL
    type.
    """
    if value is None:
        return "NULL"

    base_type = str(data_type or "").strip().upper().split("(", 1)[0].strip()
    if base_type in {"TINYINT", "SMALLINT", "INT", "INTEGER", "BIGINT"}:
        text = str(value).strip()
        if isinstance(value, bool) or not re.fullmatch(r"[+-]?\d+", text):
            raise ValueError(
                f"Invalid {base_type} partition value: {value!r}"
            )
        return str(int(text))

    if base_type in {"DECIMAL", "FLOAT", "DOUBLE", "REAL"}:
        try:
            number = Decimal(str(value).strip())
        except (InvalidOperation, ValueError) as error:
            raise ValueError(
                f"Invalid {base_type} partition value: {value!r}"
            ) from error
        if not number.is_finite():
            raise ValueError(f"Invalid {base_type} partition value: {value!r}")
        return format(number, "f")

    if base_type == "BOOLEAN":
        if isinstance(value, bool):
            return "TRUE" if value else "FALSE"
        normalized = str(value).strip().casefold()
        if normalized in {"true", "1", "yes", "si", "sí"}:
            return "TRUE"
        if normalized in {"false", "0", "no"}:
            return "FALSE"
        raise ValueError(f"Invalid BOOLEAN partition value: {value!r}")

    return sql_literal(value)
