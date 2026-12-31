from __future__ import annotations

from datetime import UTC, datetime, timedelta
import uuid

import pytest
from pydantic import ValidationError

from backend.app.schemas.grievance import GrievanceStatus, WorkflowAction
from backend.app.schemas.grievance_workflow import (
    GrievanceAssignRequest,
    GrievanceReassignRequest,
    GrievanceResolveRequest,
    GrievanceStartWorkRequest,
)
from backend.app.services.grievance_workflow_policy import (
    SENSITIVE_WORKFLOW_RESTRICTION_REASON,
    WORKFLOW_ACTION_SPECS,
    compute_allowed_workflow_actions,
    compute_resolution_sla_metrics,
    compute_workflow_request_fingerprint,
    get_workflow_restriction,
    resolve_next_status,
    should_emit_citizen_timeline_event,
)


def test_workflow_action_specs_and_allowed_actions_matrix():
    off_1 = uuid.uuid4()
    off_2 = uuid.uuid4()
    sup_1 = uuid.uuid4()

    assert WORKFLOW_ACTION_SPECS[WorkflowAction.ASSIGN].next_status == GrievanceStatus.ASSIGNED
    assert WORKFLOW_ACTION_SPECS[WorkflowAction.REASSIGN].next_status is None
    assert resolve_next_status(WorkflowAction.REASSIGN, GrievanceStatus.ASSIGNED) == GrievanceStatus.ASSIGNED
    assert resolve_next_status(WorkflowAction.REASSIGN, GrievanceStatus.IN_PROGRESS) == GrievanceStatus.IN_PROGRESS
    assert should_emit_citizen_timeline_event(WorkflowAction.REASSIGN, GrievanceStatus.IN_PROGRESS, GrievanceStatus.IN_PROGRESS) is False
    assert should_emit_citizen_timeline_event(WorkflowAction.ASSIGN, GrievanceStatus.SUBMITTED, GrievanceStatus.ASSIGNED) is True
    assert WORKFLOW_ACTION_SPECS[WorkflowAction.START_WORK].next_status == GrievanceStatus.IN_PROGRESS
    assert WORKFLOW_ACTION_SPECS[WorkflowAction.RESOLVE].next_status == GrievanceStatus.RESOLVED

    # SUBMITTED
    assert compute_allowed_workflow_actions(
        status=GrievanceStatus.SUBMITTED,
        actor_department_role="SUPERVISOR",
        actor_membership_id=sup_1,
        active_officer_membership_id=None,
        is_sensitive=False,
        identity_hiding=False,
    ) == [WorkflowAction.ASSIGN]
    assert (
        compute_allowed_workflow_actions(
            status=GrievanceStatus.SUBMITTED,
            actor_department_role="OFFICER",
            actor_membership_id=off_1,
            active_officer_membership_id=None,
            is_sensitive=False,
            identity_hiding=False,
        )
        == []
    )

    # ASSIGNED
    assert compute_allowed_workflow_actions(
        status=GrievanceStatus.ASSIGNED,
        actor_department_role="SUPERVISOR",
        actor_membership_id=sup_1,
        active_officer_membership_id=off_1,
        is_sensitive=False,
        identity_hiding=False,
    ) == [WorkflowAction.REASSIGN]
    assert compute_allowed_workflow_actions(
        status=GrievanceStatus.ASSIGNED,
        actor_department_role="OFFICER",
        actor_membership_id=off_1,
        active_officer_membership_id=off_1,
        is_sensitive=False,
        identity_hiding=False,
    ) == [WorkflowAction.START_WORK]
    assert (
        compute_allowed_workflow_actions(
            status=GrievanceStatus.ASSIGNED,
            actor_department_role="OFFICER",
            actor_membership_id=off_2,
            active_officer_membership_id=off_1,
            is_sensitive=False,
            identity_hiding=False,
        )
        == []
    )

    # IN_PROGRESS
    assert compute_allowed_workflow_actions(
        status=GrievanceStatus.IN_PROGRESS,
        actor_department_role="OFFICER",
        actor_membership_id=off_1,
        active_officer_membership_id=off_1,
        is_sensitive=False,
        identity_hiding=False,
    ) == [WorkflowAction.RESOLVE]

    # Sensitive/identity-hiding restricts officer actions
    assert (
        compute_allowed_workflow_actions(
            status=GrievanceStatus.ASSIGNED,
            actor_department_role="OFFICER",
            actor_membership_id=off_1,
            active_officer_membership_id=off_1,
            is_sensitive=True,
            identity_hiding=False,
        )
        == []
    )
    assert get_workflow_restriction(is_sensitive=True, identity_hiding=False) == (
        True,
        SENSITIVE_WORKFLOW_RESTRICTION_REASON,
    )
    assert get_workflow_restriction(is_sensitive=False, identity_hiding=False) == (
        False,
        None,
    )

    # RESOLVED & CLOSED
    for terminal in (GrievanceStatus.RESOLVED, GrievanceStatus.CLOSED):
        assert (
            compute_allowed_workflow_actions(
                status=terminal,
                actor_department_role="SUPERVISOR",
                actor_membership_id=sup_1,
                active_officer_membership_id=off_1,
                is_sensitive=False,
                identity_hiding=False,
            )
            == []
        )


def test_resolution_sla_boundary_and_request_fingerprints():
    due = datetime(2026, 7, 1, 12, 0, 0, tzinfo=UTC)
    assert compute_resolution_sla_metrics(sla_due_at=due, resolved_at=due) is True
    assert (
        compute_resolution_sla_metrics(
            sla_due_at=due,
            resolved_at=due - timedelta(seconds=1),
        )
        is True
    )
    assert (
        compute_resolution_sla_metrics(
            sla_due_at=due,
            resolved_at=due + timedelta(seconds=1),
        )
        is False
    )

    gid = uuid.uuid4()
    fp1 = compute_workflow_request_fingerprint(
        action=WorkflowAction.ASSIGN,
        grievance_id=gid,
        expected_version=1,
        payload={"officer_membership_id": "abc", "assignment_reason": None},
    )
    fp2 = compute_workflow_request_fingerprint(
        action=WorkflowAction.ASSIGN,
        grievance_id=gid,
        expected_version=1,
        payload={"assignment_reason": None, "officer_membership_id": "abc"},
    )
    fp3 = compute_workflow_request_fingerprint(
        action=WorkflowAction.ASSIGN,
        grievance_id=gid,
        expected_version=2,
        payload={"officer_membership_id": "abc", "assignment_reason": None},
    )
    assert fp1 == fp2
    assert len(fp1) == 64
    assert fp1 != fp3


def test_workflow_schema_strict_validation_and_redacted_repr():
    mid = uuid.uuid4()
    req = GrievanceAssignRequest(
        officer_membership_id=mid,
        expected_version=1,
        assignment_reason="  Urgent drainage clearing  ",
    )
    assert req.assignment_reason == "Urgent drainage clearing"
    assert "Urgent drainage clearing" not in repr(req)

    re_req = GrievanceReassignRequest(
        officer_membership_id=mid,
        expected_version=2,
        reason="  Reassigning due to ward duty rotation  ",
    )
    assert re_req.reason == "Reassigning due to ward duty rotation"

    re_mr = GrievanceReassignRequest(
        officer_membership_id=mid,
        expected_version=2,
        reason="  क्षेत्रीय कार्यभार संतुलनासाठी बदली  ",
    )
    assert "क्षेत्रीय" in re_mr.reason

    re_hi = GrievanceReassignRequest(
        officer_membership_id=mid,
        expected_version=2,
        reason="  क्षेत्रीय निरीक्षण हेतु अधिकारी बदली  ",
    )
    assert "निरीक्षण" in re_hi.reason

    for bad_reason in (None, "", "   ", "Too short", "Line1\nLine2" * 2, "x" * 501):
        with pytest.raises(ValidationError):
            GrievanceReassignRequest(  # type: ignore[arg-type]
                officer_membership_id=mid,
                expected_version=2,
                reason=bad_reason,
            )

    res_req = GrievanceResolveRequest(
        expected_version=3,
        public_resolution_summary="  Completed site drainage cleaning and desilting.  ",
        internal_resolution_notes="  Secret internal supervisor note.  ",
    )
    assert "Completed site" not in repr(res_req)
    assert "Secret internal" not in repr(res_req)

    with pytest.raises(ValidationError):
        GrievanceStartWorkRequest(expected_version=0)
    with pytest.raises(ValidationError):
        GrievanceStartWorkRequest(expected_version=True)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        GrievanceAssignRequest(
            officer_membership_id=mid,
            expected_version=1,
            assignment_reason="Bad\x00control",
        )
    with pytest.raises(ValidationError):
        GrievanceResolveRequest(
            expected_version=2,
            public_resolution_summary="Too short",
        )
    with pytest.raises(ValidationError):
        GrievanceResolveRequest(
            expected_version=2,
            public_resolution_summary="Valid resolution summary text over twenty chars.",
            extra="forbidden",  # type: ignore[call-arg]
        )
