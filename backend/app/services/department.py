from ..repositories import (
    DepartmentRepository,
    PaginationRequest,
    RepositoryDatabaseError,
    RepositoryValidationError,
)
from ..schemas.common import PaginatedResponse
from ..schemas.common import PaginationParams
from ..schemas.department import (
    DepartmentSummary,
    DepartmentWithCategoriesResponse,
    JurisdictionValidationResult,
)
from .exceptions import (
    ResourceNotFoundError,
    ServiceUnavailableError,
    ServiceValidationError,
)
from ._support import repository_pagination


class DepartmentService:
    def __init__(
        self,
        department_repository: DepartmentRepository,
        taluka_service=None,
    ) -> None:
        self._departments = department_repository
        self._talukas = taluka_service

    def _id(self, value: str) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ServiceValidationError("department_id must not be blank.")
        return value.strip()

    def _map(self, item) -> DepartmentSummary:
        if item is None:
            raise ResourceNotFoundError("Department was not found.")
        return DepartmentSummary(
            department_id=item.department_id,
            department_name=item.department_name,
            service_scope=item.service_scope,
            jurisdiction_type=item.jurisdiction_type,
            jurisdiction_mapping=item.jurisdiction_mapping,
        )

    def get_department(self, department_id: str) -> DepartmentSummary:
        try:
            item = self._departments.get_by_id(self._id(department_id))
        except RepositoryValidationError as exc:
            raise ServiceValidationError("Department input is invalid.") from None
        except RepositoryDatabaseError:
            raise ServiceUnavailableError("Department service is unavailable.") from None
        return self._map(item)

    def get_department_by_name(self, department_name: str) -> DepartmentSummary:
        if not isinstance(department_name, str) or not department_name.strip():
            raise ServiceValidationError("department_name must not be blank.")
        try:
            item = self._departments.get_by_name(department_name.strip())
        except RepositoryValidationError as exc:
            raise ServiceValidationError("Department name is invalid.") from None
        except RepositoryDatabaseError:
            raise ServiceUnavailableError("Department service is unavailable.") from None
        return self._map(item)

    def list_departments(
        self,
        pagination: PaginationParams | PaginationRequest | None = None,
    ) -> PaginatedResponse[DepartmentSummary]:
        try:
            page = self._departments.list_all(repository_pagination(pagination))
        except RepositoryValidationError as exc:
            raise ServiceValidationError("Department pagination is invalid.") from None
        except RepositoryDatabaseError:
            raise ServiceUnavailableError("Department service is unavailable.") from None
        return self._page(page)

    def get_departments_by_taluka(
        self,
        taluka_name: str,
        pagination: PaginationParams | PaginationRequest | None = None,
    ) -> PaginatedResponse[DepartmentSummary]:
        if not isinstance(taluka_name, str) or not taluka_name.strip():
            raise ServiceValidationError("taluka_name must not be blank.")
        if self._talukas is not None:
            validation = self._talukas.validate_taluka(taluka_name)
            if not validation.valid:
                raise ResourceNotFoundError("Taluka was not found.")
        try:
            page = self._departments.get_by_taluka(
                taluka_name.strip(),
                repository_pagination(pagination),
            )
        except RepositoryValidationError as exc:
            raise ServiceValidationError("Taluka or pagination input is invalid.") from None
        except RepositoryDatabaseError:
            raise ServiceUnavailableError("Department service is unavailable.") from None
        return self._page(page)

    def _page(self, page):
        items = tuple(self._map(item) for item in page.items)
        return PaginatedResponse(
            page=page.page,
            page_size=page.page_size,
            total_items=page.total,
            total_pages=page.total_pages,
            has_next=page.has_next,
            has_previous=page.has_previous,
            items=items,
        )

    def get_department_with_categories(
        self,
        department_id: str,
    ) -> DepartmentWithCategoriesResponse:
        try:
            item = self._departments.get_with_categories(self._id(department_id))
        except RepositoryValidationError as exc:
            raise ServiceValidationError("Department input is invalid.") from None
        except RepositoryDatabaseError:
            raise ServiceUnavailableError("Department service is unavailable.") from None
        if item is None:
            raise ResourceNotFoundError("Department was not found.")
        return DepartmentWithCategoriesResponse(
            department_id=item.department_id,
            department_name=item.department_name,
            service_scope=item.service_scope,
            jurisdiction_type=item.jurisdiction_type,
            jurisdiction_mapping=item.jurisdiction_mapping,
            category_ids=item.categories,
        )

    def validate_jurisdiction(
        self,
        department_id: str,
        taluka_name: str,
    ) -> JurisdictionValidationResult:
        department_id = self._id(department_id)
        if not isinstance(taluka_name, str) or not taluka_name.strip():
            raise ServiceValidationError("taluka_name must not be blank.")
        if self._talukas is not None:
            validation = self._talukas.validate_taluka(taluka_name)
            if not validation.valid:
                raise ResourceNotFoundError("Taluka was not found.")
            canonical = validation.canonical_name
        else:
            canonical = taluka_name.strip()
        try:
            department = self._departments.get_by_id(department_id)
        except RepositoryValidationError:
            raise ServiceValidationError("Department input is invalid.") from None
        except RepositoryDatabaseError:
            raise ServiceUnavailableError("Department service is unavailable.") from None
        if not department:
            raise ResourceNotFoundError("Department was not found.")
        try:
            covers = self._departments.department_covers_taluka(
                department_id,
                canonical or taluka_name,
            )
        except RepositoryValidationError as exc:
            raise ServiceValidationError("Jurisdiction input is invalid.") from None
        except RepositoryDatabaseError:
            raise ServiceUnavailableError("Department service is unavailable.") from None
        return JurisdictionValidationResult(
            department_id=department_id,
            taluka_name=taluka_name.strip(),
            canonical_taluka_name=canonical or taluka_name.strip(),
            covers_taluka=covers,
        )

    def department_exists(self, department_id: str) -> bool:
        try:
            return self._departments.exists(self._id(department_id))
        except RepositoryValidationError as exc:
            raise ServiceValidationError("Department input is invalid.") from None
        except RepositoryDatabaseError:
            raise ServiceUnavailableError("Department service is unavailable.") from None
