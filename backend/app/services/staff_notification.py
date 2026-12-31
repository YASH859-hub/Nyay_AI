"""Service layer for the authenticated Officer / Staff Notification Inbox."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
import math
from typing import Protocol
from uuid import UUID

from ..repositories.staff_notification import StaffNotificationRow
from ..schemas.auth import AuthenticatedUserContext
from ..schemas.common import PaginationParams
from ..schemas.identity import DepartmentRole
from ..schemas.staff_notification import (
    StaffNotificationEventType,
    StaffNotificationItem,
    StaffNotificationListResponse,
    StaffNotificationMarkAllReadResponse,
    StaffNotificationMarkReadResponse,
    StaffNotificationUnreadCountResponse,
)
from .authorization import AuthorizationService
from .exceptions import ResourceNotFoundError


class StaffNotificationRepositoryProtocol(Protocol):
    def list_notifications(
        self,
        *,
        user_id: UUID,
        department_ids: Sequence[str],
        page: int,
        page_size: int,
        unread_only: bool = False,
    ) -> tuple[list[StaffNotificationRow], int, int]: ...

    def count_unread(
        self,
        *,
        user_id: UUID,
        department_ids: Sequence[str],
    ) -> int: ...

    def mark_read(
        self,
        *,
        notification_id: UUID,
        user_id: UUID,
        department_ids: Sequence[str],
    ) -> datetime | None: ...

    def mark_all_read(
        self,
        *,
        user_id: UUID,
        department_ids: Sequence[str],
    ) -> int: ...


_EVENT_TITLES: dict[str, str] = {
    "GRIEVANCE_REGISTERED": "New grievance registered",
    "GRIEVANCE_ASSIGNED": "Grievance assigned to department",
    "SLA_WARNING": "SLA deadline warning",
    "RESOLUTION_PROPOSED": "Resolution proposed",
    "GRIEVANCE_REOPENED": "Grievance reopened by citizen",
    "CITIZEN_INFORMATION_REQUESTED": "Citizen information requested",
    "CITIZEN_REMINDER": "Citizen reminder sent",
    "RESOLUTION_CONFIRMATION_REMINDER": "Resolution confirmation reminder sent",
    "CITIZEN_RESPONSE_RECEIVED": "Citizen follow-up response received",
    "HUMAN_INTERVENTION_REQUIRED": "Urgent human intervention required",
    "REMINDER": "Action reminder",
    "ESCALATION": "Grievance escalated",
}


def _build_safe_copy(row: StaffNotificationRow) -> tuple[str, str]:
    """Generate privacy-safe title and message without leaking citizen identity or sensitive details."""
    ref = row.grievance_reference or "a department grievance"
    loc_part = f" ({row.taluka_name})" if row.taluka_name else ""

    # Accurate wording for E03 hand-off loop escalations (never mislabeled as generic SLA warning)
    if row.action_key and row.action_key.startswith("e03:loop:"):
        esc_title = "Hand-off loop escalation — supervisor intervention required"
        if row.is_sensitive_masked:
            return (
                esc_title,
                f"Protected grievance {ref} has a transfer-locked task awaiting supervisor intervention.",
            )
        return (
            esc_title,
            f"Grievance {ref}{loc_part} has a transfer-locked departmental task awaiting supervisor intervention.",
        )

    title = _EVENT_TITLES.get(row.event_type, "Department grievance update")
    if row.event_type == "ESCALATION" and row.manual_assignment_required:
        return (
            title,
            f"Protected grievance {ref} requires manual assignment and human review.",
        )
    if row.is_sensitive_masked:
        return (
            title,
            f"Protected grievance {ref} requires authorized department review.",
        )

    if row.event_type == "GRIEVANCE_REGISTERED":
        return title, f"Grievance {ref}{loc_part} has been registered in your department queue."
    if row.event_type == "GRIEVANCE_ASSIGNED":
        return title, f"Grievance {ref}{loc_part} has been assigned for department action."
    if row.event_type == "SLA_WARNING":
        return title, f"Grievance {ref}{loc_part} is approaching its SLA deadline."
    if row.event_type == "GRIEVANCE_REOPENED":
        return title, f"Grievance {ref}{loc_part} was reopened and requires supervisor review."
    if row.event_type == "RESOLUTION_PROPOSED":
        return title, f"A resolution was proposed for grievance {ref}{loc_part}."
    if row.event_type == "ESCALATION":
        return title, f"Grievance {ref}{loc_part} has been escalated for urgent attention."
    return title, f"Update recorded for grievance {ref}{loc_part}."


def _allowed_departments_for_staff(
    current_user: AuthenticatedUserContext,
    *,
    requested_department_id: str | None = None,
) -> tuple[str, ...]:
    AuthorizationService.require_staff(current_user, allow_admin=False)
    AuthorizationService.require_any_department_role(
        current_user,
        allowed_roles=(DepartmentRole.OFFICER, DepartmentRole.SUPERVISOR),
    )
    allowed = tuple(
        sorted(
            {
                m.department_id
                for m in current_user.department_memberships
                if m.department_role in {DepartmentRole.OFFICER, DepartmentRole.SUPERVISOR}
            }
        )
    )
    if requested_department_id is not None:
        cleaned = requested_department_id.strip()
        AuthorizationService.require_department_membership(
            current_user,
            cleaned,
            allowed_roles=(DepartmentRole.OFFICER, DepartmentRole.SUPERVISOR),
        )
        return (cleaned,)
    return allowed


def _supervisor_departments_for_staff(
    current_user: AuthenticatedUserContext,
    dept_ids: Sequence[str],
) -> tuple[str, ...]:
    allowed_set = set(dept_ids)
    return tuple(
        sorted(
            {
                m.department_id
                for m in current_user.department_memberships
                if m.department_role == DepartmentRole.SUPERVISOR
                and m.department_id in allowed_set
            }
        )
    )


class StaffNotificationService:
    """Business logic and department-scope enforcement for Officer Portal notifications."""

    def __init__(self, repository: StaffNotificationRepositoryProtocol) -> None:
        self._repository = repository

    @staticmethod
    def _call_repo(fn, **kwargs):
        import inspect

        sig = inspect.signature(fn)
        if "supervisor_department_ids" not in sig.parameters:
            kwargs.pop("supervisor_department_ids", None)
        return fn(**kwargs)

    def list_notifications(
        self,
        current_user: AuthenticatedUserContext,
        *,
        pagination: PaginationParams,
        unread_only: bool = False,
        department_id: str | None = None,
    ) -> StaffNotificationListResponse:
        dept_ids = _allowed_departments_for_staff(
            current_user,
            requested_department_id=department_id,
        )
        sup_depts = _supervisor_departments_for_staff(current_user, dept_ids)
        rows, total_items, unread_count = self._call_repo(
            self._repository.list_notifications,
            user_id=current_user.user_id,
            department_ids=dept_ids,
            page=pagination.page,
            page_size=pagination.page_size,
            unread_only=unread_only,
            supervisor_department_ids=sup_depts,
        )
        total_pages = math.ceil(total_items / pagination.page_size) if total_items > 0 else 0
        items = tuple(
            StaffNotificationItem(
                id=row.id,
                event_type=row.event_type,  # type: ignore[arg-type]
                title=_build_safe_copy(row)[0],
                message=_build_safe_copy(row)[1],
                grievance_id=row.grievance_id,
                grievance_reference=row.grievance_reference,
                department_id=row.department_id,
                is_read=row.read_at is not None,
                read_at=row.read_at,
                created_at=row.created_at,
            )
            for row in rows
        )
        return StaffNotificationListResponse(
            items=items,
            page=pagination.page,
            page_size=pagination.page_size,
            total_items=total_items,
            total_pages=total_pages,
            has_next=pagination.page < total_pages,
            has_previous=pagination.page > 1 and total_pages > 0,
            unread_count=unread_count,
        )

    def get_unread_count(
        self,
        current_user: AuthenticatedUserContext,
        *,
        department_id: str | None = None,
    ) -> StaffNotificationUnreadCountResponse:
        dept_ids = _allowed_departments_for_staff(
            current_user,
            requested_department_id=department_id,
        )
        sup_depts = _supervisor_departments_for_staff(current_user, dept_ids)
        count = self._call_repo(
            self._repository.count_unread,
            user_id=current_user.user_id,
            department_ids=dept_ids,
            supervisor_department_ids=sup_depts,
        )
        return StaffNotificationUnreadCountResponse(unread_count=count)

    def mark_read(
        self,
        current_user: AuthenticatedUserContext,
        *,
        notification_id: UUID,
    ) -> StaffNotificationMarkReadResponse:
        dept_ids = _allowed_departments_for_staff(current_user)
        sup_depts = _supervisor_departments_for_staff(current_user, dept_ids)
        read_at = self._call_repo(
            self._repository.mark_read,
            notification_id=notification_id,
            user_id=current_user.user_id,
            department_ids=dept_ids,
            supervisor_department_ids=sup_depts,
        )
        if read_at is None:
            raise ResourceNotFoundError("Notification was not found in your authorized queue.")
        return StaffNotificationMarkReadResponse(
            id=notification_id,
            is_read=True,
            read_at=read_at,
        )

    def mark_all_read(
        self,
        current_user: AuthenticatedUserContext,
        *,
        department_id: str | None = None,
    ) -> StaffNotificationMarkAllReadResponse:
        dept_ids = _allowed_departments_for_staff(
            current_user,
            requested_department_id=department_id,
        )
        sup_depts = _supervisor_departments_for_staff(current_user, dept_ids)
        marked_count = self._call_repo(
            self._repository.mark_all_read,
            user_id=current_user.user_id,
            department_ids=dept_ids,
            supervisor_department_ids=sup_depts,
        )
        return StaffNotificationMarkAllReadResponse(marked_count=marked_count)
