"""Authenticated District Administrator REST API router (/api/v1/admin/*)."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy.orm import Session

from ...repositories.admin import AdminRepository
from ...schemas.admin import (
    AdminAIMonitoringResponse,
    AdminAnalyticsResponse,
    AdminAssignGrievanceRequest,
    AdminAssignmentActionResponse,
    AdminAssignmentsOverviewResponse,
    AdminAuditLogListResponse,
    AdminCreateMembershipRequest,
    AdminDashboardResponse,
    AdminDepartmentListResponse,
    AdminDepartmentPerformanceItem,
    AdminEscalationListResponse,
    AdminEvidenceListResponse,
    AdminFollowupListResponse,
    AdminGrievanceDetailResponse,
    AdminGrievanceListResponse,
    AdminNotificationListResponse,
    AdminReassignGrievanceRequest,
    AdminStaffDetailResponse,
    AdminStaffListResponse,
    AdminStaffSummaryItem,
    AdminStaffWorkloadResponse,
    AdminTaskListResponse,
    AdminUpdateMembershipRequest,
    AdminUpdateStaffStatusRequest,
)
from ...schemas.api import ApiErrorResponse
from ...schemas.auth import AuthenticatedUserContext
from ...schemas.hotspots import HotspotAnalysisResponse
from ...services.admin import AdminService
from ...services.hotspots import HotspotAnalyticsService
from ...services.live_policy import DatabaseLivePolicyResolver
from ...services.notification_outbox import NotificationOutboxService
from ..auth_dependencies import require_admin
from ..dependencies import (
    get_reference_db,
    get_writable_db,
    reject_detail_query,
    set_private_cache_headers,
    validate_reference_query,
)

router = APIRouter(prefix="/admin", tags=["Admin Governance"])


def _allow_query(*names: str):
    allowed = frozenset(names)

    def _validate(request: Request) -> None:
        validate_reference_query(request, set(allowed))

    return _validate

_AUTH_RESPONSES = {
    401: {"model": ApiErrorResponse},
    403: {"model": ApiErrorResponse},
    503: {"model": ApiErrorResponse},
}


def get_admin_read_service(
    session: Annotated[Session, Depends(get_reference_db)],
) -> AdminService:
    return AdminService(
        AdminRepository(session),
        policy_resolver=DatabaseLivePolicyResolver(session),
    )


def get_admin_write_service(
    session: Annotated[Session, Depends(get_writable_db)],
) -> AdminService:
    return AdminService(
        AdminRepository(session),
        policy_resolver=DatabaseLivePolicyResolver(session),
        notifications=NotificationOutboxService(session),
    )


@router.get(
    "/dashboard",
    response_model=AdminDashboardResponse,
    responses=_AUTH_RESPONSES,
    dependencies=[Depends(reject_detail_query)],
    summary="Get district-wide admin dashboard KPIs, SLA overview, and recent activity",
    operation_id="adminGetDashboard",
)
def admin_get_dashboard(
    response: Response,
    admin_user: Annotated[AuthenticatedUserContext, Depends(require_admin)],
    service: Annotated[AdminService, Depends(get_admin_read_service)],
) -> AdminDashboardResponse:
    set_private_cache_headers(response)
    return service.get_dashboard(admin_user)


@router.get(
    "/staff",
    response_model=AdminStaffListResponse,
    responses=_AUTH_RESPONSES,
    dependencies=[
        Depends(
            _allow_query("page", "page_size", "search", "department_id", "role", "is_active")
        )
    ],
    summary="List and filter accounts, staff memberships, and officer workloads",
    operation_id="adminListStaff",
)
def admin_list_staff(
    response: Response,
    admin_user: Annotated[AuthenticatedUserContext, Depends(require_admin)],
    service: Annotated[AdminService, Depends(get_admin_read_service)],
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
    search: Annotated[str | None, Query(max_length=120)] = None,
    department_id: Annotated[str | None, Query(max_length=100)] = None,
    role: Annotated[str | None, Query(max_length=32)] = None,
    is_active: bool | None = Query(default=None),
) -> AdminStaffListResponse:
    set_private_cache_headers(response)
    return service.list_staff(
        admin_user,
        page=page,
        page_size=page_size,
        search=search,
        department_id=department_id,
        role=role,
        is_active=is_active,
    )


@router.get(
    "/staff/{user_id}",
    response_model=AdminStaffDetailResponse,
    responses={**_AUTH_RESPONSES, 404: {"model": ApiErrorResponse}},
    dependencies=[Depends(reject_detail_query)],
    summary="Get full staff profile, memberships, and recent assignments",
    operation_id="adminGetStaffDetail",
)
def admin_get_staff_detail(
    user_id: UUID,
    response: Response,
    admin_user: Annotated[AuthenticatedUserContext, Depends(require_admin)],
    service: Annotated[AdminService, Depends(get_admin_read_service)],
) -> AdminStaffDetailResponse:
    set_private_cache_headers(response)
    return service.get_staff_detail(admin_user, user_id)


@router.get(
    "/staff/{user_id}/workload",
    response_model=AdminStaffWorkloadResponse,
    responses={**_AUTH_RESPONSES, 404: {"model": ApiErrorResponse}},
    dependencies=[Depends(reject_detail_query)],
    summary="Get active and historical grievance workload for a staff account",
    operation_id="adminGetStaffWorkload",
)
def admin_get_staff_workload(
    user_id: UUID,
    response: Response,
    admin_user: Annotated[AuthenticatedUserContext, Depends(require_admin)],
    service: Annotated[AdminService, Depends(get_admin_read_service)],
) -> AdminStaffWorkloadResponse:
    set_private_cache_headers(response)
    return service.get_staff_workload(admin_user, user_id)


@router.post(
    "/staff/{user_id}/memberships",
    response_model=AdminStaffSummaryItem,
    status_code=201,
    responses={
        **_AUTH_RESPONSES,
        404: {"model": ApiErrorResponse},
        409: {"model": ApiErrorResponse},
        422: {"model": ApiErrorResponse},
    },
    summary="Assign an OFFICER or SUPERVISOR department membership to an eligible account",
    operation_id="adminCreateStaffMembership",
)
def admin_create_staff_membership(
    user_id: UUID,
    payload: AdminCreateMembershipRequest,
    response: Response,
    admin_user: Annotated[AuthenticatedUserContext, Depends(require_admin)],
    service: Annotated[AdminService, Depends(get_admin_write_service)],
) -> AdminStaffSummaryItem:
    set_private_cache_headers(response)
    return service.create_staff_membership(admin_user, user_id, payload)


@router.patch(
    "/staff/{user_id}/memberships/{membership_id}",
    response_model=AdminStaffSummaryItem,
    responses={
        **_AUTH_RESPONSES,
        404: {"model": ApiErrorResponse},
        409: {"model": ApiErrorResponse},
        422: {"model": ApiErrorResponse},
    },
    summary="Update role, transfer department, or toggle active state of a membership",
    operation_id="adminUpdateStaffMembership",
)
def admin_update_staff_membership(
    user_id: UUID,
    membership_id: UUID,
    payload: AdminUpdateMembershipRequest,
    response: Response,
    admin_user: Annotated[AuthenticatedUserContext, Depends(require_admin)],
    service: Annotated[AdminService, Depends(get_admin_write_service)],
) -> AdminStaffSummaryItem:
    set_private_cache_headers(response)
    return service.update_staff_membership(admin_user, user_id, membership_id, payload)


@router.patch(
    "/staff/{user_id}/status",
    response_model=AdminStaffSummaryItem,
    responses={
        **_AUTH_RESPONSES,
        404: {"model": ApiErrorResponse},
        409: {"model": ApiErrorResponse},
        422: {"model": ApiErrorResponse},
    },
    summary="Activate or deactivate a staff profile (blocks orphaning active assignments)",
    operation_id="adminUpdateStaffStatus",
)
def admin_update_staff_status(
    user_id: UUID,
    payload: AdminUpdateStaffStatusRequest,
    response: Response,
    admin_user: Annotated[AuthenticatedUserContext, Depends(require_admin)],
    service: Annotated[AdminService, Depends(get_admin_write_service)],
) -> AdminStaffSummaryItem:
    set_private_cache_headers(response)
    return service.update_staff_status(admin_user, user_id, payload)


@router.get(
    "/departments",
    response_model=AdminDepartmentListResponse,
    responses=_AUTH_RESPONSES,
    dependencies=[Depends(reject_detail_query)],
    summary="List all district departments with performance and staffing metrics",
    operation_id="adminListDepartments",
)
def admin_list_departments(
    response: Response,
    admin_user: Annotated[AuthenticatedUserContext, Depends(require_admin)],
    service: Annotated[AdminService, Depends(get_admin_read_service)],
) -> AdminDepartmentListResponse:
    set_private_cache_headers(response)
    return service.list_departments(admin_user)


@router.get(
    "/departments/{department_id}/performance",
    response_model=AdminDepartmentPerformanceItem,
    responses={**_AUTH_RESPONSES, 404: {"model": ApiErrorResponse}},
    dependencies=[Depends(reject_detail_query)],
    summary="Get performance metrics for a single department",
    operation_id="adminGetDepartmentPerformance",
)
def admin_get_department_performance(
    department_id: str,
    response: Response,
    admin_user: Annotated[AuthenticatedUserContext, Depends(require_admin)],
    service: Annotated[AdminService, Depends(get_admin_read_service)],
) -> AdminDepartmentPerformanceItem:
    set_private_cache_headers(response)
    return service.get_department_performance(admin_user, department_id)


@router.get(
    "/grievances",
    response_model=AdminGrievanceListResponse,
    responses=_AUTH_RESPONSES,
    dependencies=[
        Depends(
            _allow_query(
                "page",
                "page_size",
                "search",
                "department_id",
                "taluka_name",
                "priority",
                "status",
                "assigned_officer_id",
                "sla_state",
                "escalated",
                "human_review_required",
                "date_from",
                "date_to",
            )
        )
    ],
    summary="List district-wide grievances with privacy masking and multi-filters",
    operation_id="adminListGrievances",
)
def admin_list_grievances(
    response: Response,
    admin_user: Annotated[AuthenticatedUserContext, Depends(require_admin)],
    service: Annotated[AdminService, Depends(get_admin_read_service)],
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
    search: Annotated[str | None, Query(max_length=120)] = None,
    department_id: Annotated[str | None, Query(max_length=100)] = None,
    taluka_name: Annotated[str | None, Query(max_length=120)] = None,
    priority: Annotated[str | None, Query(max_length=32)] = None,
    status: Annotated[str | None, Query(max_length=32)] = None,
    assigned_officer_id: UUID | None = Query(default=None),
    sla_state: Annotated[str | None, Query(max_length=32)] = None,
    escalated: bool | None = Query(default=None),
    human_review_required: bool | None = Query(default=None),
    date_from: datetime | None = Query(default=None),
    date_to: datetime | None = Query(default=None),
) -> AdminGrievanceListResponse:
    set_private_cache_headers(response)
    return service.list_grievances(
        admin_user,
        page=page,
        page_size=page_size,
        search=search,
        department_id=department_id,
        taluka_name=taluka_name,
        priority=priority,
        status=status,
        assigned_officer_id=assigned_officer_id,
        sla_state=sla_state,
        escalated=escalated,
        human_review_required=human_review_required,
        date_from=date_from,
        date_to=date_to,
    )


@router.get(
    "/grievances/{grievance_id}",
    response_model=AdminGrievanceDetailResponse,
    responses={**_AUTH_RESPONSES, 404: {"model": ApiErrorResponse}},
    dependencies=[Depends(reject_detail_query)],
    summary="Get full privacy-masked grievance detail, timeline, tasks, follow-ups, and evidence",
    operation_id="adminGetGrievanceDetail",
)
def admin_get_grievance_detail(
    grievance_id: UUID,
    response: Response,
    admin_user: Annotated[AuthenticatedUserContext, Depends(require_admin)],
    service: Annotated[AdminService, Depends(get_admin_read_service)],
) -> AdminGrievanceDetailResponse:
    set_private_cache_headers(response)
    return service.get_grievance_detail(admin_user, grievance_id)


@router.post(
    "/grievances/{grievance_id}/assign",
    response_model=AdminAssignmentActionResponse,
    responses={
        **_AUTH_RESPONSES,
        404: {"model": ApiErrorResponse},
        409: {"model": ApiErrorResponse},
        422: {"model": ApiErrorResponse},
    },
    summary="Transactionally assign an unassigned grievance as ADMIN (with optimistic concurrency)",
    operation_id="adminAssignGrievance",
)
def admin_assign_grievance(
    grievance_id: UUID,
    payload: AdminAssignGrievanceRequest,
    response: Response,
    admin_user: Annotated[AuthenticatedUserContext, Depends(require_admin)],
    service: Annotated[AdminService, Depends(get_admin_write_service)],
) -> AdminAssignmentActionResponse:
    set_private_cache_headers(response)
    return service.assign_grievance(admin_user, grievance_id, payload)


@router.post(
    "/grievances/{grievance_id}/reassign",
    response_model=AdminAssignmentActionResponse,
    responses={
        **_AUTH_RESPONSES,
        404: {"model": ApiErrorResponse},
        409: {"model": ApiErrorResponse},
        422: {"model": ApiErrorResponse},
    },
    summary="Transactionally reassign an active grievance as ADMIN preserving history and SLA",
    operation_id="adminReassignGrievance",
)
def admin_reassign_grievance(
    grievance_id: UUID,
    payload: AdminReassignGrievanceRequest,
    response: Response,
    admin_user: Annotated[AuthenticatedUserContext, Depends(require_admin)],
    service: Annotated[AdminService, Depends(get_admin_write_service)],
) -> AdminAssignmentActionResponse:
    set_private_cache_headers(response)
    return service.reassign_grievance(admin_user, grievance_id, payload)


@router.get(
    "/assignments/overview",
    response_model=AdminAssignmentsOverviewResponse,
    responses=_AUTH_RESPONSES,
    dependencies=[Depends(reject_detail_query)],
    summary="Get unassigned/assigned queues, officer capacity, and recent assignment history",
    operation_id="adminGetAssignmentsOverview",
)
def admin_get_assignments_overview(
    response: Response,
    admin_user: Annotated[AuthenticatedUserContext, Depends(require_admin)],
    service: Annotated[AdminService, Depends(get_admin_read_service)],
) -> AdminAssignmentsOverviewResponse:
    set_private_cache_headers(response)
    return service.get_assignments_overview(admin_user)


@router.get(
    "/escalations",
    response_model=AdminEscalationListResponse,
    responses=_AUTH_RESPONSES,
    dependencies=[Depends(_allow_query("page", "page_size"))],
    summary="List overdue, reopened, critical, and human-review grievances (E07)",
    operation_id="adminListEscalations",
)
def admin_list_escalations(
    response: Response,
    admin_user: Annotated[AuthenticatedUserContext, Depends(require_admin)],
    service: Annotated[AdminService, Depends(get_admin_read_service)],
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> AdminEscalationListResponse:
    set_private_cache_headers(response)
    return service.list_escalations(admin_user, page=page, page_size=page_size)


@router.get(
    "/tasks",
    response_model=AdminTaskListResponse,
    responses=_AUTH_RESPONSES,
    dependencies=[Depends(_allow_query("page", "page_size"))],
    summary="List interdepartmental coordination tasks and loop locks (E03)",
    operation_id="adminListTasks",
)
def admin_list_tasks(
    response: Response,
    admin_user: Annotated[AuthenticatedUserContext, Depends(require_admin)],
    service: Annotated[AdminService, Depends(get_admin_read_service)],
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 25,
) -> AdminTaskListResponse:
    set_private_cache_headers(response)
    return service.list_tasks(admin_user, page=page, page_size=page_size)


@router.get(
    "/followups",
    response_model=AdminFollowupListResponse,
    responses=_AUTH_RESPONSES,
    dependencies=[Depends(_allow_query("page", "page_size"))],
    summary="List silent citizen follow-ups and human intervention queue (E05)",
    operation_id="adminListFollowups",
)
def admin_list_followups(
    response: Response,
    admin_user: Annotated[AuthenticatedUserContext, Depends(require_admin)],
    service: Annotated[AdminService, Depends(get_admin_read_service)],
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 25,
) -> AdminFollowupListResponse:
    set_private_cache_headers(response)
    return service.list_followups(admin_user, page=page, page_size=page_size)


@router.get(
    "/evidence",
    response_model=AdminEvidenceListResponse,
    responses=_AUTH_RESPONSES,
    dependencies=[Depends(_allow_query("page", "page_size"))],
    summary="List field evidence metadata requiring human verification (E04)",
    operation_id="adminListEvidence",
)
def admin_list_evidence(
    response: Response,
    admin_user: Annotated[AuthenticatedUserContext, Depends(require_admin)],
    service: Annotated[AdminService, Depends(get_admin_read_service)],
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 25,
) -> AdminEvidenceListResponse:
    set_private_cache_headers(response)
    return service.list_evidence(admin_user, page=page, page_size=page_size)


@router.get(
    "/hotspots",
    response_model=HotspotAnalysisResponse,
    responses=_AUTH_RESPONSES,
    dependencies=[
        Depends(
            _allow_query(
                "taluka_name",
                "category_id",
                "episode_window_days",
                "recurrence_gap_days",
                "min_hotspot_episodes",
                "include_history",
                "limit",
            )
        )
    ],
    summary="Analyze district-wide recurring grievance hotspots (E06)",
    operation_id="adminGetRecurringHotspots",
)
def admin_get_hotspots(
    response: Response,
    admin_user: Annotated[AuthenticatedUserContext, Depends(require_admin)],
    session: Annotated[Session, Depends(get_reference_db)],
    taluka_name: Annotated[str | None, Query(max_length=120)] = None,
    category_id: Annotated[str | None, Query(max_length=32)] = None,
    episode_window_days: Annotated[int, Query(ge=1, le=90)] = 14,
    recurrence_gap_days: Annotated[int, Query(ge=1, le=180)] = 15,
    min_hotspot_episodes: Annotated[int, Query(ge=2, le=20)] = 2,
    include_history: Annotated[bool, Query()] = True,
    limit: Annotated[int, Query(ge=1, le=1000)] = 500,
) -> HotspotAnalysisResponse:
    set_private_cache_headers(response)
    return HotspotAnalyticsService(
        session,
        policy_resolver=DatabaseLivePolicyResolver(session),
    ).analyze(
        admin_user,
        taluka_name=taluka_name,
        category_id=category_id,
        episode_window_days=episode_window_days,
        recurrence_gap_days=recurrence_gap_days,
        min_hotspot_episodes=min_hotspot_episodes,
        include_history=include_history,
        limit=limit,
    )


@router.get(
    "/ai-monitoring",
    response_model=AdminAIMonitoringResponse,
    responses=_AUTH_RESPONSES,
    dependencies=[Depends(reject_detail_query)],
    summary="Get A01-A06 telemetry metrics, provider status, and sanitized E02 security events",
    operation_id="adminGetAIMonitoring",
)
def admin_get_ai_monitoring(
    response: Response,
    admin_user: Annotated[AuthenticatedUserContext, Depends(require_admin)],
    service: Annotated[AdminService, Depends(get_admin_read_service)],
) -> AdminAIMonitoringResponse:
    set_private_cache_headers(response)
    return service.get_ai_monitoring(admin_user)


@router.get(
    "/analytics",
    response_model=AdminAnalyticsResponse,
    responses=_AUTH_RESPONSES,
    dependencies=[Depends(reject_detail_query)],
    summary="Get district-wide grievance breakdowns by department, status, priority, and taluka",
    operation_id="adminGetAnalytics",
)
def admin_get_analytics(
    response: Response,
    admin_user: Annotated[AuthenticatedUserContext, Depends(require_admin)],
    service: Annotated[AdminService, Depends(get_admin_read_service)],
) -> AdminAnalyticsResponse:
    set_private_cache_headers(response)
    return service.get_analytics(admin_user)


@router.get(
    "/audit-logs",
    response_model=AdminAuditLogListResponse,
    responses=_AUTH_RESPONSES,
    dependencies=[Depends(_allow_query("page", "page_size", "action", "target_entity_type"))],
    summary="List append-only administrative governance audit events",
    operation_id="adminListAuditLogs",
)
def admin_list_audit_logs(
    response: Response,
    admin_user: Annotated[AuthenticatedUserContext, Depends(require_admin)],
    service: Annotated[AdminService, Depends(get_admin_read_service)],
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 25,
    action: Annotated[str | None, Query(max_length=64)] = None,
    target_entity_type: Annotated[str | None, Query(max_length=32)] = None,
) -> AdminAuditLogListResponse:
    set_private_cache_headers(response)
    return service.list_audit_logs(
        admin_user,
        page=page,
        page_size=page_size,
        action=action,
        target_entity_type=target_entity_type,
    )


@router.get(
    "/notifications",
    response_model=AdminNotificationListResponse,
    responses=_AUTH_RESPONSES,
    dependencies=[Depends(_allow_query("page", "page_size"))],
    summary="List notification outbox intents and channel delivery statuses",
    operation_id="adminListNotifications",
)
def admin_list_notifications(
    response: Response,
    admin_user: Annotated[AuthenticatedUserContext, Depends(require_admin)],
    service: Annotated[AdminService, Depends(get_admin_read_service)],
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 25,
) -> AdminNotificationListResponse:
    set_private_cache_headers(response)
    return service.list_notifications(admin_user, page=page, page_size=page_size)
