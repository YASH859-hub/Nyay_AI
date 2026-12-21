from __future__ import annotations

from sqlalchemy import Select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from .pagination import (
    PaginatedResult,
    PaginationRequest,
    RepositoryDatabaseError,
    RepositoryValidationError,
    execute_page,
)


def require_text(value: str, field_name: str) -> str:
    if not isinstance(value, str):
        raise RepositoryValidationError(f"{field_name} must be a string.")
    normalized = value.strip()
    if not normalized:
        raise RepositoryValidationError(f"{field_name} must not be blank.")
    return normalized


def scalar(session: Session, statement: Select):
    try:
        with session.no_autoflush:
            return session.scalar(statement)
    except SQLAlchemyError:
        raise RepositoryDatabaseError("Database query failed.") from None


def scalars_all(session: Session, statement: Select) -> list:
    try:
        with session.no_autoflush:
            return list(session.scalars(statement).all())
    except SQLAlchemyError:
        raise RepositoryDatabaseError("Database query failed.") from None


def one_or_none(session: Session, statement: Select):
    try:
        with session.no_autoflush:
            return session.execute(statement).scalar_one_or_none()
    except SQLAlchemyError:
        raise RepositoryDatabaseError("Database query failed.") from None


def rows_all(session: Session, statement: Select) -> list:
    try:
        with session.no_autoflush:
            return list(session.execute(statement).all())
    except SQLAlchemyError:
        raise RepositoryDatabaseError("Database query failed.") from None


def row_one(session: Session, statement: Select):
    try:
        with session.no_autoflush:
            return session.execute(statement).one()
    except SQLAlchemyError:
        raise RepositoryDatabaseError("Database query failed.") from None


def paginated(
    session: Session,
    statement: Select,
    count_statement: Select,
    pagination: PaginationRequest | None,
) -> PaginatedResult:
    return execute_page(
        session,
        statement,
        count_statement,
        pagination or PaginationRequest(),
    )
