"""Domain service for District Administrator governance, role management, assignment, and oversight."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta, timezone
import math
from typing import Any
from uuid import UUID, uuid4

from ..core.config import get_settings
from ..core.exceptions import AuthorizationError
from ..intelligence.orchestration.redaction import redact_text
from ..models.department_membership import DepartmentMembership
from ..models.grievance import Grievance
from ..models.grievance_event import GrievanceEvent
from ..models.grievance_workflow import GrievanceAssignment, GrievanceWorkflowAudit
from ..models.notification import NotificationOutbox
from ..repositories.admin import (
    CLOSED_STATUSES,
    OPEN_STATUSES,
    PENDING_STATUSES,
    AdminRepository,
)
from ..schemas.admin import (
    AdminActivePolicySummary,
    AdminAgentMetricItem,
    AdminAIMonitoringResponse,
    AdminAnalyticsResponse,
    AdminAssignGrievanceRequest,
    AdminAssignmentActionResponse,
    AdminAssignmentHistoryItem,
    AdminAssignmentsOverviewResponse,
    AdminAuditLogItem,
    AdminAuditLogListResponse,
    AdminBreakdownItem,
    AdminCreateMembershipRequest,
    AdminDashboardKpis,
    AdminDashboardResponse,
    AdminDepartmentListResponse,
    AdminDepartmentPerformanceItem,
    AdminEscalationListResponse,
    AdminEvidenceItem,
    AdminEvidenceListResponse,
    AdminFollowupItem,
    AdminFollowupListResponse,
    AdminGrievanceDetailResponse,
    AdminGrievanceListItem,
    AdminGrievanceListResponse,
    AdminMembershipItem,
    AdminNotificationItem,
    AdminNotificationListResponse,
    AdminOfficerWorkloadItem,
    AdminReassignGrievanceRequest,
    AdminReopeningHistoryItem,
    AdminResolutionHistoryItem,
    AdminSecurityEventItem,
    AdminSlaOverview,
    AdminStaffDetailResponse,
    AdminStaffListResponse,
    AdminStaffSummaryItem,
    AdminStaffWorkloadItem,
    AdminStaffWorkloadResponse,
    AdminTaskItem,
    AdminTaskListResponse,
    AdminTimelineEventItem,
    AdminUpdateMembershipRequest,
    AdminUpdateStaffStatusRequest,
)
from ..schemas.auth import AuthenticatedUserContext
from .authorization import AuthorizationService
from .exceptions import (
    AssignmentConflictError,
    GrievanceNotFoundError,
    GrievanceVersionConflictError,
    OfficerNotEligibleError,
    ResourceNotFoundError,
    SensitiveWorkflowRestrictedError,
    ServiceValidationError,
)
from .grievance_policy import Clock, ensure_utc, utc_now
from .notification_outbox import NotificationOutboxService

_AGENT_NAMES = {
    "A01": "Multilingual Intake & Extraction",
    "A02": "Deterministic Policy & Routing",
    "A03": "Historical RAG Retrieval",
    "A04": "Active Incident Matching",
    "A05": "Triage & SLA Monitoring",
    "A06": "Resolution Guidance",
}
_SECURITY_EVENT_TYPES = frozenset(
    {"AUTHORIZATION_DENIED", "AGENT_FAILED", "MODEL_FALLBACK"}
)
_SECURITY_OUTCOMES = frozenset({"DENIED", "VETOED", "ABSTAINED", "FAILED"})
_ROLE_FALLBACK_LABELS = {
    "ADMIN": "District Administrator",
    "SUPERVISOR": "Department Supervisor",
    "OFFICER": "Department Officer",
    "STAFF": "Department Officer",
    "CITIZEN": "Citizen",
    "PROTECTED_CITIZEN": "Protected Citizen",
}


def _safe_actor_display_name(
    display_name: str | None,
    *,
    role: str = "STAFF",
    masked: bool = False,
) -> str:
    """Centralized safe actor display-name formatter (never exposes UUIDs/emails/phones)."""
    if masked:
        return "Protected Citizen"
    cleaned = (display_name or "").strip()
    if cleaned:
        return _safe_redact(cleaned, fallback=_ROLE_FALLBACK_LABELS.get(role.upper(), "Department Officer"))
    return _ROLE_FALLBACK_LABELS.get(role.upper(), "Department Officer")


def _total_pages(total_items: int, page_size: int) -> int:
    return max(1, math.ceil(total_items / page_size)) if page_size > 0 else 1


def _safe_redact(text_value: str | None, *, fallback: str = "") -> str:
    if not text_value:
        return fallback
    return redact_text(text_value) or fallback


def _mask_metadata(raw: dict[str, Any] | None, *, sensitive: bool) -> dict[str, Any]:
    if not raw or not isinstance(raw, dict):
        return {}
    if not sensitive:
        return {
            str(k): v
            for k, v in raw.items()
            if str(k).casefold() not in {"email", "phone", "mobile", "token", "secret", "password"}
        }
    allowed = {"department_id", "category_id", "priority", "sla_days", "assigned_by_role", "version"}
    return {str(k): v for k, v in raw.items() if str(k) in allowed}


class AdminService:
    """Authorized administrative workflows preserving all security, SLA, and audit invariants."""

    def __init__(
        self,
        repository: AdminRepository,
        *,
        clock: Clock = utc_now,
        policy_resolver: Any | None = None,
        notifications: NotificationOutboxService | None = None,
    ) -> None:
        self._repo = repository
        self._clock = clock
        self._policy_resolver = policy_resolver
        self._notifications = notifications

    def _get_notifications(self) -> NotificationOutboxService:
        if self._notifications is not None:
            return self._notifications
        return NotificationOutboxService(self._repo.session, clock=self._clock)

    def _require_admin(self, current_user: AuthenticatedUserContext) -> AuthenticatedUserContext:
        return AuthorizationService.require_admin(current_user)

    def _project_grievance_item(
        self,
        g: Grievance,
        *,
        now: datetime,
        cat_map: dict[str, Any],
        dept_map: dict[str, Any],
        assign_map: dict[UUID, Any],
        citizen_map: dict[UUID, Any],
        effective_policy_map: dict[UUID, Any],
    ) -> AdminGrievanceListItem:
        ep = effective_policy_map.get(g.id)
        due = ensure_utc(ep.effective_deadline) if ep is not None else ensure_utc(g.sla_due_at)
        submitted = ensure_utc(g.submitted_at)
        cat = cat_map.get(g.category_id)
        effective_dept_id = ep.effective_department_id if ep is not None else g.department_id
        dept = dept_map.get(effective_dept_id)
        effective_sensitive = bool(
            g.is_sensitive
            or (cat is not None and cat.sensitive)
            or (ep is not None and ep.sensitive)
        )
        effective_identity_hiding = bool(
            g.identity_hiding
            or (cat is not None and cat.identity_hiding)
            or (ep is not None and (ep.identity_hiding or ep.identity_protected))
        )
        masked = effective_sensitive or effective_identity_hiding

        is_open = g.status in OPEN_STATUSES
        is_overdue = bool(is_open and due < now)
        is_due_soon = bool(
            is_open and not is_overdue and due <= (now + timedelta(hours=24))
        )
        human_review = bool(
            masked
            or not g.auto_resolution_allowed
            or (ep is not None and ep.human_review_required)
        )
        # INTEGRATION-03: Separate operational risk signals from persisted E07 escalation levels.
        # Do not fabricate SENIOR_REVIEW or escalation owners without a persisted E07 record.
        escalation_level: str | None = None
        if is_open:
            if is_overdue:
                escalation_level = "OVERDUE_RISK"
            elif g.status == "REOPENED":
                escalation_level = "REOPENED_REVIEW"
            elif g.priority == "CRITICAL":
                escalation_level = "CRITICAL_PRIORITY"

        active_assign = assign_map.get(g.id)
        officer_mem_id = active_assign[1].id if active_assign else None
        officer_name = (
            _safe_actor_display_name(
                active_assign[2].display_name if active_assign[2] is not None else None,
                role="OFFICER",
            )
            if active_assign
            else None
        )
        citizen_prof = citizen_map.get(g.citizen_id)
        citizen_label = _safe_actor_display_name(
            citizen_prof.display_name if citizen_prof is not None else None,
            role="CITIZEN",
            masked=masked,
        )
        display_title = (
            "Sensitive grievance (details protected)"
            if masked
            else _safe_redact(g.title, fallback=g.tracking_number)
        )

        return AdminGrievanceListItem(
            grievance_id=g.id,
            tracking_number=g.tracking_number,
            title=display_title,
            category_id=g.category_id,
            category_name=cat.category if cat else None,
            department_id=effective_dept_id,
            department_name=(
                ep.effective_department_name
                if ep is not None
                else (dept.department_name if dept else None)
            ),
            taluka_name=g.taluka_name,
            priority=g.priority,
            status=g.status,
            sla_days=ep.effective_sla_days if ep is not None else g.sla_days,
            sla_due_at=due,
            submitted_at=submitted,
            version=g.version,
            is_overdue=is_overdue,
            is_due_soon=is_due_soon,
            is_sensitive=effective_sensitive,
            identity_hiding=effective_identity_hiding,
            human_review_required=human_review,
            assigned_officer_membership_id=officer_mem_id,
            assigned_officer_name=officer_name,
            citizen_display_name=citizen_label,
            policy_version=ep.policy_version if ep is not None else None,
            escalation_level=escalation_level,
        )

    def _project_many_grievances(
        self, grievances: list[Grievance], *, now: datetime
    ) -> list[AdminGrievanceListItem]:
        if not grievances:
            return []
        cat_map = self._repo.get_category_map()
        dept_map = self._repo.get_department_map()
        gids = [g.id for g in grievances]
        assign_map = self._repo.get_active_assignments_map(gids)
        citizen_map = self._repo.get_profile_map({g.citizen_id for g in grievances})
        effective_policy_map = self._repo.get_effective_policy_map(gids)
        return [
            self._project_grievance_item(
                g,
                now=now,
                cat_map=cat_map,
                dept_map=dept_map,
                assign_map=assign_map,
                citizen_map=citizen_map,
                effective_policy_map=effective_policy_map,
            )
            for g in grievances
        ]

    def _get_active_policy_summary(self) -> AdminActivePolicySummary | None:
        if self._policy_resolver is None:
            return None
        try:
            summary = self._policy_resolver.get_active_policy()
            return AdminActivePolicySummary(
                policy_version=summary.policy_version,
                policy_revision=summary.policy_revision,
                activated_at=ensure_utc(summary.activated_at) if summary.activated_at else None,
                category_count=int(summary.category_count),
                department_count=int(summary.department_count),
                field_count=int(summary.field_count),
            )
        except Exception:
            return None

    def get_dashboard(self, current_user: AuthenticatedUserContext) -> AdminDashboardResponse:
        self._require_admin(current_user)
        now = ensure_utc(self._clock())
        aggs = self._repo.get_dashboard_aggregates(now=now)
        all_raw = self._repo.list_all_grievances_raw()
        projected = self._project_many_grievances(all_raw, now=now)

        recent = tuple(projected[:8])
        immediate = tuple(
            item
            for item in sorted(
                projected,
                key=lambda x: (not x.is_overdue, x.status != "REOPENED", x.sla_due_at),
            )
            if item.status in OPEN_STATUSES
            and (item.is_overdue or item.priority == "CRITICAL" or item.status == "REOPENED")
        )[:6]
        reopened = tuple(item for item in projected if item.status == "REOPENED")[:6]

        dept_perf = tuple(
            AdminDepartmentPerformanceItem(**d)
            for d in self._repo.list_department_performance(now=now)
        )
        officer_work = tuple(
            AdminOfficerWorkloadItem(**o)
            for o in self._repo.list_officer_workloads(now=now)
        )
        audit_rows, _, _ = self._repo.list_audit_logs(page=1, page_size=8)
        actor_map = self._repo.get_profile_map({row.actor_user_id for row in audit_rows})
        recent_audits = tuple(
            AdminAuditLogItem(
                id=row.id,
                actor_user_id=row.actor_user_id,
                actor_display_name=(
                    actor_map[row.actor_user_id].display_name
                    if row.actor_user_id in actor_map
                    else None
                ),
                action=row.action,
                target_entity_type=row.target_entity_type,
                target_entity_id=row.target_entity_id,
                reason=row.reason,
                previous_state=dict(row.previous_state or {}),
                new_state=dict(row.new_state or {}),
                outcome=row.outcome,
                correlation_id=row.correlation_id,
                occurred_at=ensure_utc(row.occurred_at),
            )
            for row in audit_rows
        )

        return AdminDashboardResponse(
            generated_at=now,
            kpis=AdminDashboardKpis(**aggs["kpis"]),
            sla_overview=AdminSlaOverview(**aggs["sla_overview"]),
            recent_grievances=recent,
            department_performance=dept_perf,
            officer_workload=officer_work[:12],
            immediate_intervention=immediate,
            recently_reopened=reopened,
            active_policy=self._get_active_policy_summary(),
            recent_audit_logs=recent_audits,
        )

    def list_staff(
        self,
        current_user: AuthenticatedUserContext,
        *,
        page: int = 1,
        page_size: int = 20,
        search: str | None = None,
        department_id: str | None = None,
        role: str | None = None,
        is_active: bool | None = None,
    ) -> AdminStaffListResponse:
        self._require_admin(current_user)
        now = ensure_utc(self._clock())
        rows, total = self._repo.list_staff_profiles(
            now=now,
            page=page,
            page_size=page_size,
            search=search,
            department_id=department_id,
            role=role,
            is_active=is_active,
        )
        items = tuple(
            AdminStaffSummaryItem(
                **{
                    **row,
                    "memberships": tuple(AdminMembershipItem(**m) for m in row["memberships"]),
                }
            )
            for row in rows
        )
        return AdminStaffListResponse(
            items=items,
            page=page,
            page_size=page_size,
            total_items=total,
            total_pages=_total_pages(total, page_size),
        )

    def get_staff_detail(
        self, current_user: AuthenticatedUserContext, user_id: UUID
    ) -> AdminStaffDetailResponse:
        self._require_admin(current_user)
        now = ensure_utc(self._clock())
        rows, _ = self._repo.list_staff_profiles(
            now=now, page=1, page_size=50, search=str(user_id)
        )
        match = next((r for r in rows if r["user_id"] == user_id), None)
        if match is None:
            raise ResourceNotFoundError("The requested staff profile was not found.")
        profile_item = AdminStaffSummaryItem(
            **{
                **match,
                "memberships": tuple(AdminMembershipItem(**m) for m in match["memberships"]),
            }
        )
        workload_items = tuple(
            AdminStaffWorkloadItem(**w)
            for w in self._repo.list_workload_items_for_user(user_id, now=now, limit=25)
        )
        return AdminStaffDetailResponse(
            profile=profile_item,
            recent_assignments=workload_items,
        )

    def get_staff_workload(
        self, current_user: AuthenticatedUserContext, user_id: UUID
    ) -> AdminStaffWorkloadResponse:
        self._require_admin(current_user)
        now = ensure_utc(self._clock())
        prof = self._repo.get_profile(user_id)
        if prof is None:
            raise ResourceNotFoundError("The requested profile was not found.")
        all_items = self._repo.list_workload_items_for_user(user_id, now=now, limit=200)
        active = [w for w in all_items if w["status"] in OPEN_STATUSES]
        pending = sum(1 for w in active if w["status"] in PENDING_STATUSES)
        in_prog = sum(1 for w in active if w["status"] == "IN_PROGRESS")
        overdue = sum(1 for w in active if w["is_overdue"])
        resolved = sum(1 for w in all_items if w["status"] in CLOSED_STATUSES)
        return AdminStaffWorkloadResponse(
            user_id=prof.id,
            display_name=prof.display_name,
            platform_role=prof.platform_role,
            is_active=prof.is_active,
            total_active_assignments=len(active),
            pending_count=pending,
            in_progress_count=in_prog,
            resolved_count=resolved,
            overdue_count=overdue,
            active_items=tuple(AdminStaffWorkloadItem(**w) for w in active[:50]),
        )

    def create_staff_membership(
        self,
        current_user: AuthenticatedUserContext,
        user_id: UUID,
        payload: AdminCreateMembershipRequest,
    ) -> AdminStaffSummaryItem:
        self._require_admin(current_user)
        if user_id == current_user.user_id:
            raise AuthorizationError("Administrators cannot assign staff roles to themselves.")

        dept_id = payload.department_id.strip()
        dept = self._repo.get_department(dept_id)
        if dept is None:
            raise ResourceNotFoundError(f"Department {dept_id!r} was not found.")

        profile = self._repo.get_profile(user_id, for_update=True)
        if profile is None:
            raise ResourceNotFoundError("Target account profile was not found.")
        if not profile.is_active:
            raise ServiceValidationError(
                "Cannot assign a department role to an inactive account."
            )
        if profile.platform_role == "ADMIN":
            raise ServiceValidationError(
                "ADMIN accounts cannot be converted into department staff memberships."
            )

        existing = self._repo.get_membership_by_user_department(user_id, dept_id)
        if existing is not None:
            raise AssignmentConflictError(
                "This user already has a membership in the selected department."
            )

        prev_state = {
            "platform_role": profile.platform_role,
            "is_active": profile.is_active,
        }
        now = ensure_utc(self._clock())

        if profile.platform_role == "CITIZEN":
            profile.platform_role = "STAFF"
            profile.updated_at = now

        membership = DepartmentMembership(
            id=uuid4(),
            user_id=user_id,
            department_id=dept_id,
            department_role=payload.department_role,
            is_active=payload.is_active,
            created_at=now,
            updated_at=now,
        )
        self._repo.add_membership(membership)
        self._repo.write_audit_event(
            actor_user_id=current_user.user_id,
            action="STAFF_MEMBERSHIP_CREATED",
            target_entity_type="DEPARTMENT_MEMBERSHIP",
            target_entity_id=str(membership.id),
            reason=payload.reason,
            previous_state=prev_state,
            new_state={
                "user_id": str(user_id),
                "platform_role": profile.platform_role,
                "department_id": dept_id,
                "department_role": payload.department_role,
                "is_active": payload.is_active,
            },
            outcome="SUCCEEDED",
        )
        self._repo.commit()
        return self.get_staff_detail(current_user, user_id).profile

    def update_staff_membership(
        self,
        current_user: AuthenticatedUserContext,
        user_id: UUID,
        membership_id: UUID,
        payload: AdminUpdateMembershipRequest,
    ) -> AdminStaffSummaryItem:
        self._require_admin(current_user)
        if user_id == current_user.user_id:
            raise AuthorizationError("Administrators cannot modify their own roles.")

        profile = self._repo.get_profile(user_id, for_update=True)
        if profile is None:
            raise ResourceNotFoundError("Target account profile was not found.")

        membership = self._repo.get_membership(membership_id, for_update=True)
        if membership is None or membership.user_id != user_id:
            raise ResourceNotFoundError("The requested department membership was not found.")

        new_dept_id = payload.department_id.strip() if payload.department_id else membership.department_id
        new_role = payload.department_role or membership.department_role
        new_active = membership.is_active if payload.is_active is None else payload.is_active

        if (
            new_dept_id == membership.department_id
            and new_role == membership.department_role
            and new_active == membership.is_active
        ):
            raise ServiceValidationError(
                "Specify at least one membership change (department, role, or active status)."
            )

        if new_dept_id != membership.department_id:
            if self._repo.get_department(new_dept_id) is None:
                raise ResourceNotFoundError(f"Department {new_dept_id!r} was not found.")
            duplicate = self._repo.get_membership_by_user_department(user_id, new_dept_id)
            if duplicate is not None and duplicate.id != membership.id:
                raise AssignmentConflictError(
                    "This user already has a membership in the target department."
                )

        removing_officer_capacity = (
            membership.department_role == "OFFICER"
            and membership.is_active
            and (
                not new_active
                or new_role != "OFFICER"
                or new_dept_id != membership.department_id
            )
        )
        changing_department_or_deactivating = (
            membership.is_active
            and (
                not new_active
                or new_dept_id != membership.department_id
                or new_role != membership.department_role
            )
        )
        blocking_reasons: list[str] = []
        if removing_officer_capacity:
            open_count = self._repo.count_active_open_assignments_for_membership(membership.id)
            if open_count > 0:
                blocking_reasons.append(f"{open_count} active assigned grievance(s)")

        if changing_department_or_deactivating:
            e03_counts = self._repo.count_incomplete_e03_tasks_for_user(
                user_id,
                department_id=membership.department_id,
                for_update=True,
            )
            e03_total = sum(e03_counts.values())
            if e03_total > 0:
                detail = ", ".join(f"{cnt} {st}" for st, cnt in sorted(e03_counts.items()))
                blocking_reasons.append(
                    f"{e03_total} incomplete departmental task(s) ({detail}) in {membership.department_id}"
                )
            esc_count = self._repo.count_active_escalations_for_user(
                user_id, department_id=membership.department_id
            )
            if esc_count > 0:
                blocking_reasons.append(
                    f"{esc_count} active escalation responsibility(ies) in {membership.department_id}"
                )

        if blocking_reasons:
            raise AssignmentConflictError(
                "Cannot modify or deactivate this department membership while "
                + " and ".join(blocking_reasons)
                + " remain owned by this user. Reassign or transfer them first."
            )

        prev_state = {
            "department_id": membership.department_id,
            "department_role": membership.department_role,
            "is_active": membership.is_active,
        }
        now = ensure_utc(self._clock())
        membership.department_id = new_dept_id
        membership.department_role = new_role
        membership.is_active = new_active
        membership.updated_at = now
        self._repo.flush()

        self._repo.write_audit_event(
            actor_user_id=current_user.user_id,
            action="STAFF_MEMBERSHIP_UPDATED",
            target_entity_type="DEPARTMENT_MEMBERSHIP",
            target_entity_id=str(membership.id),
            reason=payload.reason,
            previous_state=prev_state,
            new_state={
                "user_id": str(user_id),
                "department_id": new_dept_id,
                "department_role": new_role,
                "is_active": new_active,
            },
            outcome="SUCCEEDED",
        )
        self._repo.commit()
        return self.get_staff_detail(current_user, user_id).profile

    def update_staff_status(
        self,
        current_user: AuthenticatedUserContext,
        user_id: UUID,
        payload: AdminUpdateStaffStatusRequest,
    ) -> AdminStaffSummaryItem:
        self._require_admin(current_user)
        if user_id == current_user.user_id and not payload.is_active:
            raise AuthorizationError("Administrators cannot deactivate their own account.")

        profile = self._repo.get_profile(user_id, for_update=True)
        if profile is None:
            raise ResourceNotFoundError("Target account profile was not found.")

        memberships = self._repo.list_memberships_for_user(user_id, for_update=True)
        deactivated_membership_ids: list[str] = []

        if not payload.is_active and profile.is_active:
            if profile.platform_role == "ADMIN" and self._repo.count_active_admins() <= 1:
                raise AssignmentConflictError(
                    "Cannot deactivate the last active district administrator."
                )
            blocking_reasons: list[str] = []
            open_count = self._repo.count_active_open_assignments_for_user(user_id)
            if open_count > 0:
                blocking_reasons.append(f"{open_count} active assigned grievance(s)")

            e03_counts = self._repo.count_incomplete_e03_tasks_for_user(
                user_id, for_update=True
            )
            e03_total = sum(e03_counts.values())
            if e03_total > 0:
                detail = ", ".join(f"{cnt} {st}" for st, cnt in sorted(e03_counts.items()))
                blocking_reasons.append(f"{e03_total} incomplete departmental task(s) ({detail})")

            esc_count = self._repo.count_active_escalations_for_user(user_id)
            if esc_count > 0:
                blocking_reasons.append(f"{esc_count} active escalation responsibility(ies)")

            if blocking_reasons:
                raise AssignmentConflictError(
                    "Cannot deactivate this account while "
                    + " and ".join(blocking_reasons)
                    + " remain assigned. Reassign or transfer them first."
                )

        prev_state = {
            "platform_role": profile.platform_role,
            "is_active": profile.is_active,
            "active_membership_ids": [str(m.id) for m in memberships if m.is_active],
        }
        now = ensure_utc(self._clock())
        try:
            # Migration 004 trigger forbids setting profile.is_active = false while active
            # department memberships exist. Deactivate and flush memberships first atomically.
            # Reactivation intentionally does NOT silently restore previously removed memberships.
            if not payload.is_active:
                for mem in memberships:
                    if mem.is_active:
                        mem.is_active = False
                        mem.updated_at = now
                        deactivated_membership_ids.append(str(mem.id))
                if deactivated_membership_ids:
                    self._repo.flush()

            profile.is_active = payload.is_active
            profile.updated_at = now
            self._repo.flush()

            self._repo.write_audit_event(
                actor_user_id=current_user.user_id,
                action="STAFF_STATUS_CHANGED",
                target_entity_type="PROFILE",
                target_entity_id=str(user_id),
                reason=payload.reason,
                previous_state=prev_state,
                new_state={
                    "platform_role": profile.platform_role,
                    "is_active": profile.is_active,
                    "deactivated_membership_ids": deactivated_membership_ids,
                },
                outcome="SUCCEEDED",
            )
            self._repo.commit()
        except Exception:
            self._repo.rollback()
            raise
        return self.get_staff_detail(current_user, user_id).profile

    def list_departments(
        self, current_user: AuthenticatedUserContext
    ) -> AdminDepartmentListResponse:
        self._require_admin(current_user)
        now = ensure_utc(self._clock())
        return AdminDepartmentListResponse(
            items=tuple(
                AdminDepartmentPerformanceItem(**d)
                for d in self._repo.list_department_performance(now=now)
            )
        )

    def get_department_performance(
        self, current_user: AuthenticatedUserContext, department_id: str
    ) -> AdminDepartmentPerformanceItem:
        self._require_admin(current_user)
        now = ensure_utc(self._clock())
        clean = department_id.strip()
        items = self._repo.list_department_performance(now=now)
        match = next((d for d in items if d["department_id"] == clean), None)
        if match is None:
            raise ResourceNotFoundError(f"Department {clean!r} was not found.")
        return AdminDepartmentPerformanceItem(**match)

    def list_grievances(
        self,
        current_user: AuthenticatedUserContext,
        *,
        page: int = 1,
        page_size: int = 20,
        search: str | None = None,
        department_id: str | None = None,
        taluka_name: str | None = None,
        priority: str | None = None,
        status: str | None = None,
        assigned_officer_id: UUID | None = None,
        sla_state: str | None = None,
        escalated: bool | None = None,
        human_review_required: bool | None = None,
        date_from: datetime | None = None,
        date_to: datetime | None = None,
    ) -> AdminGrievanceListResponse:
        self._require_admin(current_user)
        from_dt = ensure_utc(date_from) if date_from is not None else None
        to_dt = ensure_utc(date_to) if date_to is not None else None
        if from_dt is not None and to_dt is not None and from_dt > to_dt:
            raise ServiceValidationError("date_from cannot be after date_to.")
        now = ensure_utc(self._clock())
        projected = self._project_many_grievances(
            self._repo.list_all_grievances_raw(), now=now
        )
        q = search.strip().casefold() if search and search.strip() else None

        filtered: list[AdminGrievanceListItem] = []
        for item in projected:
            if department_id and item.department_id != department_id:
                continue
            if taluka_name and item.taluka_name.casefold() != taluka_name.strip().casefold():
                continue
            if priority and item.priority != priority.upper():
                continue
            if status:
                st = status.upper()
                if st == "PENDING_ACTION":
                    if item.status not in PENDING_STATUSES:
                        continue
                elif st == "RESOLVED_CLOSED":
                    if item.status not in CLOSED_STATUSES:
                        continue
                elif item.status != st:
                    continue
            if assigned_officer_id and item.assigned_officer_membership_id != assigned_officer_id:
                continue
            if sla_state:
                state_key = sla_state.upper()
                if state_key == "OVERDUE" and not item.is_overdue:
                    continue
                if state_key == "DUE_SOON" and not item.is_due_soon:
                    continue
                if state_key == "WITHIN_SLA" and (item.is_overdue or item.is_due_soon):
                    continue
            if escalated is True and item.escalation_level is None:
                continue
            if human_review_required is True and not item.human_review_required:
                continue
            if from_dt is not None and ensure_utc(item.submitted_at) < from_dt:
                continue
            if to_dt is not None and ensure_utc(item.submitted_at) > to_dt:
                continue
            if q:
                if not (
                    q in item.tracking_number.casefold()
                    or q in item.title.casefold()
                    or q in item.department_id.casefold()
                    or q in item.taluka_name.casefold()
                ):
                    continue
            filtered.append(item)

        total = len(filtered)
        start = (page - 1) * page_size
        return AdminGrievanceListResponse(
            items=tuple(filtered[start : start + page_size]),
            page=page,
            page_size=page_size,
            total_items=total,
            total_pages=_total_pages(total, page_size),
        )

    def get_grievance_detail(
        self, current_user: AuthenticatedUserContext, grievance_id: UUID
    ) -> AdminGrievanceDetailResponse:
        self._require_admin(current_user)
        now = ensure_utc(self._clock())
        g = self._repo.get_grievance(grievance_id)
        if g is None:
            raise GrievanceNotFoundError("The requested grievance was not found.")
        item = self._project_many_grievances([g], now=now)[0]
        masked = item.is_sensitive or item.identity_hiding

        raw_events = self._repo.list_grievance_events(g.id)
        events = tuple(
            AdminTimelineEventItem(
                event_id=e.id,
                event_type=e.event_type,
                previous_status=e.previous_status,
                new_status=e.new_status,
                actor_type=e.actor_type,
                occurred_at=ensure_utc(e.occurred_at),
                metadata=_mask_metadata(e.metadata_json, sensitive=masked),
            )
            for e in raw_events
        )

        raw_assigns = self._repo.list_grievance_assignments(g.id)
        mem_ids = {a.officer_membership_id for a in raw_assigns}
        mem_ids.update(
            a.assigned_by_membership_id
            for a in raw_assigns
            if a.assigned_by_membership_id is not None
        )
        mem_map = self._repo.membership_id_map(mem_ids)
        assign_admin_user_map = self._repo.get_assignment_admin_user_map(g.id)
        admin_ids = set(assign_admin_user_map.values())
        admin_map = self._repo.get_profile_map(admin_ids)
        assignments = tuple(
            AdminAssignmentHistoryItem(
                assignment_id=a.id,
                department_id=a.department_id,
                officer_membership_id=a.officer_membership_id,
                officer_name=_safe_actor_display_name(
                    mem_map[a.officer_membership_id][1].display_name
                    if a.officer_membership_id in mem_map
                    and mem_map[a.officer_membership_id][1] is not None
                    else None,
                    role="OFFICER",
                ),
                assigned_by_role=a.assigned_by_role_snapshot,
                assigned_by_label=(
                    _safe_actor_display_name(
                        admin_map[assign_admin_user_map[a.id]].display_name
                        if a.id in assign_admin_user_map
                        and assign_admin_user_map[a.id] in admin_map
                        else None,
                        role="ADMIN",
                    )
                    if a.assigned_by_role_snapshot == "ADMIN"
                    else _safe_actor_display_name(
                        mem_map[a.assigned_by_membership_id][1].display_name
                        if a.assigned_by_membership_id in mem_map
                        and mem_map[a.assigned_by_membership_id][1] is not None
                        else None,
                        role=a.assigned_by_role_snapshot,
                    )
                ),
                assigned_at=ensure_utc(a.assigned_at),
                assignment_reason=_safe_redact(a.assignment_reason) if a.assignment_reason else None,
                is_active=a.is_active,
                ended_at=ensure_utc(a.ended_at) if a.ended_at else None,
                end_reason=_safe_redact(a.end_reason) if a.end_reason else None,
            )
            for a in raw_assigns
        )

        resolutions = tuple(
            AdminResolutionHistoryItem(
                resolution_id=r.id,
                resolution_cycle=r.resolution_cycle,
                public_summary=_safe_redact(r.public_resolution_summary),
                resolved_at=ensure_utc(r.resolved_at),
                resolved_within_sla=r.resolved_within_sla,
            )
            for r in self._repo.list_grievance_resolutions(g.id)
        )
        reopenings = tuple(
            AdminReopeningHistoryItem(
                reopening_id=rp.id,
                reopening_sequence=rp.resolution_cycle,
                reason_redacted=_safe_redact(rp.reopen_reason),
                reopened_at=ensure_utc(rp.reopened_at),
            )
            for rp in self._repo.list_grievance_reopenings(g.id)
        )
        raw_ev, _, _ = self._repo.list_evidence(grievance_id=g.id, page=1, page_size=50)
        evidence = tuple(
            AdminEvidenceItem(
                attachment_id=att.id,
                grievance_id=att.grievance_id,
                tracking_number=g.tracking_number,
                department_id=g.department_id,
                evidence_type=att.evidence_type,
                upload_status=att.upload_status,
                mime_type=att.mime_type,
                file_size_bytes=att.file_size_bytes,
                width=att.width,
                height=att.height,
                caption_redacted=_safe_redact(att.caption) if att.caption else None,
                created_at=ensure_utc(att.created_at),
                human_verification_required=True,
            )
            for att in raw_ev
        )
        raw_tasks, _, _, _, _ = self._repo.list_tasks(grievance_id=g.id, page=1, page_size=50)
        tasks = tuple(
            AdminTaskItem(
                task_id=t.id,
                task_key=t.task_key,
                grievance_id=t.grievance_id,
                tracking_number=g.tracking_number,
                title_redacted=t.title_redacted,
                department_id=t.department_id,
                owner_role=t.owner_role,
                status=t.status,
                is_required=t.is_required,
                deadline_at=ensure_utc(t.deadline_at),
                transfers_locked=t.transfers_locked,
                human_intervention_required=t.human_intervention_required,
                progress_count=t.progress_count,
                version=t.version,
                updated_at=ensure_utc(t.updated_at),
            )
            for t in raw_tasks
        )
        raw_fups, _, _, _ = self._repo.list_followups(grievance_id=g.id, page=1, page_size=50)
        followups = tuple(
            AdminFollowupItem(
                followup_id=f.id,
                grievance_id=f.grievance_id,
                tracking_number=g.tracking_number,
                department_id=g.department_id,
                followup_type=f.followup_type,
                status=f.status,
                reminder_count=f.reminder_count,
                maximum_reminders=f.maximum_reminders,
                urgency_level=f.urgency_level,
                response_due_at=ensure_utc(f.response_due_at) if f.response_due_at else None,
                last_reminder_at=ensure_utc(f.last_reminder_at) if f.last_reminder_at else None,
                next_reminder_at=ensure_utc(f.next_reminder_at) if f.next_reminder_at else None,
                human_intervention_required=(f.status == "HUMAN_REVIEW_REQUIRED"),
                created_at=ensure_utc(f.created_at),
            )
            for f in raw_fups
        )
        effective_dept_id, _, _ = self._resolve_effective_department_and_sensitivity(g)
        eligible = tuple(
            AdminOfficerWorkloadItem(**o)
            for o in self._repo.list_officer_workloads(now=now, department_id=effective_dept_id)
        )

        return AdminGrievanceDetailResponse(
            grievance=item,
            description_redacted=(
                "Protected sensitive grievance content. Authorized review required."
                if masked
                else _safe_redact(g.description)
            ),
            location_description_redacted=(
                None
                if masked
                else (_safe_redact(g.location_description) if g.location_description else None)
            ),
            original_language=g.original_language,
            updated_at=ensure_utc(g.updated_at),
            events=events,
            assignments=assignments,
            resolutions=resolutions,
            reopenings=reopenings,
            evidence=evidence,
            tasks=tasks,
            followups=followups,
            eligible_officers=eligible,
        )

    def _resolve_effective_department_and_sensitivity(
        self, grievance: Grievance
    ) -> tuple[str, bool, bool]:
        effective_policy = self._repo.get_effective_policy(grievance.id)
        category = self._repo.get_category_map().get(grievance.category_id)
        effective_dept_id = (
            effective_policy.effective_department_id
            if effective_policy is not None
            else grievance.department_id
        )
        is_sensitive = bool(
            grievance.is_sensitive
            or (category is not None and category.sensitive)
            or (effective_policy is not None and effective_policy.sensitive)
        )
        identity_hiding = bool(
            grievance.identity_hiding
            or (category is not None and category.identity_hiding)
            or (
                effective_policy is not None
                and (effective_policy.identity_hiding or effective_policy.identity_protected)
            )
        )
        return effective_dept_id, is_sensitive, identity_hiding

    def _validate_target_officer(
        self,
        grievance: Grievance,
        officer_membership_id: UUID,
        *,
        effective_department_id: str | None = None,
    ) -> tuple[DepartmentMembership, Any]:
        target_department_id = effective_department_id or grievance.department_id
        membership = self._repo.get_membership(officer_membership_id, for_update=True)
        if membership is None or not membership.is_active:
            raise OfficerNotEligibleError("Target officer membership is missing or inactive.")
        if membership.department_id != target_department_id:
            raise OfficerNotEligibleError(
                "Target officer does not belong to the grievance's effective department."
            )
        if membership.department_role != "OFFICER":
            raise OfficerNotEligibleError(
                "Grievances must be assigned to an active OFFICER membership."
            )
        officer_profile = self._repo.get_profile(membership.user_id, for_update=True)
        if (
            officer_profile is None
            or not officer_profile.is_active
            or officer_profile.platform_role != "STAFF"
        ):
            raise OfficerNotEligibleError(
                "Target officer account must be an active STAFF profile."
            )
        return membership, officer_profile

    def assign_grievance(
        self,
        current_user: AuthenticatedUserContext,
        grievance_id: UUID,
        payload: AdminAssignGrievanceRequest,
    ) -> AdminAssignmentActionResponse:
        self._require_admin(current_user)
        now = ensure_utc(self._clock())
        grievance = self._repo.get_grievance(grievance_id, for_update=True)
        if grievance is None:
            raise GrievanceNotFoundError("The requested grievance was not found.")
        if grievance.version != payload.expected_version:
            raise GrievanceVersionConflictError(
                "Grievance was modified by another user. Refresh and confirm again."
            )
        if grievance.status in CLOSED_STATUSES:
            raise ServiceValidationError("Cannot assign a resolved or closed grievance.")

        effective_dept_id, is_sensitive, identity_hiding = (
            self._resolve_effective_department_and_sensitivity(grievance)
        )
        if is_sensitive or identity_hiding:
            raise SensitiveWorkflowRestrictedError(
                "Standard assignment is restricted for sensitive or identity-protected grievances."
            )

        existing_active = self._repo.get_active_assignment_for_grievance(
            grievance.id, for_update=True
        )
        if existing_active is not None:
            raise AssignmentConflictError(
                "This grievance already has an active assignment. Use reassign instead."
            )

        membership, officer_profile = self._validate_target_officer(
            grievance,
            payload.officer_membership_id,
            effective_department_id=effective_dept_id,
        )
        prev_status = grievance.status
        next_status = "ASSIGNED" if grievance.status in {"SUBMITTED", "REOPENED"} else grievance.status
        new_version = grievance.version + 1
        assignment_id = uuid4()

        try:
            grievance.status = next_status
            grievance.version = new_version
            grievance.updated_at = now
            self._repo.flush()

            self._repo.insert_admin_assignment(
                assignment_id=assignment_id,
                grievance_id=grievance.id,
                department_id=grievance.department_id,
                officer_membership_id=membership.id,
                admin_user_id=current_user.user_id,
                assigned_at=now,
                assignment_reason=payload.assignment_reason.strip(),
            )
            self._repo.insert_admin_workflow_audit(
                audit_id=uuid4(),
                grievance_id=grievance.id,
                assignment_id=assignment_id,
                action_type="ASSIGN",
                previous_status=prev_status,
                new_status=next_status,
                admin_user_id=current_user.user_id,
                department_id=grievance.department_id,
                target_officer_membership_id=membership.id,
                internal_reason=payload.assignment_reason.strip(),
                grievance_version=new_version,
                occurred_at=now,
            )
            assign_source_event: GrievanceEvent | None = None
            if prev_status in {"SUBMITTED", "REOPENED"} and next_status == "ASSIGNED":
                seq = self._repo.get_next_event_sequence(grievance.id)
                assign_source_event = GrievanceEvent(
                    id=uuid4(),
                    grievance_id=grievance.id,
                    event_type="ASSIGNED",
                    previous_status=prev_status,
                    new_status=next_status,
                    actor_type="ADMIN",
                    actor_user_id=current_user.user_id,
                    occurred_at=now,
                    event_sequence=seq,
                    citizen_visible=True,
                    # Migration 006 metadata contract: ASSIGNED permits department_id only
                    metadata_json={"department_id": effective_dept_id},
                )
                self._repo.add_grievance_event(assign_source_event)
                self._repo.flush()

            self._get_notifications().enqueue_grievance_assigned(
                grievance_id=grievance.id,
                source_event_id=(
                    assign_source_event.id if assign_source_event is not None else None
                ),
                grievance_version=new_version,
                preferred_language=grievance.original_language,
                is_sensitive_masked=bool(is_sensitive or identity_hiding),
                occurred_at=now,
            )
            self._repo.write_audit_event(
                actor_user_id=current_user.user_id,
                action="GRIEVANCE_ASSIGNED",
                target_entity_type="GRIEVANCE",
                target_entity_id=str(grievance.id),
                reason=payload.assignment_reason,
                previous_state={
                    "status": prev_status,
                    "version": payload.expected_version,
                    "officer_membership_id": None,
                },
                new_state={
                    "status": next_status,
                    "version": new_version,
                    "officer_membership_id": str(membership.id),
                    "department_id": effective_dept_id,
                },
                outcome="SUCCEEDED",
            )
            self._repo.commit()
        except Exception:
            self._repo.rollback()
            raise

        return AdminAssignmentActionResponse(
            grievance_id=grievance.id,
            tracking_number=grievance.tracking_number,
            assignment_id=assignment_id,
            department_id=effective_dept_id,
            officer_membership_id=membership.id,
            officer_display_name=_safe_actor_display_name(
                officer_profile.display_name, role="OFFICER"
            ),
            status=next_status,
            version=new_version,
            assigned_by_role="ADMIN",
            assigned_at=now,
        )

    def reassign_grievance(
        self,
        current_user: AuthenticatedUserContext,
        grievance_id: UUID,
        payload: AdminReassignGrievanceRequest,
    ) -> AdminAssignmentActionResponse:
        self._require_admin(current_user)
        now = ensure_utc(self._clock())
        grievance = self._repo.get_grievance(grievance_id, for_update=True)
        if grievance is None:
            raise GrievanceNotFoundError("The requested grievance was not found.")
        if grievance.version != payload.expected_version:
            raise GrievanceVersionConflictError(
                "Grievance was modified by another user. Refresh and confirm again."
            )
        if grievance.status in CLOSED_STATUSES:
            raise ServiceValidationError("Cannot reassign a resolved or closed grievance.")

        effective_dept_id, is_sensitive, identity_hiding = (
            self._resolve_effective_department_and_sensitivity(grievance)
        )
        if is_sensitive or identity_hiding:
            raise SensitiveWorkflowRestrictedError(
                "Standard reassignment is restricted for sensitive or identity-protected grievances."
            )

        current_active = self._repo.get_active_assignment_for_grievance(
            grievance.id, for_update=True
        )
        if current_active is None:
            raise AssignmentConflictError(
                "This grievance has no active assignment. Use assign instead."
            )
        if current_active.officer_membership_id == payload.officer_membership_id:
            raise ServiceValidationError(
                "Target officer is already assigned to this grievance."
            )

        membership, officer_profile = self._validate_target_officer(
            grievance,
            payload.officer_membership_id,
            effective_department_id=effective_dept_id,
        )
        prev_officer_mem_id = current_active.officer_membership_id
        prev_status = grievance.status
        new_version = grievance.version + 1
        assignment_id = uuid4()

        try:
            self._repo.end_assignment_by_admin(
                assignment_id=current_active.id,
                admin_user_id=current_user.user_id,
                ended_at=now,
                end_reason=payload.reason.strip(),
            )

            grievance.version = new_version
            grievance.updated_at = now
            self._repo.flush()

            self._repo.insert_admin_assignment(
                assignment_id=assignment_id,
                grievance_id=grievance.id,
                department_id=grievance.department_id,
                officer_membership_id=membership.id,
                admin_user_id=current_user.user_id,
                assigned_at=now,
                assignment_reason=payload.reason.strip(),
            )
            self._repo.insert_admin_workflow_audit(
                audit_id=uuid4(),
                grievance_id=grievance.id,
                assignment_id=assignment_id,
                action_type="REASSIGN",
                previous_status=prev_status,
                new_status=prev_status,
                admin_user_id=current_user.user_id,
                department_id=grievance.department_id,
                target_officer_membership_id=membership.id,
                internal_reason=payload.reason.strip(),
                grievance_version=new_version,
                occurred_at=now,
            )
            # Canonical GrievanceWorkflowService.reassign_grievance does NOT emit a
            # citizen-visible timeline event or citizen-facing notification on REASSIGN.
            self._repo.write_audit_event(
                actor_user_id=current_user.user_id,
                action="GRIEVANCE_REASSIGNED",
                target_entity_type="GRIEVANCE",
                target_entity_id=str(grievance.id),
                reason=payload.reason,
                previous_state={
                    "status": prev_status,
                    "version": payload.expected_version,
                    "officer_membership_id": str(prev_officer_mem_id),
                },
                new_state={
                    "status": prev_status,
                    "version": new_version,
                    "officer_membership_id": str(membership.id),
                    "department_id": effective_dept_id,
                },
                outcome="SUCCEEDED",
            )
            self._repo.commit()
        except Exception:
            self._repo.rollback()
            raise

        return AdminAssignmentActionResponse(
            grievance_id=grievance.id,
            tracking_number=grievance.tracking_number,
            assignment_id=assignment_id,
            department_id=effective_dept_id,
            officer_membership_id=membership.id,
            officer_display_name=_safe_actor_display_name(
                officer_profile.display_name, role="OFFICER"
            ),
            status=prev_status,
            version=new_version,
            assigned_by_role="ADMIN",
            assigned_at=now,
        )

    def get_assignments_overview(
        self, current_user: AuthenticatedUserContext
    ) -> AdminAssignmentsOverviewResponse:
        self._require_admin(current_user)
        now = ensure_utc(self._clock())
        projected = self._project_many_grievances(
            self._repo.list_all_grievances_raw(), now=now
        )
        open_items = [g for g in projected if g.status in OPEN_STATUSES]
        unassigned = [g for g in open_items if g.assigned_officer_membership_id is None]
        assigned = [g for g in open_items if g.assigned_officer_membership_id is not None]
        workloads = tuple(
            AdminOfficerWorkloadItem(**o)
            for o in self._repo.list_officer_workloads(now=now)
        )
        recent_raw = self._repo.list_grievance_assignments(limit=15)
        mem_ids = {a.officer_membership_id for a in recent_raw}
        mem_ids.update(
            a.assigned_by_membership_id
            for a in recent_raw
            if a.assigned_by_membership_id is not None
        )
        mem_map = self._repo.membership_id_map(mem_ids)
        assign_admin_user_map = self._repo.get_assignment_admin_user_map_by_ids(
            [a.id for a in recent_raw]
        )
        adm_map = self._repo.get_profile_map(set(assign_admin_user_map.values()))
        recent_hist = tuple(
            AdminAssignmentHistoryItem(
                assignment_id=a.id,
                department_id=a.department_id,
                officer_membership_id=a.officer_membership_id,
                officer_name=_safe_actor_display_name(
                    mem_map[a.officer_membership_id][1].display_name
                    if a.officer_membership_id in mem_map
                    and mem_map[a.officer_membership_id][1] is not None
                    else None,
                    role="OFFICER",
                ),
                assigned_by_role=a.assigned_by_role_snapshot,
                assigned_by_label=(
                    _safe_actor_display_name(
                        adm_map[assign_admin_user_map[a.id]].display_name
                        if a.id in assign_admin_user_map
                        and assign_admin_user_map[a.id] in adm_map
                        else None,
                        role="ADMIN",
                    )
                    if a.assigned_by_role_snapshot == "ADMIN"
                    else _safe_actor_display_name(
                        mem_map[a.assigned_by_membership_id][1].display_name
                        if a.assigned_by_membership_id in mem_map
                        and mem_map[a.assigned_by_membership_id][1] is not None
                        else None,
                        role=a.assigned_by_role_snapshot,
                    )
                ),
                assigned_at=ensure_utc(a.assigned_at),
                assignment_reason=_safe_redact(a.assignment_reason) if a.assignment_reason else None,
                is_active=a.is_active,
                ended_at=ensure_utc(a.ended_at) if a.ended_at else None,
                end_reason=_safe_redact(a.end_reason) if a.end_reason else None,
            )
            for a in recent_raw
        )
        return AdminAssignmentsOverviewResponse(
            unassigned_count=len(unassigned),
            assigned_count=len(assigned),
            unassigned_grievances=tuple(unassigned[:50]),
            assigned_grievances=tuple(assigned[:50]),
            officer_workloads=workloads,
            recent_reassignments=recent_hist,
        )

    def list_escalations(
        self,
        current_user: AuthenticatedUserContext,
        *,
        page: int = 1,
        page_size: int = 20,
    ) -> AdminEscalationListResponse:
        self._require_admin(current_user)
        now = ensure_utc(self._clock())
        projected = self._project_many_grievances(
            self._repo.list_all_grievances_raw(), now=now
        )
        escalated = [
            item
            for item in projected
            if item.status in OPEN_STATUSES
            and (
                item.is_overdue
                or item.status == "REOPENED"
                or item.priority == "CRITICAL"
                or item.human_review_required
            )
        ]
        escalated.sort(key=lambda x: (not x.is_overdue, x.status != "REOPENED", x.sla_due_at))
        total = len(escalated)
        start = (page - 1) * page_size
        return AdminEscalationListResponse(
            items=tuple(escalated[start : start + page_size]),
            page=page,
            page_size=page_size,
            total_items=total,
            total_pages=_total_pages(total, page_size),
            overdue_count=sum(1 for x in escalated if x.is_overdue),
            reopened_count=sum(1 for x in escalated if x.status == "REOPENED"),
            critical_count=sum(1 for x in escalated if x.priority == "CRITICAL"),
            human_review_count=sum(1 for x in escalated if x.human_review_required),
        )

    def list_tasks(
        self,
        current_user: AuthenticatedUserContext,
        *,
        page: int = 1,
        page_size: int = 25,
    ) -> AdminTaskListResponse:
        self._require_admin(current_user)
        rows, total, blocked, locked, available = self._repo.list_tasks(
            page=page, page_size=page_size
        )
        tmap = self._repo.get_tracking_number_map({r.grievance_id for r in rows})
        items = tuple(
            AdminTaskItem(
                task_id=r.id,
                task_key=r.task_key,
                grievance_id=r.grievance_id,
                tracking_number=tmap.get(r.grievance_id, (None, None))[0],
                title_redacted=r.title_redacted,
                department_id=r.department_id,
                owner_role=r.owner_role,
                status=r.status,
                is_required=r.is_required,
                deadline_at=ensure_utc(r.deadline_at),
                transfers_locked=r.transfers_locked,
                human_intervention_required=r.human_intervention_required,
                progress_count=r.progress_count,
                version=r.version,
                updated_at=ensure_utc(r.updated_at),
            )
            for r in rows
        )
        return AdminTaskListResponse(
            items=items,
            page=page,
            page_size=page_size,
            total_items=total,
            total_pages=_total_pages(total, page_size),
            blocked_count=blocked,
            loop_locked_count=locked,
            table_available=available,
        )

    def list_followups(
        self,
        current_user: AuthenticatedUserContext,
        *,
        page: int = 1,
        page_size: int = 25,
    ) -> AdminFollowupListResponse:
        self._require_admin(current_user)
        rows, total, human_count, available = self._repo.list_followups(
            page=page, page_size=page_size
        )
        tmap = self._repo.get_tracking_number_map({r.grievance_id for r in rows})
        items = tuple(
            AdminFollowupItem(
                followup_id=r.id,
                grievance_id=r.grievance_id,
                tracking_number=tmap.get(r.grievance_id, (None, None))[0],
                department_id=tmap.get(r.grievance_id, (None, None))[1],
                followup_type=r.followup_type,
                status=r.status,
                reminder_count=r.reminder_count,
                maximum_reminders=r.maximum_reminders,
                urgency_level=r.urgency_level,
                response_due_at=ensure_utc(r.response_due_at) if r.response_due_at else None,
                last_reminder_at=ensure_utc(r.last_reminder_at) if r.last_reminder_at else None,
                next_reminder_at=ensure_utc(r.next_reminder_at) if r.next_reminder_at else None,
                human_intervention_required=(r.status == "HUMAN_REVIEW_REQUIRED"),
                created_at=ensure_utc(r.created_at),
            )
            for r in rows
        )
        return AdminFollowupListResponse(
            items=items,
            page=page,
            page_size=page_size,
            total_items=total,
            total_pages=_total_pages(total, page_size),
            human_intervention_count=human_count,
            table_available=available,
        )

    def list_evidence(
        self,
        current_user: AuthenticatedUserContext,
        *,
        page: int = 1,
        page_size: int = 25,
    ) -> AdminEvidenceListResponse:
        self._require_admin(current_user)
        rows, total, available = self._repo.list_evidence(
            page=page, page_size=page_size
        )
        tmap = self._repo.get_tracking_number_map({r.grievance_id for r in rows})
        items = tuple(
            AdminEvidenceItem(
                attachment_id=r.id,
                grievance_id=r.grievance_id,
                tracking_number=tmap.get(r.grievance_id, (None, None))[0],
                department_id=tmap.get(r.grievance_id, (None, None))[1],
                evidence_type=r.evidence_type,
                upload_status=r.upload_status,
                mime_type=r.mime_type,
                file_size_bytes=r.file_size_bytes,
                width=r.width,
                height=r.height,
                caption_redacted=_safe_redact(r.caption) if r.caption else None,
                created_at=ensure_utc(r.created_at),
                human_verification_required=True,
            )
            for r in rows
        )
        return AdminEvidenceListResponse(
            items=items,
            page=page,
            page_size=page_size,
            total_items=total,
            total_pages=_total_pages(total, page_size),
            table_available=available,
        )

    def get_ai_monitoring(
        self, current_user: AuthenticatedUserContext
    ) -> AdminAIMonitoringResponse:
        self._require_admin(current_user)
        now = ensure_utc(self._clock())
        settings = get_settings()
        available, total_runs, events, runs = self._repo.list_ai_telemetry()

        stats: dict[str, dict[str, Any]] = {
            agent_id: {
                "executions": 0,
                "successes": 0,
                "failures": 0,
                "fallbacks": 0,
                "human_review": 0,
                "durations": [],
            }
            for agent_id in _AGENT_NAMES
        }
        security_events: list[AdminSecurityEventItem] = []

        for ev in events:
            if ev.agent_id in stats:
                bucket = stats[ev.agent_id]
                bucket["executions"] += 1
                if ev.outcome in {"OK", "COMPLETED", "CONFIRMED"}:
                    bucket["successes"] += 1
                if ev.outcome in {"FAILED", "DENIED"}:
                    bucket["failures"] += 1
                if ev.fallback_used or ev.outcome == "FALLBACK":
                    bucket["fallbacks"] += 1
                if ev.human_review_required:
                    bucket["human_review"] += 1
                if ev.duration_ms is not None and ev.duration_ms >= 0:
                    bucket["durations"].append(ev.duration_ms)

            if (
                ev.event_type in _SECURITY_EVENT_TYPES
                or ev.outcome in _SECURITY_OUTCOMES
                or (ev.reason_code and "PROMPT" in ev.reason_code.upper())
            ) and len(security_events) < 50:
                run = runs.get(ev.run_id)
                security_events.append(
                    AdminSecurityEventItem(
                        event_id=ev.id,
                        trace_id=run.trace_id if run else str(ev.run_id),
                        event_type=ev.event_type,
                        outcome=ev.outcome,
                        reason_code=ev.reason_code,
                        grievance_id=run.grievance_id if run else None,
                        occurred_at=ensure_utc(ev.created_at),
                    )
                )

        agent_metrics = tuple(
            AdminAgentMetricItem(
                agent_id=aid,
                agent_name=name,
                executions=stats[aid]["executions"],
                successes=stats[aid]["successes"],
                failures=stats[aid]["failures"],
                fallbacks=stats[aid]["fallbacks"],
                human_review_flags=stats[aid]["human_review"],
                avg_latency_ms=(
                    round(sum(stats[aid]["durations"]) / len(stats[aid]["durations"]), 1)
                    if stats[aid]["durations"]
                    else None
                ),
            )
            for aid, name in _AGENT_NAMES.items()
        )
        return AdminAIMonitoringResponse(
            generated_at=now,
            telemetry_available=available,
            total_runs=total_runs,
            llm_provider=settings.llm_provider,
            embedding_provider=settings.embedding_provider,
            location_enabled=settings.location_enabled,
            langfuse_enabled=settings.langfuse_enabled,
            agent_metrics=agent_metrics,
            security_events=tuple(security_events),
        )

    def get_analytics(
        self, current_user: AuthenticatedUserContext
    ) -> AdminAnalyticsResponse:
        self._require_admin(current_user)
        now = ensure_utc(self._clock())
        aggs = self._repo.get_dashboard_aggregates(now=now)
        dept_perf = tuple(
            AdminDepartmentPerformanceItem(**d)
            for d in self._repo.list_department_performance(now=now)
        )
        projected = self._project_many_grievances(
            self._repo.list_all_grievances_raw(), now=now
        )

        def _group_by(getter) -> tuple[AdminBreakdownItem, ...]:
            buckets: dict[str, dict[str, int]] = defaultdict(
                lambda: {"count": 0, "overdue": 0, "resolved": 0}
            )
            for item in projected:
                key = str(getter(item))
                buckets[key]["count"] += 1
                if item.is_overdue:
                    buckets[key]["overdue"] += 1
                if item.status in CLOSED_STATUSES:
                    buckets[key]["resolved"] += 1
            return tuple(
                AdminBreakdownItem(
                    label=k,
                    count=v["count"],
                    overdue_count=v["overdue"],
                    resolved_count=v["resolved"],
                )
                for k, v in sorted(buckets.items(), key=lambda kv: (-kv[1]["count"], kv[0]))
            )

        return AdminAnalyticsResponse(
            generated_at=now,
            kpis=AdminDashboardKpis(**aggs["kpis"]),
            sla_overview=AdminSlaOverview(**aggs["sla_overview"]),
            by_department=dept_perf,
            by_status=_group_by(lambda x: x.status),
            by_priority=_group_by(lambda x: x.priority),
            by_taluka=_group_by(lambda x: x.taluka_name),
        )

    def list_audit_logs(
        self,
        current_user: AuthenticatedUserContext,
        *,
        page: int = 1,
        page_size: int = 25,
        action: str | None = None,
        target_entity_type: str | None = None,
    ) -> AdminAuditLogListResponse:
        self._require_admin(current_user)
        rows, total, available = self._repo.list_audit_logs(
            page=page,
            page_size=page_size,
            action=action,
            target_entity_type=target_entity_type,
        )
        actor_map = self._repo.get_profile_map({r.actor_user_id for r in rows})
        items = tuple(
            AdminAuditLogItem(
                id=r.id,
                actor_user_id=r.actor_user_id,
                actor_display_name=_safe_actor_display_name(
                    actor_map[r.actor_user_id].display_name
                    if r.actor_user_id in actor_map
                    else None,
                    role="ADMIN",
                ),
                action=r.action,
                target_entity_type=r.target_entity_type,
                target_entity_id=r.target_entity_id,
                reason=r.reason,
                previous_state=dict(r.previous_state or {}),
                new_state=dict(r.new_state or {}),
                outcome=r.outcome,
                correlation_id=r.correlation_id,
                occurred_at=ensure_utc(r.occurred_at),
            )
            for r in rows
        )
        return AdminAuditLogListResponse(
            items=items,
            page=page,
            page_size=page_size,
            total_items=total,
            total_pages=_total_pages(total, page_size),
            audit_table_available=available,
        )

    def list_notifications(
        self,
        current_user: AuthenticatedUserContext,
        *,
        page: int = 1,
        page_size: int = 25,
    ) -> AdminNotificationListResponse:
        self._require_admin(current_user)
        rows, deliveries_map, total = self._repo.list_notifications(
            page=page, page_size=page_size
        )
        items = tuple(
            AdminNotificationItem(
                outbox_id=r.id,
                event_id=r.event_id,
                event_type=r.event_type,
                grievance_id=r.grievance_id,
                recipient_alias=r.recipient_alias,
                preferred_language=r.preferred_language,
                template=r.template,
                is_sensitive_masked=r.is_sensitive_masked,
                delivery_statuses=deliveries_map.get(r.id, {}),
                created_at=ensure_utc(r.created_at),
            )
            for r in rows
        )
        return AdminNotificationListResponse(
            items=items,
            page=page,
            page_size=page_size,
            total_items=total,
            total_pages=_total_pages(total, page_size),
        )
