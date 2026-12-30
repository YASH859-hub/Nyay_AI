"""Comprehensive regression tests for Admin Governance APIs (auth, roles, assignment, privacy, audits)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Iterator
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from backend.app.api.auth_dependencies import get_current_user
from backend.app.api.dependencies import get_reference_db, get_writable_db
from backend.app.api.v1.admin import get_admin_write_service
from backend.app.database.base import Base
from backend.app.main import app
from backend.app.models.admin_audit import AdminAuditEvent
from backend.app.models.category import GrievanceCategory
from backend.app.models.department import Department
from backend.app.models.department_coordination import GrievanceDepartmentTask
from backend.app.models.department_membership import DepartmentMembership
from backend.app.models.grievance import Grievance
from backend.app.models.grievance_event import GrievanceEvent
from backend.app.models.grievance_workflow import (
    GrievanceAssignment,
    GrievanceResolution,
    GrievanceWorkflowAudit,
    GrievanceWorkflowRequest,
)
from backend.app.models.notification import NotificationDelivery, NotificationOutbox
from backend.app.models.profile import Profile
from backend.app.models.taluka import Taluka
from backend.app.repositories.admin import AdminRepository
from backend.app.schemas.auth import AuthenticatedUserContext, DepartmentMembershipSummary
from backend.app.schemas.identity import DepartmentRole, PlatformRole, PreferredLanguage
from backend.app.services.admin import AdminService
from backend.app.services.notification_outbox import NotificationOutboxService


@pytest.fixture()
def admin_env():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        execution_options={"schema_translate_map": {"app": None}},
    )

    @event.listens_for(engine, "connect")
    def _set_sqlite_pragma(dbapi_connection, _connection_record):
        dbapi_connection.create_function("btrim", 1, lambda v: v.strip() if isinstance(v, str) else v)
        dbapi_connection.create_function("gen_random_uuid", 0, lambda: str(uuid4()))
        dbapi_connection.create_function("char_length", 1, lambda v: len(v) if isinstance(v, str) else 0)
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    tables = [
        Taluka.__table__,
        Department.__table__,
        GrievanceCategory.__table__,
        Profile.__table__,
        DepartmentMembership.__table__,
        Grievance.__table__,
        GrievanceEvent.__table__,
        GrievanceAssignment.__table__,
        GrievanceResolution.__table__,
        GrievanceWorkflowAudit.__table__,
        GrievanceWorkflowRequest.__table__,
        GrievanceDepartmentTask.__table__,
        NotificationOutbox.__table__,
        NotificationDelivery.__table__,
        AdminAuditEvent.__table__,
    ]
    Base.metadata.create_all(engine, tables=tables)
    with engine.begin() as conn:
        conn.exec_driver_sql("ALTER TABLE grievance_assignments ADD COLUMN assigned_by_admin_user_id CHAR(32)")
        conn.exec_driver_sql("ALTER TABLE grievance_assignments ADD COLUMN ended_by_admin_user_id CHAR(32)")
        conn.exec_driver_sql("ALTER TABLE grievance_workflow_audit ADD COLUMN actor_admin_user_id CHAR(32)")
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    now = datetime.now(timezone.utc)
    admin_id = uuid4()
    admin_inactive_id = uuid4()
    citizen_id = uuid4()
    officer_id = uuid4()
    officer2_id = uuid4()
    supervisor_id = uuid4()
    officer_mem_id = uuid4()
    officer2_mem_id = uuid4()
    sup_mem_id = uuid4()

    with SessionLocal() as seed:
        seed.add_all(
            [
                Taluka(name="Nanded"),
                Taluka(name="Hadgaon"),
                Department(
                    department_id="D001",
                    department_name="Water Supply Department",
                    service_scope="Water",
                    jurisdiction_type="District",
                    jurisdiction_mapping="All",
                    is_real_contact=False,
                ),
                Department(
                    department_id="D002",
                    department_name="Public Works Department",
                    service_scope="Roads",
                    jurisdiction_type="District",
                    jurisdiction_mapping="All",
                    is_real_contact=False,
                ),
                GrievanceCategory(
                    category_id="C001",
                    category="Water Supply",
                    subcategory="Pipeline Leak",
                    responsible_department_id="D001",
                    responsible_department="Water Supply Department",
                    default_assignee="Officer",
                    sla_days=3,
                    sensitive=False,
                    identity_hiding=False,
                    default_priority="HIGH",
                    auto_resolution_allowed=True,
                    policy_note="Standard water rule",
                ),
                GrievanceCategory(
                    category_id="C099",
                    category="Vigilance",
                    subcategory="Sensitive Complaint",
                    responsible_department_id="D001",
                    responsible_department="Water Supply Department",
                    default_assignee="Supervisor",
                    sla_days=5,
                    sensitive=True,
                    identity_hiding=True,
                    default_priority="CRITICAL",
                    auto_resolution_allowed=False,
                    policy_note="Protected sensitive category",
                ),
                Profile(id=admin_id, display_name="District Admin", platform_role="ADMIN", preferred_language="en", is_active=True),
                Profile(id=admin_inactive_id, display_name="Old Admin", platform_role="ADMIN", preferred_language="en", is_active=False),
                Profile(id=citizen_id, display_name="Ramesh Citizen", platform_role="CITIZEN", preferred_language="en", taluka_name="Nanded", is_active=True),
                Profile(id=officer_id, display_name="Officer One", platform_role="STAFF", preferred_language="en", is_active=True),
                Profile(id=officer2_id, display_name="Officer Two", platform_role="STAFF", preferred_language="en", is_active=True),
                Profile(id=supervisor_id, display_name="Supervisor One", platform_role="STAFF", preferred_language="en", is_active=True),
                DepartmentMembership(id=officer_mem_id, user_id=officer_id, department_id="D001", department_role="OFFICER", is_active=True),
                DepartmentMembership(id=officer2_mem_id, user_id=officer2_id, department_id="D001", department_role="OFFICER", is_active=True),
                DepartmentMembership(id=sup_mem_id, user_id=supervisor_id, department_id="D001", department_role="SUPERVISOR", is_active=True),
            ]
        )

        # Normal unassigned grievance + sensitive grievance + overdue grievance
        g_normal = Grievance(
            id=uuid4(),
            tracking_number="NYAY-2026-NORM001",
            citizen_id=citizen_id,
            title="Water pipeline leakage at Vishnupuri",
            description="Major water pipeline leak near main square.",
            original_language="en",
            category_id="C001",
            department_id="D001",
            taluka_name="Nanded",
            status="SUBMITTED",
            priority="HIGH",
            sla_days=3,
            sla_due_at=now + timedelta(days=2),
            is_sensitive=False,
            identity_hiding=False,
            auto_resolution_allowed=True,
            submission_channel="WEB",
            submitted_at=now - timedelta(hours=5),
            idempotency_key=uuid4(),
            version=1,
        )
        g_sensitive = Grievance(
            id=uuid4(),
            tracking_number="NYAY-2026-SENS002",
            citizen_id=citizen_id,
            title="Confidential harassment report",
            description="Private whistleblower evidence 9876543210",
            original_language="en",
            category_id="C099",
            department_id="D001",
            taluka_name="Hadgaon",
            status="SUBMITTED",
            priority="CRITICAL",
            sla_days=5,
            sla_due_at=now - timedelta(hours=4),  # overdue
            is_sensitive=True,
            identity_hiding=True,
            auto_resolution_allowed=False,
            submission_channel="WEB",
            submitted_at=now - timedelta(days=6),
            idempotency_key=uuid4(),
            version=1,
        )
        seed.add_all([g_normal, g_sensitive])
        seed.commit()
        g_normal_id = g_normal.id
        g_sensitive_id = g_sensitive.id

    def _override_db() -> Iterator[Session]:
        s = SessionLocal()
        try:
            yield s
        finally:
            s.close()

    current_actor: dict[str, AuthenticatedUserContext] = {
        "user": AuthenticatedUserContext(
            user_id=admin_id,
            display_name="District Admin",
            platform_role=PlatformRole.ADMIN,
            preferred_language=PreferredLanguage.ENGLISH,
            is_active=True,
            department_memberships=(),
        )
    }

    def _override_write_svc() -> Iterator[AdminService]:
        s = SessionLocal()
        try:
            yield AdminService(
                AdminRepository(s),
                notifications=NotificationOutboxService(s, enabled=True),
            )
        finally:
            s.close()

    app.dependency_overrides[get_reference_db] = _override_db
    app.dependency_overrides[get_writable_db] = _override_db
    app.dependency_overrides[get_admin_write_service] = _override_write_svc
    app.dependency_overrides[get_current_user] = lambda: current_actor["user"]

    try:
        with TestClient(app) as client:
            yield {
                "client": client,
                "SessionLocal": SessionLocal,
                "actor": current_actor,
                "ids": {
                    "admin": admin_id,
                    "admin_inactive": admin_inactive_id,
                    "citizen": citizen_id,
                    "officer": officer_id,
                    "officer2": officer2_id,
                    "supervisor": supervisor_id,
                    "officer_mem": officer_mem_id,
                    "officer2_mem": officer2_mem_id,
                    "sup_mem": sup_mem_id,
                    "g_normal": g_normal_id,
                    "g_sensitive": g_sensitive_id,
                },
            }
    finally:
        app.dependency_overrides.pop(get_reference_db, None)
        app.dependency_overrides.pop(get_writable_db, None)
        app.dependency_overrides.pop(get_admin_write_service, None)
        app.dependency_overrides.pop(get_current_user, None)
        engine.dispose()


def _set_role(actor_box, user_id: UUID, role: PlatformRole, *, active: bool = True, mems=()):
    actor_box["user"] = AuthenticatedUserContext(
        user_id=user_id,
        display_name="Test User",
        platform_role=role,
        preferred_language=PreferredLanguage.ENGLISH,
        is_active=active,
        department_memberships=mems,
    )


def test_non_admin_and_inactive_admin_rejected(admin_env):
    client = admin_env["client"]
    ids = admin_env["ids"]
    actor = admin_env["actor"]

    # Citizen
    _set_role(actor, ids["citizen"], PlatformRole.CITIZEN)
    assert client.get("/api/v1/admin/dashboard").status_code == 403
    assert client.get("/api/v1/admin/staff").status_code == 403

    # Officer
    _set_role(
        actor,
        ids["officer"],
        PlatformRole.STAFF,
        mems=(
            DepartmentMembershipSummary(
                department_id="D001",
                department_role=DepartmentRole.OFFICER,
            ),
        ),
    )
    assert client.get("/api/v1/admin/dashboard").status_code == 403

    # Supervisor
    _set_role(
        actor,
        ids["supervisor"],
        PlatformRole.STAFF,
        mems=(
            DepartmentMembershipSummary(
                department_id="D001",
                department_role=DepartmentRole.SUPERVISOR,
            ),
        ),
    )
    assert client.get("/api/v1/admin/dashboard").status_code == 403

    # Inactive Admin
    _set_role(actor, ids["admin_inactive"], PlatformRole.ADMIN, active=False)
    assert client.get("/api/v1/admin/dashboard").status_code == 403


def test_dashboard_totals_and_privacy_masking(admin_env):
    client = admin_env["client"]
    res = client.get("/api/v1/admin/dashboard")
    assert res.status_code == 200
    body = res.json()
    assert body["kpis"]["total_grievances"] == 2
    assert body["kpis"]["pending_action"] == 2
    assert body["kpis"]["overdue_grievances"] == 1
    assert body["kpis"]["awaiting_human_review"] == 1
    assert body["kpis"]["active_staff"] == 3

    # Sensitive grievance identity & title masked
    list_res = client.get("/api/v1/admin/grievances?page=1&page_size=1")
    assert list_res.status_code == 200
    assert list_res.json()["total_items"] == 2
    assert len(list_res.json()["items"]) == 1

    sens_res = client.get(f"/api/v1/admin/grievances/{admin_env['ids']['g_sensitive']}")
    assert sens_res.status_code == 200
    sens = sens_res.json()
    assert sens["grievance"]["citizen_display_name"] == "Protected Citizen"
    assert "9876543210" not in sens["description_redacted"]


def test_role_assignment_and_multi_department_memberships(admin_env):
    client = admin_env["client"]
    ids = admin_env["ids"]
    SL = admin_env["SessionLocal"]

    # Promote citizen -> STAFF with OFFICER role in D001
    r1 = client.post(
        f"/api/v1/admin/staff/{ids['citizen']}/memberships",
        json={
            "department_id": "D001",
            "department_role": "OFFICER",
            "is_active": True,
            "reason": "Appointed Water Supply nodal officer",
        },
    )
    assert r1.status_code == 201
    assert r1.json()["platform_role"] == "STAFF"
    assert len(r1.json()["memberships"]) == 1

    # Add second department membership (SUPERVISOR in D002)
    r2 = client.post(
        f"/api/v1/admin/staff/{ids['citizen']}/memberships",
        json={
            "department_id": "D002",
            "department_role": "SUPERVISOR",
            "is_active": True,
            "reason": "Secondary PWD oversight assignment",
        },
    )
    assert r2.status_code == 201
    assert len(r2.json()["memberships"]) == 2

    # Duplicate membership rejected (409)
    r_dup = client.post(
        f"/api/v1/admin/staff/{ids['citizen']}/memberships",
        json={
            "department_id": "D001",
            "department_role": "SUPERVISOR",
            "is_active": True,
            "reason": "Duplicate membership attempt",
        },
    )
    assert r_dup.status_code == 409

    # Invalid department rejected (404)
    r_bad_dept = client.post(
        f"/api/v1/admin/staff/{ids['citizen']}/memberships",
        json={
            "department_id": "D999",
            "department_role": "OFFICER",
            "is_active": True,
            "reason": "Invalid department test",
        },
    )
    assert r_bad_dept.status_code == 404

    # Self-assignment & last admin deactivation blocked
    assert client.post(
        f"/api/v1/admin/staff/{ids['admin']}/memberships",
        json={"department_id": "D001", "department_role": "OFFICER", "is_active": True, "reason": "Self assign"},
    ).status_code == 403
    assert client.patch(
        f"/api/v1/admin/staff/{ids['admin']}/status",
        json={"is_active": False, "reason": "Self deactivate"},
    ).status_code == 403

    # Audit events recorded
    with SL() as s:
        audits = list(s.execute(select(AdminAuditEvent)).scalars())
        assert len(audits) == 2


def test_assign_reassign_concurrency_orphan_block_and_notification(admin_env):
    client = admin_env["client"]
    ids = admin_env["ids"]
    SL = admin_env["SessionLocal"]

    with SL() as s:
        orig_due = s.get(Grievance, ids["g_normal"]).sla_due_at

    # Assign as ADMIN (no supervisor impersonation)
    a1 = client.post(
        f"/api/v1/admin/grievances/{ids['g_normal']}/assign",
        json={
            "officer_membership_id": str(ids["officer_mem"]),
            "assignment_reason": "Initial district assignment to Officer One",
            "expected_version": 1,
        },
    )
    assert a1.status_code == 200
    assert a1.json()["assigned_by_role"] == "ADMIN"
    assert a1.json()["version"] == 2
    assert a1.json()["status"] == "ASSIGNED"

    # Orphan deactivation blocked while active assignment exists (409)
    deact = client.patch(
        f"/api/v1/admin/staff/{ids['officer']}/status",
        json={"is_active": False, "reason": "Attempt deactivation with active case"},
    )
    assert deact.status_code == 409

    # Stale expected_version returns 409
    stale = client.post(
        f"/api/v1/admin/grievances/{ids['g_normal']}/reassign",
        json={
            "officer_membership_id": str(ids["officer2_mem"]),
            "reason": "Stale reassignment test",
            "expected_version": 1,
        },
    )
    assert stale.status_code == 409

    # Valid reassignment preserves history and SLA deadline
    a2 = client.post(
        f"/api/v1/admin/grievances/{ids['g_normal']}/reassign",
        json={
            "officer_membership_id": str(ids["officer2_mem"]),
            "reason": "Rebalancing workload to Officer Two",
            "expected_version": 2,
        },
    )
    assert a2.status_code == 200
    assert a2.json()["version"] == 3

    # Now Officer One has 0 active cases and can be deactivated cleanly
    deact_ok = client.patch(
        f"/api/v1/admin/staff/{ids['officer']}/status",
        json={"is_active": False, "reason": "Completed handover and deactivated"},
    )
    assert deact_ok.status_code == 200
    assert deact_ok.json()["is_active"] is False

    # Verify history, SLA preservation, audit log, and notification outbox
    with SL() as s:
        g = s.get(Grievance, ids["g_normal"])
        assert g.sla_due_at == orig_due
        assigns = list(
            s.execute(
                select(GrievanceAssignment)
                .where(GrievanceAssignment.grievance_id == ids["g_normal"])
                .order_by(GrievanceAssignment.assigned_at.asc())
            ).scalars()
        )
        assert len(assigns) == 2
        assert assigns[0].is_active is False
        assert assigns[0].assigned_by_role_snapshot == "ADMIN"
        assert assigns[1].is_active is True
        notifs = list(
            s.execute(
                select(NotificationOutbox).where(
                    NotificationOutbox.grievance_id == ids["g_normal"]
                )
            ).scalars()
        )
        assert len(notifs) == 2
        audits = list(s.execute(select(AdminAuditEvent)).scalars())
        assert len(audits) == 3


def test_admin_assigned_grievance_visible_in_staff_workflow_repositories(admin_env):
    """Regression for P0 (EXP-1): Admin-assigned cases must remain visible to Officer/Supervisor queries."""
    from backend.app.repositories.grievance_workflow import GrievanceWorkflowRepository
    from backend.app.schemas.grievance import StaffAssignmentSummary
    from backend.app.schemas.grievance_workflow import (
        StaffWorkflowAssignmentHistoryItem,
        StaffWorkflowAuditItem,
    )

    client = admin_env["client"]
    ids = admin_env["ids"]
    SL = admin_env["SessionLocal"]

    r = client.post(
        f"/api/v1/admin/grievances/{ids['g_normal']}/assign",
        json={
            "officer_membership_id": str(ids["officer_mem"]),
            "assignment_reason": "District admin routing",
            "expected_version": 1,
        },
    )
    assert r.status_code == 200
    assignment_id = UUID(r.json()["assignment_id"])

    with SL() as s:
        wf_repo = GrievanceWorkflowRepository(s)
        active_map = wf_repo.get_active_assignments_for_grievances([ids["g_normal"]])
        assert ids["g_normal"] in active_map
        row = active_map[ids["g_normal"]]
        assert row.assigned_by_membership_id is None
        assert row.assigned_by_role_snapshot == "ADMIN"
        assert row.assigned_by_display_name == "District Admin"

        # Verify Pydantic staff projection schemas accept ADMIN attribution
        summary = StaffAssignmentSummary(
            assignment_id=row.id,
            officer_membership_id=row.officer_membership_id,
            officer_display_name=row.officer_display_name,
            assigned_by_membership_id=row.assigned_by_membership_id,
            assigned_by_display_name=row.assigned_by_display_name,
            department_id=row.department_id,
            assigned_at=row.assigned_at,
            is_active=row.is_active,
            ended_at=row.ended_at,
        )
        assert summary.assigned_by_display_name == "District Admin"

        single = wf_repo.get_assignment_by_id(assignment_id)
        assert single is not None
        assert single.assigned_by_display_name == "District Admin"

        history = wf_repo.list_assignment_history(ids["g_normal"])
        assert len(history) == 1
        hist_item = StaffWorkflowAssignmentHistoryItem(
            assignment_id=history[0].id,
            officer_membership_id=history[0].officer_membership_id,
            officer_display_name=history[0].officer_display_name,
            assigned_by_membership_id=history[0].assigned_by_membership_id,
            assigned_by_display_name=history[0].assigned_by_display_name,
            department_id=history[0].department_id,
            assigned_at=history[0].assigned_at,
            assignment_reason=history[0].assignment_reason,
            is_active=history[0].is_active,
            ended_at=history[0].ended_at,
            ended_by_membership_id=history[0].ended_by_membership_id,
            ended_by_display_name=history[0].ended_by_display_name,
            end_reason=history[0].end_reason,
        )
        assert hist_item.assigned_by_membership_id is None

        audits = wf_repo.list_workflow_audit(ids["g_normal"])
        assert len(audits) == 1
        assert audits[0].actor_role_snapshot == "ADMIN"
        audit_item = StaffWorkflowAuditItem(
            audit_id=audits[0].id,
            action_type=audits[0].action_type,
            previous_status=audits[0].previous_status,
            new_status=audits[0].new_status,
            actor_membership_id=audits[0].actor_membership_id,
            actor_display_name=audits[0].actor_display_name,
            actor_role_snapshot=audits[0].actor_role_snapshot,
            department_id=audits[0].department_id,
            target_officer_membership_id=audits[0].target_officer_membership_id,
            target_officer_display_name=audits[0].target_officer_display_name,
            internal_reason=audits[0].internal_reason,
            grievance_version=audits[0].grievance_version,
            occurred_at=audits[0].occurred_at,
        )
        assert audit_item.actor_display_name == "District Admin"


def test_dashboard_awaiting_human_review_includes_master_sensitive_category(admin_env):
    """Regression for P1 (EXP-2): Master category sensitivity must count in awaiting_human_review."""
    client = admin_env["client"]
    ids = admin_env["ids"]
    SL = admin_env["SessionLocal"]

    before = client.get("/api/v1/admin/dashboard").json()["kpis"]["awaiting_human_review"]

    now = datetime.now(timezone.utc)
    with SL() as s:
        s.add(
            Grievance(
                id=uuid4(),
                tracking_number="NYAY-2026-MASTERSENS",
                citizen_id=ids["citizen"],
                category_id="C099",  # Master category has sensitive=True, identity_hiding=True
                department_id="D001",
                taluka_name="Nanded",
                title="Legacy row with stale row flags",
                description="Legacy description",
                original_language="en",
                status="SUBMITTED",
                priority="HIGH",
                sla_days=2,
                sla_due_at=now + timedelta(days=2),
                is_sensitive=False,
                identity_hiding=False,
                auto_resolution_allowed=True,
                submission_channel="WEB",
                submitted_at=now - timedelta(hours=1),
                idempotency_key=uuid4(),
                version=1,
            )
        )
        s.commit()

    after = client.get("/api/v1/admin/dashboard").json()["kpis"]["awaiting_human_review"]
    assert after == before + 1


def test_sensitive_grievance_standard_assignment_restricted(admin_env):
    """Regression for P1 (EXP-5): Sensitive/identity-hidden grievances cannot use standard assign."""
    client = admin_env["client"]
    ids = admin_env["ids"]

    res = client.post(
        f"/api/v1/admin/grievances/{ids['g_sensitive']}/assign",
        json={
            "officer_membership_id": str(ids["officer_mem"]),
            "assignment_reason": "Attempting standard assignment on sensitive case",
            "expected_version": 1,
        },
    )
    assert res.status_code == 403
    assert res.json()["error"]["code"] == "SENSITIVE_WORKFLOW_RESTRICTED"


def test_unknown_query_parameters_rejected_with_422(admin_env):
    """Regression for P2 (EXP-3): Strict query parameter validation on admin GET routes."""
    client = admin_env["client"]
    assert client.get("/api/v1/admin/dashboard?unexpected=1").status_code == 422
    assert client.get("/api/v1/admin/grievances?bogus_param=abc").status_code == 422
    assert client.get("/api/v1/admin/staff?unknown_filter=true").status_code == 422
    assert client.get("/api/v1/admin/departments?extra=1").status_code == 422


def test_noop_membership_patch_rejected_with_422(admin_env):
    """Regression for P2 (EXP-6): No-op membership PATCH must return 422 and not audit."""
    client = admin_env["client"]
    ids = admin_env["ids"]
    SL = admin_env["SessionLocal"]

    res = client.patch(
        f"/api/v1/admin/staff/{ids['officer']}/memberships/{ids['officer_mem']}",
        json={"reason": "No actual field changes supplied"},
    )
    assert res.status_code == 422

    with SL() as s:
        audits = list(s.execute(select(AdminAuditEvent)).scalars())
        assert len(audits) == 0


def test_grievances_date_range_filter(admin_env):
    """Regression for P2: date_from / date_to filtering and inverted range validation."""
    client = admin_env["client"]
    now = datetime.now(timezone.utc)
    past_10d = (now - timedelta(days=10)).isoformat()
    past_5d = (now - timedelta(days=5)).isoformat()
    future = (now + timedelta(days=5)).isoformat()

    all_in_range = client.get("/api/v1/admin/grievances", params={"date_from": past_10d, "date_to": future})
    assert all_in_range.status_code == 200
    assert all_in_range.json()["total_items"] == 2

    recent_only = client.get("/api/v1/admin/grievances", params={"date_from": past_5d, "date_to": future})
    assert recent_only.status_code == 200
    assert recent_only.json()["total_items"] == 1

    empty = client.get("/api/v1/admin/grievances", params={"date_from": future})
    assert empty.status_code == 200
    assert empty.json()["total_items"] == 0

    inverted = client.get("/api/v1/admin/grievances", params={"date_from": future, "date_to": past_5d})
    assert inverted.status_code == 422


def test_assignments_overview_and_null_display_names(admin_env):
    """Regression for FIX-03 & FIX-04: Overview works without ORM 019 columns and NULL display names."""
    client = admin_env["client"]
    ids = admin_env["ids"]
    SL = admin_env["SessionLocal"]

    # Set admin, officer, and supervisor display_names to NULL
    with SL() as s:
        for uid in (ids["admin"], ids["officer"], ids["supervisor"]):
            p = s.get(Profile, uid)
            p.display_name = None
        s.commit()

    asg = client.post(
        f"/api/v1/admin/grievances/{ids['g_normal']}/assign",
        json={
            "officer_membership_id": str(ids["officer_mem"]),
            "assignment_reason": "Testing NULL display names and overview",
            "expected_version": 1,
        },
    )
    assert asg.status_code == 200
    assert asg.json()["officer_display_name"] == "Department Officer"

    # FIX-01: Verify ASSIGNED event metadata conforms to Migration 006 (department_id only)
    with SL() as s:
        ev = s.execute(
            select(GrievanceEvent).where(
                GrievanceEvent.grievance_id == ids["g_normal"],
                GrievanceEvent.event_type == "ASSIGNED",
            )
        ).scalar_one()
        assert ev.metadata_json == {"department_id": "D001"}

    # FIX-03: Overview returns HTTP 200 with safe fallback labels
    ov = client.get("/api/v1/admin/assignments/overview")
    assert ov.status_code == 200
    recent = ov.json()["recent_reassignments"]
    assert len(recent) == 1
    assert recent[0]["officer_name"] == "Department Officer"
    assert recent[0]["assigned_by_label"] == "District Administrator"

    # FIX-04: Detail returns HTTP 200 with safe fallback labels
    det = client.get(f"/api/v1/admin/grievances/{ids['g_normal']}")
    assert det.status_code == 200
    assert det.json()["assignments"][0]["assigned_by_label"] == "District Administrator"


def test_e03_incomplete_task_blocks_membership_and_profile_deactivation(admin_env):
    """Regression for FIX-05 & FIX-06: Incomplete E03 tasks block membership & profile deactivation."""
    client = admin_env["client"]
    ids = admin_env["ids"]
    SL = admin_env["SessionLocal"]

    now = datetime.now(timezone.utc)
    task_id = uuid4()
    with SL() as s:
        s.add(
            GrievanceDepartmentTask(
                id=task_id,
                task_key=f"TASK-{task_id.hex[:8]}",
                grievance_id=ids["g_normal"],
                title_redacted="Inspect broken valve",
                department_id="D001",
                owner_user_id=ids["officer"],
                owner_role="OFFICER",
                deadline_at=now + timedelta(days=2),
                is_required=True,
                status="READY",
                transfers_locked=False,
                human_intervention_required=False,
                progress_count=0,
                progress_count_at_last_hop=0,
                transfer_leg_sequence=1,
                version=1,
            )
        )
        s.commit()

    # Membership deactivation blocked (409)
    r1 = client.patch(
        f"/api/v1/admin/staff/{ids['officer']}/memberships/{ids['officer_mem']}",
        json={"is_active": False, "reason": "Try removing READY task owner"},
    )
    assert r1.status_code == 409

    # Profile deactivation blocked (409)
    r2 = client.patch(
        f"/api/v1/admin/staff/{ids['officer']}/status",
        json={"is_active": False, "reason": "Try deactivating READY task owner"},
    )
    assert r2.status_code == 409

    # Once task is COMPLETED, deactivation succeeds and atomically deactivates memberships (FIX-05)
    with SL() as s:
        t = s.get(GrievanceDepartmentTask, task_id)
        t.status = "COMPLETED"
        s.commit()

    r3 = client.patch(
        f"/api/v1/admin/staff/{ids['officer']}/status",
        json={"is_active": False, "reason": "Task completed, deactivating cleanly"},
    )
    assert r3.status_code == 200
    assert r3.json()["is_active"] is False
    assert all(m["is_active"] is False for m in r3.json()["memberships"])

    # Reactivation does NOT silently restore previously deactivated memberships
    r4 = client.patch(
        f"/api/v1/admin/staff/{ids['officer']}/status",
        json={"is_active": True, "reason": "Reactivating profile only"},
    )
    assert r4.status_code == 200
    assert r4.json()["is_active"] is True
    assert all(m["is_active"] is False for m in r4.json()["memberships"])
