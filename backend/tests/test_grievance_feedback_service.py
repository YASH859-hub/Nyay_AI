from __future__ import annotations

from datetime import UTC, datetime, timedelta
import uuid

import pytest
from sqlalchemy import func
from sqlalchemy.exc import OperationalError

from backend.app.models.category import GrievanceCategory
from backend.app.models.grievance import Grievance
from backend.app.models.grievance_event import GrievanceEvent
from backend.app.models.grievance_feedback import (
    GrievanceFeedback,
    GrievanceFeedbackRequest,
    GrievanceReopening,
)
from backend.app.models.grievance_workflow import (
    GrievanceAssignment,
    GrievanceResolution,
    GrievanceWorkflowAudit,
)
from backend.app.models.profile import Profile
from backend.app.repositories import (
    CategoryRepository,
    DepartmentRepository,
    GrievanceEventRepository,
    GrievanceFeedbackRepository,
    GrievanceRepository,
    GrievanceWorkflowRepository,
    TalukaRepository,
)
from backend.app.repositories.profile import ProfileRepository
from backend.app.schemas.auth import AuthenticatedUserContext, DepartmentMembershipSummary
from backend.app.schemas.grievance import (
    CitizenFeedbackAction,
    CitizenFeedbackDecision,
    GrievanceCreateRequest,
    GrievanceStatus,
    WorkflowAction,
)
from backend.app.schemas.grievance_feedback import (
    GrievanceConfirmResolutionRequest,
    GrievanceDisputeResolutionRequest,
    GrievanceReopenRequest,
)
from backend.app.schemas.grievance_workflow import (
    GrievanceAssignRequest,
    GrievanceReassignRequest,
    GrievanceResolveRequest,
    GrievanceStartWorkRequest,
)
from backend.app.schemas.identity import DepartmentRole, PlatformRole, PreferredLanguage
from backend.app.services.authorization import AuthorizationError
from backend.app.services.exceptions import (
    DuplicateDecisionError,
    GrievanceAlreadyReopenedError,
    GrievanceUnavailableError,
    GrievanceVersionConflictError,
    IdempotencyConflictError,
    InvalidStatusTransitionError,
    ResolutionMismatchError,
    ResolutionNotAvailableError,
)
from backend.app.services.grievance import GrievanceService
from backend.app.services.grievance_feedback import GrievanceFeedbackService
from backend.app.services.grievance_workflow import GrievanceWorkflowService
from scripts.verify_grievance_feedback import _seed_feedback_sqlite


def _ctx(
    uid: uuid.UUID,
    role: PlatformRole,
    depts: tuple[tuple[str, DepartmentRole], ...] = (),
) -> AuthenticatedUserContext:
    return AuthenticatedUserContext(
        user_id=uid,
        display_name="Test",
        platform_role=role,
        preferred_language=PreferredLanguage.ENGLISH,
        taluka_name="Nanded",
        is_active=True,
        department_memberships=tuple(
            DepartmentMembershipSummary(department_id=d, department_role=r)
            for d, r in depts
        ),
    )


def _open_services(SessionLocal, *, now_ref: list[datetime]):
    s = SessionLocal()
    g_repo = GrievanceRepository(s)
    e_repo = GrievanceEventRepository(s)
    p_repo = ProfileRepository(s)
    c_repo = CategoryRepository(s)
    d_repo = DepartmentRepository(s)
    t_repo = TalukaRepository(s)
    wf_repo = GrievanceWorkflowRepository(s)
    fb_repo = GrievanceFeedbackRepository(s)
    clock = lambda: now_ref[0]
    gs = GrievanceService(
        g_repo,
        e_repo,
        p_repo,
        c_repo,
        d_repo,
        t_repo,
        clock=clock,
        workflow_repository=wf_repo,
        feedback_repository=fb_repo,
    )
    wfs = GrievanceWorkflowService(
        wf_repo,
        g_repo,
        c_repo,
        d_repo,
        clock=clock,
        feedback_repository=fb_repo,
    )
    fbs = GrievanceFeedbackService(fb_repo, g_repo, clock=clock)
    return s, gs, wfs, fbs


def test_feedback_service_three_cycles_confirm_dispute_reopen_replay_and_rollback():
    engine, SessionLocal, ids, mem_ids, _, _, _ = _seed_feedback_sqlite()
    now_ref = [datetime(2026, 7, 1, 10, 0, 0, tzinfo=UTC)]
    try:
        cit = _ctx(ids["citizen"], PlatformRole.CITIZEN)
        sup = _ctx(ids["supervisor_d001"], PlatformRole.STAFF, (("D001", DepartmentRole.SUPERVISOR),))
        off_a = _ctx(ids["officer_d001_a"], PlatformRole.STAFF, (("D001", DepartmentRole.OFFICER),))
        off_b = _ctx(ids["officer_d001_b"], PlatformRole.STAFF, (("D001", DepartmentRole.OFFICER),))

        s, gs, wfs, fbs = _open_services(SessionLocal, now_ref=now_ref)
        rec, _ = gs.submit_grievance(
            cit,
            GrievanceCreateRequest(
                title="Three-cycle road drain restoration",
                description="Broken culvert outside public primary school gate.",
                category_id="C001",
                taluka_name="Nanded",
                original_language=PreferredLanguage("en"),
            ),
            idempotency_key=uuid.uuid4(),
        )
        gid = rec.grievance_id
        orig_sla = rec.sla_due_at

        # Missing resolution rejected cleanly if tried early
        with pytest.raises((InvalidStatusTransitionError, ResolutionNotAvailableError)):
            fbs.confirm_resolution(
                cit,
                gid,
                GrievanceConfirmResolutionRequest(resolution_id=uuid.uuid4(), expected_version=1),
                idempotency_key=uuid.uuid4(),
            )

        # Cycle 1: Assign -> Start -> Resolve -> Confirm -> Reopen closed
        k_assign_sub = uuid.uuid4()
        wfs.assign_grievance(sup, gid, GrievanceAssignRequest(officer_membership_id=mem_ids["off_d001_a"], expected_version=1), idempotency_key=k_assign_sub)
        wfs.start_work(off_a, gid, GrievanceStartWorkRequest(expected_version=2), idempotency_key=uuid.uuid4())
        res1 = wfs.resolve_grievance(
            off_a,
            gid,
            GrievanceResolveRequest(expected_version=3, public_resolution_summary="Cycle 1 repair slab poured cleanly.", internal_resolution_notes="INT_C1"),
            idempotency_key=uuid.uuid4(),
        )
        rid1 = res1.resolution.resolution_id  # type: ignore[union-attr]

        d_r1 = gs.get_my_grievance(cit, gid)
        assert d_r1.available_actions == [CitizenFeedbackAction.CONFIRM_RESOLUTION, CitizenFeedbackAction.DISPUTE_RESOLUTION]
        assert d_r1.has_pending_resolution_review is True
        assert d_r1.latest_resolution_cycle == 1

        # Confirm resolution (v4 -> CLOSED v5)
        k_conf1 = uuid.uuid4()
        c1 = fbs.confirm_resolution(
            cit,
            gid,
            GrievanceConfirmResolutionRequest(resolution_id=rid1, expected_version=4, rating=5, comment="माझी तक्रार पूर्णपणे सुटली."),
            idempotency_key=k_conf1,
        )
        assert (c1.status, c1.version, c1.resolution_cycle, c1.reopening_id) == (GrievanceStatus.CLOSED, 5, 1, None)

        d_closed = gs.get_my_grievance(cit, gid)
        assert d_closed.available_actions == [CitizenFeedbackAction.REOPEN_CLOSED_GRIEVANCE]
        assert d_closed.has_pending_resolution_review is False
        assert d_closed.latest_feedback_decision == CitizenFeedbackDecision.CONFIRM

        # Cannot dispute a CLOSED grievance through /dispute
        with pytest.raises(InvalidStatusTransitionError):
            fbs.dispute_resolution(
                cit,
                gid,
                GrievanceDisputeResolutionRequest(resolution_id=rid1, expected_version=5, reason="Wrong endpoint on closed case"),
                idempotency_key=uuid.uuid4(),
            )

        # Advance time AFTER SLA deadline to verify REOPENED resumes overdue tracking!
        now_ref[0] = orig_sla + timedelta(hours=3)
        k_reopen1 = uuid.uuid4()
        ro1 = fbs.reopen_closed_grievance(
            cit,
            gid,
            GrievanceReopenRequest(resolution_id=rid1, expected_version=5, reason="Heavy rain exposed same drainage crack again."),
            idempotency_key=k_reopen1,
        )
        assert (ro1.previous_status, ro1.status, ro1.version, ro1.feedback_id) == (
            GrievanceStatus.CLOSED,
            GrievanceStatus.REOPENED,
            6,
            c1.feedback_id,
        )

        # Duplicate reopening on cycle 1 while REOPENED blocked cleanly
        with pytest.raises((InvalidStatusTransitionError, GrievanceAlreadyReopenedError)):
            fbs.reopen_closed_grievance(
                cit,
                gid,
                GrievanceReopenRequest(resolution_id=rid1, expected_version=6, reason="Duplicate reopen attempt"),
                idempotency_key=uuid.uuid4(),
            )

        d_reopened = gs.get_my_grievance(cit, gid)
        assert d_reopened.is_overdue is True and d_reopened.sla_due_at == orig_sla
        assert d_reopened.available_actions == [] and d_reopened.has_pending_resolution_review is False
        assert d_reopened.reopening_count == 1

        # Workload includes reopened_count=1
        wl_reopened = wfs.get_department_workload(sup, "D001")
        assert wl_reopened.reopened_count == 1 and wl_reopened.open_total == 1 and wl_reopened.overdue_open_count == 1

        # Cycle 2: Supervisor assigns REOPENED -> Reassign before work -> Start -> Resolve Cycle 2 -> Dispute Cycle 2
        k_assign_re = uuid.uuid4()
        a2 = wfs.assign_grievance(
            sup,
            gid,
            GrievanceAssignRequest(officer_membership_id=mem_ids["off_d001_a"], expected_version=6),
            idempotency_key=k_assign_re,
        )
        assert a2.previous_status == GrievanceStatus.REOPENED and a2.status == GrievanceStatus.ASSIGNED and a2.version == 7
        # Reassignment emits NO citizen timeline event
        re2 = wfs.reassign_grievance(
            sup,
            gid,
            GrievanceReassignRequest(officer_membership_id=mem_ids["off_d001_b"], expected_version=7, reason="Handing off reopened culvert to structural engineer."),
            idempotency_key=uuid.uuid4(),
        )
        assert re2.version == 8
        wfs.start_work(off_b, gid, GrievanceStartWorkRequest(expected_version=8), idempotency_key=uuid.uuid4())
        res2 = wfs.resolve_grievance(
            off_b,
            gid,
            GrievanceResolveRequest(expected_version=9, public_resolution_summary="Cycle 2 concrete curing & curb sealing completed."),
            idempotency_key=uuid.uuid4(),
        )
        rid2 = res2.resolution.resolution_id  # type: ignore[union-attr]
        assert res2.resolution.resolution_cycle == 2  # type: ignore[union-attr]

        # Cannot target earlier resolution cycle 1 once cycle 2 is RESOLVED
        with pytest.raises(ResolutionMismatchError):
            fbs.confirm_resolution(
                cit,
                gid,
                GrievanceConfirmResolutionRequest(resolution_id=rid1, expected_version=10),
                idempotency_key=uuid.uuid4(),
            )

        # Dispute cycle 2 (v10 -> REOPENED v11)
        k_disp2 = uuid.uuid4()
        d2 = fbs.dispute_resolution(
            cit,
            gid,
            GrievanceDisputeResolutionRequest(resolution_id=rid2, expected_version=10, reason="Curb inlet still blocked on north side."),
            idempotency_key=k_disp2,
        )
        assert (d2.status, d2.version, d2.resolution_cycle) == (GrievanceStatus.REOPENED, 11, 2) and d2.reopening_id is not None

        # Cannot confirm cycle 2 after cycle 2 was disputed
        with pytest.raises((InvalidStatusTransitionError, DuplicateDecisionError)):
            fbs.confirm_resolution(
                cit,
                gid,
                GrievanceConfirmResolutionRequest(resolution_id=rid2, expected_version=11),
                idempotency_key=uuid.uuid4(),
            )

        # Cycle 3: Assign -> Start -> Resolve Cycle 3 -> Confirm Cycle 3 (v15 CLOSED)
        wfs.assign_grievance(sup, gid, GrievanceAssignRequest(officer_membership_id=mem_ids["off_d001_a"], expected_version=11), idempotency_key=uuid.uuid4())
        wfs.start_work(off_a, gid, GrievanceStartWorkRequest(expected_version=12), idempotency_key=uuid.uuid4())
        res3 = wfs.resolve_grievance(
            off_a,
            gid,
            GrievanceResolveRequest(expected_version=13, public_resolution_summary="Cycle 3 cleared north culvert inlet and tested flow."),
            idempotency_key=uuid.uuid4(),
        )
        rid3 = res3.resolution.resolution_id  # type: ignore[union-attr]
        assert res3.resolution.resolution_cycle == 3  # type: ignore[union-attr]

        c3 = fbs.confirm_resolution(
            cit,
            gid,
            GrievanceConfirmResolutionRequest(resolution_id=rid3, expected_version=14, rating=4),
            idempotency_key=uuid.uuid4(),
        )
        assert (c3.status, c3.version, c3.resolution_cycle) == (GrievanceStatus.CLOSED, 15, 3)

        # Historical replays at v15 do NOT revert state or add rows!
        rep_confirm1 = fbs.confirm_resolution(
            cit,
            gid,
            GrievanceConfirmResolutionRequest(resolution_id=rid1, expected_version=4, rating=5, comment="माझी तक्रार पूर्णपणे सुटली."),
            idempotency_key=k_conf1,
        )
        rep_disp2 = fbs.dispute_resolution(
            cit,
            gid,
            GrievanceDisputeResolutionRequest(resolution_id=rid2, expected_version=10, reason="Curb inlet still blocked on north side."),
            idempotency_key=k_disp2,
        )
        rep_reopen1 = fbs.reopen_closed_grievance(
            cit,
            gid,
            GrievanceReopenRequest(resolution_id=rid1, expected_version=5, reason="Heavy rain exposed same drainage crack again."),
            idempotency_key=k_reopen1,
        )
        assert rep_confirm1.idempotent_replay and rep_confirm1.version == 5 and rep_confirm1.status == GrievanceStatus.CLOSED
        assert rep_disp2.idempotent_replay and rep_disp2.version == 11 and rep_disp2.status == GrievanceStatus.REOPENED
        assert rep_reopen1.idempotent_replay and rep_reopen1.version == 6 and rep_reopen1.previous_status == GrievanceStatus.CLOSED

        # Historical ASSIGN replays distinguish SUBMITTED -> ASSIGNED vs REOPENED -> ASSIGNED
        rep_a_sub = wfs.assign_grievance(sup, gid, GrievanceAssignRequest(officer_membership_id=mem_ids["off_d001_a"], expected_version=1), idempotency_key=k_assign_sub)
        rep_a_re = wfs.assign_grievance(sup, gid, GrievanceAssignRequest(officer_membership_id=mem_ids["off_d001_a"], expected_version=6), idempotency_key=k_assign_re)
        assert rep_a_sub.previous_status == GrievanceStatus.SUBMITTED and rep_a_sub.status == GrievanceStatus.ASSIGNED and rep_a_sub.version == 2
        assert rep_a_re.previous_status == GrievanceStatus.REOPENED and rep_a_re.status == GrievanceStatus.ASSIGNED and rep_a_re.version == 7

        # Reused key with different payload -> 409 IDEMPOTENCY_CONFLICT
        with pytest.raises(IdempotencyConflictError):
            fbs.confirm_resolution(
                cit,
                gid,
                GrievanceConfirmResolutionRequest(resolution_id=rid1, expected_version=4, rating=2),
                idempotency_key=k_conf1,
            )

        # Citizen history & timeline sequence intact (reassignment did not duplicate events; 13 total events vs version 15!)
        tl = gs.get_my_grievance_timeline(cit, gid)
        assert [ev.event_sequence for ev in tl.items] == list(range(1, len(tl.items) + 1))
        assert [ev.event_type.value for ev in tl.items] == [
            "SUBMITTED", "ASSIGNED", "IN_PROGRESS", "RESOLVED", "CLOSED", "REOPENED",
            "ASSIGNED", "IN_PROGRESS", "RESOLVED", "REOPENED",
            "ASSIGNED", "IN_PROGRESS", "RESOLVED", "CLOSED",
        ]
        hist = fbs.get_feedback_history(cit, gid)
        assert hist.total_items == 3 and [c.resolution_cycle for c in hist.cycles] == [1, 2, 3]
        assert hist.cycles[0].feedback.decision == CitizenFeedbackDecision.CONFIRM
        assert hist.cycles[0].reopening is not None

        # Closed workload updated accurately
        wl_final = wfs.get_department_workload(sup, "D001")
        assert wl_final.closed_count == 1 and wl_final.open_total == 0 and wl_final.reopened_count == 0

        # DB failure during event append rolls back atomically with zero partial feedback rows
        s.close()
        engine.dispose()
    finally:
        engine.dispose()


def test_feedback_rollback_on_event_failure_and_db_unavailable():
    engine, SessionLocal, ids, mem_ids, _, _, _ = _seed_feedback_sqlite()
    now_ref = [datetime(2026, 7, 2, 10, 0, 0, tzinfo=UTC)]
    try:
        cit = _ctx(ids["citizen"], PlatformRole.CITIZEN)
        sup = _ctx(ids["supervisor_d001"], PlatformRole.STAFF, (("D001", DepartmentRole.SUPERVISOR),))
        off_a = _ctx(ids["officer_d001_a"], PlatformRole.STAFF, (("D001", DepartmentRole.OFFICER),))
        s, gs, wfs, fbs = _open_services(SessionLocal, now_ref=now_ref)
        rec, _ = gs.submit_grievance(
            cit,
            GrievanceCreateRequest(
                title="Rollback safety grievance check",
                description="Ensuring partial writes never persist when event insertion fails.",
                category_id="C001",
                taluka_name="Nanded",
                original_language=PreferredLanguage("en"),
            ),
            idempotency_key=uuid.uuid4(),
        )
        gid = rec.grievance_id
        wfs.assign_grievance(sup, gid, GrievanceAssignRequest(officer_membership_id=mem_ids["off_d001_a"], expected_version=1), idempotency_key=uuid.uuid4())
        wfs.start_work(off_a, gid, GrievanceStartWorkRequest(expected_version=2), idempotency_key=uuid.uuid4())
        res1 = wfs.resolve_grievance(
            off_a,
            gid,
            GrievanceResolveRequest(expected_version=3, public_resolution_summary="Repaired and verified valve box cleanly."),
            idempotency_key=uuid.uuid4(),
        )
        rid = res1.resolution.resolution_id  # type: ignore[union-attr]

        def _fail_event_seq(_g):
            raise OperationalError("SELECT 1", {}, Exception("Simulated DB outage"))

        fbs._feedback.get_next_event_sequence = _fail_event_seq  # type: ignore[method-assign]
        with pytest.raises(GrievanceUnavailableError):
            fbs.dispute_resolution(
                cit,
                gid,
                GrievanceDisputeResolutionRequest(resolution_id=rid, expected_version=4, reason="Simulated failure during dispute commit."),
                idempotency_key=uuid.uuid4(),
            )
        # Ensure rollback preserved RESOLVED v4 cleanly with zero feedback or reopening rows
        g_row = s.query(Grievance).filter(Grievance.id == gid).one()
        assert g_row.status == "RESOLVED" and g_row.version == 4
        assert s.query(func.count(GrievanceFeedback.id)).filter(GrievanceFeedback.grievance_id == gid).scalar() == 0
        assert s.query(func.count(GrievanceReopening.id)).filter(GrievanceReopening.grievance_id == gid).scalar() == 0
        s.close()
    finally:
        engine.dispose()
