from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
import uuid

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session

from backend.app.database.base import Base
from backend.app.models import (
    Department,
    DepartmentMembership,
    Grievance,
    GrievanceAssignment,
    GrievanceCategory,
    GrievanceEvent,
    GrievanceEscalationState,
    GrievanceResolution,
    GrievanceWorkflowAudit,
    GrievanceWorkflowRequest,
    Profile,
    Taluka,
)
from backend.app.repositories import (
    CategoryRepository,
    DepartmentRepository,
    GrievanceEventRepository,
    GrievanceEscalationRepository,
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
from backend.app.services.exceptions import (
    AssignmentConflictError,
    AssignmentRequiredError,
    GrievanceVersionConflictError,
    IdempotencyConflictError,
    InvalidStatusTransitionError,
    OfficerNotEligibleError,
    ResolutionAlreadyExistsError,
    ServiceDataIntegrityError,
    SensitiveWorkflowRestrictedError,
    GrievanceUnavailableError,
)
from backend.app.services.grievance import GrievanceService
from backend.app.services.grievance_workflow import GrievanceWorkflowService


def _build_sqlite_services():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        execution_options={"schema_translate_map": {"app": None}},
    )

    @event.listens_for(engine, "connect")
    def _shims(dbapi_conn, _rec):
        dbapi_conn.isolation_level = None
        dbapi_conn.create_function("btrim", 1, lambda v: v.strip() if v is not None else None)
        dbapi_conn.create_function("gen_random_uuid", 0, lambda: uuid.uuid4().hex)

    @event.listens_for(engine, "begin")
    def _begin_transaction(connection):
        connection.exec_driver_sql("BEGIN")

    Base.metadata.create_all(
        engine,
        tables=[
            Taluka.__table__,
            Department.__table__,
            GrievanceCategory.__table__,
            Profile.__table__,
            DepartmentMembership.__table__,
            Grievance.__table__,
            GrievanceEvent.__table__,
            GrievanceEscalationState.__table__,
            GrievanceAssignment.__table__,
            GrievanceResolution.__table__,
            GrievanceWorkflowAudit.__table__,
            GrievanceWorkflowRequest.__table__,
        ],
    )
    now = datetime(2026, 7, 1, 9, 0, 0, tzinfo=UTC)
    ids = {
        "citizen": uuid.uuid4(),
        "sup_d1": uuid.uuid4(),
        "off_d1_a": uuid.uuid4(),
        "off_d1_b": uuid.uuid4(),
        "off_d1_inactive": uuid.uuid4(),
        "off_d2": uuid.uuid4(),
    }
    mem_ids = {
        "sup_d1": uuid.uuid4(),
        "off_d1_a": uuid.uuid4(),
        "off_d1_b": uuid.uuid4(),
        "off_d1_inactive": uuid.uuid4(),
        "off_d2": uuid.uuid4(),
    }
    with Session(engine) as s:
        s.add(Taluka(name="Nanded"))
        s.add_all(
            [
                Department(
                    department_id="D001",
                    department_name="Public Works",
                    service_scope="Roads",
                    jurisdiction_type="District-wide",
                    jurisdiction_mapping="All 1 talukas: Nanded",
                    is_real_contact=False,
                ),
                Department(
                    department_id="D002",
                    department_name="Health",
                    service_scope="Clinics",
                    jurisdiction_type="District-wide",
                    jurisdiction_mapping="All 1 talukas: Nanded",
                    is_real_contact=False,
                ),
            ]
        )
        s.add_all(
            [
                GrievanceCategory(
                    category_id="C001",
                    category="Roads",
                    subcategory="Surface",
                    responsible_department_id="D001",
                    responsible_department="Public Works",
                    default_assignee="Officer",
                    sla_days=5,
                    sensitive=False,
                    identity_hiding=False,
                    default_priority="HIGH",
                    auto_resolution_allowed=True,
                    policy_note="Standard",
                ),
                GrievanceCategory(
                    category_id="C099",
                    category="Safety",
                    subcategory="Harassment",
                    responsible_department_id="D001",
                    responsible_department="Public Works",
                    default_assignee="Officer",
                    sla_days=2,
                    sensitive=True,
                    identity_hiding=True,
                    default_priority="CRITICAL",
                    auto_resolution_allowed=False,
                    policy_note="Restricted",
                ),
            ]
        )
        s.add_all(
            [
                Profile(id=ids["citizen"], display_name="Cit", platform_role="CITIZEN", preferred_language="en", taluka_name="Nanded", is_active=True, created_at=now, updated_at=now),
                Profile(id=ids["sup_d1"], display_name="Sup One", platform_role="STAFF", preferred_language="en", taluka_name=None, is_active=True, created_at=now, updated_at=now),
                Profile(id=ids["off_d1_a"], display_name="Off Alpha", platform_role="STAFF", preferred_language="en", taluka_name=None, is_active=True, created_at=now, updated_at=now),
                Profile(id=ids["off_d1_b"], display_name="Off Beta", platform_role="STAFF", preferred_language="mr", taluka_name=None, is_active=True, created_at=now, updated_at=now),
                Profile(id=ids["off_d1_inactive"], display_name="Off Disabled", platform_role="STAFF", preferred_language="en", taluka_name=None, is_active=True, created_at=now, updated_at=now),
                Profile(id=ids["off_d2"], display_name="Off D2", platform_role="STAFF", preferred_language="en", taluka_name=None, is_active=True, created_at=now, updated_at=now),
            ]
        )
        s.add_all(
            [
                DepartmentMembership(id=mem_ids["sup_d1"], user_id=ids["sup_d1"], department_id="D001", department_role="SUPERVISOR", is_active=True, created_at=now, updated_at=now),
                DepartmentMembership(id=mem_ids["off_d1_a"], user_id=ids["off_d1_a"], department_id="D001", department_role="OFFICER", is_active=True, created_at=now, updated_at=now),
                DepartmentMembership(id=mem_ids["off_d1_b"], user_id=ids["off_d1_b"], department_id="D001", department_role="OFFICER", is_active=True, created_at=now, updated_at=now),
                DepartmentMembership(id=mem_ids["off_d1_inactive"], user_id=ids["off_d1_inactive"], department_id="D001", department_role="OFFICER", is_active=False, created_at=now, updated_at=now),
                DepartmentMembership(id=mem_ids["off_d2"], user_id=ids["off_d2"], department_id="D002", department_role="OFFICER", is_active=True, created_at=now, updated_at=now),
            ]
        )
        s.commit()

    def _ctx(uid, role, depts=()):
        return AuthenticatedUserContext(
            user_id=uid,
            display_name="Actor",
            platform_role=role,
            preferred_language=PreferredLanguage("en"),
            taluka_name="Nanded" if role == PlatformRole.CITIZEN else None,
            is_active=True,
            department_memberships=tuple(
                DepartmentMembershipSummary(department_id=d, department_role=r)
                for d, r in depts
            ),
        )

    clock_val = [now]

    def _open_services(
        *,
        escalation_repository_type=GrievanceEscalationRepository,
    ):
        session = Session(engine)
        wf_repo = GrievanceWorkflowRepository(session)
        escalation_repo = escalation_repository_type(session)
        g_service = GrievanceService(
            GrievanceRepository(session),
            GrievanceEventRepository(session),
            ProfileRepository(session),
            CategoryRepository(session),
            DepartmentRepository(session),
            TalukaRepository(session),
            clock=lambda: clock_val[0],
            workflow_repository=wf_repo,
        )
        wf_service = GrievanceWorkflowService(
            wf_repo,
            GrievanceRepository(session),
            CategoryRepository(session),
            DepartmentRepository(session),
            clock=lambda: clock_val[0],
            escalation_repository=escalation_repo,
        )
        return session, g_service, wf_service

    return engine, ids, mem_ids, _ctx, clock_val, _open_services


def test_resolution_marks_e07_state_resolved_in_workflow_transaction():
    engine, ids, mem_ids, make_context, clock_val, open_services = (
        _build_sqlite_services()
    )
    try:
        session, grievance_service, workflow_service = open_services()
        citizen = make_context(ids["citizen"], PlatformRole.CITIZEN)
        supervisor = make_context(
            ids["sup_d1"],
            PlatformRole.STAFF,
            (("D001", DepartmentRole.SUPERVISOR),),
        )
        officer = make_context(
            ids["off_d1_a"],
            PlatformRole.STAFF,
            (("D001", DepartmentRole.OFFICER),),
        )
        receipt, _ = grievance_service.submit_grievance(
            citizen,
            GrievanceCreateRequest(
                title="E07 lifecycle resolution",
                description="Synthetic workflow lifecycle check.",
                category_id="C001",
                taluka_name="Nanded",
                original_language=PreferredLanguage("en"),
            ),
            idempotency_key=uuid.uuid4(),
        )
        grievance_id = receipt.grievance_id
        escalation_repo = GrievanceEscalationRepository(session)
        escalation_repo.create_state(
            grievance_id=grievance_id,
            current_stage="DUTY_OFFICER",
            stage_entered_at=clock_val[0],
            state_version=1,
            policy_version="V9",
            policy_revision="r17",
        )
        session.commit()

        workflow_service.assign_grievance(
            supervisor,
            grievance_id,
            GrievanceAssignRequest(
                officer_membership_id=mem_ids["off_d1_a"],
                expected_version=1,
            ),
            idempotency_key=uuid.uuid4(),
        )
        workflow_service.start_work(
            officer,
            grievance_id,
            GrievanceStartWorkRequest(expected_version=2),
            idempotency_key=uuid.uuid4(),
        )
        workflow_service.resolve_grievance(
            officer,
            grievance_id,
            GrievanceResolveRequest(
                expected_version=3,
                public_resolution_summary="Synthetic completed work.",
            ),
            idempotency_key=uuid.uuid4(),
        )

        state = escalation_repo.get_state(grievance_id)
        assert state.escalation_status.value == "RESOLVED"
        assert state.resolved_at.replace(tzinfo=UTC) == clock_val[0]
        assert state.state_version == 2
    finally:
        engine.dispose()


def test_resolution_rolls_back_grievance_and_e07_state_together():
    class _FailAfterE07Update(GrievanceEscalationRepository):
        def resolve_state_for_terminal_grievance(self, **values):
            assert super().resolve_state_for_terminal_grievance(**values)
            return False

    engine, ids, mem_ids, make_context, clock_val, open_services = (
        _build_sqlite_services()
    )
    try:
        session, grievance_service, workflow_service = open_services(
            escalation_repository_type=_FailAfterE07Update,
        )
        citizen = make_context(ids["citizen"], PlatformRole.CITIZEN)
        supervisor = make_context(
            ids["sup_d1"],
            PlatformRole.STAFF,
            (("D001", DepartmentRole.SUPERVISOR),),
        )
        officer = make_context(
            ids["off_d1_a"],
            PlatformRole.STAFF,
            (("D001", DepartmentRole.OFFICER),),
        )
        receipt, _ = grievance_service.submit_grievance(
            citizen,
            GrievanceCreateRequest(
                title="E07 lifecycle rollback",
                description="Synthetic transaction rollback check.",
                category_id="C001",
                taluka_name="Nanded",
                original_language=PreferredLanguage("en"),
            ),
            idempotency_key=uuid.uuid4(),
        )
        grievance_id = receipt.grievance_id
        escalation_repo = GrievanceEscalationRepository(session)
        escalation_repo.create_state(
            grievance_id=grievance_id,
            current_stage="DUTY_OFFICER",
            stage_entered_at=clock_val[0],
            state_version=1,
            policy_version="V9",
            policy_revision="r17",
        )
        session.commit()

        workflow_service.assign_grievance(
            supervisor,
            grievance_id,
            GrievanceAssignRequest(
                officer_membership_id=mem_ids["off_d1_a"],
                expected_version=1,
            ),
            idempotency_key=uuid.uuid4(),
        )
        workflow_service.start_work(
            officer,
            grievance_id,
            GrievanceStartWorkRequest(expected_version=2),
            idempotency_key=uuid.uuid4(),
        )

        with pytest.raises(ServiceDataIntegrityError, match="E07 state changed"):
            workflow_service.resolve_grievance(
                officer,
                grievance_id,
                GrievanceResolveRequest(
                    expected_version=3,
                    public_resolution_summary="Synthetic completed work.",
                ),
                idempotency_key=uuid.uuid4(),
            )

        session.expire_all()
        grievance = session.get(Grievance, grievance_id)
        state = escalation_repo.get_state(grievance_id)
        assert grievance.status == GrievanceStatus.IN_PROGRESS.value
        assert grievance.version == 3
        assert state.escalation_status.value == "ACTIVE"
        assert state.state_version == 1
        assert session.query(GrievanceResolution).filter_by(
            grievance_id=grievance_id
        ).count() == 0
    finally:
        engine.dispose()


def test_submission_initializes_e07_state_from_active_policy_in_same_transaction(
    monkeypatch,
):
    engine, ids, _mem_ids, make_context, clock_val, _open = _build_sqlite_services()
    session = Session(engine)
    escalation_repo = GrievanceEscalationRepository(session)

    class _EffectivePolicy:
        def __init__(self, **values):
            self.__dict__.update(values)

        def model_copy(self, *, update):
            return _EffectivePolicy(**(self.__dict__ | update))

    class _LivePolicyRepository:
        def tables_present(self):
            return True

        def acquire_shared_policy_lock(self):
            return None

        def load_active_snapshot(self):
            return (
                SimpleNamespace(categories={"C001": object()}),
                SimpleNamespace(policy_version="V9", policy_revision="r17"),
                uuid.uuid4(),
            )

        def upsert_effective_policy(self, **_values):
            return None

    effective = _EffectivePolicy(
        policy_version="V9",
        policy_revision="r17",
        effective_department_id="D001",
        effective_department_name="Public Works",
        effective_sla_days=5,
        auto_resolution_eligible=True,
        human_review_required=False,
        requires_follow_up=False,
        required_fields=(),
        missing_fields=(),
        invalid_fields=(),
    )
    monkeypatch.setattr(
        "backend.app.policies.live.resolver.resolve_effective_policy",
        lambda *_args, **_values: effective,
    )
    monkeypatch.setattr(
        "backend.app.policies.live.validator.validate_dynamic_answers",
        lambda *_args, **_kwargs: SimpleNamespace(
            invalid_fields=(),
            normalized_answers={},
        ),
    )

    class _CheckingEventRepository(GrievanceEventRepository):
        def append_event(self, **values):
            state = escalation_repo.get_state(values["grievance_id"])
            assert state is not None
            assert state.current_stage.value == "DUTY_OFFICER"
            assert state.policy_version == "V9"
            assert state.policy_revision == "r17"
            assert session.in_transaction()
            return super().append_event(**values)

    service = GrievanceService(
        GrievanceRepository(session),
        _CheckingEventRepository(session),
        ProfileRepository(session),
        CategoryRepository(session),
        DepartmentRepository(session),
        TalukaRepository(session),
        clock=lambda: clock_val[0],
        live_policy_repository=_LivePolicyRepository(),
        escalation_repository=escalation_repo,
    )
    receipt, replayed = service.submit_grievance(
        make_context(ids["citizen"], PlatformRole.CITIZEN),
        GrievanceCreateRequest(
            title="E07 submission initialization check",
            description="Synthetic submission for E07 state initialization.",
            category_id="C001",
            taluka_name="Nanded",
            original_language=PreferredLanguage("en"),
        ),
        idempotency_key=uuid.uuid4(),
    )

    state = escalation_repo.get_state(receipt.grievance_id)
    assert replayed is False
    assert state is not None
    assert state.current_stage.value == "DUTY_OFFICER"
    assert state.state_version == 1
    assert state.policy_version == "V9"
    assert state.policy_revision == "r17"
    assert state.escalation_rule is None
    assert state.window_due_at is None
    session.close()
    engine.dispose()


def test_submission_rolls_back_when_live_policy_is_unavailable_for_e07():
    engine, ids, _mem_ids, make_context, clock_val, _open = _build_sqlite_services()
    session = Session(engine)
    service = GrievanceService(
        GrievanceRepository(session),
        GrievanceEventRepository(session),
        ProfileRepository(session),
        CategoryRepository(session),
        DepartmentRepository(session),
        TalukaRepository(session),
        clock=lambda: clock_val[0],
        escalation_repository=GrievanceEscalationRepository(session),
    )

    with pytest.raises(GrievanceUnavailableError, match="Active E01 policy"):
        service.submit_grievance(
            make_context(ids["citizen"], PlatformRole.CITIZEN),
            GrievanceCreateRequest(
                title="E07 unavailable policy check",
                description="Submission must not persist without E01 provenance.",
                category_id="C001",
                taluka_name="Nanded",
                original_language=PreferredLanguage("en"),
            ),
            idempotency_key=uuid.uuid4(),
        )

    assert session.query(Grievance).count() == 0
    assert session.query(GrievanceEscalationState).count() == 0
    session.close()
    engine.dispose()


def test_workflow_service_lifecycle_conflicts_and_idempotency():
    engine, ids, mem_ids, _ctx, clock_val, _open = _build_sqlite_services()
    try:
        citizen = _ctx(ids["citizen"], PlatformRole.CITIZEN)
        sup = _ctx(ids["sup_d1"], PlatformRole.STAFF, (("D001", DepartmentRole.SUPERVISOR),))
        off_a = _ctx(ids["off_d1_a"], PlatformRole.STAFF, (("D001", DepartmentRole.OFFICER),))
        off_b = _ctx(ids["off_d1_b"], PlatformRole.STAFF, (("D001", DepartmentRole.OFFICER),))

        s1, gs1, wfs1 = _open()
        receipt, _ = gs1.submit_grievance(
            citizen,
            GrievanceCreateRequest(
                title="Culvert collapse near school",
                description="Drainage culvert collapsed causing waterlogging on street.",
                category_id="C001",
                taluka_name="Nanded",
                original_language=PreferredLanguage("en"),
            ),
            idempotency_key=uuid.uuid4(),
        )
        s1.close()

        gid = receipt.grievance_id
        s2, _, wfs2 = _open()
        # Reassign / Start before assignment raises AssignmentRequiredError
        with pytest.raises(AssignmentRequiredError):
            wfs2.reassign_grievance(
                sup,
                gid,
                GrievanceReassignRequest(
                    officer_membership_id=mem_ids["off_d1_a"],
                    expected_version=1,
                    reason="Testing unassigned reassignment rejection.",
                ),
                idempotency_key=uuid.uuid4(),
            )
        with pytest.raises(AssignmentRequiredError):
            wfs2.start_work(
                off_a,
                gid,
                GrievanceStartWorkRequest(expected_version=1),
                idempotency_key=uuid.uuid4(),
            )

        # Ineligible target officers rejected
        for bad_target in (mem_ids["off_d1_inactive"], mem_ids["off_d2"], mem_ids["sup_d1"], uuid.uuid4()):
            with pytest.raises(OfficerNotEligibleError):
                wfs2.assign_grievance(
                    sup,
                    gid,
                    GrievanceAssignRequest(officer_membership_id=bad_target, expected_version=1),
                    idempotency_key=uuid.uuid4(),
                )

        # Version conflict rejected
        with pytest.raises(GrievanceVersionConflictError):
            wfs2.assign_grievance(
                sup,
                gid,
                GrievanceAssignRequest(officer_membership_id=mem_ids["off_d1_a"], expected_version=2),
                idempotency_key=uuid.uuid4(),
            )

        # Assign succeeds
        k1 = uuid.uuid4()
        clock_val[0] += timedelta(minutes=10)
        res1 = wfs2.assign_grievance(
            sup,
            gid,
            GrievanceAssignRequest(
                officer_membership_id=mem_ids["off_d1_a"],
                expected_version=1,
                assignment_reason="Initial assignment",
            ),
            idempotency_key=k1,
        )
        assert res1.status == GrievanceStatus.ASSIGNED
        assert res1.version == 2

        # Replay after version increment still replays cleanly!
        replay1 = wfs2.assign_grievance(
            sup,
            gid,
            GrievanceAssignRequest(
                officer_membership_id=mem_ids["off_d1_a"],
                expected_version=1,
                assignment_reason="Initial assignment",
            ),
            idempotency_key=k1,
        )
        assert replay1.idempotent_replay is True
        assert replay1.version == 2

        # Idempotency conflict with same key + different payload
        with pytest.raises(IdempotencyConflictError):
            wfs2.assign_grievance(
                sup,
                gid,
                GrievanceAssignRequest(
                    officer_membership_id=mem_ids["off_d1_b"],
                    expected_version=1,
                ),
                idempotency_key=k1,
            )

        # Reassign to same officer rejected
        with pytest.raises(AssignmentConflictError):
            wfs2.reassign_grievance(
                sup,
                gid,
                GrievanceReassignRequest(
                    officer_membership_id=mem_ids["off_d1_a"],
                    expected_version=2,
                    reason="Testing duplicate officer conflict guard.",
                ),
                idempotency_key=uuid.uuid4(),
            )

        # Resolve before start_work rejected
        with pytest.raises(InvalidStatusTransitionError):
            wfs2.resolve_grievance(
                off_a,
                gid,
                GrievanceResolveRequest(
                    expected_version=2,
                    public_resolution_summary="Attempted premature resolution before start.",
                ),
                idempotency_key=uuid.uuid4(),
            )

        # Reassign to Officer B resets status -> ASSIGNED cleanly
        clock_val[0] += timedelta(minutes=10)
        res2 = wfs2.reassign_grievance(
            sup,
            gid,
            GrievanceReassignRequest(
                officer_membership_id=mem_ids["off_d1_b"],
                expected_version=2,
                reason="Workload balance",
            ),
            idempotency_key=uuid.uuid4(),
        )
        assert res2.version == 3
        assert res2.active_assignment is not None
        assert res2.active_assignment.officer_membership_id == mem_ids["off_d1_b"]

        # Officer B starts & resolves
        clock_val[0] += timedelta(minutes=20)
        res3 = wfs2.start_work(off_b, gid, GrievanceStartWorkRequest(expected_version=3), idempotency_key=uuid.uuid4())
        assert res3.status == GrievanceStatus.IN_PROGRESS
        assert res3.version == 4

        clock_val[0] += timedelta(hours=1)
        res4 = wfs2.resolve_grievance(
            off_b,
            gid,
            GrievanceResolveRequest(
                expected_version=4,
                public_resolution_summary="Replaced concrete culvert slab and cleared blocked drain.",
                internal_resolution_notes="Private engineering QA pass.",
            ),
            idempotency_key=uuid.uuid4(),
        )
        assert res4.status == GrievanceStatus.RESOLVED
        assert res4.version == 5
        assert res4.resolution is not None
        assert res4.resolution.resolved_within_sla is True

        # Second resolve fails
        with pytest.raises(ResolutionAlreadyExistsError):
            wfs2.resolve_grievance(
                off_b,
                gid,
                GrievanceResolveRequest(
                    expected_version=5,
                    public_resolution_summary="Duplicate resolution summary attempt.",
                ),
                idempotency_key=uuid.uuid4(),
            )
        s2.close()
    finally:
        engine.dispose()


def test_sensitive_workflow_fails_closed_at_service_layer():
    engine, ids, mem_ids, _ctx, _, _open = _build_sqlite_services()
    try:
        citizen = _ctx(ids["citizen"], PlatformRole.CITIZEN)
        sup = _ctx(ids["sup_d1"], PlatformRole.STAFF, (("D001", DepartmentRole.SUPERVISOR),))
        off_a = _ctx(ids["off_d1_a"], PlatformRole.STAFF, (("D001", DepartmentRole.OFFICER),))

        s, gs, wfs = _open()
        receipt, _ = gs.submit_grievance(
            citizen,
            GrievanceCreateRequest(
                title="Confidential harassment case",
                description="Private protected complaint description.",
                category_id="C099",
                taluka_name="Nanded",
                original_language=PreferredLanguage("en"),
            ),
            idempotency_key=uuid.uuid4(),
        )
        wfs.assign_grievance(
            sup,
            receipt.grievance_id,
            GrievanceAssignRequest(officer_membership_id=mem_ids["off_d1_a"], expected_version=1),
            idempotency_key=uuid.uuid4(),
        )
        with pytest.raises(SensitiveWorkflowRestrictedError):
            wfs.start_work(
                off_a,
                receipt.grievance_id,
                GrievanceStartWorkRequest(expected_version=2),
                idempotency_key=uuid.uuid4(),
            )
        detail = gs.get_staff_grievance(off_a, receipt.grievance_id)
        assert detail.content_redacted is True
        assert detail.title is None
        assert detail.description is None
        assert detail.workflow_restricted is True
        assert detail.allowed_actions == []
        s.close()
    finally:
        engine.dispose()


def test_workflow_safe_replay_continuity_and_revocation_offline():
    from backend.app.services.authorization import AuthorizationError
    from backend.app.services.exceptions import WorkflowActionForbiddenError

    engine, ids, mem_ids, _ctx, clock_val, _open = _build_sqlite_services()
    try:
        citizen = _ctx(ids["citizen"], PlatformRole.CITIZEN)
        sup = _ctx(ids["sup_d1"], PlatformRole.STAFF, (("D001", DepartmentRole.SUPERVISOR),))
        off_a = _ctx(ids["off_d1_a"], PlatformRole.STAFF, (("D001", DepartmentRole.OFFICER),))
        off_b = _ctx(ids["off_d1_b"], PlatformRole.STAFF, (("D001", DepartmentRole.OFFICER),))

        s, gs, wfs = _open()
        rec1, _ = gs.submit_grievance(
            citizen,
            GrievanceCreateRequest(
                title="Main pipeline burst on Market Road",
                description="Heavy potable water leakage since morning.",
                category_id="C001",
                taluka_name="Nanded",
                original_language=PreferredLanguage("en"),
            ),
            idempotency_key=uuid.uuid4(),
        )
        rec2, _ = gs.submit_grievance(
            citizen,
            GrievanceCreateRequest(
                title="Open manhole cover missing near station",
                description="Safety hazard for pedestrians near east exit.",
                category_id="C001",
                taluka_name="Nanded",
                original_language=PreferredLanguage("en"),
            ),
            idempotency_key=uuid.uuid4(),
        )
        gid1, gid2 = rec1.grievance_id, rec2.grievance_id

        # 1. Failed version transaction followed by legitimate retry with same Idempotency-Key
        shared_retry_key = uuid.uuid4()
        with pytest.raises(GrievanceVersionConflictError):
            wfs.assign_grievance(
                sup,
                gid1,
                GrievanceAssignRequest(officer_membership_id=mem_ids["off_d1_a"], expected_version=99),
                idempotency_key=shared_retry_key,
            )
        assign_1 = wfs.assign_grievance(
            sup,
            gid1,
            GrievanceAssignRequest(
                officer_membership_id=mem_ids["off_d1_a"],
                expected_version=1,
                assignment_reason="Primary engineer assigned",
            ),
            idempotency_key=shared_retry_key,
        )
        assert assign_1.version == 2 and assign_1.idempotent_replay is False

        # Same Idempotency-Key works independently on gid2 without leaking gid1
        assign_2 = wfs.assign_grievance(
            sup,
            gid2,
            GrievanceAssignRequest(
                officer_membership_id=mem_ids["off_d1_a"],
                expected_version=1,
            ),
            idempotency_key=shared_retry_key,
        )
        assert assign_2.grievance_id == gid2 and assign_2.idempotent_replay is False

        # 2. Officer A starts work on gid1
        k_start = uuid.uuid4()
        st1 = wfs.start_work(off_a, gid1, GrievanceStartWorkRequest(expected_version=2), idempotency_key=k_start)
        assert st1.status == GrievanceStatus.IN_PROGRESS and st1.version == 3

        # 3. Supervisor reassigns IN_PROGRESS gid1 to Officer B -> status stays IN_PROGRESS, SLA preserved
        k_re1 = uuid.uuid4()
        re1 = wfs.reassign_grievance(
            sup,
            gid1,
            GrievanceReassignRequest(
                officer_membership_id=mem_ids["off_d1_b"],
                expected_version=3,
                reason="क्षेत्रीय कार्यभार संतुलनासाठी बदली केली आहे",
            ),
            idempotency_key=k_re1,
        )
        assert re1.status == GrievanceStatus.IN_PROGRESS
        assert re1.version == 4

        # Supervisor replaying initial ASSIGN key returns ORIGINAL ASSIGNED v2 state, NOT v4!
        assign_replay = wfs.assign_grievance(
            sup,
            gid1,
            GrievanceAssignRequest(
                officer_membership_id=mem_ids["off_d1_a"],
                expected_version=1,
                assignment_reason="Primary engineer assigned",
            ),
            idempotency_key=shared_retry_key,
        )
        assert assign_replay.idempotent_replay is True
        assert assign_replay.status == assign_1.status == GrievanceStatus.ASSIGNED
        assert assign_replay.version == assign_1.version == 2
        assert assign_replay.active_assignment is not None
        assert assign_replay.active_assignment.assignment_id == assign_1.active_assignment.assignment_id
        assert assign_replay.active_assignment.officer_membership_id == assign_1.active_assignment.officer_membership_id == mem_ids["off_d1_a"]
        assert assign_replay.active_assignment.is_active is True
        assert assign_replay.active_assignment.ended_at is None
        assert assign_replay.resolution is None
        assert assign_replay.allowed_actions == []

        # Officer A retrying old START_WORK key after reassignment is DENIED (403)
        with pytest.raises(WorkflowActionForbiddenError):
            wfs.start_work(off_a, gid1, GrievanceStartWorkRequest(expected_version=2), idempotency_key=k_start)

        # R08: Reassign BACK to Officer A (Officer A -> B -> A). Returning under a DIFFERENT
        # assignment must NOT restore replay rights for Officer A's previous START_WORK!
        k_re_back = uuid.uuid4()
        re_back = wfs.reassign_grievance(
            sup,
            gid1,
            GrievanceReassignRequest(
                officer_membership_id=mem_ids["off_d1_a"],
                expected_version=4,
                reason="Officer B escalated back to original Officer A",
            ),
            idempotency_key=k_re_back,
        )
        assert re_back.status == GrievanceStatus.IN_PROGRESS
        assert re_back.version == 5
        assert re_back.active_assignment is not None
        assert re_back.active_assignment.assignment_id != assign_1.active_assignment.assignment_id

        with pytest.raises(WorkflowActionForbiddenError):
            wfs.start_work(off_a, gid1, GrievanceStartWorkRequest(expected_version=2), idempotency_key=k_start)

        # R05 & R06: Replaying earlier IN_PROGRESS REASSIGN key returns THAT reassignment's
        # exact original IN_PROGRESS state & assignment ID without exposing re_back (v5)!
        re_replay_mid = wfs.reassign_grievance(
            sup,
            gid1,
            GrievanceReassignRequest(
                officer_membership_id=mem_ids["off_d1_b"],
                expected_version=3,
                reason="क्षेत्रीय कार्यभार संतुलनासाठी बदली केली आहे",
            ),
            idempotency_key=k_re1,
        )
        assert re_replay_mid.idempotent_replay is True
        assert re_replay_mid.status == GrievanceStatus.IN_PROGRESS
        assert re_replay_mid.version == re1.version == 4
        assert re_replay_mid.active_assignment is not None
        assert re_replay_mid.active_assignment.assignment_id == re1.active_assignment.assignment_id
        assert re_replay_mid.active_assignment.officer_membership_id == mem_ids["off_d1_b"]
        assert re_replay_mid.active_assignment.is_active is True
        assert re_replay_mid.active_assignment.ended_at is None
        assert re_replay_mid.resolution is None
        assert re_replay_mid.allowed_actions == []

        # Assign Officer A resolves now, and test replays AFTER resolution (R04, R09, R16, R18, R19)
        k_resolve = uuid.uuid4()
        res1 = wfs.resolve_grievance(
            off_a,
            gid1,
            GrievanceResolveRequest(
                expected_version=5,
                public_resolution_summary="Replaced broken main joint and restored full water supply.",
                internal_resolution_notes="CONFIDENTIAL_NOTES_REPLAY_ONLY",
            ),
            idempotency_key=k_resolve,
        )
        assert res1.status == GrievanceStatus.RESOLVED and res1.version == 6
        assert gs.get_my_grievance(citizen, gid1).sla_due_at == rec1.sla_due_at

        # R04 & R16: Supervisor replaying ASSIGN after RESOLUTION still gets exact historical ASSIGNED v2
        assign_replay_after_res = wfs.assign_grievance(
            sup,
            gid1,
            GrievanceAssignRequest(
                officer_membership_id=mem_ids["off_d1_a"],
                expected_version=1,
                assignment_reason="Primary engineer assigned",
            ),
            idempotency_key=shared_retry_key,
        )
        assert assign_replay_after_res.idempotent_replay is True
        assert assign_replay_after_res.status == assign_1.status == GrievanceStatus.ASSIGNED
        assert assign_replay_after_res.version == assign_1.version == 2
        assert assign_replay_after_res.active_assignment is not None
        assert assign_replay_after_res.active_assignment.assignment_id == assign_1.active_assignment.assignment_id
        assert assign_replay_after_res.active_assignment.officer_membership_id == assign_1.active_assignment.officer_membership_id
        assert assign_replay_after_res.active_assignment.is_active is True
        assert assign_replay_after_res.active_assignment.ended_at is None
        assert assign_replay_after_res.resolution is None
        assert assign_replay_after_res.allowed_actions == []

        # R07: Officer A still cannot replay START_WORK after resolution
        with pytest.raises(WorkflowActionForbiddenError):
            wfs.start_work(off_a, gid1, GrievanceStartWorkRequest(expected_version=2), idempotency_key=k_start)

        # R09: Author Officer A CAN replay RESOLVE even though active assignment ended!
        res_replay = wfs.resolve_grievance(
            off_a,
            gid1,
            GrievanceResolveRequest(
                expected_version=5,
                public_resolution_summary="Replaced broken main joint and restored full water supply.",
                internal_resolution_notes="CONFIDENTIAL_NOTES_REPLAY_ONLY",
            ),
            idempotency_key=k_resolve,
        )
        assert res_replay.idempotent_replay is True
        assert res_replay.status == GrievanceStatus.RESOLVED
        assert res_replay.version == 6
        assert res_replay.active_assignment is None
        assert res_replay.allowed_actions == []
        assert res_replay.resolution is not None
        assert res_replay.resolution.internal_resolution_notes == "CONFIDENTIAL_NOTES_REPLAY_ONLY"

        # R10: Separate actor (Officer B) cannot hijack Officer A's recorded resolution via k_resolve
        with pytest.raises((ResolutionAlreadyExistsError, GrievanceVersionConflictError)):
            wfs.resolve_grievance(
                off_b,
                gid1,
                GrievanceResolveRequest(
                    expected_version=5,
                    public_resolution_summary="Replaced broken main joint and restored full water supply.",
                    internal_resolution_notes="CONFIDENTIAL_NOTES_REPLAY_ONLY",
                ),
                idempotency_key=k_resolve,
            )

        # R18 & R19: Verify replay operations (both permitted and denied) created zero duplicate records
        from sqlalchemy import func
        from backend.app.models.grievance_event import GrievanceEvent
        from backend.app.models.grievance_workflow import (
            GrievanceAssignment,
            GrievanceResolution,
            GrievanceWorkflowAudit,
            GrievanceWorkflowRequest,
        )
        assert s.query(func.count(GrievanceAssignment.id)).filter(GrievanceAssignment.grievance_id == gid1).scalar() == 3
        assert s.query(func.count(GrievanceResolution.id)).filter(GrievanceResolution.grievance_id == gid1).scalar() == 1
        assert s.query(func.count(GrievanceWorkflowAudit.id)).filter(GrievanceWorkflowAudit.grievance_id == gid1).scalar() == 5
        assert s.query(func.count(GrievanceWorkflowRequest.id)).filter(GrievanceWorkflowRequest.grievance_id == gid1).scalar() == 5
        assert s.query(func.count(GrievanceEvent.id)).filter(GrievanceEvent.grievance_id == gid1).scalar() == 4

        # Role change blocks RESOLVE replay (R13)
        mem_a = s.query(DepartmentMembership).filter(DepartmentMembership.id == mem_ids["off_d1_a"]).one()
        mem_a.department_role = "SUPERVISOR"
        s.commit()
        with pytest.raises(WorkflowActionForbiddenError):
            wfs.resolve_grievance(
                off_a,
                gid1,
                GrievanceResolveRequest(
                    expected_version=5,
                    public_resolution_summary="Replaced broken main joint and restored full water supply.",
                    internal_resolution_notes="CONFIDENTIAL_NOTES_REPLAY_ONLY",
                ),
                idempotency_key=k_resolve,
            )

        # Restore role, then test sensitivity tightening blocks RESOLVE replay (R14, 403)
        mem_a.department_role = "OFFICER"
        cat = s.query(GrievanceCategory).filter(GrievanceCategory.category_id == "C001").one()
        cat.sensitive = True
        s.commit()
        with pytest.raises(SensitiveWorkflowRestrictedError):
            wfs.resolve_grievance(
                off_a,
                gid1,
                GrievanceResolveRequest(
                    expected_version=5,
                    public_resolution_summary="Replaced broken main joint and restored full water supply.",
                    internal_resolution_notes="CONFIDENTIAL_NOTES_REPLAY_ONLY",
                ),
                idempotency_key=k_resolve,
            )

        # Membership & profile deactivation block replay (R11 & R12, 403)
        mem_sup = s.query(DepartmentMembership).filter(DepartmentMembership.id == mem_ids["sup_d1"]).one()
        mem_sup.is_active = False
        s.commit()
        with pytest.raises(AuthorizationError):
            wfs.assign_grievance(
                sup,
                gid1,
                GrievanceAssignRequest(
                    officer_membership_id=mem_ids["off_d1_a"],
                    expected_version=1,
                    assignment_reason="Primary engineer assigned",
                ),
                idempotency_key=shared_retry_key,
            )
        s.close()
    finally:
        engine.dispose()
