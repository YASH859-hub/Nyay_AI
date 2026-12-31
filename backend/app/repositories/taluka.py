from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session, load_only

from ..models import Taluka
from ._support import paginated, require_text, scalar, scalars_all
from .pagination import (
    PaginatedResult,
    PaginationRequest,
    RepositoryValidationError,
)


def normalize_name(name: str, field_name: str = "name") -> str:
    return require_text(name, field_name).lower()


class TalukaRepository:
    """Read-only access to the authoritative taluka name table."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def get_by_name(self, name: str) -> Taluka | None:
        normalized = normalize_name(name, "name")
        statement = (
            select(Taluka)
            .options(load_only(Taluka.name, raiseload=True))
            .where(func.lower(func.btrim(Taluka.name)) == normalized)
            .limit(2)
        )
        matches = scalars_all(self._session, statement)
        if len(matches) > 1:
            raise RepositoryValidationError(
                "Taluka name is ambiguous after case and whitespace normalization."
            )
        return matches[0] if matches else None

    def list_all(
        self,
        pagination: PaginationRequest | None = None,
    ) -> PaginatedResult[Taluka]:
        statement = (
            select(Taluka)
            .options(load_only(Taluka.name, raiseload=True))
            .order_by(func.lower(Taluka.name), Taluka.name)
        )
        count_statement = select(func.count()).select_from(Taluka)
        return paginated(self._session, statement, count_statement, pagination)

    def exists(self, name: str) -> bool:
        normalized = normalize_name(name, "name")
        return bool(scalar(
            self._session,
            select(
                select(Taluka.name)
                .where(func.lower(func.btrim(Taluka.name)) == normalized)
                .exists()
            ),
        ))

    def count(self) -> int:
        result = scalar(
            self._session,
            select(func.count()).select_from(Taluka),
        )
        if result is None:
            raise RuntimeError("The taluka count query returned no result.")
        return int(result)
