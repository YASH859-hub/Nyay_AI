"""Authenticated Officer / Staff Notification Inbox endpoints (/api/v1/staff/notifications)."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy.orm import Session

from ...repositories.staff_notification import StaffNotificationRepository
from ...schemas.api import ApiErrorResponse
from ...schemas.auth import AuthenticatedUserContext
from ...schemas.common import PaginationParams
from ...schemas.identity import DepartmentRole
from ...schemas.staff_notification import (
    StaffNotificationListResponse,
    StaffNotificationMarkAllReadResponse,
    StaffNotificationMarkReadResponse,
    StaffNotificationUnreadCountResponse,
)
from ...services.authorization import AuthorizationService
from ...services.staff_notification import StaffNotificationService
from ..auth_dependencies import require_active_user
from ..dependencies import (
    get_pagination,
    get_reference_db,
    get_writable_db,
    reject_detail_query,
    set_private_cache_headers,
    validate_reference_query,
)

router = APIRouter(prefix="/staff/notifications", tags=["Staff Notifications"])


def require_authorized_notification_staff(
    current_user: Annotated[AuthenticatedUserContext, Depends(require_active_user)],
) -> AuthenticatedUserContext:
    AuthorizationService.require_staff(current_user, allow_admin=False)
    return AuthorizationService.require_any_department_role(
        current_user,
        allowed_roles=(DepartmentRole.OFFICER, DepartmentRole.SUPERVISOR),
    )


def get_staff_notification_read_service(
    session: Annotated[Session, Depends(get_reference_db)],
) -> StaffNotificationService:
    return StaffNotificationService(StaffNotificationRepository(session))


def get_staff_notification_write_service(
    session: Annotated[Session, Depends(get_writable_db)],
) -> StaffNotificationService:
    return StaffNotificationService(StaffNotificationRepository(session))


def validate_staff_notification_list_query(request: Request) -> None:
    validate_reference_query(
        request,
        {"page", "page_size", "unread_only", "department_id"},
    )


def validate_staff_notification_dept_query(request: Request) -> None:
    validate_reference_query(request, {"department_id"})


@router.get(
    "",
    response_model=StaffNotificationListResponse,
    responses={
        401: {"model": ApiErrorResponse},
        403: {"model": ApiErrorResponse},
        422: {"model": ApiErrorResponse},
        503: {"model": ApiErrorResponse},
    },
    summary="List officer notifications",
    description=(
        "Returns a paginated, department-scoped notification inbox for active STAFF "
        "officers and supervisors, along with the caller's unread count."
    ),
    operation_id="listStaffNotifications",
)
def list_staff_notifications(
    response: Response,
    _: Annotated[None, Depends(validate_staff_notification_list_query)],
    current_user: Annotated[
        AuthenticatedUserContext,
        Depends(require_authorized_notification_staff),
    ],
    pagination: Annotated[PaginationParams, Depends(get_pagination)],
    service: Annotated[
        StaffNotificationService,
        Depends(get_staff_notification_read_service),
    ],
    unread_only: Annotated[bool, Query()] = False,
    department_id: Annotated[str | None, Query(min_length=1, max_length=100)] = None,
) -> StaffNotificationListResponse:
    set_private_cache_headers(response)
    return service.list_notifications(
        current_user,
        pagination=pagination,
        unread_only=unread_only,
        department_id=department_id,
    )


@router.get(
    "/unread-count",
    response_model=StaffNotificationUnreadCountResponse,
    responses={
        401: {"model": ApiErrorResponse},
        403: {"model": ApiErrorResponse},
        422: {"model": ApiErrorResponse},
        503: {"model": ApiErrorResponse},
    },
    summary="Get unread officer notification count",
    description="Returns the count of unread notifications in the caller's authorized departments.",
    operation_id="getStaffNotificationUnreadCount",
)
def get_staff_notification_unread_count(
    response: Response,
    _: Annotated[None, Depends(validate_staff_notification_dept_query)],
    current_user: Annotated[
        AuthenticatedUserContext,
        Depends(require_authorized_notification_staff),
    ],
    service: Annotated[
        StaffNotificationService,
        Depends(get_staff_notification_read_service),
    ],
    department_id: Annotated[str | None, Query(min_length=1, max_length=100)] = None,
) -> StaffNotificationUnreadCountResponse:
    set_private_cache_headers(response)
    return service.get_unread_count(current_user, department_id=department_id)


@router.patch(
    "/{notification_id}/read",
    response_model=StaffNotificationMarkReadResponse,
    responses={
        401: {"model": ApiErrorResponse},
        403: {"model": ApiErrorResponse},
        404: {"model": ApiErrorResponse},
        422: {"model": ApiErrorResponse},
        503: {"model": ApiErrorResponse},
    },
    summary="Mark a single officer notification as read",
    description="Idempotently marks a department-authorized notification as read for the current staff user.",
    operation_id="markStaffNotificationRead",
)
def mark_staff_notification_read(
    notification_id: UUID,
    response: Response,
    _: Annotated[None, Depends(reject_detail_query)],
    current_user: Annotated[
        AuthenticatedUserContext,
        Depends(require_authorized_notification_staff),
    ],
    service: Annotated[
        StaffNotificationService,
        Depends(get_staff_notification_write_service),
    ],
) -> StaffNotificationMarkReadResponse:
    set_private_cache_headers(response)
    return service.mark_read(current_user, notification_id=notification_id)


@router.post(
    "/read-all",
    response_model=StaffNotificationMarkAllReadResponse,
    responses={
        401: {"model": ApiErrorResponse},
        403: {"model": ApiErrorResponse},
        422: {"model": ApiErrorResponse},
        503: {"model": ApiErrorResponse},
    },
    summary="Mark all authorized officer notifications as read",
    description="Marks all currently unread notifications in the caller's authorized departments as read.",
    operation_id="markAllStaffNotificationsRead",
)
def mark_all_staff_notifications_read(
    response: Response,
    _: Annotated[None, Depends(validate_staff_notification_dept_query)],
    current_user: Annotated[
        AuthenticatedUserContext,
        Depends(require_authorized_notification_staff),
    ],
    service: Annotated[
        StaffNotificationService,
        Depends(get_staff_notification_write_service),
    ],
    department_id: Annotated[str | None, Query(min_length=1, max_length=100)] = None,
) -> StaffNotificationMarkAllReadResponse:
    set_private_cache_headers(response)
    return service.mark_all_read(current_user, department_id=department_id)
