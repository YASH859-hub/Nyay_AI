"""Comprehensive offline & adversarial regression tests for Extension 03.

Covers:
- Burst pipeline DAG, parallel READY vs BLOCKED, cycle detection, optional tasks.
- EXP-1: IN_PROGRESS task + add_dependency -> cannot complete early.
- EXP-2: Loop detection cannot be bypassed by bare booleans or arbitrary strings.
- EXP-3: Senior reassignment records SENIOR_REASSIGNMENT leg; path stays accurate.
- EXP-4: Strict AuthenticatedUserContext authorization; blocks unlocked-task hijack.
- EXP-5: Immutable frozen snapshots; callers cannot bypass locks/DAG via mutation.
- EXP-6: Legacy 0-task grievances allowed to close; workflow/feedback gates wired.
- EXP-7: record_progress blocked on BLOCKED/locked tasks; department & UTC checks.
- EXP-8: PII redacted in titles and zero raw actor identities in audit summaries.
- Thread safety / concurrent audit & transfer sequence uniqueness.
- E01 PolicyChangeReconciliationHook (DEVEN_E03_CONSUMER) idempotency & safety.
- FastAPI HTTP endpoints & OpenAPI HTTPBearer documentation + auth denials.
- Static SQL checks on Migration 014, rollback, and read-only verification scripts.
"""
from __future__ import annotations

import threading
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from backend.app.api.auth_dependencies import get_identity_repository, require_active_user
from backend.app.api.dependencies import get_reference_db, get_writable_db
from backend.app.core.exceptions import AuthorizationError
from backend.app.intelligence.coordination import (
    DepartmentTaskCoordinator,
    HandoffLoopDetector,
    TaskBlockedError,
    TaskDependencyCycleError,
    TaskStatus,
    TaskTransferLockedError,
    build_burst_pipeline_demo,
)
from backend.app.main import app
from backend.app.policies.live import GrievancePolicyChangedEvent
from backend.app.repositories.department_coordination import ClosureGateSnapshot
from backend.app.schemas.auth import AuthenticatedUserContext, DepartmentMembershipSummary
from backend.app.schemas.department_coordination import (
    DepartmentTaskResponse,
    GrievanceClosureGateResponse,
    TaskBoardResponse,
)
from backend.app.schemas.identity import DepartmentRole, PlatformRole, PreferredLanguage
from backend.app.services.e03_policy_reconciler import E03PolicyReconciler
from backend.app.services.exceptions import InvalidStatusTransitionError
from backend.app.services.grievance_feedback import GrievanceFeedbackService
from backend.app.services.grievance_workflow import GrievanceWorkflowService
from backend.app.services.policy_reconciliation import (
    DEVEN_E03_CONSUMER,
    PolicyReconciliationRegistry,
)


def _user(
    *,
    platform_role: PlatformRole = PlatformRole.STAFF,
    memberships: tuple[tuple[str, DepartmentRole], ...] = (),
    is_active: bool = True,
) -> AuthenticatedUserContext:
    return AuthenticatedUserContext(
        user_id=uuid4(),
        display_name="Test Actor",
        platform_role=platform_role,
        preferred_language=PreferredLanguage.ENGLISH,
        taluka_name="Nanded",
        is_active=is_active,
        department_memberships=tuple(
            DepartmentMembershipSummary(department_id=d, department_role=r)
            for d, r in memberships
        ),
    )


def _admin() -> AuthenticatedUserContext:
    return _user(platform_role=PlatformRole.ADMIN)


def _supervisor(dept: str) -> AuthenticatedUserContext:
    return _user(memberships=((dept, DepartmentRole.SUPERVISOR),))


def _officer(dept: str) -> AuthenticatedUserContext:
    return _user(memberships=((dept, DepartmentRole.OFFICER),))


def _citizen() -> AuthenticatedUserContext:
    return _user(platform_role=PlatformRole.CITIZEN)


# ---------------------------------------------------------------------------
# Happy-path DAG & Burst Pipeline
# ---------------------------------------------------------------------------


def test_burst_pipeline_parallel_and_dependency_gating() -> None:
    coord = DepartmentTaskCoordinator()
    admin = _admin()
    water_off = _officer("D002")
    elec_off = _officer("D005")
    road_off = _officer("D001")
    gid = "GRV-BURST-PIPE-001"
    board = build_burst_pipeline_demo(coord, actor=admin, grievance_id=gid)

    assert {t.task_id for t in board.ready_tasks} == {f"{gid}-WATER", f"{gid}-ELEC"}
    assert {t.task_id for t in board.blocked_tasks} == {f"{gid}-ROAD"}
    assert board.closure_gate.can_close is False
    assert set(board.closure_gate.blocking_task_ids) == {
        f"{gid}-WATER",
        f"{gid}-ELEC",
        f"{gid}-ROAD",
    }

    with pytest.raises(TaskBlockedError):
        coord.start_task(f"{gid}-ROAD", actor=road_off)

    coord.start_task(f"{gid}-WATER", actor=water_off)
    coord.start_task(f"{gid}-ELEC", actor=elec_off)
    unblocked = coord.complete_task(
        f"{gid}-WATER",
        "Burst pipeline isolated and repaired",
        actor=water_off,
    )
    assert unblocked == (f"{gid}-ROAD",)
    assert coord.get_task(f"{gid}-ROAD").status == TaskStatus.READY
    assert coord.can_close_grievance(gid).can_close is False

    coord.complete_task(f"{gid}-ELEC", "Wiring inspected and safe", actor=elec_off)
    assert coord.can_close_grievance(gid).blocking_task_ids == (f"{gid}-ROAD",)

    coord.start_task(f"{gid}-ROAD", actor=road_off)
    coord.complete_task(f"{gid}-ROAD", "Road surface restored", actor=road_off)
    assert coord.can_close_grievance(gid).can_close is True


def test_optional_task_does_not_block_closure() -> None:
    coord = DepartmentTaskCoordinator()
    sup = _supervisor("D002")
    off = _officer("D002")
    coord.create_task(
        task_id="T-REQ",
        grievance_id="GRV-OPT-1",
        title="Required fix",
        department_id="D002",
        owner_id="OFF-1",
        deadline_utc="2026-06-10T12:00:00+00:00",
        actor=sup,
        is_required=True,
    )
    coord.create_task(
        task_id="T-OPT",
        grievance_id="GRV-OPT-1",
        title="Optional follow-up inspection",
        department_id="D002",
        owner_id="OFF-1",
        deadline_utc="2026-06-12T12:00:00+00:00",
        actor=sup,
        is_required=False,
    )
    coord.complete_task("T-REQ", "Done", actor=off)
    gate = coord.can_close_grievance("GRV-OPT-1")
    assert gate.can_close is True
    assert gate.total_required_count == 1


def test_cycle_detection_self_and_multihop() -> None:
    coord = DepartmentTaskCoordinator()
    admin = _admin()
    with pytest.raises(TaskDependencyCycleError):
        coord.create_task(
            task_id="T-SELF",
            grievance_id="GRV-CYC",
            title="Self dep",
            department_id="D001",
            owner_id="OFF-1",
            deadline_utc="2026-06-10T12:00:00+00:00",
            actor=admin,
            depends_on=("T-SELF",),
        )

    coord.create_task(
        task_id="T-A",
        grievance_id="GRV-CYC",
        title="Task A",
        department_id="D001",
        owner_id="OFF-1",
        deadline_utc="2026-06-10T12:00:00+00:00",
        actor=admin,
    )
    coord.create_task(
        task_id="T-B",
        grievance_id="GRV-CYC",
        title="Task B",
        department_id="D002",
        owner_id="OFF-2",
        deadline_utc="2026-06-10T12:00:00+00:00",
        actor=admin,
        depends_on=("T-A",),
    )
    coord.create_task(
        task_id="T-C",
        grievance_id="GRV-CYC",
        title="Task C",
        department_id="D003",
        owner_id="OFF-3",
        deadline_utc="2026-06-10T12:00:00+00:00",
        actor=admin,
        depends_on=("T-B",),
    )
    with pytest.raises(TaskDependencyCycleError):
        coord.add_dependency("T-A", "T-C", actor=admin)


# ---------------------------------------------------------------------------
# EXP-1: IN_PROGRESS task + add_dependency -> must NOT complete early
# ---------------------------------------------------------------------------


def test_exp1_in_progress_task_blocked_when_incomplete_dependency_added() -> None:
    coord = DepartmentTaskCoordinator()
    admin = _admin()
    off1 = _officer("D001")
    off2 = _officer("D002")

    coord.create_task(
        task_id="T1",
        grievance_id="GRV-EXP1",
        title="Road resurfacing",
        department_id="D001",
        owner_id="O1",
        deadline_utc="2026-06-10T12:00:00+00:00",
        actor=admin,
    )
    coord.create_task(
        task_id="T2",
        grievance_id="GRV-EXP1",
        title="Pipeline check",
        department_id="D002",
        owner_id="O2",
        deadline_utc="2026-06-10T12:00:00+00:00",
        actor=admin,
    )
    coord.start_task("T1", actor=off1)
    assert coord.get_task("T1").status == TaskStatus.IN_PROGRESS

    updated = coord.add_dependency("T1", "T2", actor=admin)
    assert updated.status == TaskStatus.BLOCKED

    with pytest.raises(TaskBlockedError):
        coord.complete_task("T1", "Trying to close early", actor=off1)
    assert coord.get_task("T1").status == TaskStatus.BLOCKED

    coord.complete_task("T2", "Pipeline checked", actor=off2)
    assert coord.get_task("T1").status == TaskStatus.READY
    coord.complete_task("T1", "Resurfacing complete", actor=off1)
    assert coord.get_task("T1").status == TaskStatus.COMPLETED


# ---------------------------------------------------------------------------
# EXP-2: Loop detection cannot be bypassed by arbitrary 4-char strings
# ---------------------------------------------------------------------------


def test_exp2_loop_detection_blocks_unverified_strings_and_bare_booleans() -> None:
    valid_refs = {("GRV-EXP2", "att-uuid-valid-1")}
    coord = DepartmentTaskCoordinator()
    detector = HandoffLoopDetector(
        coord,
        evidence_verifier=lambda gid, ref: (gid, ref) in valid_refs,
    )
    admin = _admin()
    off1 = _officer("D001")
    off2 = _officer("D002")

    coord.create_task(
        task_id="TL",
        grievance_id="GRV-EXP2",
        title="Drainage check",
        department_id="D001",
        owner_id="O1",
        deadline_utc="2026-06-10T12:00:00+00:00",
        actor=admin,
    )

    r1 = detector.transfer_task(
        task_id="TL",
        to_department_id="D002",
        actor=off1,
        reason="Initial handoff",
    )
    assert r1.accepted is True

    # Arbitrary fake 4-char string + bare boolean MUST NOT bypass loop detection!
    r2 = detector.transfer_task(
        task_id="TL",
        to_department_id="D001",
        actor=off2,
        reason="Bounce back",
        meaningful_progress_recorded=True,
        progress_evidence_ref="xxxx",
    )
    assert r2.accepted is False
    assert r2.loop_detected is True
    assert r2.transfer_blocked is True
    assert r2.intervention_alert is not None
    assert r2.intervention_alert.loop_path == ("D001", "D002", "D001")
    assert coord.get_task("TL").transfers_locked is True

    # Second task: verified evidence allows ONE return hop, reusing it blocks loop!
    coord.create_task(
        task_id="TL2",
        grievance_id="GRV-EXP2",
        title="Valve repair",
        department_id="D001",
        owner_id="O1",
        deadline_utc="2026-06-10T12:00:00+00:00",
        actor=admin,
    )
    assert detector.transfer_task(
        task_id="TL2", to_department_id="D002", actor=off1, reason="Handoff"
    ).accepted
    assert detector.transfer_task(
        task_id="TL2",
        to_department_id="D001",
        actor=off2,
        reason="Returning with verified attachment",
        progress_evidence_ref="att-uuid-valid-1",
    ).accepted
    replayed = detector.transfer_task(
        task_id="TL2",
        to_department_id="D002",
        actor=off1,
        reason="Replaying old attachment ref",
        progress_evidence_ref="att-uuid-valid-1",
    )
    assert replayed.accepted is False
    assert replayed.loop_detected is True


# ---------------------------------------------------------------------------
# EXP-3: Senior reassignment records transfer leg; path stays accurate
# ---------------------------------------------------------------------------


def test_exp3_senior_reassignment_preserves_accurate_transfer_path() -> None:
    coord = DepartmentTaskCoordinator()
    detector = HandoffLoopDetector(coord)
    admin = _admin()
    off1 = _officer("D001")
    off2 = _officer("D002")
    off3 = _officer("D003")
    sup20 = _supervisor("D020")

    coord.create_task(
        task_id="T-PATH",
        grievance_id="GRV-EXP3",
        title="Cross-dept task",
        department_id="D001",
        owner_id="O1",
        deadline_utc="2026-06-10T12:00:00+00:00",
        actor=admin,
    )
    assert detector.transfer_task(
        task_id="T-PATH", to_department_id="D002", actor=off1, reason="D1 to D2"
    ).accepted
    blocked = detector.transfer_task(
        task_id="T-PATH", to_department_id="D001", actor=off2, reason="D2 back to D1"
    )
    assert blocked.loop_detected is True

    reassigned = detector.senior_officer_assign_owner(
        task_id="T-PATH",
        actor=sup20,
        target_department_id="D003",
        new_owner_id="O3",
        decision_reason="Assigned to D003 after review",
    )
    assert reassigned.department_id == "D003"
    assert reassigned.transfer_leg == 2
    assert reassigned.transfers_locked is False

    history = detector.get_transfer_history("T-PATH")
    assert any(
        r.entry_type == "SENIOR_REASSIGNMENT"
        and r.from_department_id == "D002"
        and r.to_department_id == "D003"
        for r in history
    )

    leg2_hop = detector.transfer_task(
        task_id="T-PATH", to_department_id="D002", actor=off3, reason="Leg2 D3 to D2"
    )
    assert leg2_hop.accepted is True

    leg2_loop = detector.transfer_task(
        task_id="T-PATH", to_department_id="D003", actor=off2, reason="Leg2 D2 back to D3"
    )
    assert leg2_loop.loop_detected is True
    assert leg2_loop.intervention_alert is not None
    assert leg2_loop.intervention_alert.loop_path == ("D003", "D002", "D003")


# ---------------------------------------------------------------------------
# EXP-4: Strict Authorization & Unlocked Task Hijack Prevention
# ---------------------------------------------------------------------------


def test_exp4_authorization_denies_citizens_wrong_dept_and_unlocked_hijack() -> None:
    coord = DepartmentTaskCoordinator()
    detector = HandoffLoopDetector(coord)
    citizen = _citizen()
    inactive_sup = _user(memberships=(("D001", DepartmentRole.SUPERVISOR),), is_active=False)
    sup1 = _supervisor("D001")
    off1 = _officer("D001")
    off2 = _officer("D002")

    with pytest.raises(AuthorizationError):
        coord.create_task(
            task_id="T-UNAUTH",
            grievance_id="GRV-EXP4",
            title="Unauthorized create",
            department_id="D001",
            owner_id="O1",
            deadline_utc="2026-06-10T12:00:00+00:00",
            actor=citizen,
        )

    with pytest.raises(AuthorizationError):
        coord.create_task(
            task_id="T-UNAUTH2",
            grievance_id="GRV-EXP4",
            title="Inactive sup create",
            department_id="D001",
            owner_id="O1",
            deadline_utc="2026-06-10T12:00:00+00:00",
            actor=inactive_sup,
        )

    coord.create_task(
        task_id="T-AUTH",
        grievance_id="GRV-EXP4",
        title="Legit task",
        department_id="D001",
        owner_id="O1",
        deadline_utc="2026-06-10T12:00:00+00:00",
        actor=sup1,
    )

    # Cross-department officer and citizen rejected on every mutation
    for bad_actor in (citizen, off2):
        with pytest.raises(AuthorizationError):
            coord.start_task("T-AUTH", actor=bad_actor)
        with pytest.raises(AuthorizationError):
            coord.record_progress("T-AUTH", "Fake progress", actor=bad_actor)
        with pytest.raises(AuthorizationError):
            coord.complete_task("T-AUTH", "Hijack complete", actor=bad_actor)
        with pytest.raises(AuthorizationError):
            detector.transfer_task(
                task_id="T-AUTH",
                to_department_id="D002",
                actor=bad_actor,
                reason="Hijack transfer",
            )

    # Plain officer cannot add dependencies (requires SUPERVISOR/ADMIN)
    with pytest.raises(AuthorizationError):
        coord.add_dependency("T-AUTH", "T-AUTH", actor=off1)

    # Unlocked task hijack via senior_officer_assign_owner is ALWAYS blocked!
    with pytest.raises(ValueError, match="loop-locked"):
        detector.senior_officer_assign_owner(
            task_id="T-AUTH",
            actor=sup1,
            target_department_id="D002",
            new_owner_id="EVIL",
            decision_reason="Attempting hijack of unlocked task",
        )

    # Lock the task via A -> B -> A loop; citizen & plain officer cannot unlock
    detector.transfer_task(
        task_id="T-AUTH", to_department_id="D002", actor=off1, reason="D1 -> D2"
    )
    detector.transfer_task(
        task_id="T-AUTH", to_department_id="D001", actor=off2, reason="D2 -> D1"
    )
    assert coord.get_task("T-AUTH").transfers_locked is True
    for bad_actor in (citizen, off1, off2, _supervisor("D001")):
        with pytest.raises(AuthorizationError):
            detector.senior_officer_assign_owner(
                task_id="T-AUTH",
                actor=bad_actor,
                target_department_id="D002",
                new_owner_id="O2",
                decision_reason="Unauthorized unlock",
            )


# ---------------------------------------------------------------------------
# EXP-5: Immutable frozen DTO snapshots
# ---------------------------------------------------------------------------


def test_exp5_returned_task_and_audit_snapshots_are_immutable() -> None:
    coord = DepartmentTaskCoordinator()
    detector = HandoffLoopDetector(coord)
    admin = _admin()
    off1 = _officer("D001")
    off2 = _officer("D002")

    coord.create_task(
        task_id="TM",
        grievance_id="GRV-EXP5",
        title="Locked task",
        department_id="D001",
        owner_id="O1",
        deadline_utc="2026-06-10T12:00:00+00:00",
        actor=admin,
    )
    detector.transfer_task(
        task_id="TM", to_department_id="D002", actor=off1, reason="D1 -> D2"
    )
    detector.transfer_task(
        task_id="TM", to_department_id="D001", actor=off2, reason="D2 -> D1"
    )

    snap = coord.get_task("TM")
    with pytest.raises((AttributeError, TypeError)):
        snap.transfers_locked = False  # type: ignore[misc]
    with pytest.raises((AttributeError, TypeError)):
        snap.status = TaskStatus.READY  # type: ignore[misc]

    ev = coord.get_audit_events(task_id="TM")[0]
    with pytest.raises(TypeError):
        ev.metadata["tampered"] = True  # type: ignore[index]

    # Internal lock still holds (wrong dept rejected with AuthorizationError, owning dept with TaskTransferLockedError)
    with pytest.raises(AuthorizationError):
        coord.complete_task("TM", "Bypass attempt", actor=off1)
    with pytest.raises(TaskTransferLockedError):
        coord.complete_task("TM", "Bypass attempt", actor=off2)


# ---------------------------------------------------------------------------
# EXP-6: Legacy 0-task grievances allowed + workflow/feedback gate wired
# ---------------------------------------------------------------------------


def test_exp6_legacy_zero_task_grievance_and_workflow_gate_enforcement() -> None:
    coord = DepartmentTaskCoordinator()
    legacy_gate = coord.can_close_grievance("LEGACY-GRV-001")
    assert legacy_gate.can_close is True
    assert legacy_gate.total_required_count == 0
    assert legacy_gate.blocking_task_ids == ()

    # Workflow service resolve_grievance blocks when required task incomplete
    gid = uuid4()
    uid = uuid4()
    mid = uuid4()
    grievance = SimpleNamespace(
        id=gid,
        tracking_number="GRV-2026-0001",
        department_id="D002",
        category_id="C003",
        status="IN_PROGRESS",
        version=2,
        is_sensitive=False,
        identity_hiding=False,
        original_language="en",
        sla_due_at=datetime(2026, 6, 10, tzinfo=UTC),
        updated_at=datetime(2026, 6, 1, tzinfo=UTC),
    )
    active_assignment = SimpleNamespace(id=uuid4(), officer_membership_id=mid)
    actor_db = SimpleNamespace(
        user_id=uid,
        membership_id=mid,
        department_id="D002",
        department_role="OFFICER",
        platform_role="STAFF",
        membership_active=True,
        profile_active=True,
    )
    wf_repo = MagicMock()
    wf_repo.lock_grievance_for_update.return_value = grievance
    wf_repo.lock_authorization_records_for_update.return_value = (actor_db, None)
    wf_repo.get_workflow_request_by_idempotency_key.return_value = None
    wf_repo.get_active_assignment_for_update.return_value = active_assignment
    cat_repo = MagicMock()
    cat_repo.get_by_id.return_value = SimpleNamespace(sensitive=False, identity_hiding=False)
    dept_tasks_repo = MagicMock()
    dept_tasks_repo.tables_present.return_value = True
    dept_tasks_repo.evaluate_closure_gate.return_value = ClosureGateSnapshot(
        grievance_id=gid,
        can_close=False,
        blocking_task_ids=(uuid4(),),
        incomplete_required_count=1,
        total_required_count=2,
        reason="1 required task still incomplete.",
    )
    svc = GrievanceWorkflowService(
        wf_repo,
        MagicMock(),
        cat_repo,
        MagicMock(),
        department_task_repository=dept_tasks_repo,
    )
    user = AuthenticatedUserContext(
        user_id=uid,
        display_name="Officer",
        platform_role=PlatformRole.STAFF,
        preferred_language=PreferredLanguage.ENGLISH,
        is_active=True,
        department_memberships=(
            DepartmentMembershipSummary(department_id="D002", department_role=DepartmentRole.OFFICER),
        ),
    )
    payload = SimpleNamespace(
        expected_version=2,
        public_resolution_summary="Resolved summary",
        internal_resolution_notes=None,
        resolution_attachment_ids=None,
    )
    with pytest.raises(InvalidStatusTransitionError, match="incomplete"):
        svc.resolve_grievance(user, gid, payload, idempotency_key=uuid4())

    # Feedback service confirm_resolution also blocks if a required task is incomplete
    fb_repo = MagicMock()
    fb_repo.lock_grievance_for_citizen_update.return_value = SimpleNamespace(
        id=gid,
        citizen_id=uid,
        status="RESOLVED",
        version=3,
        department_id="D002",
        tracking_number="GRV-2026-0001",
    )
    fb_repo.lock_citizen_profile_for_update.return_value = SimpleNamespace(
        id=uid, is_active=True, platform_role="CITIZEN"
    )
    fb_repo.get_feedback_request_by_idempotency_key.return_value = None
    fb_repo.has_active_assignment_for_update.return_value = False
    res_id = uuid4()
    fb_repo.lock_latest_resolution_for_update.return_value = SimpleNamespace(
        id=res_id, resolution_cycle=1
    )
    fb_repo.lock_feedback_for_resolution.return_value = None
    fb_svc = GrievanceFeedbackService(
        fb_repo,
        MagicMock(),
        department_task_repository=dept_tasks_repo,
    )
    citizen_user = AuthenticatedUserContext(
        user_id=uid,
        display_name="Citizen",
        platform_role=PlatformRole.CITIZEN,
        preferred_language=PreferredLanguage.ENGLISH,
        is_active=True,
    )
    with pytest.raises(InvalidStatusTransitionError, match="incomplete"):
        fb_svc.confirm_resolution(
            citizen_user,
            gid,
            SimpleNamespace(
                resolution_id=res_id,
                expected_version=3,
                rating=5,
                comment="Looks good",
            ),
            idempotency_key=uuid4(),
        )


# ---------------------------------------------------------------------------
# EXP-7: BLOCKED progress, department directory & strict UTC validation
# ---------------------------------------------------------------------------


def test_exp7_progress_state_department_and_utc_validation() -> None:
    coord = DepartmentTaskCoordinator()
    admin = _admin()
    off1 = _officer("D001")

    with pytest.raises(ValueError, match="Unknown department_id"):
        coord.create_task(
            task_id="T-BADDEPT",
            grievance_id="GRV-EXP7",
            title="Bad dept",
            department_id="FAKE-DEPT-999",
            owner_id="O1",
            deadline_utc="2026-06-10T12:00:00+00:00",
            actor=admin,
        )

    with pytest.raises(ValueError, match="timezone"):
        coord.create_task(
            task_id="T-NAIVE",
            grievance_id="GRV-EXP7",
            title="Naive deadline",
            department_id="D001",
            owner_id="O1",
            deadline_utc="2026-06-10",
            actor=admin,
        )

    coord.create_task(
        task_id="T-P1",
        grievance_id="GRV-EXP7",
        title="Prereq",
        department_id="D002",
        owner_id="O2",
        deadline_utc="2026-06-10T12:00:00+00:00",
        actor=admin,
    )
    coord.create_task(
        task_id="T-P2",
        grievance_id="GRV-EXP7",
        title="Blocked child",
        department_id="D001",
        owner_id="O1",
        deadline_utc="2026-06-10T12:00:00+00:00",
        actor=admin,
        depends_on=("T-P1",),
    )

    with pytest.raises(TaskBlockedError):
        coord.record_progress("T-P2", "Should not work while blocked", actor=off1)

    with pytest.raises(ValueError, match="timezone"):
        coord.start_task("T-P1", actor=_officer("D002"), occurred_at_utc="2026-06-10T10:00:00")


# ---------------------------------------------------------------------------
# EXP-8: PII redaction in titles & zero raw actor IDs in audit summaries
# ---------------------------------------------------------------------------


def test_exp8_title_pii_redacted_and_no_raw_actor_ids_in_audits() -> None:
    coord = DepartmentTaskCoordinator()
    detector = HandoffLoopDetector(coord)
    secret_uid = uuid4()
    admin = AuthenticatedUserContext(
        user_id=secret_uid,
        display_name="Sensitive Name",
        platform_role=PlatformRole.ADMIN,
        preferred_language=PreferredLanguage.ENGLISH,
        is_active=True,
    )

    task = coord.create_task(
        task_id="T-PII",
        grievance_id="GRV-EXP8",
        title="Call 9876543210 ramesh@example.com immediately",
        department_id="D001",
        owner_id="officer-uuid-12345",
        deadline_utc="2026-06-10T12:00:00+00:00",
        actor=admin,
    )
    assert "9876543210" not in task.title
    assert "ramesh@example.com" not in task.title

    coord.start_task("T-PII", actor=admin)
    coord.record_progress(
        "T-PII",
        "Contacted 9988776655 test@domain.in",
        actor=admin,
    )
    detector.transfer_task(
        task_id="T-PII",
        to_department_id="D002",
        actor=admin,
        reason="Call 9123456789 urgently",
    )
    detector.transfer_task(
        task_id="T-PII",
        to_department_id="D001",
        actor=admin,
        reason="No work done",
    )

    for ev in coord.get_audit_events(task_id="T-PII"):
        assert str(secret_uid) not in ev.summary_redacted
        assert "officer-uuid-12345" not in ev.summary_redacted
        assert "9876543210" not in ev.summary_redacted
        assert "9988776655" not in ev.summary_redacted
        assert "9123456789" not in ev.summary_redacted
        assert "ramesh@example.com" not in ev.summary_redacted
        assert "test@domain.in" not in ev.summary_redacted


# ---------------------------------------------------------------------------
# Thread safety: concurrent audit & task operations produce unique event IDs
# ---------------------------------------------------------------------------


def test_concurrent_audit_event_ids_are_unique() -> None:
    coord = DepartmentTaskCoordinator()
    admin = _admin()
    coord.create_task(
        task_id="T-CONC",
        grievance_id="GRV-CONC",
        title="Concurrent progress",
        department_id="D001",
        owner_id="O1",
        deadline_utc="2026-06-10T12:00:00+00:00",
        actor=admin,
    )

    errors: list[Exception] = []

    def worker(idx: int) -> None:
        try:
            coord.record_progress("T-CONC", f"Update {idx}", actor=admin)
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors
    events = coord.get_audit_events(task_id="T-CONC")
    event_ids = [e.event_id for e in events]
    assert len(event_ids) == len(set(event_ids))
    assert len(coord.get_task("T-CONC").progress_notes) == 20


# ---------------------------------------------------------------------------
# E01 Policy Reconciliation Consumer (DEVEN_E03_CONSUMER)
# ---------------------------------------------------------------------------


def test_e03_policy_reconciler_flags_idempotently_and_never_auto_transfers() -> None:
    coord = DepartmentTaskCoordinator()
    admin = _admin()
    gid = uuid4()
    coord.create_task(
        task_id="T-REC-1",
        grievance_id=str(gid),
        title="Open task in old dept",
        department_id="D001",
        owner_id="O1",
        deadline_utc="2026-06-10T12:00:00+00:00",
        actor=admin,
    )
    reconciler = E03PolicyReconciler(coordinator=coord)
    registry = PolicyReconciliationRegistry()
    registry.register(DEVEN_E03_CONSUMER, reconciler)

    event = GrievancePolicyChangedEvent(
        event_id=uuid4(),
        grievance_id=gid,
        previous_policy_version="V1",
        policy_version="V2",
        previous_policy_revision="rev-1",
        policy_revision="rev-2",
        previous_department_id="D001",
        effective_department_id="D002",
        effective_deadline=datetime(2026, 6, 15, tzinfo=UTC),
        routing_changed=True,
        deadline_changed=False,
        review_changed=False,
        follow_up_required=False,
        occurred_at=datetime(2026, 6, 1, tzinfo=UTC),
    )

    hook = registry.get(DEVEN_E03_CONSUMER)
    assert hook is not None
    hook.on_grievance_policy_changed(event)
    hook.on_grievance_policy_changed(event)  # duplicate event_id ignored

    snap = coord.get_task("T-REC-1")
    assert snap.human_intervention_required is True
    assert snap.department_id == "D001"  # NEVER blindly transferred
    assert snap.status == TaskStatus.READY  # NEVER auto-completed/cancelled
    flagged_events = [
        e for e in coord.get_audit_events(task_id="T-REC-1")
        if e.event_type == "POLICY_ROUTING_CHANGE_FLAGGED"
    ]
    assert len(flagged_events) == 1


# ---------------------------------------------------------------------------
# FastAPI HTTP & OpenAPI verification
# ---------------------------------------------------------------------------


def test_e03_openapi_and_auth_boundaries(monkeypatch: pytest.MonkeyPatch) -> None:
    def _fake_db():
        yield MagicMock()

    prev = dict(app.dependency_overrides)
    app.dependency_overrides[get_reference_db] = _fake_db
    app.dependency_overrides[get_writable_db] = _fake_db
    app.dependency_overrides[get_identity_repository] = lambda: MagicMock()
    try:
        client = TestClient(app)
        spec = client.get("/openapi.json")
        assert spec.status_code == 200
        paths = spec.json()["paths"]
        assert "/api/v1/staff/grievances/{grievance_id}/tasks" in paths
        assert "/api/v1/staff/tasks/{task_id}/transfer" in paths
        assert "/api/v1/staff/tasks/{task_id}/senior-reassign" in paths
        get_board = paths["/api/v1/staff/grievances/{grievance_id}/tasks"]["get"]
        assert {"HTTPBearer": []} in get_board.get("security", [])

        # Unauthenticated rejected with 401
        gid = uuid4()
        assert client.get(f"/api/v1/staff/grievances/{gid}/tasks").status_code == 401

        # Citizen rejected with 403
        app.dependency_overrides[require_active_user] = _citizen
        assert client.get(f"/api/v1/staff/grievances/{gid}/tasks").status_code == 403

        # Authorized staff call succeeds with DI override
        expected = TaskBoardResponse(
            grievance_id=gid,
            ready_tasks=(),
            blocked_tasks=(),
            in_progress_tasks=(),
            completed_tasks=(),
            escalated_tasks=(),
            closure_gate=GrievanceClosureGateResponse(
                grievance_id=gid,
                can_close=True,
                blocking_task_ids=(),
                incomplete_required_count=0,
                total_required_count=0,
                reason="No linked departmental tasks blocking closure.",
            ),
        )
        from backend.app.api.v1 import department_tasks as dt_router

        monkeypatch.setattr(
            dt_router.DepartmentCoordinationService,
            "get_task_board",
            lambda self, user, grievance_id: expected,
        )
        app.dependency_overrides[require_active_user] = _admin
        resp = client.get(f"/api/v1/staff/grievances/{gid}/tasks")
        assert resp.status_code == 200
        assert resp.json()["closure_gate"]["can_close"] is True
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(prev)


# ---------------------------------------------------------------------------
# Static SQL contract check for Migration 014 / rollback / verification
# ---------------------------------------------------------------------------


def test_migration_014_sql_security_invariants() -> None:
    root = Path(__file__).resolve().parents[2]
    mig = (root / "scripts/sql/migrations/014_department_coordination_schema.sql").read_text(
        encoding="utf-8"
    )
    rb = (root / "scripts/sql/rollback/014_department_coordination_schema.sql").read_text(
        encoding="utf-8"
    )
    ver = (root / "scripts/sql/verification/extension_03_department_coordination.sql").read_text(
        encoding="utf-8"
    )

    for tbl in (
        "grievance_department_tasks",
        "task_dependencies",
        "task_progress_entries",
        "task_transfer_history",
        "task_audit_events",
        "task_policy_reconciliations",
    ):
        assert f"app.{tbl}" in mig
        assert f"app.{tbl}" in rb
        assert tbl in ver

    assert "ENABLE ROW LEVEL SECURITY" in mig
    assert "FORCE ROW LEVEL SECURITY" in mig
    assert "SECURITY INVOKER" in mig
    assert "SET search_path = pg_catalog" in mig
    assert "REVOKE ALL ON TABLE" in mig
    assert "app.allow_department_coordination_rollback" in rb
    rb_code = "\n".join(
        line for line in rb.splitlines() if not line.lstrip().startswith("--")
    )
    assert "CASCADE" not in rb_code.upper()
    assert "BEGIN TRANSACTION READ ONLY" in ver


# ---------------------------------------------------------------------------
# FIX-06, FIX-07, FIX-09 Offline Hardening Regression Tests
# ---------------------------------------------------------------------------


def test_fix06_task_transfer_request_rejects_client_supplied_senior_department() -> None:
    """FIX-06: Client cannot control escalation authority by supplying senior_department_id."""
    from pydantic import ValidationError
    from backend.app.schemas.department_coordination import TaskTransferRequest

    with pytest.raises(ValidationError):
        TaskTransferRequest(
            to_department_id="D002",
            reason="Legitimate transfer",
            new_owner_user_id=uuid4(),
            senior_department_id="D001",  # type: ignore[call-arg]
        )


def test_fix07_meaningful_progress_rejects_trivial_and_repeated_phrases() -> None:
    """FIX-07: Trivial boilerplate phrases cannot bypass hand-off loop detection."""
    from backend.app.services.department_coordination import (
        _is_trivial_progress_note,
        _normalize_progress_text,
    )

    for trivial in (
        "Please check again",
        "please check again!!!",
        "forwarded",
        "recheck",
        "same as before",
        "not our department",
    ):
        assert _is_trivial_progress_note(_normalize_progress_text(trivial)) is True

    real_milestone = "Replaced 150mm main valve flange and verified zero leakage at 4 bar"
    assert _is_trivial_progress_note(_normalize_progress_text(real_milestone)) is False


def test_fix09_e03_policy_reconciler_raises_when_schema_unavailable_instead_of_silent_complete() -> None:
    """FIX-09: E03PolicyReconciler must never silently complete when E03 tables are absent."""
    from contextlib import contextmanager
    from backend.app.services import e03_policy_reconciler as rec_mod

    class _MissingSchemaRepo:
        def __init__(self, _session) -> None:
            pass

        def tables_present(self) -> bool:
            return False

    orig_repo = rec_mod.DepartmentTaskRepository
    rec_mod.DepartmentTaskRepository = _MissingSchemaRepo  # type: ignore[assignment]
    try:
        @contextmanager
        def _opener():
            yield object()

        hook = E03PolicyReconciler(open_writable_session=_opener)
        event = GrievancePolicyChangedEvent(
            event_id=uuid4(),
            grievance_id=uuid4(),
            previous_policy_version="V1",
            policy_version="V2",
            previous_policy_revision="rev-1",
            policy_revision="rev-2",
            previous_department_id="D002",
            effective_department_id="D008",
            effective_deadline=datetime(2026, 6, 20, tzinfo=UTC),
            routing_changed=True,
            deadline_changed=False,
            review_changed=False,
            follow_up_required=False,
            occurred_at=datetime(2026, 6, 1, tzinfo=UTC),
        )
        with pytest.raises(RuntimeError, match="unavailable"):
            hook.on_grievance_policy_changed(event)
    finally:
        rec_mod.DepartmentTaskRepository = orig_repo


def test_progress_defaults_to_note_and_requires_trustworthy_verification() -> None:
    """Ordinary progress defaults to NOTE; officer text milestones alone never reset loop progress_count."""
    from backend.app.models.department_coordination import GrievanceDepartmentTask
    from backend.app.schemas.department_coordination import TaskProgressCreateRequest
    from backend.app.services.department_coordination import DepartmentCoordinationService

    req = TaskProgressCreateRequest(summary="Site visited and photographed valve area")
    assert req.progress_kind == "NOTE"

    gid = uuid4()
    tid = uuid4()
    off_uid = uuid4()
    sup_uid = uuid4()
    officer = AuthenticatedUserContext(
        user_id=off_uid,
        display_name="Water Officer",
        platform_role=PlatformRole.STAFF,
        preferred_language=PreferredLanguage.ENGLISH,
        is_active=True,
        department_memberships=(
            DepartmentMembershipSummary(department_id="D002", department_role=DepartmentRole.OFFICER),
        ),
    )
    supervisor = AuthenticatedUserContext(
        user_id=sup_uid,
        display_name="Water Supervisor",
        platform_role=PlatformRole.STAFF,
        preferred_language=PreferredLanguage.ENGLISH,
        is_active=True,
        department_memberships=(
            DepartmentMembershipSummary(department_id="D002", department_role=DepartmentRole.SUPERVISOR),
        ),
    )

    now = datetime(2026, 6, 1, tzinfo=UTC)
    task_obj = GrievanceDepartmentTask(
        id=tid,
        task_key="TSK-01",
        grievance_id=gid,
        title_redacted="Repair water main",
        department_id="D002",
        owner_user_id=off_uid,
        owner_role="OFFICER",
        deadline_at=datetime(2026, 6, 15, tzinfo=UTC),
        is_required=True,
        status="IN_PROGRESS",
        transfers_locked=False,
        human_intervention_required=False,
        progress_count=0,
        transfer_leg_sequence=0,
        version=1,
        created_at=now,
        updated_at=now,
    )

    audit_metas: list[dict] = []

    repo = MagicMock()
    repo.tables_present.return_value = True
    repo.get_task.return_value = task_obj
    repo.lock_grievance_for_update.return_value = SimpleNamespace(
        id=gid, tracking_number="NS-2026-0001", department_id="D002", is_sensitive=False, identity_hiding=False
    )
    repo.lock_tasks_for_grievance.return_value = [task_obj]
    repo.get_dependencies_map.return_value = {}
    repo.list_progress_summaries.return_value = []
    repo.get_active_staff_actor.side_effect = lambda uid, dept: SimpleNamespace(
        user_id=uid,
        profile_active=True,
        platform_role="STAFF",
        membership_active=True,
        department_role="SUPERVISOR" if uid == sup_uid else "OFFICER",
    )

    def _capture_audit(rec):
        if getattr(rec, "event_type", None) == "TASK_PROGRESS_RECORDED":
            audit_metas.append(dict(rec.metadata_json or {}))
        return rec

    repo.add_and_flush.side_effect = _capture_audit
    svc = DepartmentCoordinationService(MagicMock())
    svc._repo = repo

    # 1. Officer default NOTE -> not verified, progress_count stays 0
    svc.record_progress(officer, tid, TaskProgressCreateRequest(summary="Visited site and spoke to residents"))
    assert task_obj.progress_count == 0
    assert audit_metas[-1]["meaningful_progress_verified"] is False

    # 2. Officer self-asserted MILESTONE without evidence -> not verified, progress_count stays 0
    svc.record_progress(
        officer,
        tid,
        TaskProgressCreateRequest(
            summary="Replaced 150mm main valve flange and tested pressure",
            progress_kind="MILESTONE",
        ),
    )
    assert task_obj.progress_count == 0
    assert audit_metas[-1]["meaningful_progress_verified"] is False

    # 3. Supervisor-verified non-trivial MILESTONE -> verified, progress_count increments to 1
    svc.record_progress(
        supervisor,
        tid,
        TaskProgressCreateRequest(
            summary="Field supervisor verified 150mm flange replacement at 4 bar pressure",
            progress_kind="MILESTONE",
        ),
    )
    assert task_obj.progress_count == 1
    assert audit_metas[-1]["meaningful_progress_verified"] is True


def test_fix02_authoritative_departmental_evidence_validation_matrix() -> None:
    """FIX-02: Citizen evidence, stale pre-transfer evidence, unauthorized uploaders, bad states, and reused hashes are rejected."""
    from datetime import timedelta
    from backend.app.models.department_coordination import (
        GrievanceDepartmentTask,
        TaskTransferHistory,
    )
    from backend.app.repositories.department_coordination import ProgressEvidenceRecord
    from backend.app.schemas.department_coordination import (
        TaskProgressCreateRequest,
        TaskTransferRequest,
    )
    from backend.app.services.department_coordination import DepartmentCoordinationService
    from backend.app.services.exceptions import ServiceValidationError

    gid = uuid4()
    other_gid = uuid4()
    tid = uuid4()
    off_d005_uid = uuid4()
    off_d002_uid = uuid4()
    cit_uid = uuid4()
    t0 = datetime(2026, 6, 1, 8, 0, tzinfo=UTC)
    t_transfer = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    t_after = datetime(2026, 6, 1, 14, 0, tzinfo=UTC)

    task_obj = GrievanceDepartmentTask(
        id=tid,
        task_key="TSK-EV",
        grievance_id=gid,
        title_redacted="Inspect electrical pole",
        department_id="D005",
        owner_user_id=off_d005_uid,
        owner_role="OFFICER",
        deadline_at=datetime(2026, 6, 15, tzinfo=UTC),
        is_required=True,
        status="IN_PROGRESS",
        transfers_locked=False,
        human_intervention_required=False,
        progress_count=0,
        progress_count_at_last_hop=0,
        transfer_leg_sequence=0,
        version=2,
        created_at=t0,
        updated_at=t_after + timedelta(hours=5),  # Deliberately newer updated_at must NOT be used as boundary
    )
    transfer_rec = TaskTransferHistory(
        id=uuid4(),
        task_id=tid,
        grievance_id=gid,
        sequence_no=1,
        transfer_leg=0,
        entry_type="TRANSFER",
        from_department_id="D002",
        to_department_id="D005",
        actor_user_id=off_d002_uid,
        actor_role="OFFICER",
        reason_redacted="Hand off to electricity",
        meaningful_progress_verified=False,
        progress_evidence_attachment_id=None,
        progress_fingerprint="fp-1",
        blocked=False,
        loop_detected=False,
        loop_path_json=None,
        occurred_at=t_transfer,
    )

    off_d005 = AuthenticatedUserContext(
        user_id=off_d005_uid,
        display_name="Electricity Officer",
        platform_role=PlatformRole.STAFF,
        preferred_language=PreferredLanguage.ENGLISH,
        is_active=True,
        department_memberships=(
            DepartmentMembershipSummary(department_id="D005", department_role=DepartmentRole.OFFICER),
        ),
    )

    def _ev(**overrides) -> ProgressEvidenceRecord:
        base = dict(
            id=uuid4(),
            grievance_id=gid,
            uploaded_by=off_d005_uid,
            evidence_type="OFFICER_RESOLUTION",
            upload_status="READY",
            storage_object_written=True,
            thumbnail_object_written=True,
            content_sha256="a" * 64,
            created_at=t_after,
            finalized_at=t_after,
            deleted_at=None,
            assignment_id=None,
            assignment_department_id=None,
        )
        base.update(overrides)
        return ProgressEvidenceRecord(**base)

    def _make_svc(ev_rec: ProgressEvidenceRecord | None, *, used_ids=None, used_shas=None):
        repo = MagicMock()
        repo.tables_present.return_value = True
        repo.get_task.return_value = task_obj
        repo.lock_grievance_for_update.return_value = SimpleNamespace(
            id=gid, tracking_number="NS-2026-0002", department_id="D002", is_sensitive=False, identity_hiding=False
        )
        repo.lock_tasks_for_grievance.return_value = [task_obj]
        repo.get_dependencies_map.return_value = {}
        repo.department_exists.return_value = True
        repo.list_transfer_history.return_value = [transfer_rec]
        repo.list_progress_summaries.return_value = []
        repo.get_evidence_attachment_record.return_value = ev_rec
        repo.list_grievance_progress_evidence_ids.return_value = set(used_ids or ())
        repo.list_grievance_used_evidence_sha256s.return_value = set(used_shas or ())
        repo.get_next_transfer_sequence.return_value = 2

        def _staff_actor(uid, dept):
            if uid == off_d005_uid and dept == "D005":
                return SimpleNamespace(
                    user_id=uid, profile_active=True, platform_role="STAFF",
                    membership_active=True, department_role="OFFICER",
                )
            if uid == off_d002_uid and dept == "D002":
                return SimpleNamespace(
                    user_id=uid, profile_active=True, platform_role="STAFF",
                    membership_active=True, department_role="OFFICER",
                )
            return SimpleNamespace(
                user_id=uid, profile_active=True, platform_role="CITIZEN" if uid == cit_uid else "STAFF",
                membership_active=False, department_role=None,
            )

        repo.get_active_staff_actor.side_effect = _staff_actor
        repo.add_and_flush.side_effect = lambda rec: rec
        svc = DepartmentCoordinationService(MagicMock())
        svc._repo = repo
        return svc

    reused_id = uuid4()
    reused_sha = "b" * 64
    invalid_cases = [
        ("missing", None, (), ()),
        ("CITIZEN_INITIAL", _ev(evidence_type="CITIZEN_INITIAL", uploaded_by=cit_uid), (), ()),
        ("CITIZEN_ADDITIONAL", _ev(evidence_type="CITIZEN_ADDITIONAL", uploaded_by=cit_uid), (), ()),
        ("CITIZEN_DISPUTE", _ev(evidence_type="CITIZEN_DISPUTE", uploaded_by=cit_uid), (), ()),
        ("CITIZEN_REOPEN", _ev(evidence_type="CITIZEN_REOPEN", uploaded_by=cit_uid), (), ()),
        ("other_grievance", _ev(grievance_id=other_gid), (), ()),
        ("wrong_dept_uploader", _ev(uploaded_by=off_d002_uid), (), ()),
        ("wrong_dept_assignment", _ev(assignment_id=uuid4(), assignment_department_id="D002"), (), ()),
        ("deleted", _ev(deleted_at=t_after), (), ()),
        ("pending", _ev(upload_status="PENDING"), (), ()),
        ("failed", _ev(upload_status="FAILED"), (), ()),
        ("unwritten_storage", _ev(storage_object_written=False), (), ()),
        ("predates_transfer", _ev(created_at=t_transfer - timedelta(minutes=5), finalized_at=t_transfer - timedelta(minutes=1)), (), ()),
        ("reused_id", _ev(id=reused_id), (reused_id,), ()),
        ("reused_sha", _ev(content_sha256=reused_sha), (), (reused_sha,)),
    ]

    for label, ev_rec, u_ids, u_shas in invalid_cases:
        svc = _make_svc(ev_rec, used_ids=u_ids, used_shas=u_shas)
        target_id = ev_rec.id if ev_rec is not None else uuid4()
        with pytest.raises(ServiceValidationError, match="."):
            svc.record_progress(
                off_d005,
                tid,
                TaskProgressCreateRequest(summary=f"Attempting {label}", evidence_attachment_id=target_id),
            )
        with pytest.raises(ServiceValidationError, match="."):
            svc.transfer_task(
                off_d005,
                tid,
                TaskTransferRequest(
                    to_department_id="D002",
                    reason=f"Attempting transfer with {label}",
                    new_owner_user_id=off_d002_uid,
                    progress_evidence_attachment_id=target_id,
                ),
            )
        assert task_obj.progress_count == 0

    # Valid new departmental evidence created & finalized after transfer boundary succeeds
    valid_ev = _ev(content_sha256="c" * 64)
    svc_ok = _make_svc(valid_ev)
    svc_ok.record_progress(
        off_d005,
        tid,
        TaskProgressCreateRequest(
            summary="Replaced damaged streetlight feeder fuse and logged photo",
            evidence_attachment_id=valid_ev.id,
        ),
    )
    assert task_obj.progress_count == 1
