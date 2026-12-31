from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Request, Response, status
from sqlalchemy.orm import Session

from ...core.config import get_settings
from ...repositories import (
    CategoryRepository,
    DepartmentRepository,
    GrievanceEventRepository,
    GrievanceFeedbackRepository,
    GrievanceRepository,
    GrievanceWorkflowRepository,
    TalukaRepository,
)
from ...repositories.grievance_escalation import GrievanceEscalationRepository
from ...repositories.live_policy import LivePolicyRepository
from ...repositories.profile import ProfileRepository
from ...schemas.api import ApiErrorResponse, PaginatedApiResponse
from ...schemas.auth import AuthenticatedUserContext
from ...schemas.common import PaginationParams
from ...schemas.grievance import (
    CitizenGrievanceDetail,
    CitizenGrievanceSummary,
    GrievanceCreateRequest,
    GrievanceReceiptResponse,
    GrievanceStatus,
    normalize_idempotency_key_header,
)
from ...schemas.grievance_event import CitizenTimelineEvent
from ...services.exceptions import BadRequestError
from ...services.grievance import GrievanceService
from ...services.notification_outbox import NotificationOutboxService
from ..auth_dependencies import require_citizen
from ..dependencies import (
    get_pagination,
    get_reference_db,
    get_writable_session_opener,
    reject_detail_query,
    set_private_cache_headers,
    validate_reference_query,
)

router = APIRouter(prefix="/grievances", tags=["Grievances"])


def _build_grievance_service(session: Session) -> GrievanceService:
    escalation_repository = (
        GrievanceEscalationRepository(session)
        if get_settings().escalation_monitor_enabled
        else None
    )
    return GrievanceService(
        GrievanceRepository(session),
        GrievanceEventRepository(session),
        ProfileRepository(session),
        CategoryRepository(session),
        DepartmentRepository(session),
        TalukaRepository(session),
        workflow_repository=GrievanceWorkflowRepository(session),
        feedback_repository=GrievanceFeedbackRepository(session),
        notification_outbox=NotificationOutboxService(session),
        live_policy_repository=LivePolicyRepository(session),
        escalation_repository=escalation_repository,
    )


def get_grievance_read_service(
    session: Annotated[Session, Depends(get_reference_db)],
) -> GrievanceService:
    return _build_grievance_service(session)


def require_idempotency_key(
    idempotency_key: Annotated[
        str | None,
        Header(
            alias="Idempotency-Key",
            description="Client-generated UUID v4 key ensuring safe retry idempotency.",
        ),
    ] = None,
) -> UUID:
    if idempotency_key is None or not idempotency_key.strip():
        raise BadRequestError(
            "Idempotency-Key header is required.",
            error_code="INVALID_IDEMPOTENCY_KEY",
        )
    try:
        return normalize_idempotency_key_header(idempotency_key)
    except ValueError:
        raise BadRequestError(
            "Idempotency-Key header must be a valid UUID.",
            error_code="INVALID_IDEMPOTENCY_KEY",
        ) from None


def validate_citizen_grievance_list_query(request: Request) -> None:
    validate_reference_query(
        request,
        {
            "page",
            "page_size",
            "status",
            "category_id",
            "submitted_from",
            "submitted_to",
        },
    )


def validate_timeline_query(request: Request) -> None:
    validate_reference_query(request, {"page", "page_size"})


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    response_model=GrievanceReceiptResponse,
    responses={
        200: {"model": GrievanceReceiptResponse, "description": "Idempotent replay of an earlier submission."},
        400: {"model": ApiErrorResponse},
        401: {"model": ApiErrorResponse},
        403: {"model": ApiErrorResponse},
        409: {"model": ApiErrorResponse},
        422: {"model": ApiErrorResponse},
        503: {"model": ApiErrorResponse},
    },
    summary="Submit a new citizen grievance",
    description=(
        "Creates a citizen grievance with deterministic category routing, "
        "server-derived priority, SLA deadline, sensitive policy snapshot, "
        "append-only SUBMITTED audit event, and citizen-scoped UUID idempotency."
    ),
    operation_id="createGrievance",
)
def create_grievance(
    response: Response,
    _: Annotated[None, Depends(reject_detail_query)],
    current_user: Annotated[AuthenticatedUserContext, Depends(require_citizen)],
    idempotency_key: Annotated[UUID, Depends(require_idempotency_key)],
    payload: GrievanceCreateRequest,
    open_writable_session: Annotated[
        Callable[[], AbstractContextManager[Session]],
        Depends(get_writable_session_opener),
    ],
) -> GrievanceReceiptResponse:
    set_private_cache_headers(response)
    with open_writable_session() as session:
        service = _build_grievance_service(session)
        receipt, replayed = service.submit_grievance(
            current_user,
            payload,
            idempotency_key=idempotency_key,
        )
    if replayed:
        response.status_code = status.HTTP_200_OK
        response.headers["Idempotency-Replayed"] = "true"
    return receipt


@router.get(
    "/me",
    response_model=PaginatedApiResponse[CitizenGrievanceSummary],
    responses={
        401: {"model": ApiErrorResponse},
        403: {"model": ApiErrorResponse},
        422: {"model": ApiErrorResponse},
        503: {"model": ApiErrorResponse},
    },
    summary="List authenticated citizen grievances",
    description="Lists only grievances owned by the authenticated citizen.",
    operation_id="listMyGrievances",
)
def list_my_grievances(
    response: Response,
    _: Annotated[None, Depends(validate_citizen_grievance_list_query)],
    current_user: Annotated[AuthenticatedUserContext, Depends(require_citizen)],
    pagination: Annotated[PaginationParams, Depends(get_pagination)],
    service: Annotated[GrievanceService, Depends(get_grievance_read_service)],
    status_filter: Annotated[
        GrievanceStatus | None,
        Query(alias="status"),
    ] = None,
    category_id: Annotated[
        str | None,
        Query(min_length=1, max_length=100),
    ] = None,
    submitted_from: datetime | None = Query(default=None),
    submitted_to: datetime | None = Query(default=None),
) -> PaginatedApiResponse[CitizenGrievanceSummary]:
    set_private_cache_headers(response)
    page = service.list_my_grievances(
        current_user,
        status=status_filter,
        category_id=category_id,
        submitted_from=submitted_from,
        submitted_to=submitted_to,
        pagination=pagination,
    )
    return PaginatedApiResponse(
        items=page.items,
        page=page.page,
        page_size=page.page_size,
        total_items=page.total_items,
        total_pages=page.total_pages,
        has_next=page.has_next,
        has_previous=page.has_previous,
    )


@router.get(
    "/track/{tracking_number}",
    response_model=CitizenGrievanceDetail,
    responses={
        401: {"model": ApiErrorResponse},
        403: {"model": ApiErrorResponse},
        404: {"model": ApiErrorResponse},
        422: {"model": ApiErrorResponse},
        503: {"model": ApiErrorResponse},
    },
    summary="Track an owned citizen grievance by tracking number",
    description=(
        "Retrieves a grievance by server-generated tracking number only if "
        "owned by the authenticated citizen."
    ),
    operation_id="trackMyGrievance",
)
def track_my_grievance(
    response: Response,
    tracking_number: str,
    _: Annotated[None, Depends(reject_detail_query)],
    current_user: Annotated[AuthenticatedUserContext, Depends(require_citizen)],
    service: Annotated[GrievanceService, Depends(get_grievance_read_service)],
) -> CitizenGrievanceDetail:
    set_private_cache_headers(response)
    return service.track_my_grievance(current_user, tracking_number)


@router.get(
    "/{grievance_id}",
    response_model=CitizenGrievanceDetail,
    responses={
        401: {"model": ApiErrorResponse},
        403: {"model": ApiErrorResponse},
        404: {"model": ApiErrorResponse},
        422: {"model": ApiErrorResponse},
        503: {"model": ApiErrorResponse},
    },
    summary="Get owned citizen grievance details",
    operation_id="getMyGrievance",
)
def get_my_grievance(
    response: Response,
    grievance_id: UUID,
    _: Annotated[None, Depends(reject_detail_query)],
    current_user: Annotated[AuthenticatedUserContext, Depends(require_citizen)],
    service: Annotated[GrievanceService, Depends(get_grievance_read_service)],
) -> CitizenGrievanceDetail:
    set_private_cache_headers(response)
    return service.get_my_grievance(current_user, grievance_id)


@router.get(
    "/{grievance_id}/timeline",
    response_model=PaginatedApiResponse[CitizenTimelineEvent],
    responses={
        401: {"model": ApiErrorResponse},
        403: {"model": ApiErrorResponse},
        404: {"model": ApiErrorResponse},
        422: {"model": ApiErrorResponse},
        503: {"model": ApiErrorResponse},
    },
    summary="Get citizen-visible grievance timeline events",
    operation_id="getMyGrievanceTimeline",
)
def get_my_grievance_timeline(
    response: Response,
    grievance_id: UUID,
    _: Annotated[None, Depends(validate_timeline_query)],
    current_user: Annotated[AuthenticatedUserContext, Depends(require_citizen)],
    pagination: Annotated[PaginationParams, Depends(get_pagination)],
    service: Annotated[GrievanceService, Depends(get_grievance_read_service)],
) -> PaginatedApiResponse[CitizenTimelineEvent]:
    set_private_cache_headers(response)
    page = service.get_my_grievance_timeline(
        current_user,
        grievance_id,
        pagination=pagination,
    )
    return PaginatedApiResponse(
        items=page.items,
        page=page.page,
        page_size=page.page_size,
        total_items=page.total_items,
        total_pages=page.total_pages,
        has_next=page.has_next,
        has_previous=page.has_previous,
    )
