from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response, status
from sqlalchemy.orm import Session

from ...core.config import get_settings
from ...repositories import (
    DepartmentTaskRepository,
    GrievanceEscalationRepository,
    GrievanceFeedbackRepository,
    GrievanceRepository,
)
from ...schemas.api import ApiErrorResponse
from ...schemas.auth import AuthenticatedUserContext
from ...schemas.common import PaginationParams
from ...schemas.grievance_feedback import (
    CitizenFeedbackActionResponse,
    CitizenGrievanceFeedbackHistoryResponse,
    GrievanceConfirmResolutionRequest,
    GrievanceDisputeResolutionRequest,
    GrievanceReopenRequest,
)
from ...services.grievance_feedback import GrievanceFeedbackService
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
from .grievances import require_idempotency_key

router = APIRouter(
    prefix="/grievances",
    tags=["Grievance Feedback"],
)


def _build_feedback_service(session: Session) -> GrievanceFeedbackService:
    escalation_repository = (
        GrievanceEscalationRepository(session)
        if get_settings().escalation_monitor_enabled
        else None
    )
    return GrievanceFeedbackService(
        GrievanceFeedbackRepository(session),
        GrievanceRepository(session),
        notification_outbox=NotificationOutboxService(session),
        escalation_repository=escalation_repository,
        department_task_repository=DepartmentTaskRepository(session),
    )


def get_feedback_read_service(
    session: Annotated[Session, Depends(get_reference_db)],
) -> GrievanceFeedbackService:
    return _build_feedback_service(session)


def validate_feedback_history_query(request: Request) -> None:
    validate_reference_query(request, {"page", "page_size"})


@router.post(
    "/{grievance_id}/confirm-resolution",
    status_code=status.HTTP_200_OK,
    response_model=CitizenFeedbackActionResponse,
    responses={
        400: {"model": ApiErrorResponse},
        401: {"model": ApiErrorResponse},
        403: {"model": ApiErrorResponse},
        404: {"model": ApiErrorResponse},
        409: {"model": ApiErrorResponse},
        422: {"model": ApiErrorResponse},
        503: {"model": ApiErrorResponse},
    },
    summary="Confirm grievance resolution and close the grievance",
    description=(
        "Explicitly confirms the latest RESOLVED cycle by the owning active CITIZEN, "
        "transitioning status from RESOLVED to CLOSED with optional 1..5 satisfaction rating "
        "and comment while preserving SLA and prior resolution evidence."
    ),
    operation_id="confirmGrievanceResolution",
)
def confirm_grievance_resolution(
    response: Response,
    grievance_id: UUID,
    _: Annotated[None, Depends(reject_detail_query)],
    current_user: Annotated[AuthenticatedUserContext, Depends(require_citizen)],
    idempotency_key: Annotated[UUID, Depends(require_idempotency_key)],
    payload: GrievanceConfirmResolutionRequest,
    open_writable_session: Annotated[
        Callable[[], AbstractContextManager[Session]],
        Depends(get_writable_session_opener),
    ],
) -> CitizenFeedbackActionResponse:
    set_private_cache_headers(response)
    with open_writable_session() as session:
        service = _build_feedback_service(session)
        result = service.confirm_resolution(
            current_user,
            grievance_id,
            payload,
            idempotency_key=idempotency_key,
        )
    if result.idempotent_replay:
        response.headers["Idempotency-Replayed"] = "true"
    return result


@router.post(
    "/{grievance_id}/dispute",
    status_code=status.HTTP_200_OK,
    response_model=CitizenFeedbackActionResponse,
    responses={
        400: {"model": ApiErrorResponse},
        401: {"model": ApiErrorResponse},
        403: {"model": ApiErrorResponse},
        404: {"model": ApiErrorResponse},
        409: {"model": ApiErrorResponse},
        422: {"model": ApiErrorResponse},
        503: {"model": ApiErrorResponse},
    },
    summary="Dispute a grievance resolution and reopen for supervisor review",
    description=(
        "Atomically disputes the latest RESOLVED cycle by the owning active CITIZEN with a "
        "mandatory reason (10-2000 characters), reopening the grievance to REOPENED while "
        "preserving original SLA and prior resolution records."
    ),
    operation_id="disputeGrievanceResolution",
)
def dispute_grievance_resolution(
    response: Response,
    grievance_id: UUID,
    _: Annotated[None, Depends(reject_detail_query)],
    current_user: Annotated[AuthenticatedUserContext, Depends(require_citizen)],
    idempotency_key: Annotated[UUID, Depends(require_idempotency_key)],
    payload: GrievanceDisputeResolutionRequest,
    open_writable_session: Annotated[
        Callable[[], AbstractContextManager[Session]],
        Depends(get_writable_session_opener),
    ],
) -> CitizenFeedbackActionResponse:
    set_private_cache_headers(response)
    with open_writable_session() as session:
        service = _build_feedback_service(session)
        result = service.dispute_resolution(
            current_user,
            grievance_id,
            payload,
            idempotency_key=idempotency_key,
        )
    if result.idempotent_replay:
        response.headers["Idempotency-Replayed"] = "true"
    return result


@router.post(
    "/{grievance_id}/reopen",
    status_code=status.HTTP_200_OK,
    response_model=CitizenFeedbackActionResponse,
    responses={
        400: {"model": ApiErrorResponse},
        401: {"model": ApiErrorResponse},
        403: {"model": ApiErrorResponse},
        404: {"model": ApiErrorResponse},
        409: {"model": ApiErrorResponse},
        422: {"model": ApiErrorResponse},
        503: {"model": ApiErrorResponse},
    },
    summary="Reopen a previously closed grievance",
    description=(
        "Reopens a CLOSED grievance back to REOPENED by the owning active CITIZEN with a "
        "mandatory reason (10-2000 characters) when the issue recurs, permanently preserving "
        "the previous CONFIRM feedback decision."
    ),
    operation_id="reopenClosedGrievance",
)
def reopen_closed_grievance(
    response: Response,
    grievance_id: UUID,
    _: Annotated[None, Depends(reject_detail_query)],
    current_user: Annotated[AuthenticatedUserContext, Depends(require_citizen)],
    idempotency_key: Annotated[UUID, Depends(require_idempotency_key)],
    payload: GrievanceReopenRequest,
    open_writable_session: Annotated[
        Callable[[], AbstractContextManager[Session]],
        Depends(get_writable_session_opener),
    ],
) -> CitizenFeedbackActionResponse:
    set_private_cache_headers(response)
    with open_writable_session() as session:
        service = _build_feedback_service(session)
        result = service.reopen_closed_grievance(
            current_user,
            grievance_id,
            payload,
            idempotency_key=idempotency_key,
        )
    if result.idempotent_replay:
        response.headers["Idempotency-Replayed"] = "true"
    return result


@router.get(
    "/{grievance_id}/feedback",
    response_model=CitizenGrievanceFeedbackHistoryResponse,
    responses={
        401: {"model": ApiErrorResponse},
        403: {"model": ApiErrorResponse},
        404: {"model": ApiErrorResponse},
        422: {"model": ApiErrorResponse},
        503: {"model": ApiErrorResponse},
    },
    summary="List citizen resolution cycles, feedback decisions, and reopenings",
    description=(
        "Returns ordered, paginated citizen-safe resolution cycles, confirmation/dispute "
        "decisions, and reopening history without internal staff notes or identifiers."
    ),
    operation_id="getMyGrievanceFeedbackHistory",
)
def get_my_grievance_feedback_history(
    response: Response,
    grievance_id: UUID,
    _: Annotated[None, Depends(validate_feedback_history_query)],
    current_user: Annotated[AuthenticatedUserContext, Depends(require_citizen)],
    pagination: Annotated[PaginationParams, Depends(get_pagination)],
    service: Annotated[GrievanceFeedbackService, Depends(get_feedback_read_service)],
) -> CitizenGrievanceFeedbackHistoryResponse:
    set_private_cache_headers(response)
    return service.get_feedback_history(
        current_user,
        grievance_id,
        pagination=pagination,
    )


__all__ = ["router"]
