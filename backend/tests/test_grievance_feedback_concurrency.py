from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
import os
from threading import Barrier
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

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
from backend.app.schemas.grievance import GrievanceCreateRequest, GrievanceStatus
from backend.app.schemas.grievance_feedback import (
    GrievanceConfirmResolutionRequest,
    GrievanceDisputeResolutionRequest,
    GrievanceReopenRequest,
)
from backend.app.schemas.grievance_workflow import (
    GrievanceAssignRequest,
    GrievanceResolveRequest,
    GrievanceStartWorkRequest,
)
from backend.app.schemas.identity import DepartmentRole, PlatformRole, PreferredLanguage
from backend.app.services.authorization import AuthorizationError
from backend.app.services.exceptions import (
    DuplicateDecisionError,
    GrievanceAlreadyReopenedError,
    GrievanceVersionConflictError,
    IdempotencyConflictError,
    InvalidStatusTransitionError,
    ResolutionMismatchError,
)
from backend.app.services.grievance import GrievanceService
from backend.app.services.grievance_feedback import GrievanceFeedbackService
from backend.app.services.grievance_workflow import GrievanceWorkflowService
from backend.tests.grievance_feedback_db_support import (
    capture_feedback_db_fingerprint,
    cleanup_isolated_grievance_database,
    provision_isolated_feedback_database,
    validate_disposable_grievance_bootstrap,
)

pytestmark = pytest.mark.integration
_BARRIER_TIMEOUT = 10.0


@pytest.fixture(scope="module")
def isolated_fb_concurrency_db():
    if os.getenv("RUN_DB_INTEGRATION_TESTS", "").lower() != "true":
        pytest.skip("Set RUN_DB_INTEGRATION_TESTS=true to run PostgreSQL 5C concurrency tests.")
    bootstrap = validate_disposable_grievance_bootstrap()
    before_parent = capture_feedback_db_fingerprint(bootstrap.engine)
    isolated = provision_isolated_feedback_database(bootstrap, apply_migration_008_flag=True)
    try:
        yield isolated
    finally:
        try:
            cleanup_isolated_grievance_database(bootstrap, isolated)
        finally:
            after_parent = capture_feedback_db_fingerprint(bootstrap.engine)
            bootstrap.engine.dispose()
            assert before_parent == after_parent


def _ctx(uid: uuid.UUID, role: PlatformRole, depts: tuple[tuple[str, DepartmentRole], ...] = ()) -> AuthenticatedUserContext:
    return AuthenticatedUserContext(
        user_id=uid,
        display_name="Race Actor",
        platform_role=role,
        preferred_language=PreferredLanguage.ENGLISH,
        taluka_name="Nanded",
        is_active=True,
        department_memberships=tuple(DepartmentMembershipSummary(department_id=d, department_role=r) for d, r in depts),
    )


def _open(engine):
    s: Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)()
    g_repo = GrievanceRepository(s)
    fb_repo = GrievanceFeedbackRepository(s)
    wf_repo = GrievanceWorkflowRepository(s)
    c_repo = CategoryRepository(s)
    d_repo = DepartmentRepository(s)
    gs = GrievanceService(g_repo, GrievanceEventRepository(s), ProfileRepository(s), c_repo, d_repo, TalukaRepository(s), workflow_repository=wf_repo, feedback_repository=fb_repo)
    wfs = GrievanceWorkflowService(wf_repo, g_repo, c_repo, d_repo, feedback_repository=fb_repo)
    fbs = GrievanceFeedbackService(fb_repo, g_repo)
    return s, gs, wfs, fbs


def _seed_resolved_case(engine, *, closed: bool = False):
    cit_id, sup_id, off_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    sup_mem, off_mem = uuid.uuid4(), uuid.uuid4()
    with engine.begin() as tx:
        for uid in (cit_id, sup_id, off_id):
            tx.execute(text("INSERT INTO auth.users(id) VALUES (:id)"), {"id": uid})
        for uid, name, role, tal in (
            (cit_id, "Race 5C Cit", "CITIZEN", "Nanded"),
            (sup_id, "Race 5C Sup", "STAFF", None),
            (off_id, "Race 5C Off", "STAFF", None),
        ):
            tx.execute(
                text("UPDATE app.profiles SET display_name = :n, platform_role = :r, taluka_name = :t, is_active = true WHERE id = :id"),
                {"id": uid, "n": name, "r": role, "t": tal},
            )
        tx.execute(
            text("INSERT INTO app.department_memberships(id, user_id, department_id, department_role, is_active) VALUES (:sm, :s, 'D001', 'SUPERVISOR', true), (:om, :o, 'D001', 'OFFICER', true)"),
            {"sm": sup_mem, "s": sup_id, "om": off_mem, "o": off_id},
        )
    s0, gs0, wfs0, fbs0 = _open(engine)
    cit_ctx = _ctx(cit_id, PlatformRole.CITIZEN)
    sup_ctx = _ctx(sup_id, PlatformRole.STAFF, (("D001", DepartmentRole.SUPERVISOR),))
    off_ctx = _ctx(off_id, PlatformRole.STAFF, (("D001", DepartmentRole.OFFICER),))
    rec, _ = gs0.submit_grievance(
        cit_ctx,
        GrievanceCreateRequest(
            title="Concurrency 5C drain pipe",
            description="Concurrency race verification target complaint.",
            category_id="C001",
            taluka_name="Nanded",
            original_language=PreferredLanguage("en"),
        ),
        idempotency_key=uuid.uuid4(),
    )
    gid = rec.grievance_id
    wfs0.assign_grievance(sup_ctx, gid, GrievanceAssignRequest(officer_membership_id=off_mem, expected_version=1), idempotency_key=uuid.uuid4())
    wfs0.start_work(off_ctx, gid, GrievanceStartWorkRequest(expected_version=2), idempotency_key=uuid.uuid4())
    res = wfs0.resolve_grievance(
        off_ctx,
        gid,
        GrievanceResolveRequest(expected_version=3, public_resolution_summary="Completed synthetic race test repair cleanly."),
        idempotency_key=uuid.uuid4(),
    )
    rid = res.resolution.resolution_id  # type: ignore[union-attr]
    if closed:
        fbs0.confirm_resolution(cit_ctx, gid, GrievanceConfirmResolutionRequest(resolution_id=rid, expected_version=4), idempotency_key=uuid.uuid4())
    s0.close()
    return cit_id, cit_ctx, sup_id, sup_ctx, sup_mem, off_id, off_ctx, off_mem, gid, rid


def test_concurrent_two_confirmations(isolated_fb_concurrency_db):
    _cid, cit_ctx, *_mid, gid, rid = _seed_resolved_case(isolated_fb_concurrency_db.engine)
    barrier = Barrier(2, timeout=_BARRIER_TIMEOUT)

    def _run():
        s, _, _, fbs = _open(isolated_fb_concurrency_db.engine)
        try:
            barrier.wait(timeout=_BARRIER_TIMEOUT)
            fbs.confirm_resolution(cit_ctx, gid, GrievanceConfirmResolutionRequest(resolution_id=rid, expected_version=4, rating=5), idempotency_key=uuid.uuid4())
            return "confirmed"
        except (GrievanceVersionConflictError, InvalidStatusTransitionError, DuplicateDecisionError):
            return "conflict"
        finally:
            s.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1, f2 = pool.submit(_run), pool.submit(_run)
        assert sorted((f1.result(timeout=15), f2.result(timeout=15))) == ["confirmed", "conflict"]


def test_concurrent_confirm_vs_dispute(isolated_fb_concurrency_db):
    _cid, cit_ctx, *_mid, gid, rid = _seed_resolved_case(isolated_fb_concurrency_db.engine)
    barrier = Barrier(2, timeout=_BARRIER_TIMEOUT)

    def _confirm():
        s, _, _, fbs = _open(isolated_fb_concurrency_db.engine)
        try:
            barrier.wait(timeout=_BARRIER_TIMEOUT)
            fbs.confirm_resolution(cit_ctx, gid, GrievanceConfirmResolutionRequest(resolution_id=rid, expected_version=4), idempotency_key=uuid.uuid4())
            return "confirmed"
        except (GrievanceVersionConflictError, InvalidStatusTransitionError, DuplicateDecisionError):
            return "conflict"
        finally:
            s.close()

    def _dispute():
        s, _, _, fbs = _open(isolated_fb_concurrency_db.engine)
        try:
            barrier.wait(timeout=_BARRIER_TIMEOUT)
            fbs.dispute_resolution(cit_ctx, gid, GrievanceDisputeResolutionRequest(resolution_id=rid, expected_version=4, reason="Concurrent confirm vs dispute race test."), idempotency_key=uuid.uuid4())
            return "disputed"
        except (GrievanceVersionConflictError, InvalidStatusTransitionError, DuplicateDecisionError):
            return "conflict"
        finally:
            s.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1, f2 = pool.submit(_confirm), pool.submit(_dispute)
        outcomes = sorted((f1.result(timeout=15), f2.result(timeout=15)))
    assert outcomes in (["confirmed", "conflict"], ["conflict", "disputed"])


def test_concurrent_two_disputes(isolated_fb_concurrency_db):
    _cid, cit_ctx, *_mid, gid, rid = _seed_resolved_case(isolated_fb_concurrency_db.engine)
    barrier = Barrier(2, timeout=_BARRIER_TIMEOUT)

    def _dispute():
        s, _, _, fbs = _open(isolated_fb_concurrency_db.engine)
        try:
            barrier.wait(timeout=_BARRIER_TIMEOUT)
            fbs.dispute_resolution(cit_ctx, gid, GrievanceDisputeResolutionRequest(resolution_id=rid, expected_version=4, reason="Concurrent double dispute race test."), idempotency_key=uuid.uuid4())
            return "disputed"
        except (GrievanceVersionConflictError, InvalidStatusTransitionError, DuplicateDecisionError, GrievanceAlreadyReopenedError):
            return "conflict"
        finally:
            s.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1, f2 = pool.submit(_dispute), pool.submit(_dispute)
        assert sorted((f1.result(timeout=15), f2.result(timeout=15))) == ["conflict", "disputed"]


def test_concurrent_two_reopenings(isolated_fb_concurrency_db):
    _cid, cit_ctx, *_mid, gid, rid = _seed_resolved_case(isolated_fb_concurrency_db.engine, closed=True)
    barrier = Barrier(2, timeout=_BARRIER_TIMEOUT)

    def _reopen():
        s, _, _, fbs = _open(isolated_fb_concurrency_db.engine)
        try:
            barrier.wait(timeout=_BARRIER_TIMEOUT)
            fbs.reopen_closed_grievance(cit_ctx, gid, GrievanceReopenRequest(resolution_id=rid, expected_version=5, reason="Concurrent double reopen race test."), idempotency_key=uuid.uuid4())
            return "reopened"
        except (GrievanceVersionConflictError, InvalidStatusTransitionError, GrievanceAlreadyReopenedError):
            return "conflict"
        finally:
            s.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1, f2 = pool.submit(_reopen), pool.submit(_reopen)
        assert sorted((f1.result(timeout=15), f2.result(timeout=15))) == ["conflict", "reopened"]


def test_concurrent_same_idempotency_key_and_payload(isolated_fb_concurrency_db):
    _cid, cit_ctx, *_mid, gid, rid = _seed_resolved_case(isolated_fb_concurrency_db.engine)
    shared_key = uuid.uuid4()
    barrier = Barrier(2, timeout=_BARRIER_TIMEOUT)

    def _confirm():
        s, _, _, fbs = _open(isolated_fb_concurrency_db.engine)
        try:
            barrier.wait(timeout=_BARRIER_TIMEOUT)
            res = fbs.confirm_resolution(cit_ctx, gid, GrievanceConfirmResolutionRequest(resolution_id=rid, expected_version=4, rating=5), idempotency_key=shared_key)
            return res.idempotent_replay, res.version
        finally:
            s.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1, f2 = pool.submit(_confirm), pool.submit(_confirm)
        r1, r2 = f1.result(timeout=15), f2.result(timeout=15)
    assert sorted((r1[0], r2[0])) == [False, True]
    assert r1[1] == 5 and r2[1] == 5


def test_concurrent_same_key_incompatible_payload(isolated_fb_concurrency_db):
    _cid, cit_ctx, *_mid, gid, rid = _seed_resolved_case(isolated_fb_concurrency_db.engine)
    shared_key = uuid.uuid4()
    barrier = Barrier(2, timeout=_BARRIER_TIMEOUT)

    def _confirm(rating: int):
        s, _, _, fbs = _open(isolated_fb_concurrency_db.engine)
        try:
            barrier.wait(timeout=_BARRIER_TIMEOUT)
            fbs.confirm_resolution(cit_ctx, gid, GrievanceConfirmResolutionRequest(resolution_id=rid, expected_version=4, rating=rating), idempotency_key=shared_key)
            return "ok"
        except IdempotencyConflictError:
            return "idem_conflict"
        finally:
            s.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1, f2 = pool.submit(_confirm, 5), pool.submit(_confirm, 1)
        assert sorted((f1.result(timeout=15), f2.result(timeout=15))) == ["idem_conflict", "ok"]


def test_concurrent_reopening_vs_supervisor_assign_race(isolated_fb_concurrency_db):
    _cid, cit_ctx, _sid, sup_ctx, _sm, _oid, _oc, off_mem, gid, rid = _seed_resolved_case(isolated_fb_concurrency_db.engine, closed=True)
    barrier = Barrier(2, timeout=_BARRIER_TIMEOUT)

    def _reopen():
        s, _, _, fbs = _open(isolated_fb_concurrency_db.engine)
        try:
            barrier.wait(timeout=_BARRIER_TIMEOUT)
            fbs.reopen_closed_grievance(cit_ctx, gid, GrievanceReopenRequest(resolution_id=rid, expected_version=5, reason="Concurrent reopen before supervisor assign."), idempotency_key=uuid.uuid4())
            return "reopened"
        finally:
            s.close()

    def _assign_too_early():
        s, _, wfs, _ = _open(isolated_fb_concurrency_db.engine)
        try:
            barrier.wait(timeout=_BARRIER_TIMEOUT)
            wfs.assign_grievance(sup_ctx, gid, GrievanceAssignRequest(officer_membership_id=off_mem, expected_version=6), idempotency_key=uuid.uuid4())
            return "assigned"
        except (GrievanceVersionConflictError, InvalidStatusTransitionError):
            return "rejected"
        finally:
            s.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1, f2 = pool.submit(_reopen), pool.submit(_assign_too_early)
        assert f1.result(timeout=15) == "reopened"
        a_out = f2.result(timeout=15)
    assert a_out in ("assigned", "rejected")


def test_concurrent_profile_deactivation_vs_decision(isolated_fb_concurrency_db):
    cid, cit_ctx, *_mid, gid, rid = _seed_resolved_case(isolated_fb_concurrency_db.engine)
    barrier = Barrier(2, timeout=_BARRIER_TIMEOUT)

    def _deact():
        with isolated_fb_concurrency_db.engine.begin() as tx:
            tx.execute(text("SET LOCAL lock_timeout = '8s'"))
            barrier.wait(timeout=_BARRIER_TIMEOUT)
            tx.execute(text("UPDATE app.profiles SET is_active = false WHERE id = :c"), {"c": cid})
            return "deactivated"

    def _dispute():
        s, _, _, fbs = _open(isolated_fb_concurrency_db.engine)
        try:
            barrier.wait(timeout=_BARRIER_TIMEOUT)
            fbs.dispute_resolution(cit_ctx, gid, GrievanceDisputeResolutionRequest(resolution_id=rid, expected_version=4, reason="Concurrent profile deactivation vs dispute."), idempotency_key=uuid.uuid4())
            return "disputed"
        except AuthorizationError:
            return "rejected"
        finally:
            s.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1, f2 = pool.submit(_deact), pool.submit(_dispute)
        assert f1.result(timeout=15) == "deactivated"
        assert f2.result(timeout=15) in ("disputed", "rejected")


def test_concurrent_stale_cycle1_decision_vs_newer_cycle(isolated_fb_concurrency_db):
    _cid, cit_ctx, _sid, sup_ctx, _sm, _oid, off_ctx, off_mem, gid, rid1 = _seed_resolved_case(isolated_fb_concurrency_db.engine)
    s0, _, wfs0, fbs0 = _open(isolated_fb_concurrency_db.engine)
    fbs0.dispute_resolution(cit_ctx, gid, GrievanceDisputeResolutionRequest(resolution_id=rid1, expected_version=4, reason="Move into cycle 2 resolution test."), idempotency_key=uuid.uuid4())
    wfs0.assign_grievance(sup_ctx, gid, GrievanceAssignRequest(officer_membership_id=off_mem, expected_version=5), idempotency_key=uuid.uuid4())
    wfs0.start_work(off_ctx, gid, GrievanceStartWorkRequest(expected_version=6), idempotency_key=uuid.uuid4())
    res2 = wfs0.resolve_grievance(off_ctx, gid, GrievanceResolveRequest(expected_version=7, public_resolution_summary="Cycle 2 replacement completed cleanly."), idempotency_key=uuid.uuid4())
    rid2 = res2.resolution.resolution_id  # type: ignore[union-attr]
    s0.close()

    barrier = Barrier(2, timeout=_BARRIER_TIMEOUT)

    def _stale_cycle1():
        s, _, _, fbs = _open(isolated_fb_concurrency_db.engine)
        try:
            barrier.wait(timeout=_BARRIER_TIMEOUT)
            fbs.confirm_resolution(cit_ctx, gid, GrievanceConfirmResolutionRequest(resolution_id=rid1, expected_version=8), idempotency_key=uuid.uuid4())
            return "bad"
        except (ResolutionMismatchError, GrievanceVersionConflictError):
            return "rejected"
        finally:
            s.close()

    def _valid_cycle2():
        s, _, _, fbs = _open(isolated_fb_concurrency_db.engine)
        try:
            barrier.wait(timeout=_BARRIER_TIMEOUT)
            fbs.confirm_resolution(cit_ctx, gid, GrievanceConfirmResolutionRequest(resolution_id=rid2, expected_version=8), idempotency_key=uuid.uuid4())
            return "confirmed"
        finally:
            s.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1, f2 = pool.submit(_stale_cycle1), pool.submit(_valid_cycle2)
        assert f1.result(timeout=15) == "rejected"
        assert f2.result(timeout=15) == "confirmed"
