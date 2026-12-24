from __future__ import annotations

import os
from threading import Barrier, Event
from concurrent.futures import ThreadPoolExecutor
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from backend.app.repositories import (
    CategoryRepository,
    DepartmentRepository,
    GrievanceEventRepository,
    GrievanceRepository,
    GrievanceWorkflowRepository,
    TalukaRepository,
)
from backend.app.repositories.profile import ProfileRepository
from backend.app.schemas.auth import AuthenticatedUserContext, DepartmentMembershipSummary
from backend.app.schemas.grievance import GrievanceCreateRequest, GrievanceStatus
from backend.app.schemas.grievance_workflow import (
    GrievanceAssignRequest,
    GrievanceReassignRequest,
    GrievanceResolveRequest,
    GrievanceStartWorkRequest,
)
from backend.app.schemas.identity import DepartmentRole, PlatformRole, PreferredLanguage
from backend.app.services.authorization import AuthorizationError
from backend.app.services.exceptions import (
    AssignmentConflictError,
    GrievanceVersionConflictError,
    InvalidStatusTransitionError,
    OfficerNotEligibleError,
    ResolutionAlreadyExistsError,
    WorkflowActionForbiddenError,
)
from backend.app.services.grievance import GrievanceService
from backend.app.services.grievance_workflow import GrievanceWorkflowService
from backend.tests.grievance_workflow_db_support import (
    capture_workflow_db_fingerprint,
    cleanup_isolated_grievance_database,
    provision_isolated_workflow_database,
    validate_disposable_grievance_bootstrap,
)

pytestmark = pytest.mark.integration

_BARRIER_TIMEOUT = 10.0


@pytest.fixture(scope="module")
def isolated_concurrency_db():
    if os.getenv("RUN_DB_INTEGRATION_TESTS", "").lower() != "true":
        pytest.skip("Set RUN_DB_INTEGRATION_TESTS=true to run PostgreSQL concurrency tests.")
    bootstrap = validate_disposable_grievance_bootstrap()
    before_parent = capture_workflow_db_fingerprint(bootstrap.engine)
    isolated = provision_isolated_workflow_database(bootstrap, apply_migration_007_flag=True)
    try:
        yield isolated
    finally:
        try:
            cleanup_isolated_grievance_database(bootstrap, isolated)
        finally:
            after_parent = capture_workflow_db_fingerprint(bootstrap.engine)
            bootstrap.engine.dispose()
            assert before_parent == after_parent


def _ctx(uid: uuid.UUID, role: PlatformRole, depts: tuple[tuple[str, DepartmentRole], ...] = ()) -> AuthenticatedUserContext:
    return AuthenticatedUserContext(
        user_id=uid,
        display_name="PG Actor",
        platform_role=role,
        preferred_language=PreferredLanguage("en"),
        taluka_name="Nanded" if role == PlatformRole.CITIZEN else None,
        is_active=True,
        department_memberships=tuple(
            DepartmentMembershipSummary(department_id=d, department_role=r)
            for d, r in depts
        ),
    )


def _seed_case_actors(engine):
    cit = uuid.uuid4()
    sup1 = uuid.uuid4()
    sup2 = uuid.uuid4()
    off1 = uuid.uuid4()
    off2 = uuid.uuid4()
    with engine.begin() as tx:
        for uid in (cit, sup1, sup2, off1, off2):
            tx.execute(text("INSERT INTO auth.users(id) VALUES (:id)"), {"id": uid})
        for uid, name, role, taluka in (
            (cit, "Conc Citizen", "CITIZEN", "Nanded"),
            (sup1, "Conc Sup 1", "STAFF", None),
            (sup2, "Conc Sup 2", "STAFF", None),
            (off1, "Conc Off 1", "STAFF", None),
            (off2, "Conc Off 2", "STAFF", None),
        ):
            tx.execute(
                text(
                    "UPDATE app.profiles SET display_name = :n, platform_role = :r, "
                    "preferred_language = 'en', taluka_name = :t, is_active = true WHERE id = :id"
                ),
                {"id": uid, "n": name, "r": role, "t": taluka},
            )
        mems = {}
        for key, uid, role in (
            ("sup1", sup1, "SUPERVISOR"),
            ("sup2", sup2, "SUPERVISOR"),
            ("off1", off1, "OFFICER"),
            ("off2", off2, "OFFICER"),
        ):
            mems[key] = tx.execute(
                text(
                    "INSERT INTO app.department_memberships(id, user_id, department_id, department_role, is_active) "
                    "VALUES (:mid, :uid, 'D001', :role, true) "
                    "ON CONFLICT (user_id, department_id) DO UPDATE SET department_role = :role, is_active = true "
                    "RETURNING id"
                ),
                {"mid": uuid.uuid4(), "uid": uid, "role": role},
            ).scalar_one()
    return {"cit": cit, "sup1": sup1, "sup2": sup2, "off1": off1, "off2": off2, "mem": mems}


def _open_wf(engine):
    s = Session(engine)
    return s, GrievanceWorkflowService(
        GrievanceWorkflowRepository(s),
        GrievanceRepository(s),
        CategoryRepository(s),
        DepartmentRepository(s),
    )


def _submit_grievance(engine, cit_id: uuid.UUID) -> uuid.UUID:
    with Session(engine) as s:
        gs = GrievanceService(
            GrievanceRepository(s),
            GrievanceEventRepository(s),
            ProfileRepository(s),
            CategoryRepository(s),
            DepartmentRepository(s),
            TalukaRepository(s),
        )
        rec, _ = gs.submit_grievance(
            _ctx(cit_id, PlatformRole.CITIZEN),
            GrievanceCreateRequest(
                title="Concurrency test infrastructure defect",
                description="Drainage blockage outside municipal dispensary.",
                category_id="C001",
                taluka_name="Nanded",
                original_language=PreferredLanguage("en"),
            ),
            idempotency_key=uuid.uuid4(),
        )
        return rec.grievance_id


def test_concurrent_officer_deactivation_vs_start_work(isolated_concurrency_db):
    actors = _seed_case_actors(isolated_concurrency_db.engine)
    gid = _submit_grievance(isolated_concurrency_db.engine, actors["cit"])
    s0, wfs0 = _open_wf(isolated_concurrency_db.engine)
    sup_ctx = _ctx(actors["sup1"], PlatformRole.STAFF, (("D001", DepartmentRole.SUPERVISOR),))
    off1_ctx = _ctx(actors["off1"], PlatformRole.STAFF, (("D001", DepartmentRole.OFFICER),))
    wfs0.assign_grievance(
        sup_ctx,
        gid,
        GrievanceAssignRequest(officer_membership_id=actors["mem"]["off1"], expected_version=1),
        idempotency_key=uuid.uuid4(),
    )
    s0.close()

    barrier = Barrier(2, timeout=_BARRIER_TIMEOUT)

    def _deactivate_first():
        with isolated_concurrency_db.engine.begin() as tx:
            tx.execute(text("SET LOCAL lock_timeout = '8s'"))
            barrier.wait(timeout=_BARRIER_TIMEOUT)
            tx.execute(
                text("UPDATE app.department_memberships SET is_active = false WHERE id = :m"),
                {"m": actors["mem"]["off1"]},
            )
            return "deactivated"

    def _start_work():
        s, wfs = _open_wf(isolated_concurrency_db.engine)
        try:
            barrier.wait(timeout=_BARRIER_TIMEOUT)
            wfs.start_work(off1_ctx, gid, GrievanceStartWorkRequest(expected_version=2), idempotency_key=uuid.uuid4())
            return "started"
        except AuthorizationError:
            return "rejected"
        finally:
            s.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_deact = pool.submit(_deactivate_first)
        f_start = pool.submit(_start_work)
        assert f_deact.result(timeout=15) == "deactivated"
        start_outcome = f_start.result(timeout=15)

    with isolated_concurrency_db.engine.connect() as conn:
        status, ver, audit_cnt = conn.execute(
            text(
                "SELECT g.status, g.version, (SELECT count(*) FROM app.grievance_workflow_audit WHERE grievance_id = g.id) "
                "FROM app.grievances g WHERE g.id = :g"
            ),
            {"g": gid},
        ).one()
    if start_outcome == "started":
        assert (status, ver, audit_cnt) == ("IN_PROGRESS", 3, 2)
    else:
        assert (status, ver, audit_cnt) == ("ASSIGNED", 2, 1)


def test_concurrent_officer_deactivation_vs_resolve(isolated_concurrency_db):
    actors = _seed_case_actors(isolated_concurrency_db.engine)
    gid = _submit_grievance(isolated_concurrency_db.engine, actors["cit"])
    s0, wfs0 = _open_wf(isolated_concurrency_db.engine)
    sup_ctx = _ctx(actors["sup1"], PlatformRole.STAFF, (("D001", DepartmentRole.SUPERVISOR),))
    off1_ctx = _ctx(actors["off1"], PlatformRole.STAFF, (("D001", DepartmentRole.OFFICER),))
    wfs0.assign_grievance(
        sup_ctx,
        gid,
        GrievanceAssignRequest(officer_membership_id=actors["mem"]["off1"], expected_version=1),
        idempotency_key=uuid.uuid4(),
    )
    wfs0.start_work(off1_ctx, gid, GrievanceStartWorkRequest(expected_version=2), idempotency_key=uuid.uuid4())
    s0.close()

    barrier = Barrier(2, timeout=_BARRIER_TIMEOUT)

    def _deactivate():
        with isolated_concurrency_db.engine.begin() as tx:
            tx.execute(text("SET LOCAL lock_timeout = '8s'"))
            barrier.wait(timeout=_BARRIER_TIMEOUT)
            tx.execute(
                text("UPDATE app.department_memberships SET is_active = false WHERE id = :m"),
                {"m": actors["mem"]["off1"]},
            )
            return "deactivated"

    def _resolve():
        s, wfs = _open_wf(isolated_concurrency_db.engine)
        try:
            barrier.wait(timeout=_BARRIER_TIMEOUT)
            wfs.resolve_grievance(
                off1_ctx,
                gid,
                GrievanceResolveRequest(
                    expected_version=3,
                    public_resolution_summary="Completed concurrent resolution work verification.",
                ),
                idempotency_key=uuid.uuid4(),
            )
            return "resolved"
        except AuthorizationError:
            return "rejected"
        finally:
            s.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(_deactivate)
        f2 = pool.submit(_resolve)
        assert f1.result(timeout=15) == "deactivated"
        outcome = f2.result(timeout=15)

    with isolated_concurrency_db.engine.connect() as conn:
        status, res_cnt = conn.execute(
            text(
                "SELECT g.status, (SELECT count(*) FROM app.grievance_resolutions WHERE grievance_id = g.id) "
                "FROM app.grievances g WHERE g.id = :g"
            ),
            {"g": gid},
        ).one()
    if outcome == "resolved":
        assert (status, res_cnt) == ("RESOLVED", 1)
    else:
        assert (status, res_cnt) == ("IN_PROGRESS", 0)


def test_concurrent_supervisor_deactivation_vs_assign(isolated_concurrency_db):
    actors = _seed_case_actors(isolated_concurrency_db.engine)
    gid = _submit_grievance(isolated_concurrency_db.engine, actors["cit"])
    sup_ctx = _ctx(actors["sup1"], PlatformRole.STAFF, (("D001", DepartmentRole.SUPERVISOR),))
    barrier = Barrier(2, timeout=_BARRIER_TIMEOUT)

    def _deact_sup():
        with isolated_concurrency_db.engine.begin() as tx:
            barrier.wait(timeout=_BARRIER_TIMEOUT)
            tx.execute(
                text("UPDATE app.department_memberships SET is_active = false WHERE id = :m"),
                {"m": actors["mem"]["sup1"]},
            )
            return "deactivated"

    def _assign():
        s, wfs = _open_wf(isolated_concurrency_db.engine)
        try:
            barrier.wait(timeout=_BARRIER_TIMEOUT)
            wfs.assign_grievance(
                sup_ctx,
                gid,
                GrievanceAssignRequest(officer_membership_id=actors["mem"]["off1"], expected_version=1),
                idempotency_key=uuid.uuid4(),
            )
            return "assigned"
        except AuthorizationError:
            return "rejected"
        finally:
            s.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1, f2 = pool.submit(_deact_sup), pool.submit(_assign)
        assert f1.result(timeout=15) == "deactivated"
        outcome = f2.result(timeout=15)

    with isolated_concurrency_db.engine.connect() as conn:
        status, acnt = conn.execute(
            text(
                "SELECT g.status, (SELECT count(*) FROM app.grievance_assignments WHERE grievance_id = g.id) "
                "FROM app.grievances g WHERE g.id = :g"
            ),
            {"g": gid},
        ).one()
    assert (status, acnt) == (("ASSIGNED", 1) if outcome == "assigned" else ("SUBMITTED", 0))


def test_concurrent_target_officer_deactivation_vs_assign(isolated_concurrency_db):
    actors = _seed_case_actors(isolated_concurrency_db.engine)
    gid = _submit_grievance(isolated_concurrency_db.engine, actors["cit"])
    sup_ctx = _ctx(actors["sup1"], PlatformRole.STAFF, (("D001", DepartmentRole.SUPERVISOR),))
    barrier = Barrier(2, timeout=_BARRIER_TIMEOUT)

    def _deact_off():
        with isolated_concurrency_db.engine.begin() as tx:
            barrier.wait(timeout=_BARRIER_TIMEOUT)
            tx.execute(
                text("UPDATE app.department_memberships SET is_active = false WHERE id = :m"),
                {"m": actors["mem"]["off1"]},
            )
            return "deactivated"

    def _assign():
        s, wfs = _open_wf(isolated_concurrency_db.engine)
        try:
            barrier.wait(timeout=_BARRIER_TIMEOUT)
            wfs.assign_grievance(
                sup_ctx,
                gid,
                GrievanceAssignRequest(officer_membership_id=actors["mem"]["off1"], expected_version=1),
                idempotency_key=uuid.uuid4(),
            )
            return "assigned"
        except OfficerNotEligibleError:
            return "ineligible"
        finally:
            s.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1, f2 = pool.submit(_deact_off), pool.submit(_assign)
        assert f1.result(timeout=15) == "deactivated"
        outcome = f2.result(timeout=15)

    with isolated_concurrency_db.engine.connect() as conn:
        status, acnt = conn.execute(
            text(
                "SELECT g.status, (SELECT count(*) FROM app.grievance_assignments WHERE grievance_id = g.id) "
                "FROM app.grievances g WHERE g.id = :g"
            ),
            {"g": gid},
        ).one()
    assert (status, acnt) == (("ASSIGNED", 1) if outcome == "assigned" else ("SUBMITTED", 0))


def test_concurrent_profile_deactivation_vs_reassign(isolated_concurrency_db):
    actors = _seed_case_actors(isolated_concurrency_db.engine)
    gid = _submit_grievance(isolated_concurrency_db.engine, actors["cit"])
    s0, wfs0 = _open_wf(isolated_concurrency_db.engine)
    sup_ctx = _ctx(actors["sup1"], PlatformRole.STAFF, (("D001", DepartmentRole.SUPERVISOR),))
    wfs0.assign_grievance(
        sup_ctx,
        gid,
        GrievanceAssignRequest(officer_membership_id=actors["mem"]["off1"], expected_version=1),
        idempotency_key=uuid.uuid4(),
    )
    s0.close()

    barrier = Barrier(2, timeout=_BARRIER_TIMEOUT)

    def _deact_prof():
        with isolated_concurrency_db.engine.begin() as tx:
            tx.execute(text("SET LOCAL lock_timeout = '8s'"))
            barrier.wait(timeout=_BARRIER_TIMEOUT)
            tx.execute(
                text("SELECT id FROM app.profiles WHERE id = :u FOR UPDATE"),
                {"u": actors["off2"]},
            )
            tx.execute(
                text(
                    "UPDATE app.department_memberships "
                    "SET is_active = false "
                    "WHERE user_id = :u AND is_active IS TRUE"
                ),
                {"u": actors["off2"]},
            )
            tx.execute(
                text("UPDATE app.profiles SET is_active = false WHERE id = :u"),
                {"u": actors["off2"]},
            )
            return "deactivated"

    def _reassign():
        s, wfs = _open_wf(isolated_concurrency_db.engine)
        try:
            barrier.wait(timeout=_BARRIER_TIMEOUT)
            wfs.reassign_grievance(
                sup_ctx,
                gid,
                GrievanceReassignRequest(
                    officer_membership_id=actors["mem"]["off2"],
                    expected_version=2,
                    reason="Profile deactivation concurrency guard test",
                ),
                idempotency_key=uuid.uuid4(),
            )
            return "reassigned"
        except OfficerNotEligibleError:
            return "ineligible"
        finally:
            s.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1, f2 = pool.submit(_deact_prof), pool.submit(_reassign)
        assert f1.result(timeout=15) == "deactivated"
        outcome = f2.result(timeout=15)

    with isolated_concurrency_db.engine.connect() as conn:
        prof_active, active_mem_cnt = conn.execute(
            text(
                "SELECT p.is_active, "
                "(SELECT count(*) FROM app.department_memberships WHERE user_id = p.id AND is_active IS TRUE) "
                "FROM app.profiles p WHERE p.id = :u"
            ),
            {"u": actors["off2"]},
        ).one()
        assert prof_active is False
        assert active_mem_cnt == 0

        active_rows = conn.execute(
            text(
                "SELECT officer_membership_id FROM app.grievance_assignments "
                "WHERE grievance_id = :g AND is_active IS TRUE"
            ),
            {"g": gid},
        ).scalars().all()
        assert len(active_rows) == 1
        expected_off = actors["mem"]["off2"] if outcome == "reassigned" else actors["mem"]["off1"]
        assert active_rows[0] == expected_off

        status, ver, audit_cnt, req_cnt, res_cnt = conn.execute(
            text(
                "SELECT g.status, g.version, "
                "(SELECT count(*) FROM app.grievance_workflow_audit WHERE grievance_id = g.id), "
                "(SELECT count(*) FROM app.grievance_workflow_requests WHERE grievance_id = g.id), "
                "(SELECT count(*) FROM app.grievance_resolutions WHERE grievance_id = g.id) "
                "FROM app.grievances g WHERE g.id = :g"
            ),
            {"g": gid},
        ).one()
    if outcome == "reassigned":
        assert (status, ver, audit_cnt, req_cnt, res_cnt) == ("ASSIGNED", 3, 2, 2, 0)
        off2_ctx = _ctx(actors["off2"], PlatformRole.STAFF, (("D001", DepartmentRole.OFFICER),))
        s_chk, wfs_chk = _open_wf(isolated_concurrency_db.engine)
        try:
            with pytest.raises(AuthorizationError):
                wfs_chk.start_work(
                    off2_ctx,
                    gid,
                    GrievanceStartWorkRequest(expected_version=3),
                    idempotency_key=uuid.uuid4(),
                )
        finally:
            s_chk.close()
    else:
        assert (status, ver, audit_cnt, req_cnt, res_cnt) == ("ASSIGNED", 2, 1, 1, 0)


def test_deterministic_profile_deactivation_before_reassign(isolated_concurrency_db):
    actors = _seed_case_actors(isolated_concurrency_db.engine)
    gid = _submit_grievance(isolated_concurrency_db.engine, actors["cit"])
    s0, wfs0 = _open_wf(isolated_concurrency_db.engine)
    sup_ctx = _ctx(actors["sup1"], PlatformRole.STAFF, (("D001", DepartmentRole.SUPERVISOR),))
    wfs0.assign_grievance(
        sup_ctx,
        gid,
        GrievanceAssignRequest(officer_membership_id=actors["mem"]["off1"], expected_version=1),
        idempotency_key=uuid.uuid4(),
    )
    s0.close()

    deact_committed = Event()

    def _deact_first():
        with isolated_concurrency_db.engine.begin() as tx:
            tx.execute(text("SET LOCAL lock_timeout = '8s'"))
            tx.execute(text("SELECT id FROM app.profiles WHERE id = :u FOR UPDATE"), {"u": actors["off2"]})
            tx.execute(
                text("UPDATE app.department_memberships SET is_active = false WHERE user_id = :u AND is_active IS TRUE"),
                {"u": actors["off2"]},
            )
            tx.execute(text("UPDATE app.profiles SET is_active = false WHERE id = :u"), {"u": actors["off2"]})
        deact_committed.set()
        return "deactivated"

    def _reassign_second():
        assert deact_committed.wait(timeout=15)
        s, wfs = _open_wf(isolated_concurrency_db.engine)
        try:
            with pytest.raises(OfficerNotEligibleError):
                wfs.reassign_grievance(
                    sup_ctx,
                    gid,
                    GrievanceReassignRequest(
                        officer_membership_id=actors["mem"]["off2"],
                        expected_version=2,
                        reason="Deterministic Scenario A deactivation first",
                    ),
                    idempotency_key=uuid.uuid4(),
                )
            return "rejected"
        finally:
            s.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1, f2 = pool.submit(_deact_first), pool.submit(_reassign_second)
        assert f1.result(timeout=15) == "deactivated"
        assert f2.result(timeout=15) == "rejected"

    with isolated_concurrency_db.engine.connect() as conn:
        prof_active, mem_cnt, active_off, ver, audit_cnt, req_cnt, res_cnt = conn.execute(
            text(
                "SELECT "
                "(SELECT is_active FROM app.profiles WHERE id = :u), "
                "(SELECT count(*) FROM app.department_memberships WHERE user_id = :u AND is_active IS TRUE), "
                "(SELECT officer_membership_id FROM app.grievance_assignments WHERE grievance_id = :g AND is_active IS TRUE), "
                "g.version, "
                "(SELECT count(*) FROM app.grievance_workflow_audit WHERE grievance_id = g.id), "
                "(SELECT count(*) FROM app.grievance_workflow_requests WHERE grievance_id = g.id), "
                "(SELECT count(*) FROM app.grievance_resolutions WHERE grievance_id = g.id) "
                "FROM app.grievances g WHERE g.id = :g"
            ),
            {"u": actors["off2"], "g": gid},
        ).one()
    assert (prof_active, mem_cnt, active_off, ver, audit_cnt, req_cnt, res_cnt) == (
        False,
        0,
        actors["mem"]["off1"],
        2,
        1,
        1,
        0,
    )


def test_deterministic_reassign_before_profile_deactivation(isolated_concurrency_db):
    actors = _seed_case_actors(isolated_concurrency_db.engine)
    gid = _submit_grievance(isolated_concurrency_db.engine, actors["cit"])
    s0, wfs0 = _open_wf(isolated_concurrency_db.engine)
    sup_ctx = _ctx(actors["sup1"], PlatformRole.STAFF, (("D001", DepartmentRole.SUPERVISOR),))
    wfs0.assign_grievance(
        sup_ctx,
        gid,
        GrievanceAssignRequest(officer_membership_id=actors["mem"]["off1"], expected_version=1),
        idempotency_key=uuid.uuid4(),
    )
    s0.close()

    reassigned_done = Event()

    def _reassign_first():
        s, wfs = _open_wf(isolated_concurrency_db.engine)
        try:
            res = wfs.reassign_grievance(
                sup_ctx,
                gid,
                GrievanceReassignRequest(
                    officer_membership_id=actors["mem"]["off2"],
                    expected_version=2,
                    reason="Deterministic Scenario B reassign before deactivation",
                ),
                idempotency_key=uuid.uuid4(),
            )
            assert res.version == 3
        finally:
            s.close()
            reassigned_done.set()
        return "reassigned"

    def _deact_second():
        assert reassigned_done.wait(timeout=15)
        with isolated_concurrency_db.engine.begin() as tx:
            tx.execute(text("SET LOCAL lock_timeout = '8s'"))
            tx.execute(text("SELECT id FROM app.profiles WHERE id = :u FOR UPDATE"), {"u": actors["off2"]})
            tx.execute(
                text("UPDATE app.department_memberships SET is_active = false WHERE user_id = :u AND is_active IS TRUE"),
                {"u": actors["off2"]},
            )
            tx.execute(text("UPDATE app.profiles SET is_active = false WHERE id = :u"), {"u": actors["off2"]})
        return "deactivated"

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1, f2 = pool.submit(_reassign_first), pool.submit(_deact_second)
        assert f1.result(timeout=15) == "reassigned"
        assert f2.result(timeout=15) == "deactivated"

    with isolated_concurrency_db.engine.connect() as conn:
        prof_active, mem_cnt, active_cnt, active_off, ver, audit_cnt, req_cnt, res_cnt = conn.execute(
            text(
                "SELECT "
                "(SELECT is_active FROM app.profiles WHERE id = :u), "
                "(SELECT count(*) FROM app.department_memberships WHERE user_id = :u AND is_active IS TRUE), "
                "(SELECT count(*) FROM app.grievance_assignments WHERE grievance_id = :g AND is_active IS TRUE), "
                "(SELECT officer_membership_id FROM app.grievance_assignments WHERE grievance_id = :g AND is_active IS TRUE), "
                "g.version, "
                "(SELECT count(*) FROM app.grievance_workflow_audit WHERE grievance_id = g.id), "
                "(SELECT count(*) FROM app.grievance_workflow_requests WHERE grievance_id = g.id), "
                "(SELECT count(*) FROM app.grievance_resolutions WHERE grievance_id = g.id) "
                "FROM app.grievances g WHERE g.id = :g"
            ),
            {"u": actors["off2"], "g": gid},
        ).one()
    assert (prof_active, mem_cnt, active_cnt, active_off, ver, audit_cnt, req_cnt, res_cnt) == (
        False,
        0,
        1,
        actors["mem"]["off2"],
        3,
        2,
        2,
        0,
    )

    off2_ctx = _ctx(actors["off2"], PlatformRole.STAFF, (("D001", DepartmentRole.OFFICER),))
    s_chk, wfs_chk = _open_wf(isolated_concurrency_db.engine)
    try:
        with pytest.raises(AuthorizationError):
            wfs_chk.start_work(
                off2_ctx,
                gid,
                GrievanceStartWorkRequest(expected_version=3),
                idempotency_key=uuid.uuid4(),
            )
    finally:
        s_chk.close()


def test_concurrent_role_change_vs_start_work(isolated_concurrency_db):
    actors = _seed_case_actors(isolated_concurrency_db.engine)
    gid = _submit_grievance(isolated_concurrency_db.engine, actors["cit"])
    s0, wfs0 = _open_wf(isolated_concurrency_db.engine)
    sup_ctx = _ctx(actors["sup1"], PlatformRole.STAFF, (("D001", DepartmentRole.SUPERVISOR),))
    off1_ctx = _ctx(actors["off1"], PlatformRole.STAFF, (("D001", DepartmentRole.OFFICER),))
    wfs0.assign_grievance(
        sup_ctx,
        gid,
        GrievanceAssignRequest(officer_membership_id=actors["mem"]["off1"], expected_version=1),
        idempotency_key=uuid.uuid4(),
    )
    s0.close()

    barrier = Barrier(2, timeout=_BARRIER_TIMEOUT)

    def _promote_role():
        with isolated_concurrency_db.engine.begin() as tx:
            barrier.wait(timeout=_BARRIER_TIMEOUT)
            tx.execute(
                text("UPDATE app.department_memberships SET department_role = 'SUPERVISOR' WHERE id = :m"),
                {"m": actors["mem"]["off1"]},
            )
            return "promoted"

    def _start():
        s, wfs = _open_wf(isolated_concurrency_db.engine)
        try:
            barrier.wait(timeout=_BARRIER_TIMEOUT)
            wfs.start_work(off1_ctx, gid, GrievanceStartWorkRequest(expected_version=2), idempotency_key=uuid.uuid4())
            return "started"
        except WorkflowActionForbiddenError:
            return "forbidden"
        finally:
            s.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1, f2 = pool.submit(_promote_role), pool.submit(_start)
        assert f1.result(timeout=15) == "promoted"
        outcome = f2.result(timeout=15)

    with isolated_concurrency_db.engine.connect() as conn:
        status = conn.execute(text("SELECT status FROM app.grievances WHERE id = :g"), {"g": gid}).scalar_one()
    assert status == ("IN_PROGRESS" if outcome == "started" else "ASSIGNED")


def test_concurrent_two_supervisors_assign(isolated_concurrency_db):
    actors = _seed_case_actors(isolated_concurrency_db.engine)
    gid = _submit_grievance(isolated_concurrency_db.engine, actors["cit"])
    sup1_ctx = _ctx(actors["sup1"], PlatformRole.STAFF, (("D001", DepartmentRole.SUPERVISOR),))
    sup2_ctx = _ctx(actors["sup2"], PlatformRole.STAFF, (("D001", DepartmentRole.SUPERVISOR),))
    barrier = Barrier(2, timeout=_BARRIER_TIMEOUT)

    def _assign(sctx, target_mem):
        s, wfs = _open_wf(isolated_concurrency_db.engine)
        try:
            barrier.wait(timeout=_BARRIER_TIMEOUT)
            wfs.assign_grievance(
                sctx,
                gid,
                GrievanceAssignRequest(officer_membership_id=target_mem, expected_version=1),
                idempotency_key=uuid.uuid4(),
            )
            return "ok"
        except (GrievanceVersionConflictError, AssignmentConflictError):
            return "conflict"
        finally:
            s.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(_assign, sup1_ctx, actors["mem"]["off1"])
        f2 = pool.submit(_assign, sup2_ctx, actors["mem"]["off2"])
        outcomes = sorted((f1.result(timeout=15), f2.result(timeout=15)))
    assert outcomes == ["conflict", "ok"]


def test_concurrent_reassign_vs_resolve(isolated_concurrency_db):
    actors = _seed_case_actors(isolated_concurrency_db.engine)
    gid = _submit_grievance(isolated_concurrency_db.engine, actors["cit"])
    s0, wfs0 = _open_wf(isolated_concurrency_db.engine)
    sup_ctx = _ctx(actors["sup1"], PlatformRole.STAFF, (("D001", DepartmentRole.SUPERVISOR),))
    off1_ctx = _ctx(actors["off1"], PlatformRole.STAFF, (("D001", DepartmentRole.OFFICER),))
    wfs0.assign_grievance(
        sup_ctx,
        gid,
        GrievanceAssignRequest(officer_membership_id=actors["mem"]["off1"], expected_version=1),
        idempotency_key=uuid.uuid4(),
    )
    wfs0.start_work(off1_ctx, gid, GrievanceStartWorkRequest(expected_version=2), idempotency_key=uuid.uuid4())
    s0.close()

    barrier = Barrier(2, timeout=_BARRIER_TIMEOUT)

    def _reassign():
        s, wfs = _open_wf(isolated_concurrency_db.engine)
        try:
            barrier.wait(timeout=_BARRIER_TIMEOUT)
            wfs.reassign_grievance(
                sup_ctx,
                gid,
                GrievanceReassignRequest(
                    officer_membership_id=actors["mem"]["off2"],
                    expected_version=3,
                    reason="Concurrent handoff vs resolve test",
                ),
                idempotency_key=uuid.uuid4(),
            )
            return "reassigned"
        except (GrievanceVersionConflictError, InvalidStatusTransitionError):
            return "conflict"
        finally:
            s.close()

    def _resolve():
        s, wfs = _open_wf(isolated_concurrency_db.engine)
        try:
            barrier.wait(timeout=_BARRIER_TIMEOUT)
            wfs.resolve_grievance(
                off1_ctx,
                gid,
                GrievanceResolveRequest(
                    expected_version=3,
                    public_resolution_summary="Completed repair before concurrent reassignment.",
                ),
                idempotency_key=uuid.uuid4(),
            )
            return "resolved"
        except (WorkflowActionForbiddenError, ResolutionAlreadyExistsError, GrievanceVersionConflictError):
            return "conflict"
        finally:
            s.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1, f2 = pool.submit(_reassign), pool.submit(_resolve)
        r_re, r_res = f1.result(timeout=15), f2.result(timeout=15)
    assert sorted((r_re, r_res)) in (["conflict", "reassigned"], ["conflict", "resolved"])


def test_concurrent_two_resolutions(isolated_concurrency_db):
    actors = _seed_case_actors(isolated_concurrency_db.engine)
    gid = _submit_grievance(isolated_concurrency_db.engine, actors["cit"])
    s0, wfs0 = _open_wf(isolated_concurrency_db.engine)
    sup_ctx = _ctx(actors["sup1"], PlatformRole.STAFF, (("D001", DepartmentRole.SUPERVISOR),))
    off1_ctx = _ctx(actors["off1"], PlatformRole.STAFF, (("D001", DepartmentRole.OFFICER),))
    wfs0.assign_grievance(
        sup_ctx,
        gid,
        GrievanceAssignRequest(officer_membership_id=actors["mem"]["off1"], expected_version=1),
        idempotency_key=uuid.uuid4(),
    )
    wfs0.start_work(off1_ctx, gid, GrievanceStartWorkRequest(expected_version=2), idempotency_key=uuid.uuid4())
    s0.close()

    barrier = Barrier(2, timeout=_BARRIER_TIMEOUT)

    def _resolve():
        s, wfs = _open_wf(isolated_concurrency_db.engine)
        try:
            barrier.wait(timeout=_BARRIER_TIMEOUT)
            wfs.resolve_grievance(
                off1_ctx,
                gid,
                GrievanceResolveRequest(
                    expected_version=3,
                    public_resolution_summary="Concurrent resolution race test summary.",
                ),
                idempotency_key=uuid.uuid4(),
            )
            return "ok"
        except (ResolutionAlreadyExistsError, GrievanceVersionConflictError):
            return "conflict"
        finally:
            s.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1, f2 = pool.submit(_resolve), pool.submit(_resolve)
        assert sorted((f1.result(timeout=15), f2.result(timeout=15))) == ["conflict", "ok"]


def test_concurrent_matching_idempotency_requests(isolated_concurrency_db):
    actors = _seed_case_actors(isolated_concurrency_db.engine)
    gid = _submit_grievance(isolated_concurrency_db.engine, actors["cit"])
    sup_ctx = _ctx(actors["sup1"], PlatformRole.STAFF, (("D001", DepartmentRole.SUPERVISOR),))
    shared_key = uuid.uuid4()
    barrier = Barrier(2, timeout=_BARRIER_TIMEOUT)

    def _assign_same():
        s, wfs = _open_wf(isolated_concurrency_db.engine)
        try:
            barrier.wait(timeout=_BARRIER_TIMEOUT)
            res = wfs.assign_grievance(
                sup_ctx,
                gid,
                GrievanceAssignRequest(officer_membership_id=actors["mem"]["off1"], expected_version=1),
                idempotency_key=shared_key,
            )
            return res.idempotent_replay, res.version
        finally:
            s.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1, f2 = pool.submit(_assign_same), pool.submit(_assign_same)
        r1, r2 = f1.result(timeout=15), f2.result(timeout=15)

    assert sorted((r1[0], r2[0])) == [False, True]
    assert r1[1] == 2 and r2[1] == 2

    with isolated_concurrency_db.engine.connect() as conn:
        cnts = conn.execute(
            text(
                "SELECT "
                "(SELECT count(*) FROM app.grievance_assignments WHERE grievance_id = :g), "
                "(SELECT count(*) FROM app.grievance_workflow_audit WHERE grievance_id = :g), "
                "(SELECT count(*) FROM app.grievance_workflow_requests WHERE grievance_id = :g)"
            ),
            {"g": gid},
        ).one()
    assert tuple(cnts) == (1, 1, 1)
