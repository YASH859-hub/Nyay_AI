"""Offline regression tests for Extension 03: Departmental tasks & hand-off loops."""
from __future__ import annotations

import pytest

from backend.app.intelligence.coordination import (
    DepartmentTaskCoordinator,
    HandoffLoopDetector,
    TaskBlockedError,
    TaskDependencyCycleError,
    TaskStatus,
    TaskTransferLockedError,
    build_burst_pipeline_demo,
)


def test_burst_pipeline_parallel_and_dependency_gating() -> None:
    coord = DepartmentTaskCoordinator()
    gid = "GRV-BURST-PIPE-001"
    board = build_burst_pipeline_demo(coord, grievance_id=gid)

    ready_ids = {t.task_id for t in board.ready_tasks}
    blocked_ids = {t.task_id for t in board.blocked_tasks}

    assert ready_ids == {f"{gid}-WATER", f"{gid}-ELEC"}
    assert blocked_ids == {f"{gid}-ROAD"}
    assert board.closure_gate.can_close is False
    assert set(board.closure_gate.blocking_task_ids) == {
        f"{gid}-WATER",
        f"{gid}-ELEC",
        f"{gid}-ROAD",
    }

    # Blocked Road Repair cannot start or complete before Water Supply finishes.
    with pytest.raises(TaskBlockedError):
        coord.start_task(f"{gid}-ROAD", "OFFICER-D001-01")
    with pytest.raises(TaskBlockedError):
        coord.complete_task(f"{gid}-ROAD", "OFFICER-D001-01", "Attempted early completion")

    # Parallel execution: Electricity starts while Water Supply starts and finishes.
    coord.start_task(f"{gid}-ELEC", "OFFICER-D005-01")
    coord.start_task(f"{gid}-WATER", "OFFICER-D002-01")
    unblocked = coord.complete_task(f"{gid}-WATER", "OFFICER-D002-01", "Pipeline leak repaired.")
    assert unblocked == (f"{gid}-ROAD",)
    assert coord.get_task(f"{gid}-ROAD").status == TaskStatus.READY

    # Unblock audit event emitted.
    event_types = {e.event_type for e in coord.get_audit_events(task_id=f"{gid}-ROAD")}
    assert "TASK_UNBLOCKED" in event_types

    # Grievance still cannot close while Electricity and Road Repair remain incomplete.
    gate = coord.can_close_grievance(gid)
    assert gate.can_close is False
    assert set(gate.blocking_task_ids) == {f"{gid}-ELEC", f"{gid}-ROAD"}

    # Complete remaining required tasks.
    coord.complete_task(f"{gid}-ELEC", "OFFICER-D005-01", "Streetlight wiring secured.")
    assert coord.can_close_grievance(gid).can_close is False
    coord.start_task(f"{gid}-ROAD", "OFFICER-D001-01")
    coord.complete_task(f"{gid}-ROAD", "OFFICER-D001-01", "Road surface restored.")

    final_gate = coord.can_close_grievance(gid)
    assert final_gate.can_close is True
    assert final_gate.blocking_task_ids == ()


def test_optional_task_does_not_block_grievance_closure() -> None:
    coord = DepartmentTaskCoordinator()
    coord.create_task(
        task_id="T-REQ",
        grievance_id="G-1",
        title="Mandatory fix",
        department_id="D002",
        owner_id="OFF-1",
        deadline_utc="2026-06-10T00:00:00+00:00",
        is_required=True,
    )
    coord.create_task(
        task_id="T-OPT",
        grievance_id="G-1",
        title="Optional follow-up photo",
        department_id="D002",
        owner_id="OFF-2",
        deadline_utc="2026-06-12T00:00:00+00:00",
        is_required=False,
    )
    coord.complete_task("T-REQ", "OFF-1", "Done.")
    assert coord.can_close_grievance("G-1").can_close is True


def test_self_dependency_and_unknown_prerequisite_rejected() -> None:
    coord = DepartmentTaskCoordinator()
    with pytest.raises(TaskDependencyCycleError):
        coord.create_task(
            task_id="T-SELF",
            grievance_id="G-1",
            title="Self dep",
            department_id="D001",
            owner_id="OFF-1",
            deadline_utc="2026-06-10T00:00:00+00:00",
            depends_on=("T-SELF",),
        )
    with pytest.raises(ValueError, match="Unknown prerequisite"):
        coord.create_task(
            task_id="T-BAD",
            grievance_id="G-1",
            title="Bad dep",
            department_id="D001",
            owner_id="OFF-1",
            deadline_utc="2026-06-10T00:00:00+00:00",
            depends_on=("DOES-NOT-EXIST",),
        )


def test_handoff_loop_blocks_unchanged_a_to_b_to_a_and_escalates() -> None:
    coord = DepartmentTaskCoordinator()
    detector = HandoffLoopDetector(coord)
    coord.create_task(
        task_id="T-LOOP",
        grievance_id="G-LOOP",
        title="Disputed culvert ownership",
        department_id="D001",
        owner_id="OFF-D001",
        deadline_utc="2026-06-10T00:00:00+00:00",
    )

    # First transfer: D001 -> D002 (accepted)
    r1 = detector.transfer_task(
        task_id="T-LOOP",
        to_department_id="D002",
        initiated_by="OFF-D001",
        reason="Suspected water line issue.",
    )
    assert r1.accepted is True
    assert r1.loop_detected is False
    assert coord.get_task("T-LOOP").department_id == "D002"

    # Unchanged return: D002 -> D001 (loop detected & blocked!)
    r2 = detector.transfer_task(
        task_id="T-LOOP",
        to_department_id="D001",
        initiated_by="OFF-D002",
        reason="Returning to PWD without field inspection.",
        meaningful_progress_recorded=False,
        senior_officer_id="SENIOR-D020",
        senior_department_id="D020",
    )
    assert r2.accepted is False
    assert r2.loop_detected is True
    assert r2.transfer_blocked is True
    assert r2.intervention_alert is not None
    assert r2.intervention_alert.loop_path == ("D001", "D002", "D001")
    assert r2.responsible_owner_id == "SENIOR-D020"
    assert r2.responsible_department_id == "D020"

    task = coord.get_task("T-LOOP")
    assert task.status == TaskStatus.ESCALATED_LOOP_BLOCKED
    assert task.transfers_locked is True
    assert task.human_intervention_required is True
    assert len(detector.get_transfer_history("T-LOOP")) == 2

    # Required audit events emitted
    ev_types = {e.event_type for e in coord.get_audit_events(task_id="T-LOOP")}
    assert {
        "TRANSFER_RECORDED",
        "TRANSFER_LOOP_DETECTED",
        "TRANSFER_BLOCKED",
        "SENIOR_OFFICER_ESCALATED",
        "RESPONSIBLE_OWNER_ASSIGNED",
    }.issubset(ev_types)

    # Further transfer or start attempts are locked until senior officer acts.
    with pytest.raises(TaskTransferLockedError):
        detector.transfer_task(
            task_id="T-LOOP",
            to_department_id="D003",
            initiated_by="OFF-D002",
            reason="Trying another hop.",
        )

    # Senior officer resolves lock and assigns explicit owner.
    unlocked = detector.senior_officer_assign_owner(
        task_id="T-LOOP",
        senior_officer_id="SENIOR-D020",
        target_department_id="D002",
        new_owner_id="OFF-D002-LEAD",
        decision_reason="Joint map confirms D002 pipeline ownership.",
    )
    assert unlocked.transfers_locked is False
    assert unlocked.status == TaskStatus.READY
    assert unlocked.responsible_owner_id == "OFF-D002-LEAD"
    assert unlocked.responsible_department_id == "D002"


def test_fake_progress_boolean_without_evidence_still_blocks_loop() -> None:
    coord = DepartmentTaskCoordinator()
    detector = HandoffLoopDetector(coord)
    coord.create_task(
        task_id="T-FAKE",
        grievance_id="G-FAKE",
        title="Loop bypass test",
        department_id="D001",
        owner_id="OFF-1",
        deadline_utc="2026-06-10T00:00:00+00:00",
    )
    detector.transfer_task(
        task_id="T-FAKE",
        to_department_id="D002",
        initiated_by="OFF-1",
        reason="Initial hand-off.",
    )
    # Claiming meaningful_progress_recorded=True with NO evidence or progress note still blocks.
    r2 = detector.transfer_task(
        task_id="T-FAKE",
        to_department_id="D001",
        initiated_by="OFF-2",
        reason="No actual inspection done.",
        meaningful_progress_recorded=True,
        progress_evidence_ref=None,
    )
    assert r2.loop_detected is True
    assert r2.transfer_blocked is True


def test_verified_progress_allows_legitimate_return_handoff() -> None:
    coord = DepartmentTaskCoordinator()
    detector = HandoffLoopDetector(coord)
    coord.create_task(
        task_id="T-PROG",
        grievance_id="G-PROG",
        title="Pipeline repaired then returned for road patch",
        department_id="D001",
        owner_id="OFF-1",
        deadline_utc="2026-06-10T00:00:00+00:00",
    )
    detector.transfer_task(
        task_id="T-PROG",
        to_department_id="D002",
        initiated_by="OFF-1",
        reason="Water valve isolation required first.",
    )
    coord.record_progress(
        "T-PROG",
        "OFF-2",
        "Valve isolated and leak welded.",
        evidence_ref="EVD-WELD-101",
    )
    r2 = detector.transfer_task(
        task_id="T-PROG",
        to_department_id="D001",
        initiated_by="OFF-2",
        reason="Returning after verified leak repair.",
        meaningful_progress_recorded=True,
        progress_evidence_ref="EVD-WELD-101",
    )
    assert r2.accepted is True
    assert r2.loop_detected is False
    assert r2.transfer_blocked is False
    assert coord.get_task("T-PROG").department_id == "D001"
    # Accepted transfer clears stale owner from D002
    assert coord.get_task("T-PROG").owner_id != "OFF-2"


def test_multinode_cycle_invalid_deadline_and_blank_actor_rejected() -> None:
    coord = DepartmentTaskCoordinator()
    coord.create_task(
        task_id="T-A",
        grievance_id="G-CYC",
        title="Task A",
        department_id="D001",
        owner_id="OFF-1",
        deadline_utc="2026-06-10T00:00:00Z",
    )
    coord.create_task(
        task_id="T-B",
        grievance_id="G-CYC",
        title="Task B",
        department_id="D002",
        owner_id="OFF-2",
        deadline_utc="2026-06-11T00:00:00Z",
        depends_on=("T-A",),
    )
    with pytest.raises(TaskDependencyCycleError):
        coord.add_dependency("T-A", "T-B")

    with pytest.raises(ValueError, match="Invalid ISO-8601"):
        coord.create_task(
            task_id="T-BAD-DT",
            grievance_id="G-CYC",
            title="Bad deadline",
            department_id="D001",
            owner_id="OFF-1",
            deadline_utc="not-a-date",
        )

    with pytest.raises(ValueError, match="actor_id"):
        coord.start_task("T-A", "   ")


def test_audit_and_progress_redact_pii_and_secrets() -> None:
    coord = DepartmentTaskCoordinator()
    detector = HandoffLoopDetector(coord)
    coord.create_task(
        task_id="T-PII",
        grievance_id="G-PII",
        title="Leak check",
        department_id="D001",
        owner_id="OFF-1",
        deadline_utc="2026-06-10T00:00:00+00:00",
    )
    canary_email = "citizen.secret@example.com"
    canary_phone = "9876543210"
    canary_aadhaar = "1234 5678 9012"
    canary_jwt = "Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.signature12345"

    coord.record_progress(
        "T-PII",
        "OFF-1",
        f"Called {canary_email} on {canary_phone}, ID {canary_aadhaar}, token {canary_jwt}",
        evidence_ref="EVD-CLEAN-1",
    )
    detector.transfer_task(
        task_id="T-PII",
        to_department_id="D002",
        initiated_by="OFF-1",
        reason=f"Contact {canary_email} or {canary_phone}",
    )

    all_text = " ".join(
        [ev.summary_redacted for ev in coord.get_audit_events(task_id="T-PII")]
        + list(coord.get_task("T-PII").progress_notes)
    )
    for secret in (canary_email, canary_phone, canary_aadhaar, "signature12345"):
        assert secret not in all_text


def test_reused_evidence_ref_and_unauthorized_unlock_blocked() -> None:
    coord = DepartmentTaskCoordinator()
    detector = HandoffLoopDetector(coord)
    coord.create_task(
        task_id="T-REUSE",
        grievance_id="G-REUSE",
        title="Bounce replay check",
        department_id="D001",
        owner_id="OFF-1",
        deadline_utc="2026-06-10T00:00:00+00:00",
    )
    detector.transfer_task(
        task_id="T-REUSE",
        to_department_id="D002",
        initiated_by="OFF-1",
        reason="Initial hand-off.",
    )
    # First return uses EVD-ONCE-1 validly.
    r1 = detector.transfer_task(
        task_id="T-REUSE",
        to_department_id="D001",
        initiated_by="OFF-2",
        reason="Returning after repair.",
        meaningful_progress_recorded=True,
        progress_evidence_ref="EVD-ONCE-1",
    )
    assert r1.accepted is True

    # Second bounce reuses EVD-ONCE-1 with no new progress notes -> MUST block!
    r2 = detector.transfer_task(
        task_id="T-REUSE",
        to_department_id="D002",
        initiated_by="OFF-1",
        reason="Bouncing back with reused evidence.",
        meaningful_progress_recorded=True,
        progress_evidence_ref="EVD-ONCE-1",
        senior_officer_id="SENIOR-D020",
    )
    assert r2.loop_detected is True
    assert r2.transfer_blocked is True

    # Wrong officer cannot unlock the escalated task.
    with pytest.raises(PermissionError):
        detector.senior_officer_assign_owner(
            task_id="T-REUSE",
            senior_officer_id="OFFICER-IMPOSTOR",
            target_department_id="D002",
            new_owner_id="OFF-2",
            decision_reason="Unauthorized unlock attempt.",
        )

    # Cannot reassign a completed task.
    coord.create_task(
        task_id="T-DONE",
        grievance_id="G-REUSE",
        title="Already done",
        department_id="D002",
        owner_id="OFF-2",
        deadline_utc="2026-06-10T00:00:00+00:00",
    )
    coord.complete_task("T-DONE", "OFF-2", "Completed.")
    with pytest.raises(ValueError, match="completed"):
        detector.senior_officer_assign_owner(
            task_id="T-DONE",
            senior_officer_id="SENIOR-D020",
            target_department_id="D001",
            new_owner_id="OFF-1",
            decision_reason="Should fail.",
        )
