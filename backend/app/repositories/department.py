from __future__ import annotations

import re
from collections.abc import Iterable

from sqlalchemy import func, select
from sqlalchemy.orm import Session, load_only, selectinload

from ..models import Department, Taluka
from ._support import (
    one_or_none,
    paginated,
    require_text,
    rows_all,
    scalar,
    scalars_all,
)
from .pagination import (
    PaginatedResult,
    PaginationRequest,
    RepositoryValidationError,
)
from .taluka import normalize_name

_DISTRICT_MAPPING = re.compile(
    r"^all\s+(\d+)(?:\s+sample)?\s+talukas\s*:\s*(.+)$",
    re.IGNORECASE,
)
_LIST_SEPARATOR = re.compile(r"[;,|]")
_DISTRICT_TYPES = {"district-wide"}
_TALUKA_TYPES = {"taluka", "taluka-specific"}


def _normalized_token(value: str) -> str:
    return value.strip().casefold()


def _parse_mapping(
    jurisdiction_type: str,
    mapping: str,
    valid_talukas: Iterable[str],
) -> set[str]:
    valid = {_normalized_token(name) for name in valid_talukas}
    kind = _normalized_token(jurisdiction_type)
    text = mapping.strip()
    if not text:
        raise RepositoryValidationError(
            "A department has an empty jurisdiction mapping."
        )

    if kind in _DISTRICT_TYPES:
        match = _DISTRICT_MAPPING.fullmatch(text)
        if match is None:
            if _normalized_token(text) == "all talukas":
                return valid
            raise RepositoryValidationError(
                "A district-wide jurisdiction mapping has an unsupported format."
            )
        declared_count = int(match.group(1))
        tokens = [
            _normalized_token(token)
            for token in _LIST_SEPARATOR.split(match.group(2))
            if token.strip()
        ]
        if (
            len(tokens) != declared_count
            or len(set(tokens)) != declared_count
            or set(tokens) != valid
        ):
            raise RepositoryValidationError(
                "A district-wide jurisdiction mapping does not match the taluka master."
            )
        return valid

    if kind in _TALUKA_TYPES:
        tokens = [
            _normalized_token(token)
            for token in _LIST_SEPARATOR.split(text)
            if token.strip()
        ]
        if not tokens or any(token not in valid for token in tokens):
            raise RepositoryValidationError(
                "A taluka jurisdiction mapping has an unsupported format."
            )
        return set(tokens)

    raise RepositoryValidationError(
        "A department uses an unrecognized jurisdiction type."
    )


class DepartmentRepository:
    """Read-only department access with contact fields deferred by default."""

    _safe_columns = (
        Department.department_id,
        Department.department_name,
        Department.service_scope,
        Department.jurisdiction_type,
        Department.jurisdiction_mapping,
        Department.is_real_contact,
    )

    def __init__(self, session: Session) -> None:
        self._session = session

    def get_by_id(self, department_id: str) -> Department | None:
        department_id = require_text(department_id, "department_id")
        statement = (
            select(Department)
            .options(load_only(*self._safe_columns, raiseload=True))
            .where(Department.department_id == department_id)
        )
        return one_or_none(self._session, statement)

    def get_by_name(self, department_name: str) -> Department | None:
        department_name = require_text(department_name, "department_name")
        statement = (
            select(Department)
            .options(load_only(*self._safe_columns, raiseload=True))
            .where(Department.department_name == department_name)
            .limit(2)
        )
        matches = scalars_all(self._session, statement)
        if len(matches) > 1:
            raise RepositoryValidationError(
                "Exact department name lookup returned multiple records."
            )
        return matches[0] if matches else None

    def list_all(
        self,
        pagination: PaginationRequest | None = None,
    ) -> PaginatedResult[Department]:
        statement = (
            select(Department)
            .options(load_only(*self._safe_columns, raiseload=True))
            .order_by(Department.department_id)
        )
        count_statement = select(func.count()).select_from(Department)
        return paginated(self._session, statement, count_statement, pagination)

    def get_by_taluka(
        self,
        taluka_name: str,
        pagination: PaginationRequest | None = None,
    ) -> PaginatedResult[Department]:
        requested = normalize_name(taluka_name, "taluka_name")
        talukas = scalars_all(
            self._session,
            select(Taluka.name).order_by(Taluka.name),
        )
        canonical = [
            name
            for name in talukas
            if _normalized_token(name) == requested.casefold()
        ]
        if not canonical:
            raise RepositoryValidationError("The requested taluka is not in the master.")
        if len(canonical) != 1:
            raise RepositoryValidationError(
                "Taluka lookup is ambiguous after normalization."
            )

        department_rows = rows_all(
            self._session,
            select(
                Department.department_id,
                Department.jurisdiction_type,
                Department.jurisdiction_mapping,
            ),
        )

        valid_names = tuple(talukas)
        matched_ids = []
        for department_id, jurisdiction_type, mapping in department_rows:
            covered = _parse_mapping(
                jurisdiction_type,
                mapping,
                valid_names,
            )
            if canonical[0].casefold() in covered:
                matched_ids.append(department_id)

        request = pagination or PaginationRequest()
        if not matched_ids:
            from .pagination import build_page

            return build_page(request, 0, ())
        statement = (
            select(Department)
            .options(load_only(*self._safe_columns, raiseload=True))
            .where(Department.department_id.in_(matched_ids))
            .order_by(Department.department_id)
        )
        count_statement = (
            select(func.count())
            .select_from(Department)
            .where(Department.department_id.in_(matched_ids))
        )
        return paginated(self._session, statement, count_statement, request)

    def get_with_categories(self, department_id: str) -> Department | None:
        department_id = require_text(department_id, "department_id")
        statement = (
            select(Department)
            .options(
                load_only(*self._safe_columns, raiseload=True),
                selectinload(Department.categories),
            )
            .where(Department.department_id == department_id)
        )
        return one_or_none(self._session, statement)

    def exists(self, department_id: str) -> bool:
        department_id = require_text(department_id, "department_id")
        return bool(scalar(
            self._session,
            select(
                select(Department.department_id)
                .where(Department.department_id == department_id)
                .exists()
            ),
        ))

    def count(self) -> int:
        result = scalar(
            self._session,
            select(func.count()).select_from(Department),
        )
        if result is None:
            raise RuntimeError("The department count query returned no result.")
        return int(result)
