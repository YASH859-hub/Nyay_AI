"""Authenticated FastAPI endpoints for Extension 03 departmental tasks & loop control."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy.orm import Session

from ...schemas.api import ApiErrorResponse
from ...schemas.auth import AuthenticatedUserContext
from ...schemas.department_coordination import (
    DepartmentTaskCreateRequest,
    DepartmentTaskResponse,
    TaskAuditEventListResponse,
    TaskBoardResponse,
    TaskCompleteRequest,
    TaskCompleteResponse,
    TaskDependencyAddRequest,
    TaskProgressCreateRequest,
    TaskSeniorReassignRequest,
    TaskTransferHistoryListResponse,
    TaskTransferRequest,
    TaskTransferResponse,
)
from ...services.authorization import AuthorizationService
from ...services.department_coordination import DepartmentCoordinationService
from ..auth_dependencies import require_active_user
from ..dependencies import (
    get_reference_db,
    get_writable_session_opener,
    reject_detail_query,
    set_private_cache_headers,
)

grievance_tasks_router = APIRouter(
    prefix="/staff/grievances",
    tags=["Department Coordination (E03)"],
)
tasks_router = APIRouter(
    prefix="/staff/tasks",
    tags=["Department Coordination (E03)"],
)


def require_staff_or_admin(
    current_user: Annotated[AuthenticatedUserContext, Depends(require_active_user)],
) -> AuthenticatedUserContext:
    return AuthorizationService.require_staff(current_user, allow_admin=True)


def get_coordination_read_service(
    session: Annotated[Session, Depends(get_reference_db)],
) -> DepartmentCoordinationService:
    return DepartmentCoordinationService(session)


@grievance_tasks_router.get(
    "/{grievance_id}/tasks",
    response_model=TaskBoardResponse,
    responses={
        401: {"model": ApiErrorResponse},
        403: {"model": ApiErrorResponse},
        404: {"model": ApiErrorResponse},
        503: {"model": ApiErrorResponse},
    },
    summary="Get linked departmental task board for a grievance",
    operation_id="getGrievanceTaskBoard",
)
def get_grievance_task_board(
    response: Response,
    grievance_id: UUID,
    _: Annotated[None, Depends(reject_detail_query)],
    current_user: Annotated[AuthenticatedUserContext, Depends(require_staff_or_admin)],
    service: Annotated[DepartmentCoordinationService, Depends(get_coordination_read_service)],
) -> TaskBoardResponse:
    set_private_cache_headers(response)
    return service.get_task_board(current_user, grievance_id)


@grievance_tasks_router.post(
    "/{grievance_id}/tasks",
    status_code=status.HTTP_201_CREATED,
    response_model=DepartmentTaskResponse,
    responses={
        401: {"model": ApiErrorResponse},
        403: {"model": ApiErrorResponse},
        404: {"model": ApiErrorResponse},
        409: {"model": ApiErrorResponse},
        422: {"model": ApiErrorResponse},
        503: {"model": ApiErrorResponse},
    },
    summary="Create a linked departmental task under a grievance",
    operation_id="createGrievanceDepartmentTask",
)
def create_grievance_department_task(
    response: Response,
    grievance_id: UUID,
    payload: DepartmentTaskCreateRequest,
    _: Annotated[None, Depends(reject_detail_query)],
    current_user: Annotated[AuthenticatedUserContext, Depends(require_staff_or_admin)],
    open_writable_session: Annotated[
        Callable[[], AbstractContextManager[Session]],
        Depends(get_writable_session_opener),
    ],
) -> DepartmentTaskResponse:
    set_private_cache_headers(response)
    with open_writable_session() as session:
        return DepartmentCoordinationService(session).create_task(
            current_user,
            grievance_id,
            payload,
        )


@grievance_tasks_router.get(
    "/{grievance_id}/tasks/audit",
    response_model=TaskAuditEventListResponse,
    responses={
        401: {"model": ApiErrorResponse},
        403: {"model": ApiErrorResponse},
        404: {"model": ApiErrorResponse},
        503: {"model": ApiErrorResponse},
    },
    summary="List redacted E03 audit events for a grievance",
    operation_id="listGrievanceTaskAuditEvents",
)
def list_grievance_task_audit_events(
    response: Response,
    grievance_id: UUID,
    _: Annotated[None, Depends(reject_detail_query)],
    current_user: Annotated[AuthenticatedUserContext, Depends(require_staff_or_admin)],
    service: Annotated[DepartmentCoordinationService, Depends(get_coordination_read_service)],
) -> TaskAuditEventListResponse:
    set_private_cache_headers(response)
    return service.list_audit_events(current_user, grievance_id=grievance_id)


@tasks_router.post(
    "/{task_id}/dependencies",
    response_model=DepartmentTaskResponse,
    responses={
        401: {"model": ApiErrorResponse},
        403: {"model": ApiErrorResponse},
        404: {"model": ApiErrorResponse},
        409: {"model": ApiErrorResponse},
        422: {"model": ApiErrorResponse},
        503: {"model": ApiErrorResponse},
    },
    summary="Add a prerequisite dependency edge to a departmental task",
    operation_id="addDepartmentTaskDependency",
)
def add_department_task_dependency(
    response: Response,
    task_id: UUID,
    payload: TaskDependencyAddRequest,
    _: Annotated[None, Depends(reject_detail_query)],
    current_user: Annotated[AuthenticatedUserContext, Depends(require_staff_or_admin)],
    open_writable_session: Annotated[
        Callable[[], AbstractContextManager[Session]],
        Depends(get_writable_session_opener),
    ],
) -> DepartmentTaskResponse:
    set_private_cache_headers(response)
    with open_writable_session() as session:
        return DepartmentCoordinationService(session).add_dependency(
            current_user,
            task_id,
            payload,
        )


@tasks_router.post(
    "/{task_id}/start",
    response_model=DepartmentTaskResponse,
    responses={
        401: {"model": ApiErrorResponse},
        403: {"model": ApiErrorResponse},
        404: {"model": ApiErrorResponse},
        409: {"model": ApiErrorResponse},
        503: {"model": ApiErrorResponse},
    },
    summary="Start work on a READY departmental task",
    operation_id="startDepartmentTask",
)
def start_department_task(
    response: Response,
    task_id: UUID,
    _: Annotated[None, Depends(reject_detail_query)],
    current_user: Annotated[AuthenticatedUserContext, Depends(require_staff_or_admin)],
    open_writable_session: Annotated[
        Callable[[], AbstractContextManager[Session]],
        Depends(get_writable_session_opener),
    ],
) -> DepartmentTaskResponse:
    set_private_cache_headers(response)
    with open_writable_session() as session:
        return DepartmentCoordinationService(session).start_task(current_user, task_id)


@tasks_router.post(
    "/{task_id}/progress",
    response_model=DepartmentTaskResponse,
    responses={
        401: {"model": ApiErrorResponse},
        403: {"model": ApiErrorResponse},
        404: {"model": ApiErrorResponse},
        409: {"model": ApiErrorResponse},
        422: {"model": ApiErrorResponse},
        503: {"model": ApiErrorResponse},
    },
    summary="Record verified progress on an active departmental task",
    operation_id="recordDepartmentTaskProgress",
)
def record_department_task_progress(
    response: Response,
    task_id: UUID,
    payload: TaskProgressCreateRequest,
    _: Annotated[None, Depends(reject_detail_query)],
    current_user: Annotated[AuthenticatedUserContext, Depends(require_staff_or_admin)],
    open_writable_session: Annotated[
        Callable[[], AbstractContextManager[Session]],
        Depends(get_writable_session_opener),
    ],
) -> DepartmentTaskResponse:
    set_private_cache_headers(response)
    with open_writable_session() as session:
        return DepartmentCoordinationService(session).record_progress(
            current_user,
            task_id,
            payload,
        )


@tasks_router.post(
    "/{task_id}/complete",
    response_model=TaskCompleteResponse,
    responses={
        401: {"model": ApiErrorResponse},
        403: {"model": ApiErrorResponse},
        404: {"model": ApiErrorResponse},
        409: {"model": ApiErrorResponse},
        422: {"model": ApiErrorResponse},
        503: {"model": ApiErrorResponse},
    },
    summary="Complete a departmental task and unblock ready dependents",
    operation_id="completeDepartmentTask",
)
def complete_department_task(
    response: Response,
    task_id: UUID,
    payload: TaskCompleteRequest,
    _: Annotated[None, Depends(reject_detail_query)],
    current_user: Annotated[AuthenticatedUserContext, Depends(require_staff_or_admin)],
    open_writable_session: Annotated[
        Callable[[], AbstractContextManager[Session]],
        Depends(get_writable_session_opener),
    ],
) -> TaskCompleteResponse:
    set_private_cache_headers(response)
    with open_writable_session() as session:
        return DepartmentCoordinationService(session).complete_task(
            current_user,
            task_id,
            payload,
        )


@tasks_router.post(
    "/{task_id}/transfer",
    response_model=TaskTransferResponse,
    responses={
        401: {"model": ApiErrorResponse},
        403: {"model": ApiErrorResponse},
        404: {"model": ApiErrorResponse},
        409: {"model": ApiErrorResponse},
        422: {"model": ApiErrorResponse},
        503: {"model": ApiErrorResponse},
    },
    summary="Attempt a department hand-off with automatic loop detection",
    operation_id="transferDepartmentTask",
)
def transfer_department_task(
    response: Response,
    task_id: UUID,
    payload: TaskTransferRequest,
    _: Annotated[None, Depends(reject_detail_query)],
    current_user: Annotated[AuthenticatedUserContext, Depends(require_staff_or_admin)],
    open_writable_session: Annotated[
        Callable[[], AbstractContextManager[Session]],
        Depends(get_writable_session_opener),
    ],
) -> TaskTransferResponse:
    set_private_cache_headers(response)
    with open_writable_session() as session:
        return DepartmentCoordinationService(session).transfer_task(
            current_user,
            task_id,
            payload,
        )


@tasks_router.post(
    "/{task_id}/senior-reassign",
    response_model=DepartmentTaskResponse,
    responses={
        401: {"model": ApiErrorResponse},
        403: {"model": ApiErrorResponse},
        404: {"model": ApiErrorResponse},
        409: {"model": ApiErrorResponse},
        422: {"model": ApiErrorResponse},
        503: {"model": ApiErrorResponse},
    },
    summary="Unlock and reassign a loop-locked task (SUPERVISOR/ADMIN only)",
    operation_id="seniorReassignDepartmentTask",
)
def senior_reassign_department_task(
    response: Response,
    task_id: UUID,
    payload: TaskSeniorReassignRequest,
    _: Annotated[None, Depends(reject_detail_query)],
    current_user: Annotated[AuthenticatedUserContext, Depends(require_staff_or_admin)],
    open_writable_session: Annotated[
        Callable[[], AbstractContextManager[Session]],
        Depends(get_writable_session_opener),
    ],
) -> DepartmentTaskResponse:
    set_private_cache_headers(response)
    with open_writable_session() as session:
        return DepartmentCoordinationService(session).senior_reassign_task(
            current_user,
            task_id,
            payload,
        )


@tasks_router.get(
    "/{task_id}/transfers",
    response_model=TaskTransferHistoryListResponse,
    responses={
        401: {"model": ApiErrorResponse},
        403: {"model": ApiErrorResponse},
        404: {"model": ApiErrorResponse},
        503: {"model": ApiErrorResponse},
    },
    summary="List append-only transfer and reassignment history for a task",
    operation_id="listDepartmentTaskTransfers",
)
def list_department_task_transfers(
    response: Response,
    task_id: UUID,
    _: Annotated[None, Depends(reject_detail_query)],
    current_user: Annotated[AuthenticatedUserContext, Depends(require_staff_or_admin)],
    service: Annotated[DepartmentCoordinationService, Depends(get_coordination_read_service)],
) -> TaskTransferHistoryListResponse:
    set_private_cache_headers(response)
    return service.list_transfers(current_user, task_id)


@tasks_router.get(
    "/{task_id}/audit",
    response_model=TaskAuditEventListResponse,
    responses={
        401: {"model": ApiErrorResponse},
        403: {"model": ApiErrorResponse},
        404: {"model": ApiErrorResponse},
        503: {"model": ApiErrorResponse},
    },
    summary="List redacted E03 audit events for a task",
    operation_id="listDepartmentTaskAuditEvents",
)
def list_department_task_audit_events(
    response: Response,
    task_id: UUID,
    _: Annotated[None, Depends(reject_detail_query)],
    current_user: Annotated[AuthenticatedUserContext, Depends(require_staff_or_admin)],
    service: Annotated[DepartmentCoordinationService, Depends(get_coordination_read_service)],
) -> TaskAuditEventListResponse:
    set_private_cache_headers(response)
    return service.list_audit_events(current_user, task_id=task_id)


__all__ = ["grievance_tasks_router", "tasks_router"]
