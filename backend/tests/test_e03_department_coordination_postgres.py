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
    root = Path(__file__).resolve().parents[2]
    sql = (root / rel_path).read_text(encoding="utf-8")
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        if session_gucs:
            for key, val in session_gucs.items():
                conn.execute(text(f"SELECT pg_catalog.set_config(:k, :v, false)"), {"k": key, "v": val})
        try:
            conn.exec_driver_sql(sql)
        finally:
            if session_gucs:
                for key in session_gucs:
                    conn.execute(text("SELECT pg_catalog.set_config(:k, '', false)"), {"k": key})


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
    uid = uuid4()
    session.execute(
        text(
            "INSERT INTO auth.users (id, email) "
            "VALUES (:id, :email) ON CONFLICT (id) DO NOTHING"
        ),
        {"id": uid, "email": f"{role.lower()}-{uid.hex[:8]}@example.invalid"},
    )
    session.execute(
        text(
            "INSERT INTO app.profiles "
            "(id, platform_role, display_name, preferred_language, taluka_name, is_active) "
            "VALUES (:id, :role, :name, 'en', 'Nanded', true)"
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
    svc = GrievanceService(
        GrievanceRepository(session),
        GrievanceEventRepository(session),
        ProfileRepository(session),
        CategoryRepository(session),
        DepartmentRepository(session),
        TalukaRepository(session),
    )
    res = svc.create_grievance(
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
    return res.grievance_id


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

            t_road = svc.create_task(
                sup_d001_ctx,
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
