from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Request

from ...schemas.api import (
    ApiErrorResponse,
    PaginatedApiResponse,
    PublicCategorySummary,
    PublicDepartmentDetail,
    PublicDepartmentSummary,
)
from ...schemas.common import PaginationParams
from ...services import CategoryService, DepartmentService
from ..dependencies import (
    get_category_service,
    get_department_service,
    get_pagination,
    validate_department_list_query,
    validate_department_categories_query,
    validate_department_taluka_filter,
    reject_detail_query,
)

router = APIRouter(prefix="/departments", tags=["Departments"])


@router.get(
    "",
    response_model=PaginatedApiResponse[PublicDepartmentSummary],
    responses={422: {"model": ApiErrorResponse}, 404: {"model": ApiErrorResponse},
               503: {"model": ApiErrorResponse}},
    operation_id="listDepartments",
)
def list_departments(
    request: Request,
    pagination: Annotated[PaginationParams, Depends(get_pagination)],
    _: Annotated[None, Depends(validate_department_list_query)],
    taluka_name: Annotated[
        str | None,
        Depends(validate_department_taluka_filter),
    ] = None,
    service: Annotated[DepartmentService, Depends(get_department_service)] = None,
) -> PaginatedApiResponse[PublicDepartmentSummary]:
    if taluka_name is not None:
        page = service.get_departments_by_taluka(taluka_name, pagination)
    else:
        page = service.list_departments(pagination)
    items = tuple(
        PublicDepartmentSummary(
            department_id=item.department_id,
            department_name=item.department_name,
            service_scope=item.service_scope,
        )
        for item in page.items
    )
    return PaginatedApiResponse(
        items=items,
        page=page.page,
        page_size=page.page_size,
        total_items=getattr(page, "total_items", getattr(page, "total", 0)),
        total_pages=page.total_pages,
        has_next=page.has_next,
        has_previous=page.has_previous,
    )


@router.get(
    "/{department_id}",
    response_model=PublicDepartmentDetail,
    responses={404: {"model": ApiErrorResponse}, 422: {"model": ApiErrorResponse},
               503: {"model": ApiErrorResponse}},
    operation_id="getDepartment",
)
def get_department(
    department_id: Annotated[str, Path(min_length=1, max_length=100)],
    _: Annotated[None, Depends(reject_detail_query)],
    service: Annotated[DepartmentService, Depends(get_department_service)],
) -> PublicDepartmentDetail:
    normalized = department_id.strip()
    if not normalized or any(char.isspace() for char in normalized):
        from ...services.exceptions import ServiceValidationError
        raise ServiceValidationError("department_id is invalid.")
    item = service.get_department(normalized)
    return PublicDepartmentDetail(
        department_id=item.department_id,
        department_name=item.department_name,
        service_scope=item.service_scope,
        jurisdiction_type=item.jurisdiction_type,
        jurisdiction_mapping=item.jurisdiction_mapping,
    )


@router.get(
    "/{department_id}/categories",
    response_model=PaginatedApiResponse[PublicCategorySummary],
    responses={404: {"model": ApiErrorResponse}, 422: {"model": ApiErrorResponse},
               503: {"model": ApiErrorResponse}},
    operation_id="listDepartmentCategories",
)
def list_department_categories(
    department_id: Annotated[str, Path(min_length=1, max_length=100)],
    request: Request,
    pagination: Annotated[PaginationParams, Depends(get_pagination)],
    _: Annotated[None, Depends(validate_department_categories_query)],
    department_service: Annotated[
        DepartmentService,
        Depends(get_department_service),
    ],
    category_service: Annotated[
        CategoryService,
        Depends(get_category_service),
    ],
) -> PaginatedApiResponse[PublicCategorySummary]:
    department_service.get_department(department_id)
    page = category_service.get_categories_by_department(
        department_id,
        pagination,
    )
    items = tuple(
        PublicCategorySummary(
            category_id=item.category_id,
            category=item.category,
            subcategory=item.subcategory,
        )
        for item in page.items
    )
    return PaginatedApiResponse(
        items=items,
        page=page.page,
        page_size=page.page_size,
        total_items=getattr(page, "total_items", getattr(page, "total", 0)),
        total_pages=page.total_pages,
        has_next=page.has_next,
        has_previous=page.has_previous,
    )
