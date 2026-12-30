from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy.orm import Session

from ...core.config import get_settings
from ...repositories import (
    CategoryRepository,
    DepartmentRepository,
    GrievanceEscalationRepository,
    GrievanceEventRepository,
    GrievanceFeedbackRepository,
    GrievanceRepository,
    GrievanceWorkflowRepository,
    TalukaRepository,
)
from ...repositories.profile import ProfileRepository
from ...schemas.api import ApiErrorResponse, PaginatedApiResponse
from ...schemas.auth import AuthenticatedUserContext
from ...schemas.common import PaginationParams
from ...schemas.grievance import (
    GrievancePriority,
    GrievanceStatus,
    StaffGrievanceDetail,
    StaffGrievanceQueueItem,
)
from ...schemas.identity import DepartmentRole, PlatformRole
from ...services.authorization import AuthorizationService
from ...services.grievance import GrievanceService
from ...services.grievance_workflow import GrievanceWorkflowService
from ..auth_dependencies import require_active_user
from ..dependencies import (
    get_pagination,
    get_reference_db,
    reject_detail_query,
    set_private_cache_headers,
    validate_reference_query,
)

router = APIRouter(prefix="/staff/grievances", tags=["Staff Grievances"])


def require_authorized_department_staff(
    current_user: Annotated[AuthenticatedUserContext, Depends(require_active_user)],
) -> AuthenticatedUserContext:
    AuthorizationService.require_staff(current_user, allow_admin=False)
    return AuthorizationService.require_any_department_role(
        current_user,
        allowed_roles=(DepartmentRole.OFFICER, DepartmentRole.SUPERVISOR),
    )


def get_staff_grievance_service(
    session: Annotated[Session, Depends(get_reference_db)],
) -> GrievanceService:
    return GrievanceService(
        GrievanceRepository(session),
        GrievanceEventRepository(session),
        ProfileRepository(session),
        CategoryRepository(session),
        DepartmentRepository(session),
        TalukaRepository(session),
        workflow_repository=GrievanceWorkflowRepository(session),
        feedback_repository=GrievanceFeedbackRepository(session),
    )


def get_staff_assigned_workflow_service(
    session: Annotated[Session, Depends(get_reference_db)],
) -> GrievanceWorkflowService:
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
        escalation_repository=escalation_repository,
    )


def validate_staff_grievance_list_query(request: Request) -> None:
    validate_reference_query(
        request,
        {
            "page",
            "page_size",
            "department_id",
            "status",
            "category_id",
            "priority",
            "overdue",
        },
    )


@router.get(
    "",
    response_model=PaginatedApiResponse[StaffGrievanceQueueItem],
    responses={
        401: {"model": ApiErrorResponse},
        403: {"model": ApiErrorResponse},
        422: {"model": ApiErrorResponse},
        503: {"model": ApiErrorResponse},
    },
    summary="List authorized department grievance queue",
    description=(
        "Returns a department-scoped read-only queue for active STAFF officers "
        "and supervisors, applying sensitive content redaction automatically."
    ),
    operation_id="listStaffGrievances",
)
def list_staff_grievances(
    response: Response,
    _: Annotated[None, Depends(validate_staff_grievance_list_query)],
    current_user: Annotated[
        AuthenticatedUserContext,
        Depends(require_authorized_department_staff),
    ],
    pagination: Annotated[PaginationParams, Depends(get_pagination)],
    service: Annotated[GrievanceService, Depends(get_staff_grievance_service)],
    department_id: Annotated[
        str | None,
        Query(min_length=1, max_length=100),
    ] = None,
    status_filter: Annotated[
        GrievanceStatus | None,
        Query(alias="status"),
    ] = None,
    category_id: Annotated[
        str | None,
        Query(min_length=1, max_length=100),
    ] = None,
    priority: GrievancePriority | None = Query(default=None),
    overdue: bool | None = Query(default=None),
) -> PaginatedApiResponse[StaffGrievanceQueueItem]:
    set_private_cache_headers(response)
    page = service.list_staff_grievances(
        current_user,
        department_id=department_id,
        status=status_filter,
        category_id=category_id,
        priority=priority,
        overdue=overdue,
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
    "/assigned-to-me",
    response_model=PaginatedApiResponse[StaffGrievanceQueueItem],
    responses={
        401: {"model": ApiErrorResponse},
        403: {"model": ApiErrorResponse},
        422: {"model": ApiErrorResponse},
        503: {"model": ApiErrorResponse},
    },
    summary="List grievances actively assigned to the authenticated officer",
    description=(
        "Returns a paginated queue of grievances actively assigned to the authenticated "
        "department OFFICER, ordered by SLA due time and preserving sensitive content masking."
    ),
    operation_id="listMyAssignedGrievances",
)
def list_my_assigned_grievances(
    response: Response,
    _: Annotated[None, Depends(validate_staff_grievance_list_query)],
    current_user: Annotated[
        AuthenticatedUserContext,
        Depends(require_authorized_department_staff),
    ],
    pagination: Annotated[PaginationParams, Depends(get_pagination)],
    service: Annotated[GrievanceWorkflowService, Depends(get_staff_assigned_workflow_service)],
    department_id: Annotated[
        str | None,
        Query(min_length=1, max_length=100),
    ] = None,
    status_filter: Annotated[
        GrievanceStatus | None,
        Query(alias="status"),
    ] = None,
    category_id: Annotated[
        str | None,
        Query(min_length=1, max_length=100),
    ] = None,
    priority: GrievancePriority | None = Query(default=None),
    overdue: bool | None = Query(default=None),
) -> PaginatedApiResponse[StaffGrievanceQueueItem]:
    set_private_cache_headers(response)
    page = service.list_assigned_to_me(
        current_user,
        department_id=department_id,
        status=status_filter,
        category_id=category_id,
        priority=priority,
        overdue=overdue,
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
    "/{grievance_id}",
    response_model=StaffGrievanceDetail,
    responses={
        401: {"model": ApiErrorResponse},
        403: {"model": ApiErrorResponse},
        404: {"model": ApiErrorResponse},
        422: {"model": ApiErrorResponse},
        503: {"model": ApiErrorResponse},
    },
    summary="Get department-scoped grievance detail",
    description=(
        "Retrieves a grievance within the active staff member's authorized "
        "department memberships, applying conservative masking for sensitive cases."
    ),
    operation_id="getStaffGrievance",
)
def get_staff_grievance(
    response: Response,
    grievance_id: UUID,
    _: Annotated[None, Depends(reject_detail_query)],
    current_user: Annotated[
        AuthenticatedUserContext,
        Depends(require_authorized_department_staff),
    ],
    service: Annotated[GrievanceService, Depends(get_staff_grievance_service)],
) -> StaffGrievanceDetail:
    set_private_cache_headers(response)
    return service.get_staff_grievance(current_user, grievance_id)
