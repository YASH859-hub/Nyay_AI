from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Request

from ...schemas.api import (
    ApiErrorResponse,
    PaginatedApiResponse,
    PublicCategoryDetail,
    PublicCategorySummary,
)
from ...schemas.category import CategoryFilterParams
from ...schemas.common import PaginationParams
from ...services import CategoryService
from ..dependencies import (
    get_category_service,
    get_pagination,
    validate_category_department_filter,
    validate_category_list_query,
    reject_detail_query,
)

router = APIRouter(prefix="/categories", tags=["Categories"])


@router.get(
    "",
    response_model=PaginatedApiResponse[PublicCategorySummary],
    responses={422: {"model": ApiErrorResponse}, 503: {"model": ApiErrorResponse}},
    operation_id="listCategories",
)
def list_categories(
    request: Request,
    pagination: Annotated[PaginationParams, Depends(get_pagination)],
    _: Annotated[None, Depends(validate_category_list_query)],
    department_id: Annotated[
        str | None,
        Depends(validate_category_department_filter),
    ] = None,
    service: Annotated[CategoryService, Depends(get_category_service)] = None,
) -> PaginatedApiResponse[PublicCategorySummary]:
    filters = (
        CategoryFilterParams(responsible_department_id=department_id)
        if department_id is not None
        else None
    )
    page = service.list_categories(filters, pagination)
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


@router.get(
    "/{category_id}",
    response_model=PublicCategoryDetail,
    responses={
        404: {"model": ApiErrorResponse},
        422: {"model": ApiErrorResponse},
        503: {"model": ApiErrorResponse},
    },
    operation_id="getCategory",
)
def get_category(
    category_id: Annotated[
        str,
        Path(min_length=1, max_length=100),
    ],
    request: Request,
    _: Annotated[None, Depends(reject_detail_query)],
    service: Annotated[CategoryService, Depends(get_category_service)],
) -> PublicCategoryDetail:
    del request
    normalized = category_id.strip()
    if not normalized or any(char.isspace() for char in normalized):
        from ...services.exceptions import ServiceValidationError
        raise ServiceValidationError("category_id is invalid.")
    item = service.get_category(normalized)
    return PublicCategoryDetail(
        category_id=item.category_id,
        category=item.category,
        subcategory=item.subcategory,
        responsible_department_id=item.responsible_department_id,
        responsible_department=item.responsible_department,
        sla_days=item.sla_days,
    )
