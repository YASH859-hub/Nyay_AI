from __future__ import annotations

from dataclasses import dataclass
from typing import Generic, TypeVar

from sqlalchemy import Select
from sqlalchemy.exc import (
    DataError,
    DBAPIError,
    DisconnectionError,
    IntegrityError,
    InterfaceError,
    OperationalError,
    SQLAlchemyError,
    TimeoutError,
)
from sqlalchemy.orm import Session

T = TypeVar("T")
DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 100


class RepositoryValidationError(ValueError):
    """A repository argument is invalid or cannot be interpreted safely."""


class RepositoryDatabaseError(RuntimeError):
    """A safe repository-level wrapper for database query failures."""


class RepositoryUnavailableError(RepositoryDatabaseError):
    """A transient database operational, connection, or timeout failure."""


class RepositoryIntegrityError(RepositoryDatabaseError):
    """A database constraint or data-integrity failure."""


def translate_sqlalchemy_error(exc: SQLAlchemyError) -> RepositoryDatabaseError:
    """Classify a SQLAlchemy failure safely without exposing query or driver details."""
    if isinstance(
        exc,
        (
            OperationalError,
            InterfaceError,
            TimeoutError,
            DisconnectionError,
        ),
    ):
        return RepositoryUnavailableError("Database service is unavailable.")
    if isinstance(exc, DBAPIError) and getattr(exc, "connection_invalidated", False):
        return RepositoryUnavailableError("Database service is unavailable.")
    if isinstance(exc, (IntegrityError, DataError)):
        return RepositoryIntegrityError("Database record violates integrity constraints.")
    return RepositoryDatabaseError("Database query failed.")


@dataclass(frozen=True, slots=True)
class PaginationRequest:
    page: int = 1
    page_size: int = DEFAULT_PAGE_SIZE

    def __post_init__(self) -> None:
        if type(self.page) is not int or self.page < 1:
            raise RepositoryValidationError("page must be a positive integer.")
        if type(self.page_size) is not int or not 1 <= self.page_size <= MAX_PAGE_SIZE:
            raise RepositoryValidationError(
                f"page_size must be an integer between 1 and {MAX_PAGE_SIZE}."
            )

    @property
    def offset(self) -> int:
        return (self.page - 1) * self.page_size


@dataclass(frozen=True, slots=True)
class PaginatedResult(Generic[T]):
    page: int
    page_size: int
    offset: int
    total: int
    total_pages: int
    has_next: bool
    has_previous: bool
    items: tuple[T, ...]


def build_page(
    request: PaginationRequest,
    total: int,
    items: tuple[T, ...],
) -> PaginatedResult[T]:
    total_pages = (total + request.page_size - 1) // request.page_size
    return PaginatedResult(
        page=request.page,
        page_size=request.page_size,
        offset=request.offset,
        total=total,
        total_pages=total_pages,
        has_next=request.page < total_pages,
        has_previous=request.page > 1 and total > 0,
        items=items,
    )


def execute_page(
    session: Session,
    statement: Select,
    count_statement: Select,
    request: PaginationRequest,
) -> PaginatedResult:
    try:
        with session.no_autoflush:
            total = session.scalar(count_statement)
            if total is None:
                raise RuntimeError("The repository count query returned no result.")
            items = tuple(
                session.scalars(
                    statement.limit(request.page_size).offset(request.offset)
                ).all()
            )
    except SQLAlchemyError as exc:
        raise translate_sqlalchemy_error(exc) from None
    return build_page(request, int(total), items)


def execute_projected_page(
    session: Session,
    statement: Select,
    count_statement: Select,
    request: PaginationRequest,
    projector,
) -> PaginatedResult:
    """Execute and project explicit column selections instead of ORM entities."""
    try:
        with session.no_autoflush:
            total = session.scalar(count_statement)
            if total is None:
                raise RuntimeError("The repository count query returned no result.")
            rows = session.execute(
                statement.limit(request.page_size).offset(request.offset)
            ).all()
            items = tuple(projector(*row) for row in rows)
    except SQLAlchemyError as exc:
        raise translate_sqlalchemy_error(exc) from None
    return build_page(request, int(total), items)
