from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import hashlib
import json
from uuid import UUID

from ..schemas.grievance import GrievanceStatus, WorkflowAction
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
    next_status: GrievanceStatus
    required_department_role: str
    event_type: GrievanceEventType
    restrict_when_sensitive: bool


WORKFLOW_ACTION_SPECS: dict[WorkflowAction, WorkflowActionSpec] = {
    WorkflowAction.ASSIGN: WorkflowActionSpec(
        action=WorkflowAction.ASSIGN,
        allowed_previous_statuses=frozenset({GrievanceStatus.SUBMITTED}),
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
        next_status=GrievanceStatus.ASSIGNED,
        required_department_role="SUPERVISOR",
        event_type=GrievanceEventType.ASSIGNED,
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
        if status == GrievanceStatus.SUBMITTED and active_officer_membership_id is None:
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


__all__ = [
    "SENSITIVE_WORKFLOW_RESTRICTION_REASON",
    "WORKFLOW_ACTION_SPECS",
    "WorkflowActionSpec",
    "compute_allowed_workflow_actions",
    "compute_resolution_sla_metrics",
    "compute_workflow_request_fingerprint",
    "get_workflow_restriction",
]
