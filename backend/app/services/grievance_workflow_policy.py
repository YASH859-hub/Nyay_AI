from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
import hashlib
import json
from uuid import UUID

from ..repositories.grievance_feedback import (
    FeedbackProjectionRow,
    ReopeningProjectionRow,
)
from ..repositories.grievance_workflow import (
    AssignmentProjectionRow,
    ResolutionProjectionRow,
    WorkflowAuditProjectionRow,
)
from ..schemas.grievance import (
    GrievanceStatus,
    ReopeningSource,
    StaffAssignmentSummary,
    StaffReopeningSummary,
    StaffResolutionSummary,
    WorkflowAction,
)
from ..schemas.grievance_event import GrievanceEventType
from .grievance_policy import ensure_utc

SENSITIVE_WORKFLOW_RESTRICTION_REASON = (
    "Standard officer work execution and resolution are restricted for "
    "sensitive or identity-protected grievances."
)


@dataclass(frozen=True)
class WorkflowActionSpec:
    """Deterministic transition specification for a single workflow action."""

    action: WorkflowAction
    allowed_previous_statuses: frozenset[GrievanceStatus]
    next_status: GrievanceStatus | None
    required_department_role: str
    event_type: GrievanceEventType | None
    restrict_when_sensitive: bool


WORKFLOW_ACTION_SPECS: dict[WorkflowAction, WorkflowActionSpec] = {
    WorkflowAction.ASSIGN: WorkflowActionSpec(
        action=WorkflowAction.ASSIGN,
        allowed_previous_statuses=frozenset(
            {GrievanceStatus.SUBMITTED, GrievanceStatus.REOPENED}
        ),
        next_status=GrievanceStatus.ASSIGNED,
        required_department_role="SUPERVISOR",
        event_type=GrievanceEventType.ASSIGNED,
        restrict_when_sensitive=False,
    ),
    WorkflowAction.REASSIGN: WorkflowActionSpec(
        action=WorkflowAction.REASSIGN,
        allowed_previous_statuses=frozenset(
            {GrievanceStatus.ASSIGNED, GrievanceStatus.IN_PROGRESS}
        ),
        next_status=None,  # Preserves current lifecycle status (ASSIGNED or IN_PROGRESS)
        required_department_role="SUPERVISOR",
        event_type=None,
        restrict_when_sensitive=False,
    ),
    WorkflowAction.START_WORK: WorkflowActionSpec(
        action=WorkflowAction.START_WORK,
        allowed_previous_statuses=frozenset({GrievanceStatus.ASSIGNED}),
        next_status=GrievanceStatus.IN_PROGRESS,
        required_department_role="OFFICER",
        event_type=GrievanceEventType.IN_PROGRESS,
        restrict_when_sensitive=True,
    ),
    WorkflowAction.RESOLVE: WorkflowActionSpec(
        action=WorkflowAction.RESOLVE,
        allowed_previous_statuses=frozenset({GrievanceStatus.IN_PROGRESS}),
        next_status=GrievanceStatus.RESOLVED,
        required_department_role="OFFICER",
        event_type=GrievanceEventType.RESOLVED,
        restrict_when_sensitive=True,
    ),
}


def resolve_next_status(
    action: WorkflowAction,
    current_status: GrievanceStatus,
) -> GrievanceStatus:
    """Resolve deterministic post-action status, preserving IN_PROGRESS on reassignment."""
    spec = WORKFLOW_ACTION_SPECS[action]
    if action == WorkflowAction.REASSIGN:
        return current_status
    if spec.next_status is None:
        return current_status
    return spec.next_status


def should_emit_citizen_timeline_event(
    action: WorkflowAction,
    previous_status: GrievanceStatus,
    next_status: GrievanceStatus,
) -> bool:
    """Emit citizen-visible timeline events only on real status progressions."""
    spec = WORKFLOW_ACTION_SPECS[action]
    if spec.event_type is None:
        return False
    return previous_status != next_status


def get_workflow_restriction(
    *,
    is_sensitive: bool,
    identity_hiding: bool,
) -> tuple[bool, str | None]:
    """Return deterministic workflow restriction flag and user-safe explanation."""
    if is_sensitive or identity_hiding:
        return True, SENSITIVE_WORKFLOW_RESTRICTION_REASON
    return False, None


def compute_allowed_workflow_actions(
    *,
    status: GrievanceStatus,
    actor_department_role: str | None,
    actor_membership_id: UUID | None,
    active_officer_membership_id: UUID | None,
    is_sensitive: bool,
    identity_hiding: bool,
) -> list[WorkflowAction]:
    """Return deterministically ordered allowed actions for the current actor & state."""
    if actor_department_role is None or actor_membership_id is None:
        return []

    if actor_department_role == "SUPERVISOR":
        if (
            status in {GrievanceStatus.SUBMITTED, GrievanceStatus.REOPENED}
            and active_officer_membership_id is None
        ):
            return [WorkflowAction.ASSIGN]
        if (
            status in {GrievanceStatus.ASSIGNED, GrievanceStatus.IN_PROGRESS}
            and active_officer_membership_id is not None
        ):
            return [WorkflowAction.REASSIGN]
        return []

    if actor_department_role == "OFFICER":
        if is_sensitive or identity_hiding:
            return []
        if active_officer_membership_id is None or active_officer_membership_id != actor_membership_id:
            return []
        if status == GrievanceStatus.ASSIGNED:
            return [WorkflowAction.START_WORK]
        if status == GrievanceStatus.IN_PROGRESS:
            return [WorkflowAction.RESOLVE]
        return []

    return []


def compute_resolution_sla_metrics(
    *,
    sla_due_at: datetime,
    resolved_at: datetime,
) -> bool:
    """Return True when resolved_at is on or before the authoritative sla_due_at."""
    return ensure_utc(resolved_at) <= ensure_utc(sla_due_at)


def compute_workflow_request_fingerprint(
    *,
    action: WorkflowAction,
    grievance_id: UUID,
    expected_version: int,
    payload: dict[str, object],
) -> str:
    """Compute canonical SHA-256 hex digest over a workflow mutation payload."""
    canonical = json.dumps(
        {
            "action": action.value,
            "grievance_id": str(grievance_id),
            "expected_version": expected_version,
            "payload": payload,
        },
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class WorkflowVisibilityContext:
    """Field-level authorization scope for department staff projections."""

    actor_role: str | None
    actor_membership_id: UUID | None
    active_officer_membership_id: UUID | None
    resolution_author_membership_id: UUID | None
    workflow_restricted: bool

    @property
    def is_supervisor(self) -> bool:
        return self.actor_role == "SUPERVISOR" and self.actor_membership_id is not None

    @property
    def is_current_assignee(self) -> bool:
        return (
            self.actor_role == "OFFICER"
            and self.actor_membership_id is not None
            and self.active_officer_membership_id == self.actor_membership_id
        )

    @property
    def is_resolution_author(self) -> bool:
        return (
            self.actor_role == "OFFICER"
            and self.actor_membership_id is not None
            and self.resolution_author_membership_id == self.actor_membership_id
        )

    @property
    def can_view_active_assignment(self) -> bool:
        return self.is_supervisor or self.is_current_assignee

    @property
    def can_view_internal_resolution_notes(self) -> bool:
        if self.workflow_restricted:
            return False
        return self.is_supervisor or self.is_resolution_author


def resolve_visibility_context(
    *,
    actor_role: str | None,
    actor_membership_id: UUID | None,
    active_assignment: AssignmentProjectionRow | None,
    resolution: ResolutionProjectionRow | None,
    is_sensitive: bool,
    identity_hiding: bool,
) -> WorkflowVisibilityContext:
    restricted, _ = get_workflow_restriction(
        is_sensitive=is_sensitive,
        identity_hiding=identity_hiding,
    )
    return WorkflowVisibilityContext(
        actor_role=actor_role,
        actor_membership_id=actor_membership_id,
        active_officer_membership_id=(
            active_assignment.officer_membership_id
            if active_assignment is not None and active_assignment.is_active
            else None
        ),
        resolution_author_membership_id=(
            resolution.resolved_by_membership_id
            if resolution is not None
            else None
        ),
        workflow_restricted=restricted,
    )


def project_assignment_summary(
    row: AssignmentProjectionRow | None,
    visibility: WorkflowVisibilityContext,
) -> StaffAssignmentSummary | None:
    """Return active assignment metadata only to supervisors or the current assignee."""
    if row is None or not visibility.can_view_active_assignment:
        return None
    return StaffAssignmentSummary(
        assignment_id=row.id,
        officer_membership_id=row.officer_membership_id,
        officer_display_name=row.officer_display_name,
        assigned_by_membership_id=row.assigned_by_membership_id,
        assigned_by_display_name=row.assigned_by_display_name,
        department_id=row.department_id,
        assigned_at=ensure_utc(row.assigned_at),
        is_active=row.is_active,
        ended_at=ensure_utc(row.ended_at) if row.ended_at is not None else None,
    )


def project_staff_resolution_summary(
    row: ResolutionProjectionRow | None,
    *,
    sla_due_at: datetime,
    visibility: WorkflowVisibilityContext,
) -> StaffResolutionSummary | None:
    """Enforce field-level visibility on staff resolution summaries and internal notes."""
    if row is None or visibility.workflow_restricted:
        return None
    return StaffResolutionSummary(
        resolution_id=row.id,
        assignment_id=row.assignment_id,
        resolution_cycle=row.resolution_cycle,
        resolved_by_membership_id=row.resolved_by_membership_id,
        resolved_by_display_name=row.resolved_by_display_name,
        public_resolution_summary=row.public_resolution_summary,
        internal_resolution_notes=(
            row.internal_resolution_notes
            if visibility.can_view_internal_resolution_notes
            else None
        ),
        resolved_at=ensure_utc(row.resolved_at),
        resolved_within_sla=compute_resolution_sla_metrics(
            sla_due_at=sla_due_at,
            resolved_at=row.resolved_at,
        ),
    )


def project_assignment_history(
    rows: Sequence[AssignmentProjectionRow],
    visibility: WorkflowVisibilityContext,
) -> list[AssignmentProjectionRow]:
    """Filter assignment history and redact internal reasons by caller role/ownership."""
    if visibility.is_supervisor:
        return [
            AssignmentProjectionRow(
                id=r.id,
                grievance_id=r.grievance_id,
                department_id=r.department_id,
                officer_membership_id=r.officer_membership_id,
                officer_display_name=r.officer_display_name,
                assigned_by_membership_id=r.assigned_by_membership_id,
                assigned_by_display_name=r.assigned_by_display_name,
                officer_role_snapshot=r.officer_role_snapshot,
                assigned_by_role_snapshot=r.assigned_by_role_snapshot,
                assigned_at=r.assigned_at,
                assignment_reason=None if visibility.workflow_restricted else r.assignment_reason,
                is_active=r.is_active,
                ended_at=r.ended_at,
                ended_by_membership_id=r.ended_by_membership_id,
                ended_by_display_name=r.ended_by_display_name,
                end_reason=None if visibility.workflow_restricted else r.end_reason,
            )
            for r in rows
        ]

    if visibility.is_current_assignee:
        return [
            AssignmentProjectionRow(
                id=r.id,
                grievance_id=r.grievance_id,
                department_id=r.department_id,
                officer_membership_id=r.officer_membership_id,
                officer_display_name=r.officer_display_name,
                assigned_by_membership_id=r.assigned_by_membership_id,
                assigned_by_display_name=r.assigned_by_display_name,
                officer_role_snapshot=r.officer_role_snapshot,
                assigned_by_role_snapshot=r.assigned_by_role_snapshot,
                assigned_at=r.assigned_at,
                assignment_reason=None if visibility.workflow_restricted else r.assignment_reason,
                is_active=r.is_active,
                ended_at=r.ended_at,
                ended_by_membership_id=r.ended_by_membership_id,
                ended_by_display_name=r.ended_by_display_name,
                end_reason=None,
            )
            for r in rows
            if r.is_active and r.officer_membership_id == visibility.actor_membership_id
        ]

    if visibility.is_resolution_author:
        return [
            AssignmentProjectionRow(
                id=r.id,
                grievance_id=r.grievance_id,
                department_id=r.department_id,
                officer_membership_id=r.officer_membership_id,
                officer_display_name=r.officer_display_name,
                assigned_by_membership_id=r.assigned_by_membership_id,
                assigned_by_display_name=r.assigned_by_display_name,
                officer_role_snapshot=r.officer_role_snapshot,
                assigned_by_role_snapshot=r.assigned_by_role_snapshot,
                assigned_at=r.assigned_at,
                assignment_reason=None if visibility.workflow_restricted else r.assignment_reason,
                is_active=r.is_active,
                ended_at=r.ended_at,
                ended_by_membership_id=r.ended_by_membership_id,
                ended_by_display_name=r.ended_by_display_name,
                end_reason=None,
            )
            for r in rows
            if r.officer_membership_id == visibility.actor_membership_id
        ]

    # Former or unassigned department officer sees no assignment history/reasons
    return []


def project_workflow_audit_trail(
    rows: Sequence[WorkflowAuditProjectionRow],
    visibility: WorkflowVisibilityContext,
    *,
    resolved_assignment_id: UUID | None = None,
) -> list[WorkflowAuditProjectionRow]:
    """Filter workflow audit log entries and internal reasons by caller role/ownership."""
    if visibility.is_supervisor:
        return [
            WorkflowAuditProjectionRow(
                id=r.id,
                grievance_id=r.grievance_id,
                assignment_id=r.assignment_id,
                action_type=r.action_type,
                previous_status=r.previous_status,
                new_status=r.new_status,
                actor_membership_id=r.actor_membership_id,
                actor_display_name=r.actor_display_name,
                actor_role_snapshot=r.actor_role_snapshot,
                department_id=r.department_id,
                target_officer_membership_id=r.target_officer_membership_id,
                target_officer_display_name=r.target_officer_display_name,
                internal_reason=None if visibility.workflow_restricted else r.internal_reason,
                grievance_version=r.grievance_version,
                occurred_at=r.occurred_at,
            )
            for r in rows
        ]

    if visibility.is_current_assignee or visibility.is_resolution_author:
        allowed_ids = {visibility.actor_membership_id}
        filtered: list[WorkflowAuditProjectionRow] = []
        for r in rows:
            if r.actor_membership_id in allowed_ids or (
                r.action_type == WorkflowAction.ASSIGN.value
                and r.target_officer_membership_id in allowed_ids
            ):
                if (
                    visibility.is_resolution_author
                    and not visibility.is_current_assignee
                    and resolved_assignment_id is not None
                    and r.assignment_id not in {None, resolved_assignment_id}
                ):
                    continue
                filtered.append(
                    WorkflowAuditProjectionRow(
                        id=r.id,
                        grievance_id=r.grievance_id,
                        assignment_id=r.assignment_id,
                        action_type=r.action_type,
                        previous_status=r.previous_status,
                        new_status=r.new_status,
                        actor_membership_id=r.actor_membership_id,
                        actor_display_name=r.actor_display_name,
                        actor_role_snapshot=r.actor_role_snapshot,
                        department_id=r.department_id,
                        target_officer_membership_id=r.target_officer_membership_id,
                        target_officer_display_name=r.target_officer_display_name,
                        internal_reason=None,
                        grievance_version=r.grievance_version,
                        occurred_at=r.occurred_at,
                    )
                )
        return filtered

    # Former or unassigned department officer sees no internal audit metadata
    return []


def project_staff_reopening_summary(
    reopening: ReopeningProjectionRow | None,
    feedback: FeedbackProjectionRow | None,
    visibility: WorkflowVisibilityContext,
) -> StaffReopeningSummary | None:
    """Expose reopening summary strictly to department supervisor or current assignee."""
    if reopening is None:
        return None
    if not (visibility.is_supervisor or visibility.is_current_assignee):
        return None
    if visibility.workflow_restricted:
        reason = None
    elif reopening.reopening_source == ReopeningSource.RESOLUTION_DISPUTE.value:
        reason = feedback.dispute_reason if feedback is not None else None
    else:
        reason = reopening.reopen_reason
    return StaffReopeningSummary(
        reopening_id=reopening.id,
        resolution_id=reopening.resolution_id,
        resolution_cycle=reopening.resolution_cycle,
        reopening_source=ReopeningSource(reopening.reopening_source),
        reason=reason,
        previous_status=GrievanceStatus(reopening.previous_status),
        resulting_version=reopening.resulting_version,
        reopened_at=ensure_utc(reopening.reopened_at),
    )


__all__ = [
    "SENSITIVE_WORKFLOW_RESTRICTION_REASON",
    "WORKFLOW_ACTION_SPECS",
    "WorkflowActionSpec",
    "WorkflowVisibilityContext",
    "compute_allowed_workflow_actions",
    "compute_resolution_sla_metrics",
    "compute_workflow_request_fingerprint",
    "get_workflow_restriction",
    "project_assignment_history",
    "project_assignment_summary",
    "project_staff_reopening_summary",
    "project_staff_resolution_summary",
    "project_workflow_audit_trail",
    "resolve_next_status",
    "resolve_visibility_context",
    "should_emit_citizen_timeline_event",
]
