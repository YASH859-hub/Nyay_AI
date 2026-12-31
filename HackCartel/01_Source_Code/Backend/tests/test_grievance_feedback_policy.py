from __future__ import annotations

from datetime import UTC, datetime, timedelta
import uuid

from backend.app.schemas.grievance import GrievanceStatus
from backend.app.schemas.grievance_feedback import (
    CitizenFeedbackAction,
    CitizenFeedbackDecision,
    ReopeningSource,
)
from backend.app.services.grievance_feedback_policy import (
    CITIZEN_ACTION_SPECS,
    compute_available_citizen_actions,
    compute_citizen_feedback_fingerprint,
)
from backend.app.services.grievance_policy import compute_sla_metrics


def test_feedback_policy_specs_available_actions_and_sla_semantics():
    res_id = uuid.uuid4()
    gid = uuid.uuid4()

    assert CITIZEN_ACTION_SPECS[CitizenFeedbackAction.CONFIRM_RESOLUTION].next_status == GrievanceStatus.CLOSED
    assert CITIZEN_ACTION_SPECS[CitizenFeedbackAction.DISPUTE_RESOLUTION].reopening_source == ReopeningSource.RESOLUTION_DISPUTE
    assert CITIZEN_ACTION_SPECS[CitizenFeedbackAction.REOPEN_CLOSED_GRIEVANCE].allowed_previous_status == GrievanceStatus.CLOSED

    # Eligible RESOLVED case without prior feedback
    actions, pending = compute_available_citizen_actions(
        status=GrievanceStatus.RESOLVED,
        latest_resolution_id=res_id,
        latest_resolution_decision=None,
        latest_resolution_reopened=False,
    )
    assert actions == [
        CitizenFeedbackAction.CONFIRM_RESOLUTION,
        CitizenFeedbackAction.DISPUTE_RESOLUTION,
    ]
    assert pending is True

    # Eligible CLOSED case confirmed and not yet reopened
    actions_c, pending_c = compute_available_citizen_actions(
        status=GrievanceStatus.CLOSED,
        latest_resolution_id=res_id,
        latest_resolution_decision=CitizenFeedbackDecision.CONFIRM.value,
        latest_resolution_reopened=False,
    )
    assert actions_c == [CitizenFeedbackAction.REOPEN_CLOSED_GRIEVANCE]
    assert pending_c is False

    # Reopened / Assigned / InProgress MUST NEVER present historical cycle 1 as pending review
    for active_status in (
        GrievanceStatus.REOPENED,
        GrievanceStatus.ASSIGNED,
        GrievanceStatus.IN_PROGRESS,
    ):
        a_act, a_pend = compute_available_citizen_actions(
            status=active_status,
            latest_resolution_id=res_id,
            latest_resolution_decision=CitizenFeedbackDecision.DISPUTE.value,
            latest_resolution_reopened=True,
        )
        assert a_act == []
        assert a_pend is False

    # Missing resolution yields no actions
    assert compute_available_citizen_actions(
        status=GrievanceStatus.RESOLVED,
        latest_resolution_id=None,
        latest_resolution_decision=None,
        latest_resolution_reopened=False,
    ) == ([], False)

    # Fingerprints canonicalize key ordering
    fp1 = compute_citizen_feedback_fingerprint(
        action=CitizenFeedbackAction.CONFIRM_RESOLUTION,
        grievance_id=gid,
        resolution_id=res_id,
        expected_version=4,
        payload={"rating": 5, "comment": "ok"},
    )
    fp2 = compute_citizen_feedback_fingerprint(
        action=CitizenFeedbackAction.CONFIRM_RESOLUTION,
        grievance_id=gid,
        resolution_id=res_id,
        expected_version=4,
        payload={"comment": "ok", "rating": 5},
    )
    fp3 = compute_citizen_feedback_fingerprint(
        action=CitizenFeedbackAction.CONFIRM_RESOLUTION,
        grievance_id=gid,
        resolution_id=res_id,
        expected_version=4,
        payload={"comment": "ok", "rating": 4},
    )
    assert fp1 == fp2 and fp1 != fp3 and len(fp1) == 64

    # SLA exact deadline & REOPENED active SLA resume semantics
    due = datetime(2026, 8, 10, 12, 0, 0, tzinfo=UTC)
    assert compute_sla_metrics(status=GrievanceStatus.RESOLVED.value, sla_due_at=due, now=due + timedelta(days=5)) == (False, 0)
    assert compute_sla_metrics(status=GrievanceStatus.CLOSED.value, sla_due_at=due, now=due + timedelta(days=5)) == (False, 0)
    assert compute_sla_metrics(status=GrievanceStatus.REOPENED.value, sla_due_at=due, now=due) == (False, 0)
    assert compute_sla_metrics(status=GrievanceStatus.REOPENED.value, sla_due_at=due, now=due + timedelta(seconds=1)) == (True, 0)
    assert compute_sla_metrics(status=GrievanceStatus.REOPENED.value, sla_due_at=due, now=due - timedelta(hours=2)) == (False, 7200)
