"""Helper to detect missing optional tables cleanly across PostgreSQL and SQLite."""

from __future__ import annotations

from sqlalchemy.exc import OperationalError, ProgrammingError


def is_table_missing_error(exc: OperationalError | ProgrammingError) -> bool:
    msg = str(exc).casefold()
    return (
        "does not exist" in msg
        or "no such table" in msg
        or "undefinedtable" in msg
    )
