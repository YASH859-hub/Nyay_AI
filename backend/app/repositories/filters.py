from __future__ import annotations

import datetime
from dataclasses import dataclass

from sqlalchemy import Select

from ..models import GrievanceCategory, HistoricalGrievance
from .pagination import RepositoryValidationError


def _optional_text(value: str | None, field_name: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise RepositoryValidationError(f"{field_name} must be a string.")
    normalized = value.strip()
    if not normalized:
        raise RepositoryValidationError(f"{field_name} must not be blank.")
    return normalized


def _optional_bool(value: bool | None, field_name: str) -> None:
    if value is not None and type(value) is not bool:
        raise RepositoryValidationError(f"{field_name} must be a Boolean.")


def _optional_date(value: datetime.date | None, field_name: str) -> None:
    if value is not None and type(value) is not datetime.date:
        raise RepositoryValidationError(f"{field_name} must be a date.")


@dataclass(frozen=True, slots=True)
class CategoryFilters:
    responsible_department_id: str | None = None
    sensitive: bool | None = None
    identity_hiding: bool | None = None
    auto_resolution_allowed: bool | None = None
    default_priority: str | None = None

    def __post_init__(self) -> None:
        for field_name in ("responsible_department_id", "default_priority"):
            object.__setattr__(
                self,
                field_name,
                _optional_text(getattr(self, field_name), field_name),
            )
        for field_name in (
            "sensitive",
            "identity_hiding",
            "auto_resolution_allowed",
        ):
            _optional_bool(getattr(self, field_name), field_name)


@dataclass(frozen=True, slots=True)
class HistoricalGrievanceFilters:
    category_id: str | None = None
    department_id: str | None = None
    taluka: str | None = None
    status: str | None = None
    priority: str | None = None
    sensitive: bool | None = None
    identity_hiding: bool | None = None
    resolved: bool | None = None
    submission_date_from: datetime.date | None = None
    submission_date_to: datetime.date | None = None
    resolution_date_from: datetime.date | None = None
    resolution_date_to: datetime.date | None = None

    def __post_init__(self) -> None:
        for field_name in (
            "category_id",
            "department_id",
            "taluka",
            "status",
            "priority",
        ):
            object.__setattr__(
                self,
                field_name,
                _optional_text(getattr(self, field_name), field_name),
            )
        for field_name in ("sensitive", "identity_hiding", "resolved"):
            _optional_bool(getattr(self, field_name), field_name)
        for field_name in (
            "submission_date_from",
            "submission_date_to",
            "resolution_date_from",
            "resolution_date_to",
        ):
            _optional_date(getattr(self, field_name), field_name)
        if (
            self.submission_date_from is not None
            and self.submission_date_to is not None
            and self.submission_date_from > self.submission_date_to
        ):
            raise RepositoryValidationError(
                "submission_date_from must not be after submission_date_to."
            )
        if (
            self.resolution_date_from is not None
            and self.resolution_date_to is not None
            and self.resolution_date_from > self.resolution_date_to
        ):
            raise RepositoryValidationError(
                "resolution_date_from must not be after resolution_date_to."
            )


def category_conditions(filters: CategoryFilters | None) -> tuple:
    if filters is None:
        return ()
    return tuple(
        condition
        for condition in (
            GrievanceCategory.responsible_department_id
            == filters.responsible_department_id
            if filters.responsible_department_id is not None
            else None,
            GrievanceCategory.sensitive == filters.sensitive
            if filters.sensitive is not None
            else None,
            GrievanceCategory.identity_hiding == filters.identity_hiding
            if filters.identity_hiding is not None
            else None,
            GrievanceCategory.auto_resolution_allowed
            == filters.auto_resolution_allowed
            if filters.auto_resolution_allowed is not None
            else None,
            GrievanceCategory.default_priority == filters.default_priority
            if filters.default_priority is not None
            else None,
        )
        if condition is not None
    )


def history_conditions(filters: HistoricalGrievanceFilters | None) -> tuple:
    if filters is None:
        return ()
    conditions = []
    for column, value in (
        (HistoricalGrievance.category_id, filters.category_id),
        (HistoricalGrievance.department_id, filters.department_id),
        (HistoricalGrievance.status, filters.status),
        (HistoricalGrievance.priority, filters.priority),
    ):
        if value is not None:
            conditions.append(column == value)
    if filters.taluka is not None:
        conditions.append(
            HistoricalGrievance.broad_location_taluka == filters.taluka
        )
    for column, value in (
        (HistoricalGrievance.sensitive, filters.sensitive),
        (HistoricalGrievance.identity_hiding, filters.identity_hiding),
    ):
        if value is not None:
            conditions.append(column == value)
    if filters.resolved is not None:
        conditions.append(
            HistoricalGrievance.resolution_date.is_not(None)
            if filters.resolved
            else HistoricalGrievance.resolution_date.is_(None)
        )
    for column, value, operator in (
        (
            HistoricalGrievance.submission_date,
            filters.submission_date_from,
            "ge",
        ),
        (
            HistoricalGrievance.submission_date,
            filters.submission_date_to,
            "le",
        ),
        (
            HistoricalGrievance.resolution_date,
            filters.resolution_date_from,
            "ge",
        ),
        (
            HistoricalGrievance.resolution_date,
            filters.resolution_date_to,
            "le",
        ),
    ):
        if value is not None:
            conditions.append(column >= value if operator == "ge" else column <= value)
    return tuple(conditions)


def apply_category_filters(statement: Select, filters: CategoryFilters | None) -> Select:
    return statement.where(*category_conditions(filters))


def apply_history_filters(
    statement: Select,
    filters: HistoricalGrievanceFilters | None,
) -> Select:
    return statement.where(*history_conditions(filters))
