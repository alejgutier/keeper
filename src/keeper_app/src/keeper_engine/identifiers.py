from __future__ import annotations

import re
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

