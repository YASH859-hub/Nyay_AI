import datetime

from ..repositories import (
    HistoricalGrievanceFilters,
    HistoricalGrievanceRepository,
    PaginationRequest,
    RepositoryDatabaseError,
    RepositoryValidationError,
)
from ..schemas.common import PaginatedResponse
from ..schemas.common import PaginationParams
from ..schemas.history import (
    EvidenceMetadataResponse,
    HistoricalGrievanceFilterParams,
    HistoricalGrievanceSummaryResponse,
    HistoricalPerformanceSummary,
    ResolutionStatisticsResponse,
    SLAStatisticsResponse,
)
from ._support import repository_pagination
from .exceptions import (
    ServiceDataIntegrityError,
    ServiceUnavailableError,
    ServiceValidationError,
)


class HistoricalGrievanceService:
    def __init__(self, history_repository: HistoricalGrievanceRepository) -> None:
        self._history = history_repository

    def _filters(
        self,
        filters: HistoricalGrievanceFilterParams | None,
    ) -> HistoricalGrievanceFilters | None:
        if filters is None:
            return None
        try:
            return HistoricalGrievanceFilters(
                category_id=filters.category_id,
                department_id=filters.department_id,
                taluka=filters.taluka,
                status=filters.status,
                priority=filters.priority,
                sensitive=filters.sensitive,
                identity_hiding=filters.identity_hiding,
                resolved=filters.resolved,
                submission_date_from=filters.submission_date_from,
                submission_date_to=filters.submission_date_to,
                resolution_date_from=filters.resolution_date_from,
                resolution_date_to=filters.resolution_date_to,
            )
        except RepositoryValidationError as exc:
            raise ServiceValidationError("Historical filters are invalid.") from None

    def _summary(self, item) -> HistoricalGrievanceSummaryResponse:
        if item is None:
            raise ServiceDataIntegrityError("Historical summary is missing.")
        return HistoricalGrievanceSummaryResponse(
            grievance_id=item.grievance_id,
            category_id=item.category_id,
            category=item.category,
            subcategory=item.subcategory,
            department_id=item.department_id,
            broad_location_taluka=item.broad_location_taluka,
            submission_date=item.submission_date,
            resolution_date=item.resolution_date,
            status=item.status,
            priority=item.priority,
            sla_days=item.sla_days,
            sensitive=item.sensitive,
            identity_hiding=item.identity_hiding,
            ai_auto_closed=item.ai_auto_closed,
            data_origin=item.data_origin,
        )

    def list_history_summaries(
        self,
        filters: HistoricalGrievanceFilterParams | None = None,
        pagination: PaginationParams | PaginationRequest | None = None,
    ) -> PaginatedResponse[HistoricalGrievanceSummaryResponse]:
        try:
            page = self._history.list_paginated(
                self._filters(filters),
                repository_pagination(pagination),
            )
        except RepositoryValidationError as exc:
            raise ServiceValidationError("Historical filters or pagination are invalid.") from None
        except RepositoryDatabaseError:
            raise ServiceUnavailableError("Historical service is unavailable.") from None
        items = tuple(self._summary(item) for item in page.items)
        return PaginatedResponse(
            page=page.page,
            page_size=page.page_size,
            total_items=page.total,
            total_pages=page.total_pages,
            has_next=page.has_next,
            has_previous=page.has_previous,
            items=items,
        )

    def get_history_by_category(
        self,
        category_id: str,
        pagination: PaginationParams | PaginationRequest | None = None,
        filters: HistoricalGrievanceFilterParams | None = None,
    ):
        if not isinstance(category_id, str) or not category_id.strip():
            raise ServiceValidationError("category_id must not be blank.")
        try:
            page = self._history.get_by_category(
                category_id.strip(),
                repository_pagination(pagination),
                self._filters(filters),
            )
        except RepositoryValidationError as exc:
            raise ServiceValidationError("Historical filters are invalid.") from None
        except RepositoryDatabaseError:
            raise ServiceUnavailableError("Historical service is unavailable.") from None
        return self._page(page)

    def get_history_by_department(
        self,
        department_id: str,
        pagination: PaginationParams | PaginationRequest | None = None,
        filters: HistoricalGrievanceFilterParams | None = None,
    ):
        if not isinstance(department_id, str) or not department_id.strip():
            raise ServiceValidationError("department_id must not be blank.")
        try:
            page = self._history.get_by_department(
                department_id.strip(),
                repository_pagination(pagination),
                self._filters(filters),
            )
        except RepositoryValidationError as exc:
            raise ServiceValidationError("Historical filters are invalid.") from None
        except RepositoryDatabaseError:
            raise ServiceUnavailableError("Historical service is unavailable.") from None
        return self._page(page)

    def get_history_by_taluka(
        self,
        taluka_name: str,
        pagination: PaginationParams | PaginationRequest | None = None,
        filters: HistoricalGrievanceFilterParams | None = None,
    ):
        if not isinstance(taluka_name, str) or not taluka_name.strip():
            raise ServiceValidationError("taluka_name must not be blank.")
        try:
            page = self._history.get_by_taluka(
                taluka_name.strip(),
                repository_pagination(pagination),
                self._filters(filters),
            )
        except RepositoryValidationError as exc:
            raise ServiceValidationError("Historical filters or taluka are invalid.") from None
        except RepositoryDatabaseError:
            raise ServiceUnavailableError("Historical service is unavailable.") from None
        return self._page(page)

    def _page(self, page):
        items = tuple(self._summary(item) for item in page.items)
        return PaginatedResponse(
            page=page.page,
            page_size=page.page_size,
            total_items=page.total,
            total_pages=page.total_pages,
            has_next=page.has_next,
            has_previous=page.has_previous,
            items=items,
        )

    def get_resolved_cases(
        self,
        filters: HistoricalGrievanceFilterParams | None = None,
        pagination: PaginationParams | PaginationRequest | None = None,
    ):
        try:
            return self._page(
                self._history.get_resolved_cases(
                    self._filters(filters),
                    repository_pagination(pagination),
                )
            )
        except RepositoryValidationError as exc:
            raise ServiceValidationError("Historical filters are invalid.") from None
        except RepositoryDatabaseError:
            raise ServiceUnavailableError("Historical service is unavailable.") from None

    def get_unresolved_cases(
        self,
        filters: HistoricalGrievanceFilterParams | None = None,
        pagination: PaginationParams | PaginationRequest | None = None,
    ):
        try:
            return self._page(
                self._history.get_unresolved_cases(
                    self._filters(filters),
                    repository_pagination(pagination),
                )
            )
        except RepositoryValidationError as exc:
            raise ServiceValidationError("Historical filters are invalid.") from None
        except RepositoryDatabaseError:
            raise ServiceUnavailableError("Historical service is unavailable.") from None

    def get_history_by_date_range(
        self,
        start_date: datetime.date,
        end_date: datetime.date,
        pagination: PaginationParams | PaginationRequest | None = None,
        filters: HistoricalGrievanceFilterParams | None = None,
    ):
        if type(start_date) is not datetime.date or type(end_date) is not datetime.date:
            raise ServiceValidationError("Date range must contain dates only.")
        if start_date > end_date:
            raise ServiceValidationError("start_date must not be after end_date.")
        try:
            page = self._history.get_by_date_range(
                start_date,
                end_date,
                repository_pagination(pagination),
                self._filters(filters),
            )
        except RepositoryValidationError as exc:
            raise ServiceValidationError("Historical date range is invalid.") from None
        except RepositoryDatabaseError:
            raise ServiceUnavailableError("Historical service is unavailable.") from None
        return self._page(page)

    def count_history(
        self,
        filters: HistoricalGrievanceFilterParams | None = None,
    ) -> int:
        try:
            return self._history.count(self._filters(filters))
        except RepositoryValidationError as exc:
            raise ServiceValidationError("Historical filters are invalid.") from None
        except RepositoryDatabaseError:
            raise ServiceUnavailableError("Historical service is unavailable.") from None

    def get_resolution_statistics(
        self,
        filters: HistoricalGrievanceFilterParams | None = None,
    ) -> ResolutionStatisticsResponse:
        try:
            item = self._history.get_resolution_statistics(self._filters(filters))
        except RepositoryValidationError as exc:
            raise ServiceValidationError("Historical filters are invalid.") from None
        except RepositoryDatabaseError:
            raise ServiceUnavailableError("Historical service is unavailable.") from None
        return ResolutionStatisticsResponse(
            total_cases=item.total_cases,
            completed_cases=item.completed_cases,
            incomplete_cases=item.incomplete_cases,
            average_resolution_days=item.average_resolution_days,
            median_resolution_days=item.median_resolution_days,
            minimum_resolution_days=item.minimum_resolution_days,
            maximum_resolution_days=item.maximum_resolution_days,
        )

    def get_sla_statistics(
        self,
        filters: HistoricalGrievanceFilterParams | None = None,
    ) -> SLAStatisticsResponse:
        try:
            item = self._history.get_sla_statistics(self._filters(filters))
        except RepositoryValidationError as exc:
            raise ServiceValidationError("Historical filters are invalid.") from None
        except RepositoryDatabaseError:
            raise ServiceUnavailableError("Historical service is unavailable.") from None
        return SLAStatisticsResponse(
            completed_cases=item.completed_cases,
            late_cases=item.late_cases,
            within_sla_cases=item.within_sla_cases,
            historical_breach_percentage=item.historical_breach_percentage,
            average_delay_days_for_late_cases=item.average_delay_days_for_late_cases,
        )

    def get_performance_summary(
        self,
        filters: HistoricalGrievanceFilterParams | None = None,
    ) -> HistoricalPerformanceSummary:
        return HistoricalPerformanceSummary(
            resolution=self.get_resolution_statistics(filters),
            sla=self.get_sla_statistics(filters),
            count=self.count_history(filters),
        )

    def get_evidence_metadata(
        self,
        filters: HistoricalGrievanceFilterParams | None = None,
        limit: int = 20,
    ) -> tuple[EvidenceMetadataResponse, ...]:
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ServiceValidationError("Evidence limit must be between 1 and 100.")
        if not hasattr(self._history, "list_evidence_metadata"):
            raise ServiceDataIntegrityError("Metadata-only evidence access is unavailable.")
        try:
            items = self._history.list_evidence_metadata(self._filters(filters), limit)
        except RepositoryValidationError as exc:
            raise ServiceValidationError("Evidence filters or limit are invalid.") from None
        except RepositoryDatabaseError:
            raise ServiceUnavailableError("Historical service is unavailable.") from None
        return tuple(EvidenceMetadataResponse(
            grievance_id=item.grievance_id,
            category_id=item.category_id,
            category=item.category,
            subcategory=item.subcategory,
            broad_location_taluka=item.broad_location_taluka,
            submission_date=item.submission_date,
            resolution_date=item.resolution_date,
            sla_days=item.sla_days,
            priority=item.priority,
        ) for item in items)
