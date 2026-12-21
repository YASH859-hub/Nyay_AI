from ..repositories import (
    CategoryFilters,
    CategoryRepository,
    DepartmentRepository,
    PaginationRequest,
    RepositoryDatabaseError,
    RepositoryValidationError,
)
from ..schemas.category import (
    CategoryDetail,
    CategoryFilterParams,
    CategoryPolicyContext,
    CategoryRoutingContext,
    CategorySummary,
)
from ..schemas.common import PaginatedResponse
from ..schemas.common import PaginationParams
from ..schemas.department import DepartmentSummary
from .exceptions import (
    ResourceNotFoundError,
    ServiceDataIntegrityError,
    ServiceUnavailableError,
    ServiceValidationError,
)
from ._support import repository_pagination, translate_repository_call_error


class CategoryService:
    def __init__(
        self,
        category_repository: CategoryRepository,
        department_repository: DepartmentRepository,
    ) -> None:
        self._categories = category_repository
        self._departments = department_repository

    def _validate_id(self, category_id: str) -> str:
        try:
            if not isinstance(category_id, str) or not category_id.strip():
                raise ServiceValidationError("category_id must not be blank.")
            return category_id.strip()
        except ServiceValidationError:
            raise

    def _detail(self, item) -> CategoryDetail:
        if item is None:
            raise ResourceNotFoundError("Category was not found.")
        try:
            sla_days = item.sla_days
            sensitive = item.sensitive
            identity_hiding = item.identity_hiding
            auto_resolution_allowed = item.auto_resolution_allowed
        except AttributeError:
            raise ServiceDataIntegrityError(
                "Category master metadata is missing."
            ) from None
        if type(sla_days) is not int or sla_days <= 0:
            raise ServiceDataIntegrityError("Category SLA metadata is invalid.")
        if type(sensitive) is not bool or type(identity_hiding) is not bool:
            raise ServiceDataIntegrityError("Category policy flags are invalid.")
        if type(auto_resolution_allowed) is not bool:
            raise ServiceDataIntegrityError("Category eligibility metadata is invalid.")
        return CategoryDetail(
            category_id=item.category_id,
            category=item.category,
            subcategory=item.subcategory,
            responsible_department_id=item.responsible_department_id,
            responsible_department=item.responsible_department,
            sla_days=item.sla_days,
            default_priority=item.default_priority,
            sensitive=item.sensitive,
            identity_hiding=item.identity_hiding,
            auto_resolution_allowed=item.auto_resolution_allowed,
        )

    def get_category(self, category_id: str) -> CategoryDetail:
        try:
            item = self._categories.get_by_id(self._validate_id(category_id))
        except RepositoryValidationError as exc:
            raise ServiceValidationError("Category input is invalid.") from None
        except RepositoryDatabaseError:
            raise ServiceUnavailableError("Category service is unavailable.") from None
        return self._detail(item)

    def list_categories(
        self,
        filters: CategoryFilterParams | None = None,
        pagination: PaginationParams | PaginationRequest | None = None,
    ) -> PaginatedResponse[CategorySummary]:
        repository_filters = None
        if filters is not None:
            try:
                repository_filters = CategoryFilters(
                    responsible_department_id=filters.responsible_department_id,
                    sensitive=filters.sensitive,
                    identity_hiding=filters.identity_hiding,
                    auto_resolution_allowed=filters.auto_resolution_allowed,
                    default_priority=filters.default_priority,
                )
            except RepositoryValidationError as exc:
                raise ServiceValidationError("Category filters are invalid.") from None
        try:
            page = self._categories.list_all(
                repository_filters,
                repository_pagination(pagination),
            )
        except RepositoryValidationError as exc:
            raise ServiceValidationError("Category pagination or filters are invalid.") from None
        except RepositoryDatabaseError:
            raise ServiceUnavailableError("Category service is unavailable.") from None
        items = tuple(CategorySummary(
            category_id=item.category_id,
            category=item.category,
            subcategory=item.subcategory,
        ) for item in page.items)
        return PaginatedResponse(
            page=page.page,
            page_size=page.page_size,
            total_items=page.total,
            total_pages=page.total_pages,
            has_next=page.has_next,
            has_previous=page.has_previous,
            items=items,
        )

    def get_categories_by_department(
        self,
        department_id: str,
        pagination: PaginationParams | PaginationRequest | None = None,
    ) -> PaginatedResponse[CategorySummary]:
        try:
            page = self._categories.get_by_department(
                self._validate_id(department_id),
                repository_pagination(pagination),
            )
        except RepositoryValidationError as exc:
            raise ServiceValidationError("Department or pagination input is invalid.") from None
        except RepositoryDatabaseError:
            raise ServiceUnavailableError("Category service is unavailable.") from None
        items = tuple(CategorySummary(
            category_id=item.category_id,
            category=item.category,
            subcategory=item.subcategory,
        ) for item in page.items)
        return PaginatedResponse(
            page=page.page,
            page_size=page.page_size,
            total_items=page.total,
            total_pages=page.total_pages,
            has_next=page.has_next,
            has_previous=page.has_previous,
            items=items,
        )

    def get_sensitive_categories(
        self,
        pagination: PaginationParams | PaginationRequest | None = None,
    ):
        try:
            page = self._categories.get_sensitive_categories(
                repository_pagination(pagination)
            )
        except (RepositoryValidationError, RepositoryDatabaseError) as exc:
            translated = translate_repository_call_error(exc)
            raise translated from None
        return self._summarize_page(page)

    def get_identity_hidden_categories(
        self,
        pagination: PaginationParams | PaginationRequest | None = None,
    ):
        try:
            page = self._categories.get_identity_hidden_categories(
                repository_pagination(pagination)
            )
        except (RepositoryValidationError, RepositoryDatabaseError) as exc:
            translated = translate_repository_call_error(exc)
            raise translated from None
        return self._summarize_page(page)

    def get_auto_resolution_candidates(
        self,
        pagination: PaginationParams | PaginationRequest | None = None,
    ):
        try:
            page = self._categories.get_auto_resolution_candidates(
                repository_pagination(pagination)
            )
        except (RepositoryValidationError, RepositoryDatabaseError) as exc:
            translated = translate_repository_call_error(exc)
            raise translated from None
        items = []
        for item in page.items:
            try:
                if (
                    type(item.sensitive) is not bool
                    or type(item.identity_hiding) is not bool
                    or type(item.auto_resolution_allowed) is not bool
                    or type(item.sla_days) is not int
                    or item.sla_days <= 0
                ):
                    raise ServiceDataIntegrityError(
                        "Category master metadata is invalid."
                    )
                if not item.sensitive and not item.identity_hiding and item.auto_resolution_allowed:
                    items.append(CategoryDetail(
                        category_id=item.category_id,
                        category=item.category,
                        subcategory=item.subcategory,
                        responsible_department_id=item.responsible_department_id,
                        responsible_department=item.responsible_department,
                        sla_days=item.sla_days,
                        default_priority=item.default_priority,
                        sensitive=item.sensitive,
                        identity_hiding=item.identity_hiding,
                        auto_resolution_allowed=item.auto_resolution_allowed,
                    ))
            except AttributeError:
                raise ServiceDataIntegrityError(
                    "Category master metadata is missing."
                ) from None
        items = tuple(items)
        return PaginatedResponse(
            page=page.page, page_size=page.page_size, total_items=page.total,
            total_pages=page.total_pages, has_next=page.has_next,
            has_previous=page.has_previous, items=items,
        )

    def _summarize_page(self, page):
        items = tuple(CategorySummary(
            category_id=item.category_id,
            category=item.category,
            subcategory=item.subcategory,
        ) for item in page.items)
        return PaginatedResponse(
            page=page.page, page_size=page.page_size, total_items=page.total,
            total_pages=page.total_pages, has_next=page.has_next,
            has_previous=page.has_previous, items=items,
        )

    def get_policy_context(self, category_id: str) -> CategoryPolicyContext:
        try:
            raw = self._categories.get_by_id(self._validate_id(category_id))
        except RepositoryValidationError:
            raise ServiceValidationError("Category input is invalid.") from None
        except RepositoryDatabaseError:
            raise ServiceUnavailableError("Category service is unavailable.") from None
        if raw is None:
            raise ResourceNotFoundError("Category was not found.")
        sla_days = getattr(raw, "sla_days", None)
        if type(sla_days) is not int or sla_days <= 0:
            raise ServiceDataIntegrityError("Category SLA metadata is invalid.")
        sensitive = getattr(raw, "sensitive", None)
        identity_hiding = getattr(raw, "identity_hiding", None)
        auto_resolution_allowed = getattr(raw, "auto_resolution_allowed", None)
        if (
            type(sensitive) is not bool
            or type(identity_hiding) is not bool
            or type(auto_resolution_allowed) is not bool
        ):
            raise ServiceDataIntegrityError("Category policy flags are invalid.")
        for name in (
            "policy_note",
            "category_id",
            "responsible_department_id",
            "default_priority",
        ):
            value = getattr(raw, name, None)
            if not isinstance(value, str) or not value.strip():
                raise ServiceDataIntegrityError("Category master metadata is incomplete.")
        if not raw.policy_note or not raw.policy_note.strip():
            raise ServiceDataIntegrityError("Category policy note is missing.")
        candidate = (
            raw.auto_resolution_allowed
            and not raw.sensitive
            and not raw.identity_hiding
        )
        return CategoryPolicyContext(
            category_id=raw.category_id,
            responsible_department_id=raw.responsible_department_id,
            sla_days=raw.sla_days,
            default_priority=raw.default_priority,
            sensitive=raw.sensitive,
            identity_hiding=raw.identity_hiding,
            auto_resolution_allowed=raw.auto_resolution_allowed,
            policy_note=raw.policy_note,
            is_auto_resolution_candidate=candidate,
        )

    def get_routing_context(self, category_id: str) -> CategoryRoutingContext:
        try:
            item = self._categories.get_with_department(
                self._validate_id(category_id)
            )
        except RepositoryValidationError:
            raise ServiceValidationError("Category input is invalid.") from None
        except RepositoryDatabaseError:
            raise ServiceUnavailableError("Category service is unavailable.") from None
        if item is None:
            raise ResourceNotFoundError("Category was not found.")
        if getattr(item, "department", None) is None:
            raise ServiceDataIntegrityError(
                "Category department relationship is missing."
            )
        if item.responsible_department_id != item.department.department_id:
            raise ServiceDataIntegrityError("Category department routing is inconsistent.")
        return CategoryRoutingContext(
            category_id=item.category_id,
            responsible_department_id=item.responsible_department_id,
            responsible_department=item.responsible_department,
            department=DepartmentSummary(
                department_id=item.department.department_id,
                department_name=item.department.department_name,
                service_scope=item.department.service_scope,
                jurisdiction_type=item.department.jurisdiction_type,
                jurisdiction_mapping=item.department.jurisdiction_mapping,
            ),
        )

    def get_sla_days(self, category_id: str) -> int:
        item = self.get_category(category_id)
        return item.sla_days

    def category_exists(self, category_id: str) -> bool:
        try:
            return self._categories.exists(self._validate_id(category_id))
        except RepositoryDatabaseError:
            raise ServiceUnavailableError("Category service is unavailable.") from None
