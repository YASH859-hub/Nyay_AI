"""Extension 05 — Authenticated Citizen & Staff Follow-Up REST Endpoints."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response, status
from sqlalchemy.orm import Session

from ...schemas.api import ApiErrorResponse
from ...schemas.auth import AuthenticatedUserContext
from ...schemas.citizen_followup import (
    CitizenFollowupListResponse,
    FollowupType,
    StaffFollowupAcknowledgeRequest,
    StaffFollowupAcknowledgeResponse,
    StaffFollowupCreateRequest,
    StaffFollowupDetailResponse,
    StaffFollowupListResponse,
    StaffFollowupSummaryResponse,
)
from ...schemas.common import PaginationParams
from ...schemas.identity import DepartmentRole
from ...services.authorization import AuthorizationService
from ...services.citizen_followup import CitizenFollowupService
from ..auth_dependencies import require_active_user
from ..dependencies import (
    get_pagination,
    get_reference_db,
    get_writable_db,
    reject_detail_query,
    set_private_cache_headers,
    validate_reference_query,
)

citizen_followups_router = APIRouter(prefix="/followups", tags=["Citizen Follow-Ups"])
grievance_followups_router = APIRouter(prefix="/grievances", tags=["Citizen Follow-Ups"])
staff_followups_router = APIRouter(prefix="/staff", tags=["Staff Follow-Ups"])


def require_citizen_for_followups(
    current_user: Annotated[AuthenticatedUserContext, Depends(require_active_user)],
) -> AuthenticatedUserContext:
    return AuthorizationService.require_citizen(current_user)


def require_staff_for_followups(
    current_user: Annotated[AuthenticatedUserContext, Depends(require_active_user)],
) -> AuthenticatedUserContext:
    AuthorizationService.require_staff(current_user, allow_admin=False)
    return AuthorizationService.require_any_department_role(
        current_user,
        allowed_roles=(DepartmentRole.OFFICER, DepartmentRole.SUPERVISOR),
    )


def get_followup_read_service(
    session: Annotated[Session, Depends(get_reference_db)],
) -> CitizenFollowupService:
    return CitizenFollowupService(session)


def get_followup_write_service(
    session: Annotated[Session, Depends(get_writable_db)],
) -> CitizenFollowupService:
    return CitizenFollowupService(session)


def validate_citizen_followup_list_query(request: Request) -> None:
    validate_reference_query(request, {"page", "page_size", "active_only"})


def validate_staff_followup_list_query(request: Request) -> None:
    validate_reference_query(
        request,
        {
            "page",
            "page_size",
            "department_id",
            "awaiting_only",
            "reminder_overdue",
            "human_review_only",
            "critical_only",
            "followup_type",
        },
    )


def validate_staff_followup_summary_query(request: Request) -> None:
    validate_reference_query(request, {"department_id"})


@citizen_followups_router.get(
    "/me",
    response_model=CitizenFollowupListResponse,
    responses={
        401: {"model": ApiErrorResponse},
        403: {"model": ApiErrorResponse},
        422: {"model": ApiErrorResponse},
        503: {"model": ApiErrorResponse},
    },
    summary="List authenticated citizen's pending and past follow-ups",
    operation_id="listMyFollowups",
)
def list_my_followups(
    response: Response,
    _: Annotated[None, Depends(validate_citizen_followup_list_query)],
    current_user: Annotated[
        AuthenticatedUserContext, Depends(require_citizen_for_followups)
    ],
    pagination: Annotated[PaginationParams, Depends(get_pagination)],
    service: Annotated[CitizenFollowupService, Depends(get_followup_read_service)],
    active_only: Annotated[bool, Query()] = False,
) -> CitizenFollowupListResponse:
    set_private_cache_headers(response)
    return service.list_citizen_followups(
        current_user,
        pagination=pagination,
        active_only=active_only,
    )


@grievance_followups_router.get(
    "/{grievance_id}/followups",
    response_model=CitizenFollowupListResponse,
    responses={
        401: {"model": ApiErrorResponse},
        403: {"model": ApiErrorResponse},
        404: {"model": ApiErrorResponse},
        422: {"model": ApiErrorResponse},
        503: {"model": ApiErrorResponse},
    },
    summary="List citizen follow-ups for one owned grievance",
    operation_id="listGrievanceFollowups",
)
def list_grievance_followups(
    grievance_id: UUID,
    response: Response,
    _: Annotated[None, Depends(validate_citizen_followup_list_query)],
    current_user: Annotated[
        AuthenticatedUserContext, Depends(require_citizen_for_followups)
    ],
    pagination: Annotated[PaginationParams, Depends(get_pagination)],
    service: Annotated[CitizenFollowupService, Depends(get_followup_read_service)],
    active_only: Annotated[bool, Query()] = False,
) -> CitizenFollowupListResponse:
    set_private_cache_headers(response)
    return service.list_citizen_followups(
        current_user,
        grievance_id=grievance_id,
        pagination=pagination,
        active_only=active_only,
    )


@staff_followups_router.get(
    "/followups",
    response_model=StaffFollowupListResponse,
    responses={
        401: {"model": ApiErrorResponse},
        403: {"model": ApiErrorResponse},
        422: {"model": ApiErrorResponse},
        503: {"model": ApiErrorResponse},
    },
    summary="List department-scoped citizen follow-ups for authorized staff",
    operation_id="listStaffFollowups",
)
def list_staff_followups(
    response: Response,
    _: Annotated[None, Depends(validate_staff_followup_list_query)],
    current_user: Annotated[
        AuthenticatedUserContext, Depends(require_staff_for_followups)
    ],
    pagination: Annotated[PaginationParams, Depends(get_pagination)],
    service: Annotated[CitizenFollowupService, Depends(get_followup_read_service)],
    department_id: Annotated[str | None, Query(min_length=1, max_length=100)] = None,
    awaiting_only: Annotated[bool, Query()] = False,
    reminder_overdue: Annotated[bool, Query()] = False,
    human_review_only: Annotated[bool, Query()] = False,
    critical_only: Annotated[bool, Query()] = False,
    followup_type: Annotated[FollowupType | None, Query()] = None,
) -> StaffFollowupListResponse:
    set_private_cache_headers(response)
    return service.list_staff_followups(
        current_user,
        pagination=pagination,
        department_id=department_id,
        awaiting_only=awaiting_only,
        reminder_overdue=reminder_overdue,
        human_review_only=human_review_only,
        critical_only=critical_only,
        followup_type=followup_type,
    )


@staff_followups_router.get(
    "/followups/summary",
    response_model=StaffFollowupSummaryResponse,
    responses={
        401: {"model": ApiErrorResponse},
        403: {"model": ApiErrorResponse},
        422: {"model": ApiErrorResponse},
        503: {"model": ApiErrorResponse},
    },
    summary="Get operational follow-up and human-intervention summary for authorized departments",
    operation_id="getStaffFollowupSummary",
)
def get_staff_followup_summary(
    response: Response,
    _: Annotated[None, Depends(validate_staff_followup_summary_query)],
    current_user: Annotated[
        AuthenticatedUserContext, Depends(require_staff_for_followups)
    ],
    service: Annotated[CitizenFollowupService, Depends(get_followup_read_service)],
    department_id: Annotated[str | None, Query(min_length=1, max_length=100)] = None,
) -> StaffFollowupSummaryResponse:
    set_private_cache_headers(response)
    return service.get_staff_followup_summary(
        current_user,
        department_id=department_id,
    )


@staff_followups_router.get(
    "/followups/{followup_id}",
    response_model=StaffFollowupDetailResponse,
    responses={
        401: {"model": ApiErrorResponse},
        403: {"model": ApiErrorResponse},
        404: {"model": ApiErrorResponse},
        422: {"model": ApiErrorResponse},
        503: {"model": ApiErrorResponse},
    },
    summary="Get detailed follow-up and audit timeline for authorized staff",
    operation_id="getStaffFollowupDetail",
)
def get_staff_followup_detail(
    followup_id: UUID,
    response: Response,
    _: Annotated[None, Depends(reject_detail_query)],
    current_user: Annotated[
        AuthenticatedUserContext, Depends(require_staff_for_followups)
    ],
    service: Annotated[CitizenFollowupService, Depends(get_followup_read_service)],
) -> StaffFollowupDetailResponse:
    set_private_cache_headers(response)
    return service.get_staff_followup_detail(current_user, followup_id=followup_id)


@staff_followups_router.post(
    "/grievances/{grievance_id}/followups",
    response_model=StaffFollowupDetailResponse,
    status_code=status.HTTP_201_CREATED,
    responses={
        401: {"model": ApiErrorResponse},
        403: {"model": ApiErrorResponse},
        404: {"model": ApiErrorResponse},
        409: {"model": ApiErrorResponse},
        422: {"model": ApiErrorResponse},
        503: {"model": ApiErrorResponse},
    },
    summary="Create a citizen follow-up request on an open department grievance",
    operation_id="createStaffGrievanceFollowup",
)
def create_staff_grievance_followup(
    grievance_id: UUID,
    payload: StaffFollowupCreateRequest,
    response: Response,
    _: Annotated[None, Depends(reject_detail_query)],
    current_user: Annotated[
        AuthenticatedUserContext, Depends(require_staff_for_followups)
    ],
    service: Annotated[CitizenFollowupService, Depends(get_followup_write_service)],
) -> StaffFollowupDetailResponse:
    set_private_cache_headers(response)
    return service.create_followup_for_staff(
        current_user,
        grievance_id=grievance_id,
        payload=payload,
    )


@staff_followups_router.post(
    "/followups/{followup_id}/acknowledge",
    response_model=StaffFollowupAcknowledgeResponse,
    responses={
        401: {"model": ApiErrorResponse},
        403: {"model": ApiErrorResponse},
        404: {"model": ApiErrorResponse},
        422: {"model": ApiErrorResponse},
        503: {"model": ApiErrorResponse},
    },
    summary="Acknowledge human-intervention responsibility for a follow-up",
    operation_id="acknowledgeStaffFollowup",
)
def acknowledge_staff_followup(
    followup_id: UUID,
    response: Response,
    _: Annotated[None, Depends(reject_detail_query)],
    current_user: Annotated[
        AuthenticatedUserContext, Depends(require_staff_for_followups)
    ],
    service: Annotated[CitizenFollowupService, Depends(get_followup_write_service)],
    payload: StaffFollowupAcknowledgeRequest | None = None,
) -> StaffFollowupAcknowledgeResponse:
    set_private_cache_headers(response)
    return service.acknowledge_followup_for_staff(
        current_user,
        followup_id=followup_id,
        payload=payload,
    )
