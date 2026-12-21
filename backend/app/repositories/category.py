from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload, load_only

from ..models import Department, GrievanceCategory
from ._support import one_or_none, paginated, require_text, scalar
from .filters import CategoryFilters, apply_category_filters
from .pagination import PaginatedResult, PaginationRequest


class CategoryRepository:
    """Read-only category master access; eligibility is not action authorization."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def get_by_id(self, category_id: str) -> GrievanceCategory | None:
        category_id = require_text(category_id, "category_id")
        statement = (
            select(GrievanceCategory)
            .where(GrievanceCategory.category_id == category_id)
        )
        return one_or_none(self._session, statement)

    def list_all(
        self,
        filters: CategoryFilters | None = None,
        pagination: PaginationRequest | None = None,
    ) -> PaginatedResult[GrievanceCategory]:
        statement = apply_category_filters(
            select(GrievanceCategory).order_by(GrievanceCategory.category_id),
            filters,
        )
        count_statement = apply_category_filters(
            select(func.count(GrievanceCategory.category_id)),
            filters,
        )
        return paginated(self._session, statement, count_statement, pagination)

    def get_by_department(
        self,
        department_id: str,
        pagination: PaginationRequest | None = None,
    ) -> PaginatedResult[GrievanceCategory]:
        return self.list_all(
            CategoryFilters(
                responsible_department_id=require_text(
                    department_id,
                    "department_id",
                )
            ),
            pagination,
        )

    def get_sensitive_categories(
        self,
        pagination: PaginationRequest | None = None,
    ) -> PaginatedResult[GrievanceCategory]:
        return self.list_all(CategoryFilters(sensitive=True), pagination)

    def get_identity_hidden_categories(
        self,
        pagination: PaginationRequest | None = None,
    ) -> PaginatedResult[GrievanceCategory]:
        return self.list_all(CategoryFilters(identity_hiding=True), pagination)

    def get_auto_resolution_candidates(
        self,
        pagination: PaginationRequest | None = None,
    ) -> PaginatedResult[GrievanceCategory]:
        filters = CategoryFilters(
            auto_resolution_allowed=True,
            sensitive=False,
            identity_hiding=False,
        )
        return self.list_all(filters, pagination)

    def get_with_department(self, category_id: str) -> GrievanceCategory | None:
        category_id = require_text(category_id, "category_id")
        statement = (
            select(GrievanceCategory)
            .options(
                joinedload(GrievanceCategory.department).load_only(
                    Department.department_id,
                    Department.department_name,
                    raiseload=True,
                )
            )
            .where(GrievanceCategory.category_id == category_id)
        )
        return one_or_none(self._session, statement)

    def exists(self, category_id: str) -> bool:
        category_id = require_text(category_id, "category_id")
        return bool(scalar(
            self._session,
            select(
                select(GrievanceCategory.category_id)
                .where(GrievanceCategory.category_id == category_id)
                .exists()
            ),
        ))

    def count(self, filters: CategoryFilters | None = None) -> int:
        statement = apply_category_filters(
            select(func.count(GrievanceCategory.category_id)),
            filters,
        )
        result = scalar(self._session, statement)
        if result is None:
            raise RuntimeError("The category count query returned no result.")
        return int(result)
