from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Response, status
from sqlalchemy.orm import Session

from ...core.config import get_settings
from ...repositories import (
    CategoryRepository,
    DepartmentRepository,
    DepartmentTaskRepository,
    GrievanceEscalationRepository,
    GrievanceFeedbackRepository,
    GrievanceRepository,
    GrievanceWorkflowRepository,
)
from ...schemas.api import ApiErrorResponse
from ...schemas.auth import AuthenticatedUserContext
from ...schemas.grievance import normalize_idempotency_key_header
from ...schemas.grievance_workflow import (
    DepartmentWorkloadSummary,
    EligibleOfficerListResponse,
    GrievanceAssignRequest,
    GrievanceReassignRequest,
    GrievanceResolveRequest,
    GrievanceStartWorkRequest,
    StaffGrievanceWorkflowHistoryResponse,
    StaffWorkflowActionResponse,
)
from ...schemas.identity import DepartmentRole
from ...services.authorization import AuthorizationService
from ...services.exceptions import BadRequestError
from ...services.grievance_workflow import GrievanceWorkflowService
from ...services.notification_outbox import NotificationOutboxService
from ..auth_dependencies import require_active_user
from ..dependencies import (
    get_reference_db,
    get_writable_session_opener,
    reject_detail_query,
    set_private_cache_headers,
    validate_department_id,
)

department_workflow_router = APIRouter(
    prefix="/departments",
    tags=["Department Workflow"],
)
staff_workflow_router = APIRouter(
    prefix="/staff/grievances",
    tags=["Staff Grievance Workflow"],
)


def _build_workflow_service(session: Session) -> GrievanceWorkflowService:
    escalation_repository = (
        GrievanceEscalationRepository(session)
        if get_settings().escalation_monitor_enabled
        else None
    )
    return GrievanceWorkflowService(
        GrievanceWorkflowRepository(session),
        GrievanceRepository(session),
        CategoryRepository(session),
        DepartmentRepository(session),
        feedback_repository=GrievanceFeedbackRepository(session),
        notification_outbox=NotificationOutboxService(session),
        escalation_repository=escalation_repository,
        department_task_repository=DepartmentTaskRepository(session),
    )


def get_workflow_read_service(
    session: Annotated[Session, Depends(get_reference_db)],
) -> GrievanceWorkflowService:
    return _build_workflow_service(session)


def require_department_staff(
    current_user: Annotated[AuthenticatedUserContext, Depends(require_active_user)],
) -> AuthenticatedUserContext:
    AuthorizationService.require_staff(current_user, allow_admin=False)
    return AuthorizationService.require_any_department_role(
        current_user,
        allowed_roles=(DepartmentRole.OFFICER, DepartmentRole.SUPERVISOR),
    )


def require_workflow_idempotency_key(
    idempotency_key: Annotated[
        str | None,
        Header(
            alias="Idempotency-Key",
            description="Client-generated UUID v4 key ensuring safe workflow retry idempotency.",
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


@department_workflow_router.get(
    "/{department_id}/officers",
    response_model=EligibleOfficerListResponse,
    responses={
        401: {"model": ApiErrorResponse},
        403: {"model": ApiErrorResponse},
        404: {"model": ApiErrorResponse},
        422: {"model": ApiErrorResponse},
        503: {"model": ApiErrorResponse},
    },
    summary="List eligible officers and active workload for a department",
    description=(
        "Returns active OFFICER members in the specified department with live "
        "active grievance workload counts. Accessible only to active department SUPERVISORs."
    ),
    operation_id="listDepartmentOfficers",
)
def list_department_officers(
    response: Response,
    _: Annotated[None, Depends(reject_detail_query)],
    department_id: Annotated[str, Depends(validate_department_id)],
    current_user: Annotated[AuthenticatedUserContext, Depends(require_department_staff)],
    service: Annotated[GrievanceWorkflowService, Depends(get_workflow_read_service)],
) -> EligibleOfficerListResponse:
    set_private_cache_headers(response)
    return service.list_eligible_officers(current_user, department_id)


@department_workflow_router.get(
    "/{department_id}/workload",
    response_model=DepartmentWorkloadSummary,
    responses={
        401: {"model": ApiErrorResponse},
        403: {"model": ApiErrorResponse},
        404: {"model": ApiErrorResponse},
        422: {"model": ApiErrorResponse},
        503: {"model": ApiErrorResponse},
    },
    summary="Get department SLA and queue workload summary",
    description=(
        "Returns department queue counts, SLA risk counts, and active officer counts "
        "for an active department SUPERVISOR."
    ),
    operation_id="getDepartmentWorkload",
)
def get_department_workload(
    response: Response,
    _: Annotated[None, Depends(reject_detail_query)],
    department_id: Annotated[str, Depends(validate_department_id)],
    current_user: Annotated[AuthenticatedUserContext, Depends(require_department_staff)],
    service: Annotated[GrievanceWorkflowService, Depends(get_workflow_read_service)],
) -> DepartmentWorkloadSummary:
    set_private_cache_headers(response)
    return service.get_department_workload(current_user, department_id)


@staff_workflow_router.post(
    "/{grievance_id}/assign",
    status_code=status.HTTP_200_OK,
    response_model=StaffWorkflowActionResponse,
    responses={
        400: {"model": ApiErrorResponse},
        401: {"model": ApiErrorResponse},
        403: {"model": ApiErrorResponse},
        404: {"model": ApiErrorResponse},
        409: {"model": ApiErrorResponse},
        422: {"model": ApiErrorResponse},
        503: {"model": ApiErrorResponse},
    },
    summary="Assign a submitted or reopened grievance to a department officer",
    description=(
        "Assigns a SUBMITTED or REOPENED grievance in the supervisor's department to an active "
        "OFFICER membership, incrementing version, recording audit history, and requiring Idempotency-Key."
    ),
    operation_id="assignStaffGrievance",
)
def assign_staff_grievance(
    response: Response,
    grievance_id: UUID,
    _: Annotated[None, Depends(reject_detail_query)],
    current_user: Annotated[AuthenticatedUserContext, Depends(require_department_staff)],
    idempotency_key: Annotated[UUID, Depends(require_workflow_idempotency_key)],
    payload: GrievanceAssignRequest,
    open_writable_session: Annotated[
        Callable[[], AbstractContextManager[Session]],
        Depends(get_writable_session_opener),
    ],
) -> StaffWorkflowActionResponse:
    set_private_cache_headers(response)
    with open_writable_session() as session:
        service = _build_workflow_service(session)
        result = service.assign_grievance(
            current_user,
            grievance_id,
            payload,
            idempotency_key=idempotency_key,
        )
    if result.idempotent_replay:
        response.headers["Idempotency-Replayed"] = "true"
    return result


@staff_workflow_router.post(
    "/{grievance_id}/reassign",
    status_code=status.HTTP_200_OK,
    response_model=StaffWorkflowActionResponse,
    responses={
        400: {"model": ApiErrorResponse},
        401: {"model": ApiErrorResponse},
        403: {"model": ApiErrorResponse},
        404: {"model": ApiErrorResponse},
        409: {"model": ApiErrorResponse},
        422: {"model": ApiErrorResponse},
        503: {"model": ApiErrorResponse},
    },
    summary="Reassign an active grievance to a different department officer",
    description=(
        "Closes the current active assignment cleanly with a mandatory internal handoff reason "
        "(10-500 characters) and creates a new active assignment for a different active department "
        "OFFICER while preserving the grievance's current status (ASSIGNED or IN_PROGRESS)."
    ),
    operation_id="reassignStaffGrievance",
)
def reassign_staff_grievance(
    response: Response,
    grievance_id: UUID,
    _: Annotated[None, Depends(reject_detail_query)],
    current_user: Annotated[AuthenticatedUserContext, Depends(require_department_staff)],
    idempotency_key: Annotated[UUID, Depends(require_workflow_idempotency_key)],
    payload: GrievanceReassignRequest,
    open_writable_session: Annotated[
        Callable[[], AbstractContextManager[Session]],
        Depends(get_writable_session_opener),
    ],
) -> StaffWorkflowActionResponse:
    set_private_cache_headers(response)
    with open_writable_session() as session:
        service = _build_workflow_service(session)
        result = service.reassign_grievance(
            current_user,
            grievance_id,
            payload,
            idempotency_key=idempotency_key,
        )
    if result.idempotent_replay:
        response.headers["Idempotency-Replayed"] = "true"
    return result


@staff_workflow_router.post(
    "/{grievance_id}/start",
    status_code=status.HTTP_200_OK,
    response_model=StaffWorkflowActionResponse,
    responses={
        400: {"model": ApiErrorResponse},
        401: {"model": ApiErrorResponse},
        403: {"model": ApiErrorResponse},
        404: {"model": ApiErrorResponse},
        409: {"model": ApiErrorResponse},
        422: {"model": ApiErrorResponse},
        503: {"model": ApiErrorResponse},
    },
    summary="Start work on an assigned grievance",
    description=(
        "Transitions an ASSIGNED grievance to IN_PROGRESS for the currently assigned OFFICER. "
        "Fails closed for sensitive/identity-protected grievances."
    ),
    operation_id="startStaffGrievanceWork",
)
def start_staff_grievance_work(
    response: Response,
    grievance_id: UUID,
    _: Annotated[None, Depends(reject_detail_query)],
    current_user: Annotated[AuthenticatedUserContext, Depends(require_department_staff)],
    idempotency_key: Annotated[UUID, Depends(require_workflow_idempotency_key)],
    payload: GrievanceStartWorkRequest,
    open_writable_session: Annotated[
        Callable[[], AbstractContextManager[Session]],
        Depends(get_writable_session_opener),
    ],
) -> StaffWorkflowActionResponse:
    set_private_cache_headers(response)
    with open_writable_session() as session:
        service = _build_workflow_service(session)
        result = service.start_work(
            current_user,
            grievance_id,
            payload,
            idempotency_key=idempotency_key,
        )
    if result.idempotent_replay:
        response.headers["Idempotency-Replayed"] = "true"
    return result


@staff_workflow_router.post(
    "/{grievance_id}/resolve",
    status_code=status.HTTP_200_OK,
    response_model=StaffWorkflowActionResponse,
    responses={
        400: {"model": ApiErrorResponse},
        401: {"model": ApiErrorResponse},
        403: {"model": ApiErrorResponse},
        404: {"model": ApiErrorResponse},
        409: {"model": ApiErrorResponse},
        422: {"model": ApiErrorResponse},
        503: {"model": ApiErrorResponse},
    },
    summary="Resolve an in-progress grievance",
    description=(
        "Records a formal resolution summary, ends the active assignment, transitions the "
        "grievance to RESOLVED, and appends a sanitized citizen-visible event."
    ),
    operation_id="resolveStaffGrievance",
)
def resolve_staff_grievance(
    response: Response,
    grievance_id: UUID,
    _: Annotated[None, Depends(reject_detail_query)],
    current_user: Annotated[AuthenticatedUserContext, Depends(require_department_staff)],
    idempotency_key: Annotated[UUID, Depends(require_workflow_idempotency_key)],
    payload: GrievanceResolveRequest,
    open_writable_session: Annotated[
        Callable[[], AbstractContextManager[Session]],
        Depends(get_writable_session_opener),
    ],
) -> StaffWorkflowActionResponse:
    set_private_cache_headers(response)
    with open_writable_session() as session:
        service = _build_workflow_service(session)
        result = service.resolve_grievance(
            current_user,
            grievance_id,
            payload,
            idempotency_key=idempotency_key,
        )
    if result.idempotent_replay:
        response.headers["Idempotency-Replayed"] = "true"
    return result


@staff_workflow_router.get(
    "/{grievance_id}/workflow",
    response_model=StaffGrievanceWorkflowHistoryResponse,
    responses={
        401: {"model": ApiErrorResponse},
        403: {"model": ApiErrorResponse},
        404: {"model": ApiErrorResponse},
        422: {"model": ApiErrorResponse},
        503: {"model": ApiErrorResponse},
    },
    summary="Get internal workflow history for a department grievance",
    description=(
        "Returns department-scoped assignment history, resolution summary, "
        "internal workflow audit trail, and allowed actions."
    ),
    operation_id="getStaffGrievanceWorkflowHistory",
)
def get_staff_grievance_workflow_history(
    response: Response,
    grievance_id: UUID,
    _: Annotated[None, Depends(reject_detail_query)],
    current_user: Annotated[AuthenticatedUserContext, Depends(require_department_staff)],
    service: Annotated[GrievanceWorkflowService, Depends(get_workflow_read_service)],
) -> StaffGrievanceWorkflowHistoryResponse:
    set_private_cache_headers(response)
    return service.get_workflow_history(current_user, grievance_id)


__all__ = [
    "department_workflow_router",
    "staff_workflow_router",
]
