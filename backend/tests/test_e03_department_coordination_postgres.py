"""Isolated PostgreSQL 17 integration tests for Extension 03 (Migration 014).

Runs against disposable PostgreSQL 17 databases (locally or in GitHub Actions
via `extension-03-department-coordination-postgres.yml`) by cloning the
validated `nyay_grievance_test` template database into a per-test scratch DB.

Skips automatically unless RUN_DB_INTEGRATION_TESTS=true.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import UTC, datetime
import os
from pathlib import Path
import re
from urllib.parse import urlsplit, urlunsplit
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import sessionmaker

from backend.app.core.exceptions import AuthorizationError
from backend.app.policies.live import GrievancePolicyChangedEvent
from backend.app.repositories import (
    CategoryRepository,
    DepartmentRepository,
    DepartmentTaskRepository,
    GrievanceEventRepository,
    GrievanceFeedbackRepository,
    GrievanceRepository,
    GrievanceWorkflowRepository,
    TalukaRepository,
)
from backend.app.repositories.profile import ProfileRepository
from backend.app.schemas.auth import AuthenticatedUserContext, DepartmentMembershipSummary
from backend.app.schemas.department_coordination import (
    DepartmentTaskCreateRequest,
    TaskCompleteRequest,
    TaskDependencyAddRequest,
    TaskProgressCreateRequest,
    TaskSeniorReassignRequest,
    TaskTransferRequest,
)
from backend.app.schemas.grievance import GrievanceCreateRequest
from backend.app.schemas.grievance_workflow import (
    GrievanceAssignRequest,
    GrievanceResolveRequest,
    GrievanceStartWorkRequest,
)
from backend.app.schemas.identity import DepartmentRole, PlatformRole, PreferredLanguage
from backend.app.services.department_coordination import DepartmentCoordinationService
from backend.app.services.e03_policy_reconciler import E03PolicyReconciler
from backend.app.services.exceptions import InvalidStatusTransitionError
from backend.app.services.grievance import GrievanceService
from backend.app.services.grievance_workflow import GrievanceWorkflowService
from backend.app.services.policy_reconciliation import (
    DEVEN_E03_CONSUMER,
    PolicyReconciliationRegistry,
)
from scripts.ci.verify_extension_01_postgres import (
    EXPECTED_TEST_DB,
    EXPECTED_TEST_MARKER,
    EXPECTED_TEST_USER,
    validate_disposable_database_url,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.getenv("RUN_DB_INTEGRATION_TESTS", "").strip().lower() != "true",
        reason="PostgreSQL 17 integration tests require RUN_DB_INTEGRATION_TESTS=true",
    ),
]

_SCRATCH_DB_PREFIX = "nyay_grievance_test_e03_"
_SCRATCH_DB_PATTERN = re.compile(r"^nyay_grievance_test_e03_[0-9a-f]{12}$")


def _replace_db_in_validated_url(raw_url: str, target_db: str) -> str:
    parsed = urlsplit(raw_url)
    return urlunsplit(
        (parsed.scheme, parsed.netloc, f"/{target_db}", parsed.query, parsed.fragment)
    )


def _run_sql_file(engine, rel_path: str, *, session_gucs: dict[str, str] | None = None) -> None:
    """FIX-01: Execute static SQL files verbatim with no_parameters=True so PostgreSQL %I/% formatting works."""
    root = Path(__file__).resolve().parents[2]
    sql = (root / rel_path).read_text(encoding="utf-8")
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        if session_gucs:
            for key, val in session_gucs.items():
                conn.execute(
                    text("SELECT pg_catalog.set_config(:k, :v, false)"),
                    {"k": key, "v": val},
                )
        failed = False
        try:
            conn.exec_driver_sql(sql, execution_options={"no_parameters": True})
        except BaseException:
            failed = True
            raise
        finally:
            if failed:
                # Discard/invalidate potentially aborted connection without masking original exception
                try:
                    conn.invalidate()
                except Exception:
                    pass
            elif session_gucs:
                for key in session_gucs:
                    try:
                        conn.execute(
                            text("SELECT pg_catalog.set_config(:k, '', false)"),
                            {"k": key},
                        )
                    except Exception:
                        pass


@contextmanager
def _isolated_disposable_db():
    """Clone validated nyay_grievance_test into a dedicated per-test PG17 scratch DB."""
    base_url = validate_disposable_database_url(os.getenv("TEST_DATABASE_URL"))
    scratch_db = f"{_SCRATCH_DB_PREFIX}{uuid4().hex[:12]}"
    if not _SCRATCH_DB_PATTERN.fullmatch(scratch_db):
        raise RuntimeError("Generated scratch database name failed safety validation.")

    admin_url = _replace_db_in_validated_url(base_url, "postgres")
    admin_engine = create_engine(admin_url, isolation_level="AUTOCOMMIT", pool_pre_ping=True)
    try:
        with admin_engine.connect() as conn:
            conn.execute(
                text(f'CREATE DATABASE "{scratch_db}" WITH TEMPLATE "{EXPECTED_TEST_DB}"')
            )
    finally:
        admin_engine.dispose()

    scratch_url = _replace_db_in_validated_url(base_url, scratch_db)
    test_engine = create_engine(scratch_url, pool_pre_ping=True)
    try:
        with test_engine.connect() as conn:
            cur_db, cur_user, ver_num = conn.execute(
                text(
                    "SELECT pg_catalog.current_database(), CURRENT_USER, "
                    "pg_catalog.current_setting('server_version_num')::integer"
                )
            ).one()
            if cur_db != scratch_db or cur_user != EXPECTED_TEST_USER:
                raise RuntimeError("Isolated scratch database identity mismatch.")
            if int(ver_num) < 170000 or int(ver_num) >= 180000:
                raise RuntimeError(f"Expected PG17 in scratch DB, got {ver_num}.")
            marker = conn.execute(
                text(
                    "SELECT marker FROM app.test_environment_marker "
                    "WHERE marker = :m LIMIT 1"
                ),
                {"m": EXPECTED_TEST_MARKER},
            ).scalar_one_or_none()
            if marker != EXPECTED_TEST_MARKER:
                raise RuntimeError("Scratch DB missing disposable marker.")

        SessionLocal = sessionmaker(
            bind=test_engine, autoflush=False, autocommit=False, expire_on_commit=False
        )
        yield test_engine, SessionLocal
    finally:
        test_engine.dispose()
        if _SCRATCH_DB_PATTERN.fullmatch(scratch_db):
            cleanup_engine = create_engine(
                admin_url, isolation_level="AUTOCOMMIT", pool_pre_ping=True
            )
            try:
                with cleanup_engine.connect() as conn:
                    conn.execute(
                        text(f'DROP DATABASE IF EXISTS "{scratch_db}" WITH (FORCE)')
                    )
            finally:
                cleanup_engine.dispose()


def _seed_user(
    session,
    *,
    role: str,
    department_roles: tuple[tuple[str, str], ...] = (),
) -> tuple[UUID, dict[str, UUID]]:
    """FIX-02: Respect Migration 004 trigger-provisioned app.profiles (update instead of duplicate insert)."""
    uid = uuid4()
    session.execute(
        text(
            "INSERT INTO auth.users (id, email) "
            "VALUES (:id, :email) ON CONFLICT (id) DO NOTHING"
        ),
        {"id": uid, "email": f"{role.lower()}-{uid.hex[:8]}@example.invalid"},
    )
    prof_count = session.execute(
        text("SELECT COUNT(*) FROM app.profiles WHERE id = :id"),
        {"id": uid},
    ).scalar_one()
    assert int(prof_count) == 1, "Migration 004 trigger must provision exactly one profile row."
    session.execute(
        text(
            "UPDATE app.profiles "
            "SET platform_role = :role, display_name = :name, "
            "    preferred_language = 'en', taluka_name = 'Nanded', is_active = true "
            "WHERE id = :id"
        ),
        {"id": uid, "role": role, "name": f"Synthetic {role}"},
    )
    mem_ids: dict[str, UUID] = {}
    for dept_id, dept_role in department_roles:
        mid = uuid4()
        session.execute(
            text(
                "INSERT INTO app.department_memberships "
                "(id, user_id, department_id, department_role, is_active) "
                "VALUES (:id, :uid, :dept, :drole, true)"
            ),
            {"id": mid, "uid": uid, "dept": dept_id, "drole": dept_role},
        )
        mem_ids[dept_id] = mid
    session.flush()
    return uid, mem_ids


def _ctx(
    user_id: UUID,
    *,
    platform_role: PlatformRole,
    memberships: tuple[tuple[str, DepartmentRole], ...] = (),
) -> AuthenticatedUserContext:
    return AuthenticatedUserContext(
        user_id=user_id,
        display_name="PG17 Test User",
        platform_role=platform_role,
        preferred_language=PreferredLanguage.ENGLISH,
        taluka_name="Nanded",
        is_active=True,
        department_memberships=tuple(
            DepartmentMembershipSummary(department_id=d, department_role=r)
            for d, r in memberships
        ),
    )


def _create_grievance(session, citizen_ctx: AuthenticatedUserContext, title: str) -> UUID:
    """FIX-03: Use actual GrievanceService.submit_grievance() contract returning (receipt, replayed)."""
    svc = GrievanceService(
        GrievanceRepository(session),
        GrievanceEventRepository(session),
        ProfileRepository(session),
        CategoryRepository(session),
        DepartmentRepository(session),
        TalukaRepository(session),
    )
    receipt, replayed = svc.submit_grievance(
        citizen_ctx,
        GrievanceCreateRequest(
            title=title,
            description="Burst drinking water pipeline affecting street road and wiring.",
            category_id="C003",
            taluka_name="Nanded",
            original_language=PreferredLanguage.ENGLISH,
        ),
        idempotency_key=uuid4(),
    )
    assert replayed is False
    return receipt.grievance_id


def test_e03_migration_014_persistence_auth_loops_workflow_and_reconciliation() -> None:
    with _isolated_disposable_db() as (engine, SessionLocal):
        _run_sql_file(engine, "scripts/sql/migrations/014_department_coordination_schema.sql")
        _run_sql_file(engine, "scripts/sql/verification/extension_03_department_coordination.sql")

        with SessionLocal() as session:
            cit_id, _ = _seed_user(session, role="CITIZEN")
            sup_d002_id, _ = _seed_user(
                session, role="STAFF", department_roles=(("D002", "SUPERVISOR"), ("D020", "SUPERVISOR"))
            )
            sup_d001_id, _ = _seed_user(
                session, role="STAFF", department_roles=(("D001", "SUPERVISOR"),)
            )
            off_d002_id, off_d002_mems = _seed_user(
                session, role="STAFF", department_roles=(("D002", "OFFICER"),)
            )
            off_d001_id, _ = _seed_user(
                session, role="STAFF", department_roles=(("D001", "OFFICER"),)
            )
            off_d003_id, _ = _seed_user(
                session, role="STAFF", department_roles=(("D003", "OFFICER"),)
            )
            session.commit()

            cit_ctx = _ctx(cit_id, platform_role=PlatformRole.CITIZEN)
            sup_d002_ctx = _ctx(
                sup_d002_id,
                platform_role=PlatformRole.STAFF,
                memberships=(
                    ("D002", DepartmentRole.SUPERVISOR),
                    ("D020", DepartmentRole.SUPERVISOR),
                ),
            )
            sup_d001_ctx = _ctx(
                sup_d001_id,
                platform_role=PlatformRole.STAFF,
                memberships=(("D001", DepartmentRole.SUPERVISOR),),
            )
            off_d002_ctx = _ctx(
                off_d002_id,
                platform_role=PlatformRole.STAFF,
                memberships=(("D002", DepartmentRole.OFFICER),),
            )
            off_d001_ctx = _ctx(
                off_d001_id,
                platform_role=PlatformRole.STAFF,
                memberships=(("D001", DepartmentRole.OFFICER),),
            )
            off_d003_ctx = _ctx(
                off_d003_id,
                platform_role=PlatformRole.STAFF,
                memberships=(("D003", DepartmentRole.OFFICER),),
            )

            gid_multi = _create_grievance(session, cit_ctx, "Burst water main in Ward 4")
            gid_legacy = _create_grievance(session, cit_ctx, "Single dept tap pressure low")

            svc = DepartmentCoordinationService(session)
            # EXP-4: citizen rejected
            with pytest.raises(AuthorizationError):
                svc.create_task(
                    cit_ctx,
                    gid_multi,
                    DepartmentTaskCreateRequest(
                        task_key="PG-UNAUTH",
                        title="Should fail",
                        department_id="D002",
                        owner_user_id=off_d002_id,
                        deadline_at=datetime(2026, 6, 10, 12, 0, tzinfo=UTC),
                    ),
                )

            # EXP-8: title PII redacted on write
            t_water = svc.create_task(
                sup_d002_ctx,
                gid_multi,
                DepartmentTaskCreateRequest(
                    task_key="PG-WATER-1",
                    title="Call 9876543210 repair main pipeline",
                    department_id="D002",
                    owner_user_id=off_d002_id,
                    deadline_at=datetime(2026, 6, 10, 12, 0, tzinfo=UTC),
                ),
            )
            assert "9876543210" not in t_water.title_redacted

            # FIX-04: Unrelated D001 supervisor cannot attach tasks to D002's grievance
            with pytest.raises(AuthorizationError):
                svc.create_task(
                    sup_d001_ctx,
                    gid_multi,
                    DepartmentTaskCreateRequest(
                        task_key="PG-ROAD-UNAUTH",
                        title="Unauthorized attachment",
                        department_id="D001",
                        owner_user_id=off_d001_id,
                        deadline_at=datetime(2026, 6, 12, 12, 0, tzinfo=UTC),
                    ),
                )

            # Primary grievance department supervisor (D002) authorizes linked D001 road task
            t_road = svc.create_task(
                sup_d002_ctx,
                gid_multi,
                DepartmentTaskCreateRequest(
                    task_key="PG-ROAD-1",
                    title="Resurface road above pipeline",
                    department_id="D001",
                    owner_user_id=off_d001_id,
                    deadline_at=datetime(2026, 6, 12, 12, 0, tzinfo=UTC),
                ),
            )

        # New independent session simulates service restart / scale-to-zero recovery
        with SessionLocal() as session2:
            svc2 = DepartmentCoordinationService(session2)
            # EXP-1: start t_road -> IN_PROGRESS, then add incomplete prereq t_water -> BLOCKED
            svc2.start_task(off_d001_ctx, t_road.id)
            blocked_road = svc2.add_dependency(
                sup_d001_ctx, t_road.id, TaskDependencyAddRequest(prerequisite_task_id=t_water.id)
            )
            assert blocked_road.status == "BLOCKED"
            with pytest.raises(InvalidStatusTransitionError):
                svc2.complete_task(
                    off_d001_ctx,
                    t_road.id,
                    TaskCompleteRequest(completion_summary="Early close"),
                )

            # EXP-3 & loop lock: D002 -> D003 -> D002 blocks, senior reassigns to D003 (leg 2)
            r1 = svc2.transfer_task(
                off_d002_ctx,
                t_water.id,
                TaskTransferRequest(
                    to_department_id="D003",
                    reason="Check storm drain first",
                    new_owner_user_id=off_d003_id,
                ),
            )
            assert r1.accepted is True
            # FIX-07: Trivial note ("Please check again") must NOT bypass loop detection!
            svc2.record_progress(
                off_d003_ctx,
                t_water.id,
                TaskProgressCreateRequest(summary="Please check again", progress_kind="NOTE"),
            )
            r2 = svc2.transfer_task(
                off_d003_ctx,
                t_water.id,
                TaskTransferRequest(
                    to_department_id="D002",
                    reason="Back to water",
                    new_owner_user_id=off_d002_id,
                ),
            )
            assert r2.loop_detected is True
            assert r2.transfer_blocked is True
            # FIX-05: Senior owner ID, role, and department are consistent and alert is in outbox
            assert r2.task.responsible_owner_user_id == sup_d002_id
            assert r2.task.responsible_owner_role == "SUPERVISOR"
            assert r2.task.responsible_department_id == "D020"
            from backend.app.repositories.staff_notification import StaffNotificationRepository

            d020_inbox, _, _ = StaffNotificationRepository(session2).list_notifications(
                user_id=sup_d002_id,
                department_ids=("D020",),
                supervisor_department_ids=("D020",),
                page=1,
                page_size=20,
            )
            assert any(
                item.grievance_id == gid_multi
                and (item.action_key or "").startswith("e03:loop:")
                for item in d020_inbox
            )
            # Non-supervisor officer must NOT see loop escalation alerts
            off_inbox, _, _ = StaffNotificationRepository(session2).list_notifications(
                user_id=off_d002_id,
                department_ids=("D002",),
                supervisor_department_ids=(),
                page=1,
                page_size=20,
            )
            assert not any((item.action_key or "").startswith("e03:loop:") for item in off_inbox)

            unlocked = svc2.senior_reassign_task(
                sup_d002_ctx,
                t_water.id,
                TaskSeniorReassignRequest(
                    target_department_id="D002",
                    new_owner_user_id=off_d002_id,
                    decision_reason="Water Supply owns primary shutoff",
                ),
            )
            assert unlocked.transfers_locked is False
            assert unlocked.transfer_leg_sequence == 2

            # EXP-6: Workflow service blocks multi-task grievance resolution until tasks complete,
            # while allowing legacy 0-task grievance to resolve normally!
            wf = GrievanceWorkflowService(
                GrievanceWorkflowRepository(session2),
                GrievanceRepository(session2),
                CategoryRepository(session2),
                DepartmentRepository(session2),
                feedback_repository=GrievanceFeedbackRepository(session2),
                department_task_repository=DepartmentTaskRepository(session2),
            )
            # Legacy 0-task grievance resolves cleanly
            wf.assign_grievance(
                sup_d002_ctx,
                gid_legacy,
                GrievanceAssignRequest(
                    officer_membership_id=off_d002_mems["D002"],
                    expected_version=1,
                    assignment_reason="Standard assignment",
                ),
                idempotency_key=uuid4(),
            )
            wf.start_work(
                off_d002_ctx,
                gid_legacy,
                GrievanceStartWorkRequest(expected_version=2),
                idempotency_key=uuid4(),
            )
            resolved_legacy = wf.resolve_grievance(
                off_d002_ctx,
                gid_legacy,
                GrievanceResolveRequest(
                    expected_version=3,
                    public_resolution_summary="Valve pressure restored.",
                ),
                idempotency_key=uuid4(),
            )
            assert resolved_legacy.status.value == "RESOLVED"

            # Multi-task grievance blocked while required tasks are incomplete
            wf.assign_grievance(
                sup_d002_ctx,
                gid_multi,
                GrievanceAssignRequest(
                    officer_membership_id=off_d002_mems["D002"],
                    expected_version=1,
                    assignment_reason="Multi-dept primary",
                ),
                idempotency_key=uuid4(),
            )
            wf.start_work(
                off_d002_ctx,
                gid_multi,
                GrievanceStartWorkRequest(expected_version=2),
                idempotency_key=uuid4(),
            )
            with pytest.raises(InvalidStatusTransitionError, match="required"):
                wf.resolve_grievance(
                    off_d002_ctx,
                    gid_multi,
                    GrievanceResolveRequest(
                        expected_version=3,
                        public_resolution_summary="Premature close attempt.",
                    ),
                    idempotency_key=uuid4(),
                )

            # E01 Policy reconciliation hook idempotently flags open task in D002
            @contextmanager
            def _open_session():
                s = SessionLocal()
                try:
                    yield s
                finally:
                    s.close()

            reconciler = E03PolicyReconciler(open_writable_session=_open_session)
            reg = PolicyReconciliationRegistry()
            reg.register(DEVEN_E03_CONSUMER, reconciler)
            ev = GrievancePolicyChangedEvent(
                event_id=uuid4(),
                grievance_id=gid_multi,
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
            reconciler.on_grievance_policy_changed(ev)
            reconciler.on_grievance_policy_changed(ev)  # idempotent

            # Complete t_water -> unblocks t_road -> complete t_road -> workflow resolve succeeds!
            svc2.record_progress(
                off_d002_ctx,
                t_water.id,
                TaskProgressCreateRequest(summary="Main valve replaced and tested."),
            )
            comp_water = svc2.complete_task(
                off_d002_ctx,
                t_water.id,
                TaskCompleteRequest(completion_summary="Water main restored."),
            )
            assert t_road.id in comp_water.unblocked_task_ids
            svc2.complete_task(
                off_d001_ctx,
                t_road.id,
                TaskCompleteRequest(completion_summary="Road resurfaced."),
            )
            resolved_multi = wf.resolve_grievance(
                off_d002_ctx,
                gid_multi,
                GrievanceResolveRequest(
                    expected_version=3,
                    public_resolution_summary="All departmental tasks completed.",
                ),
                idempotency_key=uuid4(),
            )
            assert resolved_multi.status.value == "RESOLVED"

            # Append-only triggers block DELETE on audit & transfer history
            for tbl in (
                "task_progress_entries",
                "task_transfer_history",
                "task_audit_events",
                "task_policy_reconciliations",
            ):
                with pytest.raises(DBAPIError):
                    session2.execute(text(f"DELETE FROM app.{tbl}"))
                session2.rollback()


def test_e03_migration_014_guarded_rollback_on_empty_db() -> None:
    with _isolated_disposable_db() as (engine, _SessionLocal):
        _run_sql_file(engine, "scripts/sql/migrations/014_department_coordination_schema.sql")

        # Without opt-in setting, rollback MUST fail
        with pytest.raises(DBAPIError):
            _run_sql_file(engine, "scripts/sql/rollback/014_department_coordination_schema.sql")

        # With explicit opt-in setting on empty tables, rollback succeeds cleanly
        _run_sql_file(
            engine,
            "scripts/sql/rollback/014_department_coordination_schema.sql",
            session_gucs={"app.allow_department_coordination_rollback": "true"},
        )
        with engine.connect() as conn:
            rem = conn.execute(
                text("SELECT pg_catalog.to_regclass('app.grievance_department_tasks')")
            ).scalar()
            assert rem is None


def test_e03_three_department_burst_pipeline_demonstration() -> None:
    """FIX-10: End-to-end 3-department burst pipeline (Water + Electricity parallel; Road blocked on Water)."""
    with _isolated_disposable_db() as (engine, SessionLocal):
        _run_sql_file(engine, "scripts/sql/migrations/014_department_coordination_schema.sql")
        _run_sql_file(engine, "scripts/sql/migrations/014_department_coordination_schema.sql")
        _run_sql_file(engine, "scripts/sql/verification/extension_03_department_coordination.sql")

        with SessionLocal() as session:
            cit_id, _ = _seed_user(session, role="CITIZEN")
            sup_water_id, _ = _seed_user(
                session, role="STAFF", department_roles=(("D002", "SUPERVISOR"), ("D020", "SUPERVISOR"))
            )
            off_water_id, off_water_mems = _seed_user(
                session, role="STAFF", department_roles=(("D002", "OFFICER"),)
            )
            off_elec_id, _ = _seed_user(
                session, role="STAFF", department_roles=(("D005", "OFFICER"),)
            )
            off_road_id, _ = _seed_user(
                session, role="STAFF", department_roles=(("D001", "OFFICER"),)
            )
            session.commit()

            # Verify actual department names in disposable fixture (D002=Water, D005=Electricity, D001=Public Works)
            dept_names = dict(
                session.execute(
                    text(
                        "SELECT department_id, department_name FROM app.department_directory "
                        "WHERE department_id IN ('D001', 'D002', 'D005')"
                    )
                ).all()
            )
            assert "Water" in dept_names["D002"]
            assert "Electricity" in dept_names["D005"]

            cit_ctx = _ctx(cit_id, platform_role=PlatformRole.CITIZEN)
            sup_water_ctx = _ctx(
                sup_water_id,
                platform_role=PlatformRole.STAFF,
                memberships=(("D002", DepartmentRole.SUPERVISOR), ("D020", DepartmentRole.SUPERVISOR)),
            )
            off_water_ctx = _ctx(
                off_water_id,
                platform_role=PlatformRole.STAFF,
                memberships=(("D002", DepartmentRole.OFFICER),),
            )
            off_elec_ctx = _ctx(
                off_elec_id,
                platform_role=PlatformRole.STAFF,
                memberships=(("D005", DepartmentRole.OFFICER),),
            )
            off_road_ctx = _ctx(
                off_road_id,
                platform_role=PlatformRole.STAFF,
                memberships=(("D001", DepartmentRole.OFFICER),),
            )

            gid = _create_grievance(
                session,
                cit_ctx,
                "A major water pipeline burst has damaged the road and a nearby streetlight.",
            )
            svc = DepartmentCoordinationService(session)
            t_a = svc.create_task(
                sup_water_ctx,
                gid,
                DepartmentTaskCreateRequest(
                    task_key="DEMO-WATER-A",
                    title="Repair the damaged pipeline",
                    department_id="D002",
                    owner_user_id=off_water_id,
                    deadline_at=datetime(2026, 6, 10, 12, 0, tzinfo=UTC),
                ),
            )
            t_b = svc.create_task(
                sup_water_ctx,
                gid,
                DepartmentTaskCreateRequest(
                    task_key="DEMO-ELEC-B",
                    title="Inspect the damaged streetlight",
                    department_id="D005",
                    owner_user_id=off_elec_id,
                    deadline_at=datetime(2026, 6, 10, 12, 0, tzinfo=UTC),
                ),
            )
            t_c = svc.create_task(
                sup_water_ctx,
                gid,
                DepartmentTaskCreateRequest(
                    task_key="DEMO-ROAD-C",
                    title="Repair the damaged road",
                    department_id="D001",
                    owner_user_id=off_road_id,
                    deadline_at=datetime(2026, 6, 12, 12, 0, tzinfo=UTC),
                    prerequisite_task_ids=(t_a.id,),
                ),
            )
            assert t_a.status == "READY"
            assert t_b.status == "READY"
            assert t_c.status == "BLOCKED"

            # 1. A and B start independently in parallel
            assert svc.start_task(off_water_ctx, t_a.id).status == "IN_PROGRESS"
            assert svc.start_task(off_elec_ctx, t_b.id).status == "IN_PROGRESS"

            # 2-3. C cannot start or complete while A is incomplete
            with pytest.raises(InvalidStatusTransitionError):
                svc.start_task(off_road_ctx, t_c.id)
            with pytest.raises(InvalidStatusTransitionError):
                svc.complete_task(off_road_ctx, t_c.id, TaskCompleteRequest(completion_summary="Too early"))

            # 4. Parent grievance cannot resolve
            wf = GrievanceWorkflowService(
                GrievanceWorkflowRepository(session),
                GrievanceRepository(session),
                CategoryRepository(session),
                DepartmentRepository(session),
                feedback_repository=GrievanceFeedbackRepository(session),
                department_task_repository=DepartmentTaskRepository(session),
            )
            wf.assign_grievance(
                sup_water_ctx,
                gid,
                GrievanceAssignRequest(
                    officer_membership_id=off_water_mems["D002"],
                    expected_version=1,
                    assignment_reason="Coordinate 3-dept pipeline burst",
                ),
                idempotency_key=uuid4(),
            )
            wf.start_work(off_water_ctx, gid, GrievanceStartWorkRequest(expected_version=2), idempotency_key=uuid4())
            with pytest.raises(InvalidStatusTransitionError):
                wf.resolve_grievance(
                    off_water_ctx,
                    gid,
                    GrievanceResolveRequest(
                        expected_version=3,
                        public_resolution_summary="Attempted premature resolution while required tasks remain incomplete.",
                    ),
                    idempotency_key=uuid4(),
                )

            # 5. B completes without unblocking C
            comp_b = svc.complete_task(off_elec_ctx, t_b.id, TaskCompleteRequest(completion_summary="Streetlight isolated and inspected"))
            assert comp_b.unblocked_task_ids == ()
            with pytest.raises(InvalidStatusTransitionError):
                svc.start_task(off_road_ctx, t_c.id)

            # 6-7. A completes -> C becomes READY
            comp_a = svc.complete_task(off_water_ctx, t_a.id, TaskCompleteRequest(completion_summary="Main pipeline repaired and pressure tested"))
            assert t_c.id in comp_a.unblocked_task_ids

            # 8-9. C starts & completes -> parent grievance resolves cleanly
            assert svc.start_task(off_road_ctx, t_c.id).status == "IN_PROGRESS"
            svc.complete_task(off_road_ctx, t_c.id, TaskCompleteRequest(completion_summary="Road resurfaced"))
            res = wf.resolve_grievance(
                off_water_ctx,
                gid,
                GrievanceResolveRequest(expected_version=3, public_resolution_summary="All three departments completed work."),
                idempotency_key=uuid4(),
            )
            assert res.status.value == "RESOLVED"

        # 10. All audit events persist across a new independent session
        with SessionLocal() as fresh:
            audits = DepartmentCoordinationService(fresh).list_audit_events(
                sup_water_ctx, grievance_id=gid
            )
            assert len(audits.items) >= 8


def test_e03_fix01_exact_loop_notification_scoping_postgres() -> None:
    """FIX-01 PG17: Exact task + transfer-leg loop escalation scoping across two supervisors on one grievance."""
    from backend.app.repositories.staff_notification import StaffNotificationRepository
    from backend.app.schemas.common import PaginationParams
    from backend.app.services.exceptions import ResourceNotFoundError
    from backend.app.services.staff_notification import StaffNotificationService

    with _isolated_disposable_db() as (engine, SessionLocal):
        _run_sql_file(engine, "scripts/sql/migrations/014_department_coordination_schema.sql")

        with SessionLocal() as session:
            cit_id, _ = _seed_user(session, role="CITIZEN")
            sup_a_id, _ = _seed_user(session, role="STAFF", department_roles=(("D020", "SUPERVISOR"), ("D002", "SUPERVISOR")))
            sup_b_id, _ = _seed_user(session, role="STAFF", department_roles=(("D020", "SUPERVISOR"),))
            off_w_id, _ = _seed_user(session, role="STAFF", department_roles=(("D002", "OFFICER"),))
            off_e_id, _ = _seed_user(session, role="STAFF", department_roles=(("D005", "OFFICER"),))
            session.commit()

            cit_ctx = _ctx(cit_id, platform_role=PlatformRole.CITIZEN)
            sup_a_ctx = _ctx(sup_a_id, platform_role=PlatformRole.STAFF, memberships=(("D020", DepartmentRole.SUPERVISOR), ("D002", DepartmentRole.SUPERVISOR)))
            sup_b_ctx = _ctx(sup_b_id, platform_role=PlatformRole.STAFF, memberships=(("D020", DepartmentRole.SUPERVISOR),))
            off_w_ctx = _ctx(off_w_id, platform_role=PlatformRole.STAFF, memberships=(("D002", DepartmentRole.OFFICER),))
            off_e_ctx = _ctx(off_e_id, platform_role=PlatformRole.STAFF, memberships=(("D005", DepartmentRole.OFFICER),))

            gid = _create_grievance(session, cit_ctx, "Burst pipe affecting water and streetlight in Nanded.")
            svc = DepartmentCoordinationService(session)
            t_a = svc.create_task(
                sup_a_ctx, gid,
                DepartmentTaskCreateRequest(
                    task_key="LOOP-A", title="Task A pipeline", department_id="D002",
                    owner_user_id=off_w_id, deadline_at=datetime(2026, 6, 15, tzinfo=UTC),
                ),
            )
            t_b = svc.create_task(
                sup_a_ctx, gid,
                DepartmentTaskCreateRequest(
                    task_key="LOOP-B", title="Task B streetlight", department_id="D002",
                    owner_user_id=off_w_id, deadline_at=datetime(2026, 6, 15, tzinfo=UTC),
                ),
            )

            # Loop Task A (leg 0) and Task B (leg 0)
            for t in (t_a, t_b):
                svc.transfer_task(off_w_ctx, t.id, TaskTransferRequest(to_department_id="D005", reason="Hand off", new_owner_user_id=off_e_id))
                res = svc.transfer_task(off_e_ctx, t.id, TaskTransferRequest(to_department_id="D002", reason="Bounce back", new_owner_user_id=off_w_id))
                assert res.loop_detected is True

            # Assign distinct responsible supervisors: Task A -> Sup A, Task B -> Sup B
            session.execute(
                text("UPDATE app.grievance_department_tasks SET responsible_owner_user_id = :u WHERE id = :tid"),
                {"u": sup_a_id, "tid": t_a.id},
            )
            session.execute(
                text("UPDATE app.grievance_department_tasks SET responsible_owner_user_id = :u WHERE id = :tid"),
                {"u": sup_b_id, "tid": t_b.id},
            )
            session.commit()

            inbox = StaffNotificationService(StaffNotificationRepository(session))
            a_list = inbox.list_notifications(sup_a_ctx, pagination=PaginationParams(page=1, page_size=20), department_id="D020")
            b_list = inbox.list_notifications(sup_b_ctx, pagination=PaginationParams(page=1, page_size=20), department_id="D020")
            off_list = inbox.list_notifications(off_w_ctx, pagination=PaginationParams(page=1, page_size=20))

            assert a_list.total_items == 1 and a_list.unread_count == 1
            assert b_list.total_items == 1 and b_list.unread_count == 1
            assert a_list.items[0].id != b_list.items[0].id
            assert "Hand-off loop escalation" in a_list.items[0].title
            assert all("Hand-off loop escalation" not in item.title for item in off_list.items)

            # Sup A cannot mark Sup B's alert read
            with pytest.raises(ResourceNotFoundError):
                inbox.mark_read(sup_a_ctx, notification_id=b_list.items[0].id)

            # Sup A mark_all_read affects only Sup A's alert; Sup B still has unread_count == 1
            marked = inbox.mark_all_read(sup_a_ctx, department_id="D020")
            assert marked.marked_count == 1
            assert inbox.get_unread_count(sup_a_ctx, department_id="D020").unread_count == 0
            assert inbox.get_unread_count(sup_b_ctx, department_id="D020").unread_count == 1

            # Senior reassignment unlocks Task A (advances to leg 1): leg 0 alert is no longer visible/actionable
            svc.senior_reassign_task(
                sup_a_ctx, t_a.id,
                TaskSeniorReassignRequest(
                    target_department_id="D002",
                    new_owner_user_id=off_w_id,
                    decision_reason="Supervisor A taking corrective ownership for leg 1.",
                ),
            )
            a_after_unlock = inbox.list_notifications(sup_a_ctx, pagination=PaginationParams(page=1, page_size=20), department_id="D020")
            assert a_after_unlock.total_items == 0

            # Second loop on Task A (leg 1): Sup A sees ONLY leg 1 alert (never old leg 0)
            svc.transfer_task(off_w_ctx, t_a.id, TaskTransferRequest(to_department_id="D005", reason="Leg1 hop", new_owner_user_id=off_e_id))
            svc.transfer_task(off_e_ctx, t_a.id, TaskTransferRequest(to_department_id="D002", reason="Leg1 bounce", new_owner_user_id=off_w_id))
            session.execute(
                text("UPDATE app.grievance_department_tasks SET responsible_owner_user_id = :u WHERE id = :tid"),
                {"u": sup_a_id, "tid": t_a.id},
            )
            session.commit()
            a_leg1 = inbox.list_notifications(sup_a_ctx, pagination=PaginationParams(page=1, page_size=20), department_id="D020")
            assert a_leg1.total_items == 1 and a_leg1.unread_count == 1
            assert a_leg1.items[0].id != a_list.items[0].id


def test_e03_fix02_trustworthy_evidence_progress_postgres() -> None:
    """FIX-02 PG17: Citizen & stale pre-transfer evidence rejected; valid post-transfer officer evidence accepted."""
    from datetime import timedelta
    from backend.app.models.grievance_attachment import GrievanceAttachment
    from backend.app.models.grievance_workflow import GrievanceAssignment
    from backend.app.services.exceptions import ServiceValidationError

    with _isolated_disposable_db() as (engine, SessionLocal):
        _run_sql_file(engine, "scripts/sql/migrations/014_department_coordination_schema.sql")

        with SessionLocal() as session:
            cit_id, _ = _seed_user(session, role="CITIZEN")
            sup_id, sup_mems = _seed_user(
                session,
                role="STAFF",
                department_roles=(("D002", "SUPERVISOR"), ("D005", "SUPERVISOR"), ("D020", "SUPERVISOR")),
            )
            off_w_id, off_w_mems = _seed_user(session, role="STAFF", department_roles=(("D002", "OFFICER"),))
            off_e_id, _ = _seed_user(session, role="STAFF", department_roles=(("D005", "OFFICER"),))
            session.commit()

            cit_ctx = _ctx(cit_id, platform_role=PlatformRole.CITIZEN)
            sup_ctx = _ctx(
                sup_id,
                platform_role=PlatformRole.STAFF,
                memberships=(
                    ("D002", DepartmentRole.SUPERVISOR),
                    ("D005", DepartmentRole.SUPERVISOR),
                    ("D020", DepartmentRole.SUPERVISOR),
                ),
            )
            off_w_ctx = _ctx(off_w_id, platform_role=PlatformRole.STAFF, memberships=(("D002", DepartmentRole.OFFICER),))
            off_e_ctx = _ctx(off_e_id, platform_role=PlatformRole.STAFF, memberships=(("D005", DepartmentRole.OFFICER),))

            gid = _create_grievance(session, cit_ctx, "Water leak near electrical pole in Nanded.")
            t0 = datetime(2026, 6, 1, 8, 0, tzinfo=UTC)
            t1 = t0 + timedelta(hours=2)
            t2 = t0 + timedelta(hours=4)

            d002_asg_id = uuid4()
            asg1 = GrievanceAssignment(
                id=d002_asg_id,
                grievance_id=gid,
                department_id="D002",
                officer_membership_id=off_w_mems["D002"],
                assigned_by_membership_id=sup_mems["D002"],
                assigned_at=t0,
                is_active=True,
            )
            session.add(asg1)
            session.flush()

            def _insert_att(
                uploader: UUID,
                ev_type: str,
                sha: str,
                ts: datetime,
                status: str = "READY",
                asg_id: UUID | None = None,
            ) -> UUID:
                aid = uuid4()
                shard = aid.hex[:4]
                session.add(
                    GrievanceAttachment(
                        id=aid,
                        grievance_id=gid,
                        uploaded_by=uploader,
                        evidence_type=ev_type,
                        assignment_id=(asg_id or d002_asg_id) if ev_type == "OFFICER_RESOLUTION" else None,
                        storage_bucket="grievance-evidence",
                        storage_object_key=f"v1/{shard}/{aid}/image.webp",
                        thumbnail_object_key=f"v1/{shard}/{aid}/thumbnail.webp",
                        source_mime_type="image/jpeg",
                        source_size_bytes=1024,
                        source_sha256=sha,
                        mime_type="image/webp",
                        file_size_bytes=512,
                        thumbnail_size_bytes=128,
                        width=800,
                        height=600,
                        thumbnail_width=200,
                        thumbnail_height=150,
                        content_sha256=sha,
                        thumbnail_sha256=sha,
                        upload_status=status,
                        request_fingerprint=f"{aid.hex}{aid.hex}",
                        storage_object_written=True,
                        thumbnail_object_written=True,
                        pending_expires_at=ts + timedelta(hours=1),
                        created_at=ts,
                        updated_at=ts,
                        finalized_at=ts if status in {"READY", "LINKED"} else None,
                    )
                )
                session.flush()
                return aid

            cit_att = _insert_att(cit_id, "CITIZEN_INITIAL", "1" * 64, t0)
            old_off_att = _insert_att(off_w_id, "OFFICER_RESOLUTION", "2" * 64, t0 + timedelta(minutes=30))
            new_off_att = _insert_att(off_w_id, "OFFICER_RESOLUTION", "3" * 64, t2)

            # Rotate to a second active assignment cycle so Migration 011 allows inserting a duplicate-SHA256 attachment
            asg1.is_active = False
            asg1.ended_at = t2 + timedelta(minutes=1)
            asg1.ended_by_membership_id = sup_mems["D002"]
            asg1.end_reason = "Rotated assignment cycle"
            session.flush()
            d002_asg_id_2 = uuid4()
            session.add(
                GrievanceAssignment(
                    id=d002_asg_id_2,
                    grievance_id=gid,
                    department_id="D002",
                    officer_membership_id=off_w_mems["D002"],
                    assigned_by_membership_id=sup_mems["D002"],
                    assigned_at=t2 + timedelta(minutes=2),
                    is_active=True,
                )
            )
            session.flush()
            dup_sha_att = _insert_att(
                off_w_id,
                "OFFICER_RESOLUTION",
                "3" * 64,
                t2 + timedelta(minutes=5),
                asg_id=d002_asg_id_2,
            )
            session.commit()

            svc_t0 = DepartmentCoordinationService(session, clock=lambda: t0)
            task = svc_t0.create_task(
                sup_ctx, gid,
                DepartmentTaskCreateRequest(
                    task_key="EV-PG-1", title="Joint pole check", department_id="D005",
                    owner_user_id=off_e_id, deadline_at=t0 + timedelta(days=5),
                ),
            )
            svc_t1 = DepartmentCoordinationService(session, clock=lambda: t1)
            svc_t1.transfer_task(off_e_ctx, task.id, TaskTransferRequest(to_department_id="D002", reason="Check water main", new_owner_user_id=off_w_id))

            svc_t2 = DepartmentCoordinationService(session, clock=lambda: t2)
            # Citizen initial photo rejected on both record_progress and transfer_task
            with pytest.raises(ServiceValidationError):
                svc_t2.record_progress(off_w_ctx, task.id, TaskProgressCreateRequest(summary="Using citizen photo", evidence_attachment_id=cit_att))
            with pytest.raises(ServiceValidationError):
                svc_t2.transfer_task(off_w_ctx, task.id, TaskTransferRequest(to_department_id="D005", reason="Return with citizen photo", new_owner_user_id=off_e_id, progress_evidence_attachment_id=cit_att))

            # Old officer evidence predating t1 transfer rejected
            with pytest.raises(ServiceValidationError):
                svc_t2.record_progress(off_w_ctx, task.id, TaskProgressCreateRequest(summary="Old photo", evidence_attachment_id=old_off_att))

            # Valid post-transfer officer evidence accepted & increments progress_count
            updated = svc_t2.record_progress(off_w_ctx, task.id, TaskProgressCreateRequest(summary="Repaired leaking joint with field photo", evidence_attachment_id=new_off_att))
            assert updated.progress_count == 1

            # Reusing same attachment ID or identical SHA-256 rejected
            with pytest.raises(ServiceValidationError):
                svc_t2.record_progress(off_w_ctx, task.id, TaskProgressCreateRequest(summary="Reuse ID", evidence_attachment_id=new_off_att))
            with pytest.raises(ServiceValidationError):
                svc_t2.record_progress(off_w_ctx, task.id, TaskProgressCreateRequest(summary="Reuse SHA", evidence_attachment_id=dup_sha_att))


def test_e06_fix03_fix04_postgres_chronology_and_single_snapshot_load() -> None:
    """FIX-03 & FIX-04 PG17: Real PostgreSQL HotspotAnalyticsService uses GrievanceResolution.resolved_at, preserves NULL idempotency_key, and loads 1 policy snapshot per request."""
    from datetime import timedelta
    from backend.app.models.grievance import Grievance
    from backend.app.models.grievance_workflow import GrievanceAssignment, GrievanceResolution
    from backend.app.services.hotspots import HotspotAnalyticsService
    from backend.app.services.live_policy import DatabaseLivePolicyResolver

    with _isolated_disposable_db() as (engine, SessionLocal):
        with SessionLocal() as session:
            cit_id, _ = _seed_user(session, role="CITIZEN")
            sup_id, sup_mems = _seed_user(session, role="STAFF", department_roles=(("D002", "SUPERVISOR"),))
            off_id, off_mems = _seed_user(session, role="STAFF", department_roles=(("D002", "OFFICER"),))
            session.commit()

            sup_ctx = _ctx(sup_id, platform_role=PlatformRole.STAFF, memberships=(("D002", DepartmentRole.SUPERVISOR),))

            # Seed 2 operational grievances with NULL idempotency_key (Case B: Jan 1 repaired Feb 1, second complaint Jan 20)
            g1_id, g2_id = uuid4(), uuid4()
            jan1 = datetime(2026, 1, 1, 10, 0, tzinfo=UTC)
            jan20 = datetime(2026, 1, 20, 10, 0, tzinfo=UTC)
            feb1 = datetime(2026, 2, 1, 10, 0, tzinfo=UTC)

            g1 = Grievance(
                id=g1_id,
                tracking_number=f"NYAY-2026-{g1_id.hex[:12].upper()}",
                citizen_id=cit_id,
                title="Water pipeline leakage near Shivaji Nagar",
                description="Water pipeline leakage near Shivaji Nagar main road causing water loss.",
                category_id="C003",
                department_id="D002",
                taluka_name="Nanded",
                location_description="Shivaji Nagar Main Road",
                original_language="en",
                status="IN_PROGRESS",
                priority="MEDIUM",
                sla_days=3,
                sla_due_at=jan1 + timedelta(days=3),
                is_sensitive=False,
                identity_hiding=False,
                auto_resolution_allowed=False,
                submission_channel="WEB",
                submitted_at=jan1,
                updated_at=jan1,
                idempotency_key=None,
                request_fingerprint=None,
            )
            g2 = Grievance(
                id=g2_id,
                tracking_number=f"NYAY-2026-{g2_id.hex[:12].upper()}",
                citizen_id=cit_id,
                title="Water pipeline leakage near Shivaji Nagar",
                description="Water pipeline leakage near Shivaji Nagar main road causing water loss.",
                category_id="C003",
                department_id="D002",
                taluka_name="Nanded",
                location_description="Shivaji Nagar Main Road",
                original_language="en",
                status="SUBMITTED",
                priority="MEDIUM",
                sla_days=3,
                sla_due_at=jan20 + timedelta(days=3),
                is_sensitive=False,
                identity_hiding=False,
                auto_resolution_allowed=False,
                submission_channel="WEB",
                submitted_at=jan20,
                updated_at=jan20,
                idempotency_key=None,
                request_fingerprint=None,
            )
            session.add_all([g1, g2])
            session.flush()
            asg_id = uuid4()
            session.add(
                GrievanceAssignment(
                    id=asg_id,
                    grievance_id=g1_id,
                    department_id="D002",
                    officer_membership_id=off_mems["D002"],
                    assigned_by_membership_id=sup_mems["D002"],
                    assigned_at=jan1,
                    is_active=True,
                )
            )
            session.flush()
            session.add(
                GrievanceResolution(
                    grievance_id=g1_id,
                    assignment_id=asg_id,
                    resolved_by_membership_id=off_mems["D002"],
                    department_id="D002",
                    resolution_cycle=1,
                    public_resolution_summary="Repaired damaged pipeline joint and restored normal supply.",
                    resolved_at=feb1,
                    created_at=feb1,
                )
            )
            session.flush()
            g1.status = "RESOLVED"
            g1.updated_at = datetime(2026, 5, 1, tzinfo=UTC)  # Later unrelated updated_at must NOT override GrievanceResolution.resolved_at
            session.commit()

            resolver = DatabaseLivePolicyResolver(session)
            orig_load = resolver.get_active_snapshot_and_summary
            load_calls = {"count": 0}

            def _counting_load():
                load_calls["count"] += 1
                return orig_load()

            resolver.get_active_snapshot_and_summary = _counting_load  # type: ignore[method-assign]
            hs_svc = HotspotAnalyticsService(session, policy_resolver=resolver)
            resp = hs_svc.analyze(
                sup_ctx,
                taluka_name="Nanded",
                category_id="C003",
                include_history=False,
            )
            assert load_calls["count"] == 1
            assert resp.excluded_retry_ids == ()
            assert len(resp.supporting_references) == 2
            assert resp.classification == "SINGLE_INCIDENT_MULTIPLE_REPORTS"
