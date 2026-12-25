from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from uuid import UUID

from ..schemas.grievance import GrievanceStatus
from ..schemas.grievance_event import GrievanceEventType
from ..schemas.grievance_feedback import (
    CitizenFeedbackAction,
    CitizenFeedbackDecision,
    ReopeningSource,
)


@dataclass(frozen=True)
class CitizenActionSpec:
    """Deterministic transition specification for citizen feedback & reopening actions."""

    action: CitizenFeedbackAction
    allowed_previous_status: GrievanceStatus
    next_status: GrievanceStatus
    event_type: GrievanceEventType
    decision: CitizenFeedbackDecision | None = None
    reopening_source: ReopeningSource | None = None


CITIZEN_ACTION_SPECS: dict[CitizenFeedbackAction, CitizenActionSpec] = {
    CitizenFeedbackAction.CONFIRM_RESOLUTION: CitizenActionSpec(
        action=CitizenFeedbackAction.CONFIRM_RESOLUTION,
        allowed_previous_status=GrievanceStatus.RESOLVED,
        next_status=GrievanceStatus.CLOSED,
        event_type=GrievanceEventType.CLOSED,
        decision=CitizenFeedbackDecision.CONFIRM,
        reopening_source=None,
    ),
    CitizenFeedbackAction.DISPUTE_RESOLUTION: CitizenActionSpec(
        action=CitizenFeedbackAction.DISPUTE_RESOLUTION,
        allowed_previous_status=GrievanceStatus.RESOLVED,
        next_status=GrievanceStatus.REOPENED,
        event_type=GrievanceEventType.REOPENED,
        decision=CitizenFeedbackDecision.DISPUTE,
        reopening_source=ReopeningSource.RESOLUTION_DISPUTE,
    ),
    CitizenFeedbackAction.REOPEN_CLOSED_GRIEVANCE: CitizenActionSpec(
        action=CitizenFeedbackAction.REOPEN_CLOSED_GRIEVANCE,
        allowed_previous_status=GrievanceStatus.CLOSED,
        next_status=GrievanceStatus.REOPENED,
        event_type=GrievanceEventType.REOPENED,
        decision=None,
        reopening_source=ReopeningSource.CLOSED_GRIEVANCE_REOPEN,
    ),
}


def compute_citizen_feedback_fingerprint(
    *,
    action: CitizenFeedbackAction,
    grievance_id: UUID,
    resolution_id: UUID,
    expected_version: int,
    payload: dict[str, object],
) -> str:
    """Compute canonical SHA-256 hex digest for citizen accountability mutations."""
    canonical = json.dumps(
        {
            "action": action.value,
            "grievance_id": str(grievance_id),
            "resolution_id": str(resolution_id),
            "expected_version": expected_version,
            "payload": payload,
        },
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def compute_available_citizen_actions(
    *,
    status: GrievanceStatus,
    latest_resolution_id: UUID | None,
    latest_resolution_decision: str | None,
    latest_resolution_reopened: bool,
) -> tuple[list[CitizenFeedbackAction], bool]:
    """Return (available_actions, has_pending_resolution_review) deterministically.

    Historical resolutions from earlier cycles are never marked as pending review when
    work is reopened or in progress.
    """
    if latest_resolution_id is None:
        return [], False

    if status == GrievanceStatus.RESOLVED and latest_resolution_decision is None:
        return [
            CitizenFeedbackAction.CONFIRM_RESOLUTION,
            CitizenFeedbackAction.DISPUTE_RESOLUTION,
        ], True

    if (
        status == GrievanceStatus.CLOSED
        and latest_resolution_decision == CitizenFeedbackDecision.CONFIRM.value
        and not latest_resolution_reopened
    ):
        return [CitizenFeedbackAction.REOPEN_CLOSED_GRIEVANCE], False

    return [], False


__all__ = [
    "CITIZEN_ACTION_SPECS",
    "CitizenActionSpec",
    "compute_available_citizen_actions",
    "compute_citizen_feedback_fingerprint",
]
