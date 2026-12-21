from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request

from ...schemas.api import (
    ApiErrorResponse,
    PaginatedApiResponse,
    PublicTalukaSummary,
    TalukaValidationResponse,
)
from ...schemas.common import PaginationParams
from ...services import TalukaService
from ..dependencies import (
    get_pagination,
    get_taluka_service,
    validate_taluka_list_query,
    validate_taluka_validation_query,
    validate_taluka_name,
)

router = APIRouter(prefix="/talukas", tags=["Talukas"])


@router.get(
    "",
    response_model=PaginatedApiResponse[PublicTalukaSummary],
    responses={422: {"model": ApiErrorResponse}, 503: {"model": ApiErrorResponse}},
    operation_id="listTalukas",
)
def list_talukas(
    request: Request,
    pagination: Annotated[PaginationParams, Depends(get_pagination)],
    _: Annotated[None, Depends(validate_taluka_list_query)],
    service: Annotated[TalukaService, Depends(get_taluka_service)] = None,
) -> PaginatedApiResponse[PublicTalukaSummary]:
    page = service.list_talukas(pagination)
    items = tuple(PublicTalukaSummary(name=item.name) for item in page.items)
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
    "/validate",
    response_model=TalukaValidationResponse,
    responses={422: {"model": ApiErrorResponse}, 503: {"model": ApiErrorResponse}},
    operation_id="validateTaluka",
)
def validate_taluka(
    request: Request,
    _: Annotated[None, Depends(validate_taluka_validation_query)],
    name: Annotated[str, Depends(validate_taluka_name)],
    service: Annotated[TalukaService, Depends(get_taluka_service)],
) -> TalukaValidationResponse:
    result = service.validate_taluka(name)
    return TalukaValidationResponse(
        name=result.name,
        valid=result.valid,
        canonical_name=result.canonical_name,
    )
