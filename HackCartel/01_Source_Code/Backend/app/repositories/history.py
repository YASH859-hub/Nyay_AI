from __future__ import annotations

import datetime
from dataclasses import dataclass, field, replace
from decimal import Decimal

from sqlalchemy import Numeric, cast, func, literal, select, text
from sqlalchemy.orm import Session

from ..models import Department, GrievanceCategory, HistoricalGrievance, Taluka
from ._support import one_or_none, paginated, require_text, row_one, rows_all, scalar
from .filters import HistoricalGrievanceFilters, history_conditions
from .pagination import (
    MAX_PAGE_SIZE,
    PaginatedResult,
    PaginationRequest,
    RepositoryValidationError,
    execute_projected_page,
)
from .taluka import TalukaRepository


@dataclass(frozen=True, slots=True)
class ResolutionStatistics:
    total_cases: int
    completed_cases: int
    incomplete_cases: int
    average_resolution_days: Decimal | None
    median_resolution_days: Decimal | None
    minimum_resolution_days: int | None
    maximum_resolution_days: int | None


@dataclass(frozen=True, slots=True)
class SLAStatistics:
    completed_cases: int
    late_cases: int
    within_sla_cases: int
    historical_breach_percentage: Decimal | None
    average_delay_days_for_late_cases: Decimal | None


@dataclass(frozen=True, slots=True)
class HistoricalGrievanceSummary:
    grievance_id: str
    category_id: str
    category: str
    subcategory: str
    department_id: str
    broad_location_taluka: str
    broad_location_locality: str | None
    submission_date: datetime.date
    resolution_date: datetime.date | None
    status: str
    priority: str
    sla_days: int
    sensitive: bool
    identity_hiding: bool
    ai_auto_closed: bool
    data_origin: str


@dataclass(frozen=True, slots=True)
class HistoricalEvidenceCandidate:
    grievance_id: str
    category_id: str
    category: str
    subcategory: str
    broad_location_taluka: str
    submission_date: datetime.date
    resolution_date: datetime.date
    sla_days: int
    priority: str
    complaint_text: str = field(repr=False)
    resolution_text: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class HistoricalEvidenceMetadata:
    grievance_id: str
    category_id: str
    category: str
    subcategory: str
    broad_location_taluka: str
    submission_date: datetime.date
    resolution_date: datetime.date
    sla_days: int
    priority: str


_SUMMARY_COLUMNS = (
    HistoricalGrievance.grievance_id,
    HistoricalGrievance.category_id,
    HistoricalGrievance.category,
    HistoricalGrievance.subcategory,
    HistoricalGrievance.department_id,
    HistoricalGrievance.broad_location_taluka,
    HistoricalGrievance.broad_location_locality,
    HistoricalGrievance.submission_date,
    HistoricalGrievance.resolution_date,
    HistoricalGrievance.status,
    HistoricalGrievance.priority,
    HistoricalGrievance.sla_days,
    HistoricalGrievance.sensitive,
    HistoricalGrievance.identity_hiding,
    HistoricalGrievance.ai_auto_closed,
    HistoricalGrievance.data_origin,
)


def _merge_filter(
    filters: HistoricalGrievanceFilters | None,
    **updates,
) -> HistoricalGrievanceFilters:
    current = filters or HistoricalGrievanceFilters()
    for name, value in updates.items():
        existing = getattr(current, name)
        if existing is not None and existing != value:
            raise RepositoryValidationError(
                f"Conflicting {name} filters were provided."
            )
    return replace(current, **updates)


def _decimal(value: object) -> Decimal | None:
    if value is None:
        return None
    return value if isinstance(value, Decimal) else Decimal(str(value))


def _validate_limit(limit: int) -> int:
    if type(limit) is not int or not 1 <= limit <= MAX_PAGE_SIZE:
        raise RepositoryValidationError(
            f"limit must be an integer between 1 and {MAX_PAGE_SIZE}."
        )
    return limit


class HistoricalGrievanceRepository:
    """Trusted-internal, read-only access to synthetic historical grievances."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def _validated_filters(
        self,
        filters: HistoricalGrievanceFilters | None,
    ) -> HistoricalGrievanceFilters:
        current = filters or HistoricalGrievanceFilters()
        if current.taluka is not None:
            match = TalukaRepository(self._session).get_by_name(current.taluka)
            if match is None:
                raise RepositoryValidationError(
                    "The requested taluka is not in the master."
                )
            current = replace(current, taluka=match.name)
        return current

    def _list_statement(
        self,
        filters: HistoricalGrievanceFilters | None,
    ):
        validated = self._validated_filters(filters)
        statement = (
            select(*_SUMMARY_COLUMNS)
            .where(*history_conditions(validated))
            .order_by(
                HistoricalGrievance.submission_date.desc(),
                HistoricalGrievance.grievance_id.desc(),
            )
        )
        count_statement = select(func.count(HistoricalGrievance.grievance_id)).where(
            *history_conditions(validated)
        )
        return statement, count_statement

    def get_by_id(self, grievance_id: str) -> HistoricalGrievance | None:
        """Return a full record for trusted internal consumers only."""
        grievance_id = require_text(grievance_id, "grievance_id")
        return one_or_none(
            self._session,
            select(HistoricalGrievance).where(
                HistoricalGrievance.grievance_id == grievance_id
            ),
        )

    def list_paginated(
        self,
        filters: HistoricalGrievanceFilters | None = None,
        pagination: PaginationRequest | None = None,
    ) -> PaginatedResult[HistoricalGrievanceSummary]:
        statement, count_statement = self._list_statement(filters)
        return execute_projected_page(
            self._session,
            statement,
            count_statement,
            pagination or PaginationRequest(),
            HistoricalGrievanceSummary,
        )

    def get_by_category(
        self,
        category_id: str,
        pagination: PaginationRequest | None = None,
        filters: HistoricalGrievanceFilters | None = None,
    ) -> PaginatedResult[HistoricalGrievanceSummary]:
        merged = _merge_filter(
            filters,
            category_id=require_text(category_id, "category_id"),
        )
        return self.list_paginated(merged, pagination)

    def get_by_department(
        self,
        department_id: str,
        pagination: PaginationRequest | None = None,
        filters: HistoricalGrievanceFilters | None = None,
    ) -> PaginatedResult[HistoricalGrievanceSummary]:
        merged = _merge_filter(
            filters,
            department_id=require_text(department_id, "department_id"),
        )
        return self.list_paginated(merged, pagination)

    def get_by_taluka(
        self,
        taluka_name: str,
        pagination: PaginationRequest | None = None,
        filters: HistoricalGrievanceFilters | None = None,
    ) -> PaginatedResult[HistoricalGrievanceSummary]:
        taluka = TalukaRepository(self._session).get_by_name(
            require_text(taluka_name, "taluka_name")
        )
        if taluka is None:
            raise RepositoryValidationError("The requested taluka is not in the master.")
        merged = _merge_filter(filters, taluka=taluka.name)
        return self.list_paginated(merged, pagination)

    def get_resolved_cases(
        self,
        filters: HistoricalGrievanceFilters | None = None,
        pagination: PaginationRequest | None = None,
    ) -> PaginatedResult[HistoricalGrievanceSummary]:
        return self.list_paginated(
            _merge_filter(filters, resolved=True),
            pagination,
        )

    def get_unresolved_cases(
        self,
        filters: HistoricalGrievanceFilters | None = None,
        pagination: PaginationRequest | None = None,
    ) -> PaginatedResult[HistoricalGrievanceSummary]:
        return self.list_paginated(
            _merge_filter(filters, resolved=False),
            pagination,
        )

    def get_by_date_range(
        self,
        start_date: datetime.date,
        end_date: datetime.date,
        pagination: PaginationRequest | None = None,
        filters: HistoricalGrievanceFilters | None = None,
    ) -> PaginatedResult[HistoricalGrievanceSummary]:
        date_filter = HistoricalGrievanceFilters(
            submission_date_from=start_date,
            submission_date_to=end_date,
        )
        if filters is None:
            combined = date_filter
        else:
            values = {}
            for name in (
                "category_id",
                "department_id",
                "taluka",
                "status",
                "priority",
                "sensitive",
                "identity_hiding",
                "resolved",
                "resolution_date_from",
                "resolution_date_to",
            ):
                values[name] = getattr(filters, name)
            values["submission_date_from"] = max(
                date for date in (filters.submission_date_from, start_date)
                if date is not None
            )
            values["submission_date_to"] = min(
                date for date in (filters.submission_date_to, end_date)
                if date is not None
            )
            combined = HistoricalGrievanceFilters(**values)
        return self.list_paginated(combined, pagination)

    def count(
        self,
        filters: HistoricalGrievanceFilters | None = None,
    ) -> int:
        validated = self._validated_filters(filters)
        result = scalar(
            self._session,
            select(func.count(HistoricalGrievance.grievance_id)).where(
                *history_conditions(validated)
            ),
        )
        if result is None:
            raise RuntimeError("The historical grievance count returned no result.")
        return int(result)

    def get_resolution_statistics(
        self,
        filters: HistoricalGrievanceFilters | None = None,
    ) -> ResolutionStatistics:
        validated = self._validated_filters(filters)
        conditions = history_conditions(validated)
        duration_days = (
            HistoricalGrievance.resolution_date
            - HistoricalGrievance.submission_date
        )
        completed = HistoricalGrievance.resolution_date.is_not(None)
        statement = select(
            func.count(HistoricalGrievance.grievance_id),
            func.count(HistoricalGrievance.grievance_id).filter(completed),
            func.count(HistoricalGrievance.grievance_id).filter(~completed),
            cast(func.avg(duration_days).filter(completed), Numeric(12, 2)),
            cast(
                func.percentile_cont(0.5)
                .within_group(duration_days)
                .filter(completed),
                Numeric(12, 2),
            ),
            func.min(duration_days).filter(completed),
            func.max(duration_days).filter(completed),
        ).where(*conditions)
        row = row_one(self._session, statement)
        return ResolutionStatistics(
            total_cases=int(row[0]),
            completed_cases=int(row[1]),
            incomplete_cases=int(row[2]),
            average_resolution_days=_decimal(row[3]),
            median_resolution_days=_decimal(row[4]),
            minimum_resolution_days=row[5],
            maximum_resolution_days=row[6],
        )

    def get_sla_statistics(
        self,
        filters: HistoricalGrievanceFilters | None = None,
    ) -> SLAStatistics:
        validated = self._validated_filters(filters)
        conditions = history_conditions(validated)
        duration_days = (
            HistoricalGrievance.resolution_date
            - HistoricalGrievance.submission_date
        )
        completed = HistoricalGrievance.resolution_date.is_not(None)
        late = completed & (duration_days > HistoricalGrievance.sla_days)
        within_sla = completed & (duration_days <= HistoricalGrievance.sla_days)
        completed_count = func.count(HistoricalGrievance.grievance_id).filter(completed)
        late_count = func.count(HistoricalGrievance.grievance_id).filter(late)
        breach_percentage = cast(
            late_count
            * literal(100, type_=Numeric(5, 2))
            / func.nullif(completed_count, 0),
            Numeric(5, 2),
        )
        average_delay = cast(
            func.avg(
                duration_days - HistoricalGrievance.sla_days
            ).filter(late),
            Numeric(12, 2),
        )
        statement = select(
            completed_count,
            late_count,
            func.count(HistoricalGrievance.grievance_id).filter(within_sla),
            breach_percentage,
            average_delay,
        ).where(*conditions)
        row = row_one(self._session, statement)
        completed_value = int(row[0])
        return SLAStatistics(
            completed_cases=completed_value,
            late_cases=int(row[1]),
            within_sla_cases=int(row[2]),
            historical_breach_percentage=(
                _decimal(row[3]) if completed_value else None
            ),
            average_delay_days_for_late_cases=_decimal(row[4]),
        )

    def list_evidence_candidates(
        self,
        filters: HistoricalGrievanceFilters | None = None,
        limit: int = 20,
    ) -> tuple[HistoricalEvidenceCandidate, ...]:
        """Return bounded internal evidence; callers must redact text before LLM use."""
        limit = _validate_limit(limit)
        validated = self._validated_filters(filters)
        conditions = list(history_conditions(validated))
        conditions.extend((
            HistoricalGrievance.resolution_date.is_not(None),
            HistoricalGrievance.resolution_text.is_not(None),
            text("resolution_text ~ '[^[:space:]]'"),
            HistoricalGrievance.sensitive.is_(False),
            HistoricalGrievance.identity_hiding.is_(False),
            GrievanceCategory.sensitive.is_(False),
            GrievanceCategory.identity_hiding.is_(False),
        ))
        statement = (
            select(
                HistoricalGrievance.grievance_id,
                HistoricalGrievance.category_id,
                HistoricalGrievance.category,
                HistoricalGrievance.subcategory,
                HistoricalGrievance.broad_location_taluka,
                HistoricalGrievance.submission_date,
                HistoricalGrievance.resolution_date,
                HistoricalGrievance.sla_days,
                HistoricalGrievance.priority,
                HistoricalGrievance.complaint_text,
                HistoricalGrievance.resolution_text,
            )
            .join(
                GrievanceCategory,
                GrievanceCategory.category_id == HistoricalGrievance.category_id,
            )
            .where(*conditions)
            .order_by(
                HistoricalGrievance.submission_date.desc(),
                HistoricalGrievance.grievance_id.desc(),
            )
            .limit(limit)
        )
        rows = rows_all(self._session, statement)
        return tuple(HistoricalEvidenceCandidate(*row) for row in rows)

    def list_evidence_metadata(
        self,
        filters: HistoricalGrievanceFilters | None = None,
        limit: int = 20,
    ) -> tuple[HistoricalEvidenceMetadata, ...]:
        """Return restricted evidence references without complaint or resolution text."""
        limit = _validate_limit(limit)
        validated = self._validated_filters(filters)
        conditions = list(history_conditions(validated))
        conditions.extend((
            HistoricalGrievance.resolution_date.is_not(None),
            HistoricalGrievance.resolution_text.is_not(None),
            text("resolution_text ~ '[^[:space:]]'"),
            HistoricalGrievance.sensitive.is_(False),
            HistoricalGrievance.identity_hiding.is_(False),
            GrievanceCategory.sensitive.is_(False),
            GrievanceCategory.identity_hiding.is_(False),
        ))
        statement = (
            select(
                HistoricalGrievance.grievance_id,
                HistoricalGrievance.category_id,
                HistoricalGrievance.category,
                HistoricalGrievance.subcategory,
                HistoricalGrievance.broad_location_taluka,
                HistoricalGrievance.submission_date,
                HistoricalGrievance.resolution_date,
                HistoricalGrievance.sla_days,
                HistoricalGrievance.priority,
            )
            .join(
                GrievanceCategory,
                GrievanceCategory.category_id == HistoricalGrievance.category_id,
            )
            .where(*conditions)
            .order_by(
                HistoricalGrievance.submission_date.desc(),
                HistoricalGrievance.grievance_id.desc(),
            )
            .limit(limit)
        )
        rows = rows_all(self._session, statement)
        return tuple(HistoricalEvidenceMetadata(*row) for row in rows)
