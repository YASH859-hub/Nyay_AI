"""Comprehensive PostgreSQL 17 integration tests for Admin Governance (Migration 019).

Covers scenarios PG-01 through PG-40 against genuinely migrated disposable PostgreSQL 17
databases cloned from the validated `nyay_grievance_test` template DB.
Skips automatically unless RUN_DB_INTEGRATION_TESTS=true.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import re
from typing import Iterator
from urllib.parse import urlsplit, urlunsplit
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

from backend.app.api.auth_dependencies import get_current_user
from backend.app.api.dependencies import get_reference_db, get_writable_db
from backend.app.api.v1.admin import get_admin_write_service
from backend.app.main import app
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
from backend.app.repositories.admin import AdminRepository
from backend.app.repositories.profile import ProfileRepository
from backend.app.schemas.admin import AdminAssignGrievanceRequest
from backend.app.schemas.auth import AuthenticatedUserContext, DepartmentMembershipSummary
from backend.app.schemas.department_coordination import (
    DepartmentTaskCreateRequest,
    TaskDependencyAddRequest,
    TaskTransferRequest,
)
from backend.app.schemas.grievance import GrievanceCreateRequest
from backend.app.schemas.grievance_feedback import (
    GrievanceConfirmResolutionRequest,
    GrievanceDisputeResolutionRequest,
)
from backend.app.schemas.grievance_workflow import (
    GrievanceAssignRequest,
    GrievanceResolveRequest,
    GrievanceStartWorkRequest,
)
from backend.app.schemas.identity import DepartmentRole, PlatformRole, PreferredLanguage
from backend.app.services.admin import AdminService
from backend.app.services.department_coordination import DepartmentCoordinationService
from backend.app.services.grievance import GrievanceService
from backend.app.services.grievance_feedback import GrievanceFeedbackService
from backend.app.services.grievance_workflow import GrievanceWorkflowService
from backend.app.services.live_policy import DatabaseLivePolicyResolver
from backend.app.services.notification_outbox import NotificationOutboxService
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

_SCRATCH_DB_PREFIX = "nyay_grievance_test_adm_"
_SCRATCH_DB_PATTERN = re.compile(r"^nyay_grievance_test_adm_[0-9a-f]{12}$")


def _replace_db_in_validated_url(raw_url: str, target_db: str) -> str:
    parsed = urlsplit(raw_url)
    return urlunsplit(
        (parsed.scheme, parsed.netloc, f"/{target_db}", parsed.query, parsed.fragment)
    )


def _run_sql_file(engine, rel_path: str) -> None:
    root = Path(__file__).resolve().parents[2]
    sql = (root / rel_path).read_text(encoding="utf-8")
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        conn.exec_driver_sql(sql, execution_options={"no_parameters": True})


@contextmanager
def _isolated_disposable_db(*, apply_019: bool = True):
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

        if apply_019:
            _run_sql_file(test_engine, "scripts/sql/migrations/019_admin_governance.sql")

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
    session: Session,
    *,
    role: str,
    display_name: str | None = "Synthetic User",
    is_active: bool = True,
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
    prof_count = session.execute(
        text("SELECT COUNT(*) FROM app.profiles WHERE id = :id"),
        {"id": uid},
    ).scalar_one()
    assert int(prof_count) == 1
    session.execute(
        text(
            "UPDATE app.profiles "
            "SET platform_role = :role, display_name = :name, "
            "    preferred_language = 'en', taluka_name = 'Nanded', is_active = :active "
            "WHERE id = :id"
        ),
        {"id": uid, "role": role, "name": display_name, "active": is_active},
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
    display_name: str | None = "PG17 Actor",
    is_active: bool = True,
    memberships: tuple[tuple[str, DepartmentRole], ...] = (),
) -> AuthenticatedUserContext:
    return AuthenticatedUserContext(
        user_id=user_id,
        display_name=display_name,
        platform_role=platform_role,
        preferred_language=PreferredLanguage.ENGLISH,
        taluka_name="Nanded",
        is_active=is_active,
        department_memberships=tuple(
            DepartmentMembershipSummary(department_id=d, department_role=r)
            for d, r in memberships
        ),
    )


def _create_grievance_via_service(
    session: Session,
    citizen_id: UUID,
    *,
    category_id: str,
    title: str = "Water supply pipeline burst near market road",
    description: str = "Drinking water line has been leaking heavily since morning.",
) -> UUID:
    svc = GrievanceService(
        grievance_repository=GrievanceRepository(session),
        event_repository=GrievanceEventRepository(session),
        profile_repository=ProfileRepository(session),
        category_repository=CategoryRepository(session),
        department_repository=DepartmentRepository(session),
        taluka_repository=TalukaRepository(session),
    )
    receipt, replayed = svc.submit_grievance(
        _ctx(citizen_id, platform_role=PlatformRole.CITIZEN),
        GrievanceCreateRequest(
            title=title,
            description=description,
            category_id=category_id,
            taluka_name="Nanded",
            original_language="en",
            location_description="Near Main Square, Nanded",
        ),
        idempotency_key=uuid4(),
    )
    assert replayed is False
    return receipt.grievance_id


def _lookup_standard_and_sensitive_categories(session: Session) -> tuple[tuple[str, str], tuple[str, str]]:
    std = session.execute(
        text(
            "SELECT category_id, responsible_department_id FROM app.grievance_category_master "
            "WHERE sensitive IS FALSE AND identity_hiding IS FALSE ORDER BY category_id LIMIT 1"
        )
    ).one()
    sens = session.execute(
        text(
            "SELECT category_id, responsible_department_id FROM app.grievance_category_master "
            "WHERE sensitive IS TRUE OR identity_hiding IS TRUE ORDER BY category_id LIMIT 1"
        )
    ).one()
    return (str(std[0]), str(std[1])), (str(sens[0]), str(sens[1]))


def _lookup_other_department(session: Session, exclude_dept: str) -> str:
    row = session.execute(
        text(
            "SELECT department_id FROM app.department_directory "
            "WHERE department_id <> :d ORDER BY department_id LIMIT 1"
        ),
        {"d": exclude_dept},
    ).one()
    return str(row[0])


@contextmanager
def _admin_client(SessionLocal, initial_actor: AuthenticatedUserContext, *, notifications_enabled: bool = True):
    actor_box = {"user": initial_actor}

    def _override_read() -> Iterator[Session]:
        s = SessionLocal()
        try:
            s.execute(text("SET TRANSACTION READ ONLY"))
            yield s
        finally:
            s.rollback()
            s.close()

    def _override_write() -> Iterator[Session]:
        s = SessionLocal()
        try:
            yield s
        finally:
            s.close()

    def _override_write_svc() -> Iterator[AdminService]:
        s = SessionLocal()
        try:
            yield AdminService(
                AdminRepository(s),
                policy_resolver=DatabaseLivePolicyResolver(s),
                notifications=NotificationOutboxService(s, enabled=notifications_enabled),
            )
        finally:
            s.close()

    app.dependency_overrides[get_reference_db] = _override_read
    app.dependency_overrides[get_writable_db] = _override_write
    app.dependency_overrides[get_admin_write_service] = _override_write_svc
    app.dependency_overrides[get_current_user] = lambda: actor_box["user"]
    try:
        with TestClient(app) as client:
            yield client, actor_box
    finally:
        app.dependency_overrides.clear()


# ============================================================================
# PG-01..PG-04 & PG-28..PG-30 & PG-40: Migration 019, Verification, Immutability, Rollback
# ============================================================================

def test_pg01_to_pg04_and_pg28_to_pg30_and_pg40_migration_lifecycle_and_audit_immutability():
    with _isolated_disposable_db(apply_019=False) as (engine, SessionLocal):
        # Seed pre-019 identity and grievance data (PG-04)
        with SessionLocal() as s:
            (std_cat, std_dept), _ = _lookup_standard_and_sensitive_categories(s)
            citizen_id, _ = _seed_user(s, role="CITIZEN", display_name="Pre019 Citizen")
            admin_id, _ = _seed_user(s, role="ADMIN", display_name="Pre019 Admin")
            s.commit()
            gid = _create_grievance_via_service(s, citizen_id, category_id=std_cat)

        # PG-01: First application
        _run_sql_file(engine, "scripts/sql/migrations/019_admin_governance.sql")
        # PG-02: Repeated idempotent application
        _run_sql_file(engine, "scripts/sql/migrations/019_admin_governance.sql")
        # PG-03: Verification SQL passes cleanly
        _run_sql_file(engine, "scripts/sql/verification/admin_governance.sql")

        # PG-04: Pre-existing identity and grievance data preserved
        with SessionLocal() as s:
            assert s.execute(text("SELECT COUNT(*) FROM app.grievances WHERE id = :id"), {"id": gid}).scalar_one() == 1
            # Insert an audit event to test PG-28, PG-29, PG-30, PG-40
            audit_id = uuid4()
            s.execute(
                text(
                    "INSERT INTO app.admin_audit_events "
                    "(id, actor_user_id, action, target_entity_type, target_entity_id, reason, outcome, correlation_id) "
                    "VALUES (:id, :actor, 'TEST_EVENT', 'PROFILE', :target, 'Audit immutability test', 'SUCCEEDED', 'corr-0001')"
                ),
                {"id": audit_id, "actor": admin_id, "target": str(citizen_id)},
            )
            s.commit()

        # PG-28: UPDATE blocked
        with SessionLocal() as s:
            with pytest.raises(DBAPIError):
                s.execute(
                    text("UPDATE app.admin_audit_events SET reason = 'tampered' WHERE id = :id"),
                    {"id": audit_id},
                )
            s.rollback()

        # PG-29: DELETE blocked
        with SessionLocal() as s:
            with pytest.raises(DBAPIError):
                s.execute(text("DELETE FROM app.admin_audit_events WHERE id = :id"), {"id": audit_id})
            s.rollback()

        # PG-30: TRUNCATE blocked
        with SessionLocal() as s:
            with pytest.raises(DBAPIError):
                s.execute(text("TRUNCATE TABLE app.admin_audit_events"))
            s.rollback()

        # PG-40: Rollback refuses populated administrative audit history
        with pytest.raises(DBAPIError):
            _run_sql_file(engine, "scripts/sql/rollback/019_admin_governance.sql")


# ============================================================================
# PG-05..PG-11: Role Provisioning & Authorization Enforcement
# ============================================================================

def test_pg05_to_pg11_role_provisioning_and_authorization():
    with _isolated_disposable_db(apply_019=True) as (_, SessionLocal):
        with SessionLocal() as s:
            (_, dept1), _ = _lookup_standard_and_sensitive_categories(s)
            dept2 = _lookup_other_department(s, dept1)
            admin_id, _ = _seed_user(s, role="ADMIN", display_name="District Admin")
            inactive_admin_id, _ = _seed_user(s, role="ADMIN", display_name="Old Admin", is_active=False)
            citizen1_id, _ = _seed_user(s, role="CITIZEN", display_name="Citizen One")
            citizen2_id, _ = _seed_user(s, role="CITIZEN", display_name="Citizen Two")
            s.commit()

        admin_actor = _ctx(admin_id, platform_role=PlatformRole.ADMIN)
        with _admin_client(SessionLocal, admin_actor) as (client, actor_box):
            # PG-09: Non-admin denied
            actor_box["user"] = _ctx(citizen1_id, platform_role=PlatformRole.CITIZEN)
            assert client.get("/api/v1/admin/dashboard").status_code == 403
            # PG-10: Inactive admin denied
            actor_box["user"] = _ctx(inactive_admin_id, platform_role=PlatformRole.ADMIN, is_active=False)
            assert client.get("/api/v1/admin/dashboard").status_code == 403

            actor_box["user"] = admin_actor
            # PG-05: Citizen promoted to OFFICER
            r1 = client.post(
                f"/api/v1/admin/staff/{citizen1_id}/memberships",
                json={"department_id": dept1, "department_role": "OFFICER", "is_active": True, "reason": "Nodal officer appointment"},
            )
            assert r1.status_code == 201
            assert r1.json()["platform_role"] == "STAFF"

            # PG-06: Citizen promoted to SUPERVISOR
            r2 = client.post(
                f"/api/v1/admin/staff/{citizen2_id}/memberships",
                json={"department_id": dept1, "department_role": "SUPERVISOR", "is_active": True, "reason": "Supervisor appointment"},
            )
            assert r2.status_code == 201
            assert r2.json()["platform_role"] == "STAFF"

            # PG-07: Mixed department roles (OFFICER in dept1 + SUPERVISOR in dept2)
            r3 = client.post(
                f"/api/v1/admin/staff/{citizen1_id}/memberships",
                json={"department_id": dept2, "department_role": "SUPERVISOR", "is_active": True, "reason": "Secondary oversight role"},
            )
            assert r3.status_code == 201
            assert len(r3.json()["memberships"]) == 2

            # PG-08: Duplicate membership rejected (409)
            r_dup = client.post(
                f"/api/v1/admin/staff/{citizen1_id}/memberships",
                json={"department_id": dept1, "department_role": "SUPERVISOR", "is_active": True, "reason": "Duplicate department attempt"},
            )
            assert r_dup.status_code == 409

            # PG-11: Self-modification & self-deactivation prevented
            assert client.post(
                f"/api/v1/admin/staff/{admin_id}/memberships",
                json={"department_id": dept1, "department_role": "OFFICER", "is_active": True, "reason": "Self assign"},
            ).status_code == 403
            assert client.patch(
                f"/api/v1/admin/staff/{admin_id}/status",
                json={"is_active": False, "reason": "Self deactivate"},
            ).status_code == 403


# ============================================================================
# PG-12..PG-22 & PG-31..PG-39: Full Assignment, Reassignment, Overview, NULL names,
# Concurrency, Sensitivity, Notifications, Rollback, and End-to-End Lifecycle
# ============================================================================

def test_pg12_to_pg22_and_pg31_to_pg39_assignment_overview_privacy_and_full_lifecycle():
    with _isolated_disposable_db(apply_019=True) as (_, SessionLocal):
        with SessionLocal() as s:
            (std_cat, std_dept), (sens_cat, sens_dept) = _lookup_standard_and_sensitive_categories(s)
            other_dept = _lookup_other_department(s, std_dept)

            # Intentionally NULL display names (PG-15, PG-16)
            admin_id, _ = _seed_user(s, role="ADMIN", display_name=None)
            sup_id, sup_mems = _seed_user(s, role="STAFF", display_name=None, department_roles=((std_dept, "SUPERVISOR"),))
            off1_id, off1_mems = _seed_user(s, role="STAFF", display_name=None, department_roles=((std_dept, "OFFICER"),))
            off2_id, off2_mems = _seed_user(s, role="STAFF", display_name="Officer Two", department_roles=((std_dept, "OFFICER"),))
            off_other_id, off_other_mems = _seed_user(s, role="STAFF", display_name="Other Dept Officer", department_roles=((other_dept, "OFFICER"),))
            off_inactive_id, off_inactive_mems = _seed_user(s, role="STAFF", display_name="Inactive Officer", department_roles=((std_dept, "OFFICER"),))
            s.execute(text("UPDATE app.department_memberships SET is_active = false WHERE id = :id"), {"id": off_inactive_mems[std_dept]})
            if sens_dept != std_dept:
                sens_off_id, sens_off_mems = _seed_user(s, role="STAFF", display_name="Sens Dept Officer", department_roles=((sens_dept, "OFFICER"),))
                sens_off_mem = sens_off_mems[sens_dept]
            else:
                sens_off_mem = off1_mems[std_dept]
            citizen_id, _ = _seed_user(s, role="CITIZEN", display_name="Nanded Citizen")
            s.commit()

            gid_admin = _create_grievance_via_service(s, citizen_id, category_id=std_cat, title="Pipeline burst main road")
            gid_sup = _create_grievance_via_service(s, citizen_id, category_id=std_cat, title="Valve broken near school")
            gid_sens = _create_grievance_via_service(s, citizen_id, category_id=sens_cat, title="Protected sensitive report")
            gid_dispute = _create_grievance_via_service(s, citizen_id, category_id=std_cat, title="Second water leak")

            # PG-33: Supervisor-created historical assignment with NULL supervisor display_name
            wf_svc = GrievanceWorkflowService(
                workflow_repository=GrievanceWorkflowRepository(s),
                grievance_repository=GrievanceRepository(s),
                category_repository=CategoryRepository(s),
                department_repository=DepartmentRepository(s),
            )
            wf_svc.assign_grievance(
                _ctx(sup_id, platform_role=PlatformRole.STAFF, display_name=None, memberships=((std_dept, DepartmentRole.SUPERVISOR),)),
                gid_sup,
                GrievanceAssignRequest(
                    officer_membership_id=off1_mems[std_dept],
                    assignment_reason="Supervisor initial assignment",
                    expected_version=1,
                ),
                idempotency_key=uuid4(),
            )
            orig_sla = s.execute(text("SELECT sla_due_at FROM app.grievances WHERE id = :id"), {"id": gid_admin}).scalar_one()

        admin_actor = _ctx(admin_id, platform_role=PlatformRole.ADMIN, display_name=None)
        with _admin_client(SessionLocal, admin_actor, notifications_enabled=True) as (client, _):
            # PG-19: Invalid department officer rejected (409)
            assert client.post(
                f"/api/v1/admin/grievances/{gid_admin}/assign",
                json={"officer_membership_id": str(off_other_mems[other_dept]), "assignment_reason": "Wrong dept", "expected_version": 1},
            ).status_code == 409

            # PG-20: Inactive officer rejected (409)
            assert client.post(
                f"/api/v1/admin/grievances/{gid_admin}/assign",
                json={"officer_membership_id": str(off_inactive_mems[std_dept]), "assignment_reason": "Inactive officer", "expected_version": 1},
            ).status_code == 409

            # PG-21 & PG-22: Sensitive assignment protection (403) + privacy masking on list/detail
            assert client.post(
                f"/api/v1/admin/grievances/{gid_sens}/assign",
                json={"officer_membership_id": str(sens_off_mem), "assignment_reason": "Sensitive assign attempt", "expected_version": 1},
            ).status_code == 403
            sens_det = client.get(f"/api/v1/admin/grievances/{gid_sens}")
            assert sens_det.status_code == 200
            assert sens_det.json()["grievance"]["citizen_display_name"] == "Protected Citizen"

            # PG-12 & PG-31: Successful ADMIN assignment on PG17 + canonical NotificationOutbox
            r_asg = client.post(
                f"/api/v1/admin/grievances/{gid_admin}/assign",
                json={"officer_membership_id": str(off1_mems[std_dept]), "assignment_reason": "District admin assignment", "expected_version": 1},
            )
            assert r_asg.status_code == 200
            assert r_asg.json()["status"] == "ASSIGNED"
            assert r_asg.json()["version"] == 2
            assert r_asg.json()["officer_display_name"] == "Department Officer"

            with SessionLocal() as s:
                outbox_cnt = s.execute(
                    text("SELECT COUNT(*) FROM app.notification_outbox WHERE grievance_id = :id"),
                    {"id": gid_admin},
                ).scalar_one()
                assert outbox_cnt == 2  # citizen-demo + department-demo
                ev_meta = s.execute(
                    text(
                        "SELECT metadata FROM app.grievance_events "
                        "WHERE grievance_id = :id AND event_type = 'ASSIGNED' LIMIT 1"
                    ),
                    {"id": gid_admin},
                ).scalar_one()
                assert ev_meta == {"department_id": std_dept}

            # PG-17: Stale expected_version rejected (409)
            assert client.post(
                f"/api/v1/admin/grievances/{gid_admin}/reassign",
                json={"officer_membership_id": str(off2_mems[std_dept]), "reason": "Stale version", "expected_version": 1},
            ).status_code == 409

            # PG-13: Successful ADMIN reassignment on PG17 preserving SLA and history
            r_reasg = client.post(
                f"/api/v1/admin/grievances/{gid_admin}/reassign",
                json={"officer_membership_id": str(off2_mems[std_dept]), "reason": "Rebalance to Officer Two", "expected_version": 2},
            )
            assert r_reasg.status_code == 200
            assert r_reasg.json()["version"] == 3
            with SessionLocal() as s:
                cur_sla = s.execute(text("SELECT sla_due_at FROM app.grievances WHERE id = :id"), {"id": gid_admin}).scalar_one()
                assert cur_sla == orig_sla

            # PG-14: Assignment overview with populated mixed historical records (HTTP 200, no AttributeError)
            ov = client.get("/api/v1/admin/assignments/overview")
            assert ov.status_code == 200
            assert len(ov.json()["recent_reassignments"]) >= 3

            # PG-15 & PG-16: Grievance details with NULL supervisor / officer / admin display_names (HTTP 200)
            det_sup = client.get(f"/api/v1/admin/grievances/{gid_sup}")
            assert det_sup.status_code == 200
            assert det_sup.json()["assignments"][0]["assigned_by_label"] == "Department Supervisor"
            det_adm = client.get(f"/api/v1/admin/grievances/{gid_admin}")
            assert det_adm.status_code == 200
            assert det_adm.json()["assignments"][0]["assigned_by_label"] == "District Administrator"

            # Also assign gid_dispute to off2 for PG-38
            assert client.post(
                f"/api/v1/admin/grievances/{gid_dispute}/assign",
                json={"officer_membership_id": str(off2_mems[std_dept]), "assignment_reason": "Assign dispute test case", "expected_version": 1},
            ).status_code == 200

        # PG-18: Concurrent assignment conflict with independent PG17 sessions
        with SessionLocal() as s_prep:
            gid_conc = _create_grievance_via_service(s_prep, citizen_id, category_id=std_cat, title="Concurrency test leak")
        with SessionLocal() as s1, SessionLocal() as s2:
            svc1 = AdminService(AdminRepository(s1), notifications=NotificationOutboxService(s1, enabled=False))
            svc2 = AdminService(AdminRepository(s2), notifications=NotificationOutboxService(s2, enabled=False))
            svc1.assign_grievance(
                admin_actor,
                gid_conc,
                AdminAssignGrievanceRequest(
                    officer_membership_id=off1_mems[std_dept],
                    assignment_reason="Winner session 1",
                    expected_version=1,
                ),
            )
            with pytest.raises(Exception):
                svc2.assign_grievance(
                    admin_actor,
                    gid_conc,
                    AdminAssignGrievanceRequest(
                        officer_membership_id=off2_mems[std_dept],
                        assignment_reason="Loser session 2",
                        expected_version=1,
                    ),
                )

        # PG-32: Assignment rollback on injected persistence failure
        with SessionLocal() as s_prep:
            gid_rb = _create_grievance_via_service(s_prep, citizen_id, category_id=std_cat, title="Rollback test leak")
        with SessionLocal() as s_rb:
            repo_rb = AdminRepository(s_rb)
            orig_write_audit = repo_rb.write_audit_event

            def _boom(*args, **kwargs):
                raise RuntimeError("Injected persistence failure")

            repo_rb.write_audit_event = _boom  # type: ignore[method-assign]
            svc_rb = AdminService(repo_rb, notifications=NotificationOutboxService(s_rb, enabled=False))
            with pytest.raises(RuntimeError, match="Injected persistence failure"):
                svc_rb.assign_grievance(
                    admin_actor,
                    gid_rb,
                    AdminAssignGrievanceRequest(
                        officer_membership_id=off1_mems[std_dept],
                        assignment_reason="Should roll back cleanly",
                        expected_version=1,
                    ),
                )
            repo_rb.write_audit_event = orig_write_audit  # type: ignore[method-assign]
        with SessionLocal() as s_check:
            st, ver = s_check.execute(
                text("SELECT status, version FROM app.grievances WHERE id = :id"), {"id": gid_rb}
            ).one()
            assert st == "SUBMITTED" and ver == 1
            assert s_check.execute(
                text("SELECT COUNT(*) FROM app.grievance_assignments WHERE grievance_id = :id"),
                {"id": gid_rb},
            ).scalar_one() == 0

        # PG-34..PG-39: Officer retrieves, starts, resolves admin-assigned grievance;
        # Citizen confirms (gid_admin) and disputes (gid_dispute); cross-dept officer denied.
        off2_ctx = _ctx(off2_id, platform_role=PlatformRole.STAFF, display_name="Officer Two", memberships=((std_dept, DepartmentRole.OFFICER),))
        other_ctx = _ctx(off_other_id, platform_role=PlatformRole.STAFF, display_name="Other Dept Officer", memberships=((other_dept, DepartmentRole.OFFICER),))
        cit_ctx = _ctx(citizen_id, platform_role=PlatformRole.CITIZEN, display_name="Nanded Citizen")

        with SessionLocal() as s:
            wf_svc = GrievanceWorkflowService(
                workflow_repository=GrievanceWorkflowRepository(s),
                grievance_repository=GrievanceRepository(s),
                category_repository=CategoryRepository(s),
                department_repository=DepartmentRepository(s),
            )
            fb_svc = GrievanceFeedbackService(
                feedback_repository=GrievanceFeedbackRepository(s),
                grievance_repository=GrievanceRepository(s),
            )

            # PG-34: Officer retrieves admin-assigned grievance
            assigned_list = wf_svc.list_assigned_to_me(off2_ctx)
            assert any(item.grievance_id == gid_admin for item in assigned_list.items)

            # PG-39: Cross-department officer denied
            with pytest.raises(Exception):
                wf_svc.start_work(
                    other_ctx,
                    gid_admin,
                    GrievanceStartWorkRequest(expected_version=3),
                    idempotency_key=uuid4(),
                )

            # PG-35: Officer starts admin-assigned grievance
            started = wf_svc.start_work(
                off2_ctx,
                gid_admin,
                GrievanceStartWorkRequest(expected_version=3),
                idempotency_key=uuid4(),
            )
            assert started.status.value == "IN_PROGRESS"

            # PG-36: Officer resolves admin-assigned grievance
            resolved = wf_svc.resolve_grievance(
                off2_ctx,
                gid_admin,
                GrievanceResolveRequest(
                    expected_version=started.version,
                    public_resolution_summary="Replaced burst water pipeline section and verified pressure.",
                    internal_resolution_notes="Completed field inspection.",
                ),
                idempotency_key=uuid4(),
            )
            assert resolved.status.value == "RESOLVED"

            # PG-37: Citizen confirms officer resolution -> CLOSED
            res_id = s.execute(
                text("SELECT id FROM app.grievance_resolutions WHERE grievance_id = :id ORDER BY resolution_cycle DESC LIMIT 1"),
                {"id": gid_admin},
            ).scalar_one()
            confirmed = fb_svc.confirm_resolution(
                cit_ctx,
                gid_admin,
                GrievanceConfirmResolutionRequest(
                    resolution_id=res_id,
                    expected_version=resolved.version,
                    rating=5,
                    comment="Water supply restored cleanly.",
                ),
                idempotency_key=uuid4(),
            )
            assert confirmed.status.value == "CLOSED"

            # PG-38: Citizen disputes officer resolution -> REOPENED
            st2 = wf_svc.start_work(
                off2_ctx, gid_dispute, GrievanceStartWorkRequest(expected_version=2), idempotency_key=uuid4()
            )
            res2 = wf_svc.resolve_grievance(
                off2_ctx,
                gid_dispute,
                GrievanceResolveRequest(
                    expected_version=st2.version,
                    public_resolution_summary="Temporary clamp fitted on main valve.",
                ),
                idempotency_key=uuid4(),
            )
            res2_id = s.execute(
                text("SELECT id FROM app.grievance_resolutions WHERE grievance_id = :id ORDER BY resolution_cycle DESC LIMIT 1"),
                {"id": gid_dispute},
            ).scalar_one()
            disputed = fb_svc.dispute_resolution(
                cit_ctx,
                gid_dispute,
                GrievanceDisputeResolutionRequest(
                    resolution_id=res2_id,
                    expected_version=res2.version,
                    reason="Leakage resumed the next morning.",
                ),
                idempotency_key=uuid4(),
            )
            assert disputed.status.value == "REOPENED"


# ============================================================================
# PG-23..PG-27: Profile Deactivation Trigger Compliance & E03 Orphan Prevention
# ============================================================================

def test_pg23_to_pg27_profile_deactivation_and_e03_orphan_prevention():
    with _isolated_disposable_db(apply_019=True) as (_, SessionLocal):
        with SessionLocal() as s:
            (std_cat, dept1), _ = _lookup_standard_and_sensitive_categories(s)
            dept2 = _lookup_other_department(s, dept1)

            admin_id, _ = _seed_user(s, role="ADMIN", display_name="District Admin")
            citizen_id, _ = _seed_user(s, role="CITIZEN", display_name="Task Citizen")
            off_free_id, off_free_mems = _seed_user(
                s, role="STAFF", display_name="Free Officer", department_roles=((dept1, "OFFICER"), (dept2, "SUPERVISOR"))
            )
            off_task_id, off_task_mems = _seed_user(
                s, role="STAFF", display_name="Task Owner Officer", department_roles=((dept1, "OFFICER"),)
            )
            off_dept2_id, off_dept2_mems = _seed_user(
                s, role="STAFF", display_name="Dept2 Officer", department_roles=((dept2, "OFFICER"),)
            )
            s.commit()

            gid = _create_grievance_via_service(s, citizen_id, category_id=std_cat, title="Burst pipe with E03 tasks")
            coord = DepartmentCoordinationService(s)
            deadline = datetime.now(timezone.utc) + timedelta(days=3)

            off_task_ctx = _ctx(off_task_id, platform_role=PlatformRole.STAFF, memberships=((dept1, DepartmentRole.OFFICER),))
            t_ready = coord.create_task(
                off_task_ctx,
                gid,
                DepartmentTaskCreateRequest(
                    task_key="PG24-VALVE-SHUTOFF",
                    title="Shut off main water valve",
                    department_id=dept1,
                    owner_user_id=off_task_id,
                    deadline_at=deadline,
                    is_required=True,
                ),
            )
            t_blocked = coord.create_task(
                _ctx(off_dept2_id, platform_role=PlatformRole.STAFF, memberships=((dept2, DepartmentRole.OFFICER),)),
                gid,
                DepartmentTaskCreateRequest(
                    task_key="PG26-ROAD-RESTORE",
                    title="Restore road asphalt after valve fix",
                    department_id=dept2,
                    owner_user_id=off_dept2_id,
                    deadline_at=deadline + timedelta(days=1),
                    is_required=True,
                ),
            )
            coord.add_dependency(
                _ctx(off_dept2_id, platform_role=PlatformRole.STAFF, memberships=((dept2, DepartmentRole.OFFICER),)),
                t_blocked.id,
                TaskDependencyAddRequest(prerequisite_task_id=t_ready.id),
            )

        admin_actor = _ctx(admin_id, platform_role=PlatformRole.ADMIN, display_name="District Admin")
        with _admin_client(SessionLocal, admin_actor, notifications_enabled=False) as (client, _):
            # PG-23: Deactivate multi-department staff with zero responsibilities succeeds cleanly (Migration 004 trigger safe!)
            r_deact = client.patch(
                f"/api/v1/admin/staff/{off_free_id}/status",
                json={"is_active": False, "reason": "Transferred out of district"},
            )
            assert r_deact.status_code == 200
            assert r_deact.json()["is_active"] is False
            assert all(m["is_active"] is False for m in r_deact.json()["memberships"])

            # Reactivation does NOT silently restore previously deactivated memberships
            r_react = client.patch(
                f"/api/v1/admin/staff/{off_free_id}/status",
                json={"is_active": True, "reason": "Returned to district"},
            )
            assert r_react.status_code == 200
            assert r_react.json()["is_active"] is True
            assert all(m["is_active"] is False for m in r_react.json()["memberships"])

            # PG-24 & PG-25: READY E03 task blocks BOTH membership deactivation AND profile deactivation (409)
            r_mem_block = client.patch(
                f"/api/v1/admin/staff/{off_task_id}/memberships/{off_task_mems[dept1]}",
                json={"is_active": False, "reason": "Attempt removing READY task owner"},
            )
            assert r_mem_block.status_code == 409
            assert "departmental task" in r_mem_block.json()["error"]["message"].lower()

            r_prof_block = client.patch(
                f"/api/v1/admin/staff/{off_task_id}/status",
                json={"is_active": False, "reason": "Attempt deactivating READY task owner"},
            )
            assert r_prof_block.status_code == 409

            # PG-26: BLOCKED E03 task blocks owner membership removal (409)
            r_blk_mem = client.patch(
                f"/api/v1/admin/staff/{off_dept2_id}/memberships/{off_dept2_mems[dept2]}",
                json={"is_active": False, "reason": "Attempt removing BLOCKED task owner"},
            )
            assert r_blk_mem.status_code == 409

            # PG-27: Transfer READY task from dept1 -> dept2 (off_dept2_id); now off_task_id can be deactivated!
            with SessionLocal() as s:
                coord = DepartmentCoordinationService(s)
                coord.transfer_task(
                    _ctx(off_task_id, platform_role=PlatformRole.STAFF, memberships=((dept1, DepartmentRole.OFFICER),)),
                    t_ready.id,
                    TaskTransferRequest(
                        to_department_id=dept2,
                        new_owner_user_id=off_dept2_id,
                        reason="Handover to Dept2 for joint execution",
                    ),
                )

            r_prev_ok = client.patch(
                f"/api/v1/admin/staff/{off_task_id}/memberships/{off_task_mems[dept1]}",
                json={"is_active": False, "reason": "Task transferred cleanly"},
            )
            assert r_prev_ok.status_code == 200
