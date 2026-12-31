from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
import uuid

import pytest
from sqlalchemy import create_engine, event, func, select, text, update
from sqlalchemy.orm import sessionmaker
from sqlalchemy.schema import DefaultClause
from sqlalchemy.pool import StaticPool

from backend.app.database.base import Base
from backend.app.intelligence.prediction.escalation import (
    EscalationNotificationIntent,
    EscalationReasonCode,
    EscalationRule,
    EscalationRole,
    EscalationStatus,
    EscalationStage,
    EscalationTransition,
)
from backend.app.models import (
    DepartmentMembership,
    Grievance,
    GrievanceEscalationHistory,
    GrievanceEscalationState,
    GrievanceEvent,
    GrievanceFeedback,
    GrievanceReopening,
    GrievanceResolution,
    NotificationDelivery,
    NotificationOutbox,
    Profile,
)
from backend.app.models.staff_notification_read import StaffNotificationRead
from backend.app.repositories.ai_audit import (
    AuditEventRecord,
    AuditRunRecord,
)
from backend.app.repositories.pagination import (
    MAX_PAGE_SIZE,
    RepositoryIntegrityError,
    RepositoryValidationError,
)
from backend.app.repositories.grievance_escalation import (
    EscalationAssignmentError,
    EscalationDeadlineMismatchError,
    EscalationTerminalGrievanceError,
    EscalationTransitionConflictError,
    EscalationTransitionWriteResult,
    GrievanceEscalationRepository,
)
from backend.app.repositories.staff_notification import StaffNotificationRepository
from backend.app.schemas.grievance import GrievanceStatus
from backend.app.services.escalation_transition import (
    SQLAlchemyEscalationTransitionPort,
)

NOW = datetime(2026, 7, 1, 12, 0, tzinfo=UTC)


@pytest.fixture
def session_factory():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        execution_options={"schema_translate_map": {"app": None}},
    )

    @event.listens_for(engine, "connect")
    def _sqlite_helpers(connection, _record):
        connection.isolation_level = None
        connection.create_function(
            "gen_random_uuid",
            0,
            lambda: uuid.uuid4().hex,
        )
        connection.create_function(
            "clock_timestamp",
            0,
            lambda: NOW.replace(tzinfo=None).isoformat(" "),
        )
        connection.create_function(
            "btrim",
            1,
            lambda value: value.strip() if value is not None else None,
        )

    @event.listens_for(engine, "begin")
    def _sqlite_begin(connection):
        connection.exec_driver_sql("BEGIN")

    history_id_default = GrievanceEscalationHistory.__table__.c.id.server_default
    history_created_default = (
        GrievanceEscalationHistory.__table__.c.created_at.server_default
    )
    GrievanceEscalationHistory.__table__.c.id.server_default = None
    GrievanceEscalationHistory.__table__.c.created_at.server_default = DefaultClause(
        text("CURRENT_TIMESTAMP")
    )
    try:
        Base.metadata.create_all(
            engine,
            tables=[
                Grievance.__table__,
                Profile.__table__,
                DepartmentMembership.__table__,
                GrievanceEvent.__table__,
                GrievanceResolution.__table__,
                GrievanceFeedback.__table__,
                GrievanceReopening.__table__,
                GrievanceEscalationState.__table__,
                GrievanceEscalationHistory.__table__,
                NotificationOutbox.__table__,
                NotificationDelivery.__table__,
                StaffNotificationRead.__table__,
            ],
        )
    finally:
        GrievanceEscalationHistory.__table__.c.id.server_default = history_id_default
        GrievanceEscalationHistory.__table__.c.created_at.server_default = (
            history_created_default
        )
    SessionLocal = sessionmaker(
        bind=engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )
    yield SessionLocal, engine
    engine.dispose()


def _grievance(grievance_id: uuid.UUID, *, status: str = "IN_PROGRESS", due=None):
    deadline = due or NOW - timedelta(hours=1)
    return Grievance(
        id=grievance_id,
        tracking_number=f"NYAY-2026-{grievance_id.hex[-12:].upper()}",
        citizen_id=uuid.uuid4(),
        title="Escalation persistence check",
        description="Synthetic grievance row for offline repository tests.",
        original_language="en",
        category_id="C001",
        department_id="D001",
        taluka_name="Nanded",
        status=status,
        priority="HIGH",
        sla_days=2,
        sla_due_at=deadline,
        is_sensitive=False,
        identity_hiding=False,
        auto_resolution_allowed=True,
        submitted_at=deadline - timedelta(days=2),
        created_at=deadline - timedelta(days=2),
        updated_at=deadline - timedelta(days=2),
        version=1,
    )


def _seed(session_factory, *grievances: Grievance) -> None:
    SessionLocal, _engine = session_factory
    with SessionLocal() as session:
        session.add_all(grievances)
        session.commit()


def _seed_state(
    session_factory,
    grievance_id: uuid.UUID,
    *,
    stage: EscalationStage = EscalationStage.DUTY_OFFICER,
    version: int = 1,
    policy_version: str | None = "v9",
    policy_revision: str | None = "r3",
) -> None:
    SessionLocal, _engine = session_factory
    with SessionLocal() as session:
        target_user_id = uuid.UUID(int=8001)
        target_membership_id = uuid.UUID(int=8002)
        has_staff_target = stage == EscalationStage.SUPERVISOR
        session.add(
            Profile(
                id=target_user_id,
                platform_role="STAFF",
                preferred_language="en",
                is_active=True,
                created_at=NOW,
                updated_at=NOW,
            )
        )
        session.add(
            DepartmentMembership(
                id=target_membership_id,
                user_id=target_user_id,
                department_id="D001",
                department_role="SUPERVISOR",
                is_active=True,
                created_at=NOW,
                updated_at=NOW,
            )
        )
        session.add(
            GrievanceEscalationState(
                grievance_id=grievance_id,
                current_stage=stage.value,
                stage_entered_at=NOW - timedelta(days=2),
                state_version=version,
                policy_version=policy_version,
                policy_revision=policy_revision,
                target_user_id=target_user_id if has_staff_target else None,
                target_membership_id=(
                    target_membership_id if has_staff_target else None
                ),
                target_department_id=None,
                escalation_level={
                    EscalationStage.DUTY_OFFICER: 1,
                    EscalationStage.SUPERVISOR: 2,
                    EscalationStage.SENIOR_OFFICER: 3,
                    EscalationStage.HUMAN_INTERVENTION: 4,
                }[stage],
                escalation_status=EscalationStatus.ACTIVE.value,
                escalation_rule=None,
                window_start_at=None,
                window_hours=None,
                window_due_at=None,
                manual_assignment_required=(
                    stage == EscalationStage.HUMAN_INTERVENTION
                ),
                resolved_at=None,
            )
        )
        session.commit()


def _transition(
    grievance: Grievance,
    *,
    transition_key: str = "e07:transition-1",
    expected_state_version: int = 1,
    policy_version: str = "v9",
    policy_revision: str = "r3",
) -> EscalationTransition:
    window_start_at = grievance.sla_due_at
    window_hours = 9
    return EscalationTransition(
        transition_key=transition_key,
        grievance_id=grievance.id,
        from_stage=EscalationStage.DUTY_OFFICER,
        to_stage=EscalationStage.SUPERVISOR,
        expected_state_version=expected_state_version,
        reason_code=EscalationReasonCode.SLA_DEADLINE_MISSED,
        owner_role=EscalationRole.SUPERVISOR,
        policy_version=policy_version,
        policy_revision=policy_revision,
        original_submitted_at=grievance.submitted_at,
        original_sla_due_at=grievance.sla_due_at,
        transitioned_at=NOW,
        trigger_event_id=None,
        effective_deadline=grievance.sla_due_at,
        escalation_level=2,
        escalation_rule=EscalationRule.SUPERVISOR_WINDOW,
        window_start_at=window_start_at,
        window_hours=window_hours,
        window_due_at=window_start_at + timedelta(hours=window_hours),
        escalation_status=EscalationStatus.ACTIVE,
        target_user_id=uuid.UUID(int=8001),
        target_membership_id=uuid.UUID(int=8002),
        target_department_id=None,
        manual_assignment_required=False,
        effective_department_id="D001",
    )


class _MemoryEscalationAudit:
    def __init__(self) -> None:
        self.runs: dict[str, AuditRunRecord] = {}
        self.events: dict[tuple[uuid.UUID, str], AuditEventRecord] = {}

    def create_or_get_run(self, **values):
        logical_key = values["logical_run_key"]
        existing = self.runs.get(logical_key)
        if existing is not None:
            return existing, False
        row = AuditRunRecord(
            id=uuid.uuid4(),
            trace_id=values["trace_id"],
            logical_run_key=logical_key,
            actor_type="AI_SYSTEM",
            initiating_role=values["initiating_role"],
            workflow_track=values["workflow_track"],
            grievance_id=values["grievance_id"],
            orchestration_version=values["orchestration_version"],
            policy_version=values["policy_version"],
            started_at=NOW,
        )
        self.runs[logical_key] = row
        return row, True

    def append_event(self, event):
        key = (event.run_id, event.event_key)
        existing = self.events.get(key)
        if existing is not None:
            return existing, False
        row = AuditEventRecord(
            id=uuid.uuid4(),
            run_id=event.run_id,
            event_key=event.event_key,
            sequence_number=1,
            actor_type="AI_SYSTEM",
            agent_id=event.agent_id,
            event_type=event.event_type,
            action=event.action,
            outcome=event.outcome,
            reason_code=event.reason_code,
            policy_rule_codes=event.policy_rule_codes,
            evidence_count=event.evidence_count,
            evidence_summary_codes=event.evidence_summary_codes,
            confidence=event.confidence,
            fallback_used=event.fallback_used,
            human_review_required=event.human_review_required,
            abstained=event.abstained,
            duration_ms=event.duration_ms,
            model_name=event.model_name,
            model_version=event.model_version,
            input_token_count=event.input_token_count,
            output_token_count=event.output_token_count,
            created_at=NOW,
        )
        self.events[key] = row
        return row, True


def _intent(transition: EscalationTransition) -> EscalationNotificationIntent:
    return EscalationNotificationIntent(
        transition_key=transition.transition_key,
        grievance_id=transition.grievance_id,
        owner_role=transition.owner_role,
        to_stage=transition.to_stage,
        reason_code=transition.reason_code,
        policy_version=transition.policy_version,
        policy_revision=transition.policy_revision,
        occurred_at=transition.transitioned_at,
        target_user_id=transition.target_user_id,
        target_membership_id=transition.target_membership_id,
        target_department_id=transition.target_department_id,
        manual_assignment_required=transition.manual_assignment_required,
    )


def test_transition_port_atomically_links_non_dispatchable_outbox_and_audit(
    session_factory,
):
    SessionLocal, _engine = session_factory
    grievance_id = uuid.uuid4()
    grievance = _grievance(grievance_id)
    _seed(session_factory, grievance)
    _seed_state(session_factory, grievance_id)
    audit = _MemoryEscalationAudit()

    with SessionLocal() as session:
        port = SQLAlchemyEscalationTransitionPort(
            session,
            audit_repository=audit,
        )
        transition = _transition(grievance)
        assert port.record_transition_with_intent(
            transition,
            _intent(transition),
        ).value == "RECORDED"
        assert port.record_transition_with_intent(
            transition,
            _intent(transition),
        ).value == "DUPLICATE"

        history = session.scalars(
            select(GrievanceEscalationHistory)
        ).one()
        outbox = session.scalars(select(NotificationOutbox)).one()
        assert history.outbox_id == outbox.id
        assert outbox.action_key == transition.transition_key
        assert outbox.recipient_alias == "department-demo"
        assert outbox.is_sensitive_masked is True
        assert session.scalars(select(NotificationDelivery)).all() == []
        assert len(audit.events) == 1
        assert next(iter(audit.events.values())).actor_type == "AI_SYSTEM"
        assert "E07_TRANSITION_METADATA_ONLY" in next(
            iter(audit.events.values())
        ).evidence_summary_codes
        assert session.in_transaction()
        session.commit()


def test_transition_port_rolls_back_outbox_and_transition_if_audit_fails(
    session_factory,
):
    class _FailingAudit(_MemoryEscalationAudit):
        def append_event(self, event):
            raise RuntimeError("synthetic audit storage failure")

    SessionLocal, _engine = session_factory
    grievance_id = uuid.uuid4()
    grievance = _grievance(grievance_id)
    _seed(session_factory, grievance)
    _seed_state(session_factory, grievance_id)

    with SessionLocal() as session:
        port = SQLAlchemyEscalationTransitionPort(
            session,
            audit_repository=_FailingAudit(),
        )
        transition = _transition(grievance)
        with pytest.raises(RuntimeError, match="synthetic audit storage failure"):
            port.record_transition_with_intent(transition, _intent(transition))

        assert session.scalars(select(GrievanceEscalationHistory)).all() == []
        assert session.scalars(select(NotificationOutbox)).all() == []
        assert GrievanceEscalationRepository(session).get_state(
            grievance_id
        ).state_version == 1
        session.rollback()


def test_staff_inbox_shows_escalation_only_to_current_active_target(
    session_factory,
):
    SessionLocal, _engine = session_factory
    grievance_id = uuid.uuid4()
    grievance = _grievance(grievance_id)
    _seed(session_factory, grievance)
    _seed_state(session_factory, grievance_id)
    audit = _MemoryEscalationAudit()
    other_user_id = uuid.UUID(int=9001)

    with SessionLocal() as session:
        session.add(
            Profile(
                id=other_user_id,
                platform_role="STAFF",
                preferred_language="en",
                is_active=True,
                created_at=NOW,
                updated_at=NOW,
            )
        )
        session.add(
            DepartmentMembership(
                id=uuid.UUID(int=9002),
                user_id=other_user_id,
                department_id="D001",
                department_role="OFFICER",
                is_active=True,
                created_at=NOW,
                updated_at=NOW,
            )
        )
        session.flush()
        transition = _transition(grievance)
        SQLAlchemyEscalationTransitionPort(
            session,
            audit_repository=audit,
        ).record_transition_with_intent(transition, _intent(transition))
        repo = StaffNotificationRepository(session)

        target_rows, target_total, _ = repo.list_notifications(
            user_id=uuid.UUID(int=8001),
            department_ids=("D001",),
            page=1,
            page_size=10,
        )
        other_rows, other_total, _ = repo.list_notifications(
            user_id=other_user_id,
            department_ids=("D001",),
            page=1,
            page_size=10,
        )
        assert target_total == 1
        assert target_rows[0].event_type == "ESCALATION"
        assert other_total == 0
        assert other_rows == []
        session.rollback()


def test_staff_inbox_exposes_manual_assignment_only_to_department_supervisors(
    session_factory,
):
    SessionLocal, _engine = session_factory
    grievance_id = uuid.uuid4()
    grievance = _grievance(grievance_id)
    _seed(session_factory, grievance)
    _seed_state(session_factory, grievance_id)
    audit = _MemoryEscalationAudit()
    manual_transition = replace(
        _transition(grievance),
        transition_key="e07:manual-fallback",
        to_stage=EscalationStage.HUMAN_INTERVENTION,
        owner_role=EscalationRole.HUMAN_INTERVENTION,
        escalation_level=4,
        target_user_id=None,
        target_membership_id=None,
        target_department_id="D001",
        manual_assignment_required=True,
    )

    with SessionLocal() as session:
        SQLAlchemyEscalationTransitionPort(
            session,
            audit_repository=audit,
        ).record_transition_with_intent(
            manual_transition,
            _intent(manual_transition),
        )
        rows, total, _ = StaffNotificationRepository(session).list_notifications(
            user_id=uuid.UUID(int=8001),
            department_ids=("D001",),
            page=1,
            page_size=10,
        )
        assert total == 1
        assert rows[0].event_type == "ESCALATION"
        assert rows[0].manual_assignment_required is True
        assert next(iter(audit.events.values())).fallback_used is True
        session.rollback()


def test_models_match_migration_columns_constraints_and_indexes():
    state = GrievanceEscalationState.__table__
    history = GrievanceEscalationHistory.__table__
    assert tuple(state.columns.keys()) == (
        "grievance_id",
        "current_stage",
        "stage_entered_at",
        "state_version",
        "policy_version",
        "policy_revision",
        "target_user_id",
        "target_membership_id",
        "target_department_id",
        "escalation_level",
        "escalation_status",
        "escalation_rule",
        "window_start_at",
        "window_hours",
        "window_due_at",
        "manual_assignment_required",
        "resolved_at",
    )
    assert tuple(history.columns.keys()) == (
        "id",
        "grievance_id",
        "trigger_type",
        "reason_code",
        "source_event_id",
        "from_stage",
        "to_stage",
        "owner_role",
        "policy_version",
        "policy_revision",
        "transition_key",
        "transitioned_at",
        "created_at",
        "outbox_id",
        "target_user_id",
        "target_membership_id",
        "target_department_id",
        "escalation_level",
        "escalation_status",
        "escalation_rule",
        "window_start_at",
        "window_hours",
        "window_due_at",
        "manual_assignment_required",
    )
    assert "sla_due_at" not in state.columns
    assert "sla_due_at" not in history.columns
    assert {constraint.name for constraint in state.constraints} == {
        "grievance_escalation_state_pkey",
        "grievance_escalation_state_grievance_id_fkey",
        "grievance_escalation_state_target_user_id_fkey",
        "grievance_escalation_state_target_membership_id_fkey",
        "grievance_escalation_state_target_department_id_fkey",
        "grievance_escalation_state_current_stage_check",
        "grievance_escalation_state_state_version_check",
        "grievance_escalation_state_policy_pair_check",
        "grievance_escalation_state_policy_version_check",
        "grievance_escalation_state_policy_revision_check",
        "grievance_escalation_state_target_pair_check",
        "grievance_escalation_state_target_assignment_check",
        "grievance_escalation_state_escalation_level_check",
        "grievance_escalation_state_stage_level_check",
        "grievance_escalation_state_escalation_status_check",
        "grievance_escalation_state_resolved_at_check",
        "grievance_escalation_state_rule_window_check",
        "grievance_escalation_state_target_department_check",
        "grievance_escalation_state_stage_assignment_check",
    }
    assert {constraint.name for constraint in history.constraints} == {
        "grievance_escalation_history_pkey",
        "grievance_escalation_history_grievance_transition_key_key",
        "grievance_escalation_history_grievance_id_fkey",
        "grievance_escalation_history_source_event_id_fkey",
        "grievance_escalation_history_outbox_id_fkey",
        "grievance_escalation_history_target_user_id_fkey",
        "grievance_escalation_history_target_membership_id_fkey",
        "grievance_escalation_history_target_department_id_fkey",
        "grievance_escalation_history_trigger_type_check",
        "grievance_escalation_history_reason_code_check",
        "grievance_escalation_history_adjacent_stage_check",
        "grievance_escalation_history_owner_role_check",
        "grievance_escalation_history_policy_version_check",
        "grievance_escalation_history_policy_revision_check",
        "grievance_escalation_history_transition_key_check",
        "grievance_escalation_history_trigger_source_check",
        "grievance_escalation_history_target_pair_check",
        "grievance_escalation_history_target_assignment_check",
        "grievance_escalation_history_escalation_level_check",
        "grievance_escalation_history_stage_level_check",
        "grievance_escalation_history_escalation_status_check",
        "grievance_escalation_history_escalation_rule_check",
        "grievance_escalation_history_window_hours_check",
        "grievance_escalation_history_target_department_check",
        "grievance_escalation_history_stage_assignment_check",
    }
    assert {index.name for index in history.indexes} == {
        "grievance_escalation_history_grievance_time_idx",
        "grievance_escalation_history_source_event_idx",
    }
    assert {index.name for index in state.indexes} == {
        "grievance_escalation_state_status_stage_idx",
    }
    state_fks = {
        fk.name: (fk.elements[0].target_fullname, fk.ondelete, fk.onupdate)
        for fk in state.foreign_key_constraints
    }
    history_fks = {
        fk.name: (fk.elements[0].target_fullname, fk.ondelete, fk.onupdate)
        for fk in history.foreign_key_constraints
    }
    assert state_fks == {
        "grievance_escalation_state_grievance_id_fkey": (
            "app.grievances.id",
            "RESTRICT",
            "NO ACTION",
        ),
        "grievance_escalation_state_target_user_id_fkey": (
            "app.profiles.id",
            "RESTRICT",
            "NO ACTION",
        ),
        "grievance_escalation_state_target_membership_id_fkey": (
            "app.department_memberships.id",
            "RESTRICT",
            "NO ACTION",
        ),
        "grievance_escalation_state_target_department_id_fkey": (
            "app.department_directory.department_id",
            "RESTRICT",
            "NO ACTION",
        ),
    }
    assert history_fks == {
        "grievance_escalation_history_grievance_id_fkey": (
            "app.grievances.id",
            "RESTRICT",
            "NO ACTION",
        ),
        "grievance_escalation_history_source_event_id_fkey": (
            "app.grievance_events.id",
            "RESTRICT",
            "NO ACTION",
        ),
        "grievance_escalation_history_outbox_id_fkey": (
            "app.notification_outbox.id",
            "RESTRICT",
            "NO ACTION",
        ),
        "grievance_escalation_history_target_user_id_fkey": (
            "app.profiles.id",
            "RESTRICT",
            "NO ACTION",
        ),
        "grievance_escalation_history_target_membership_id_fkey": (
            "app.department_memberships.id",
            "RESTRICT",
            "NO ACTION",
        ),
        "grievance_escalation_history_target_department_id_fkey": (
            "app.department_directory.department_id",
            "RESTRICT",
            "NO ACTION",
        ),
    }


def test_state_create_read_and_lock_preserve_external_transaction(session_factory):
    SessionLocal, _engine = session_factory
    grievance_id = uuid.uuid4()
    _seed(session_factory, _grievance(grievance_id))

    with SessionLocal() as session:
        repo = GrievanceEscalationRepository(session)
        created = repo.create_state(
            grievance_id=grievance_id,
            current_stage=EscalationStage.DUTY_OFFICER,
            stage_entered_at=NOW,
            state_version=1,
            policy_version=None,
            policy_revision=None,
        )
        assert created.current_stage == EscalationStage.DUTY_OFFICER
        assert created.policy_version is None
        assert created.policy_revision is None
        loaded = repo.get_state(grievance_id)
        locked = repo.load_and_lock_state(grievance_id)
        assert loaded is not None
        assert locked.grievance_id == grievance_id
        assert locked.current_stage == loaded.current_stage
        assert locked.state_version == loaded.state_version
        assert loaded.stage_entered_at.replace(tzinfo=UTC) == NOW
        assert session.in_transaction()
        session.rollback()

    with SessionLocal() as session:
        assert GrievanceEscalationRepository(session).get_state(grievance_id) is None


def test_candidate_scan_is_bounded_ordered_and_keeps_authoritative_deadline(
    session_factory,
):
    SessionLocal, _engine = session_factory
    ids = [uuid.UUID(int=value) for value in (3, 1, 2, 4, 5, 6, 7)]
    future_original_due = NOW + timedelta(days=2)
    _seed(
        session_factory,
        _grievance(ids[0], due=future_original_due),
        _grievance(ids[1]),
        _grievance(ids[2], due=NOW),
        _grievance(ids[3], status="CLOSED", due=future_original_due),
        _grievance(ids[4], status="REOPENED", due=future_original_due),
        _grievance(ids[5], due=future_original_due),
        _grievance(ids[6], due=future_original_due),
    )
    with SessionLocal() as session:
        session.add_all(
            [
                GrievanceEscalationState(
                    grievance_id=grievance_id,
                    current_stage=EscalationStage.DUTY_OFFICER.value,
                    stage_entered_at=NOW - timedelta(days=2),
                    state_version=1,
                    policy_version=None,
                    policy_revision=None,
                    escalation_level=1,
                    escalation_status=(
                        EscalationStatus.RESOLVED.value
                        if grievance_id == ids[5]
                        else EscalationStatus.ACTIVE.value
                    ),
                    manual_assignment_required=False,
                    resolved_at=NOW if grievance_id == ids[5] else None,
                )
                for grievance_id in ids[:-1]
            ]
        )
        session.commit()

    with SessionLocal() as session:
        repo = GrievanceEscalationRepository(session)
        page = repo.list_due_candidates(limit=2)
        assert [candidate.grievance_id for candidate in page] == [ids[1], ids[2]]
        assert page[0].sla_due_at.replace(tzinfo=UTC) == NOW - timedelta(hours=1)
        next_page = repo.list_due_candidates(
            limit=2,
            after_grievance_id=page[-1].grievance_id,
        )
        assert [candidate.grievance_id for candidate in next_page] == [
            ids[0],
            ids[4],
        ]
        assert next_page[0].sla_due_at.replace(tzinfo=UTC) == future_original_due
        last_page = repo.list_due_candidates(
            limit=2,
            after_grievance_id=next_page[-1].grievance_id,
        )
        assert [candidate.grievance_id for candidate in last_page] == [ids[6]]
        assert all(
            candidate.status != GrievanceStatus.CLOSED
            for candidate in page + next_page + last_page
        )
        assert repo.get_state(ids[6]) is None


def test_legacy_initial_state_is_created_idempotently_with_live_provenance(
    session_factory,
):
    SessionLocal, _engine = session_factory
    grievance_id = uuid.uuid4()
    grievance = _grievance(
        grievance_id,
        status="REOPENED",
        due=NOW + timedelta(days=4),
    )
    _seed(session_factory, grievance)

    with SessionLocal() as session:
        repo = GrievanceEscalationRepository(session)
        first = repo.ensure_initial_state(
            grievance_id=grievance_id,
            stage_entered_at=NOW,
            policy_version="V9",
            policy_revision="r17",
        )
        assert first is not None
        assert first.current_stage == EscalationStage.DUTY_OFFICER
        assert first.state_version == 1
        assert first.policy_version == "V9"
        assert first.policy_revision == "r17"
        assert first.escalation_rule is None
        assert first.window_start_at is None
        assert first.window_hours is None
        assert first.window_due_at is None
        assert session.in_transaction()

        duplicate = repo.ensure_initial_state(
            grievance_id=grievance_id,
            stage_entered_at=NOW + timedelta(hours=1),
            policy_version="V10",
            policy_revision="r18",
        )
        assert duplicate.current_stage == first.current_stage
        assert duplicate.state_version == first.state_version
        assert duplicate.policy_version == first.policy_version == "V9"
        assert duplicate.policy_revision == first.policy_revision == "r17"
        assert duplicate.stage_entered_at.replace(
            tzinfo=UTC
        ) == first.stage_entered_at.replace(tzinfo=UTC)
        assert session.scalar(
            select(func.count()).select_from(GrievanceEscalationState)
        ) == 1
        assert session.scalars(select(GrievanceEscalationHistory)).all() == []
        session.commit()


def test_initial_state_creation_excludes_terminal_grievances(session_factory):
    SessionLocal, _engine = session_factory
    grievance_id = uuid.uuid4()
    _seed(session_factory, _grievance(grievance_id, status="CLOSED"))

    with SessionLocal() as session:
        repo = GrievanceEscalationRepository(session)
        assert (
            repo.ensure_initial_state(
                grievance_id=grievance_id,
                stage_entered_at=NOW,
                policy_version="V9",
                policy_revision="r17",
            )
            is None
        )
        assert repo.get_state(grievance_id) is None


def test_initial_state_recovers_from_a_concurrent_primary_key_winner(
    session_factory,
    monkeypatch,
):
    SessionLocal, _engine = session_factory
    grievance_id = uuid.uuid4()
    _seed(session_factory, _grievance(grievance_id))

    with SessionLocal() as session:
        repo = GrievanceEscalationRepository(session)

        def _simulate_concurrent_winner(**_values):
            session.add(
                GrievanceEscalationState(
                    grievance_id=grievance_id,
                    current_stage=EscalationStage.DUTY_OFFICER.value,
                    stage_entered_at=NOW,
                    state_version=1,
                    policy_version="V9",
                    policy_revision="r17",
                    escalation_level=1,
                    escalation_status=EscalationStatus.ACTIVE.value,
                    manual_assignment_required=False,
                )
            )
            session.flush()
            raise RepositoryIntegrityError("simulated unique-key conflict")

        monkeypatch.setattr(repo, "create_state", _simulate_concurrent_winner)
        winner = repo.ensure_initial_state(
            grievance_id=grievance_id,
            stage_entered_at=NOW,
            policy_version="V10",
            policy_revision="r18",
        )

        assert winner is not None
        assert winner.policy_version == "V9"
        assert winner.policy_revision == "r17"
        assert session.scalar(
            select(func.count()).select_from(GrievanceEscalationState)
        ) == 1


def test_candidate_scan_includes_unhandled_citizen_dispute_and_deduplicates_it(
    session_factory,
):
    SessionLocal, _engine = session_factory
    grievance_id = uuid.uuid4()
    grievance = _grievance(
        grievance_id,
        status="REOPENED",
        due=NOW + timedelta(days=3),
    )
    dispute_event_id = uuid.uuid4()
    citizen_id = uuid.uuid4()
    resolution_id = uuid.uuid4()
    feedback_id = uuid.uuid4()
    _seed(session_factory, grievance)
    _seed_state(session_factory, grievance_id)

    with SessionLocal() as session:
        session.add_all(
            [
                GrievanceFeedback(
                    id=feedback_id,
                    grievance_id=grievance_id,
                    resolution_id=resolution_id,
                    resolution_cycle=1,
                    citizen_id=citizen_id,
                    decision="DISPUTE",
                    dispute_reason="Synthetic dispute reason for worker test.",
                    previous_status="RESOLVED",
                    resulting_status="REOPENED",
                    resulting_version=3,
                    created_at=NOW,
                ),
                GrievanceReopening(
                    id=uuid.uuid4(),
                    grievance_id=grievance_id,
                    resolution_id=resolution_id,
                    resolution_cycle=1,
                    citizen_id=citizen_id,
                    related_feedback_id=feedback_id,
                    reopening_source="RESOLUTION_DISPUTE",
                    reopen_reason=None,
                    previous_status="RESOLVED",
                    resulting_status="REOPENED",
                    resulting_version=3,
                    reopened_at=NOW,
                ),
                GrievanceEvent(
                    id=dispute_event_id,
                    grievance_id=grievance_id,
                    event_type="REOPENED",
                    previous_status="RESOLVED",
                    new_status="REOPENED",
                    actor_type="CITIZEN",
                    actor_user_id=citizen_id,
                    occurred_at=NOW,
                    event_sequence=3,
                    citizen_visible=True,
                    metadata_json={},
                ),
            ]
        )
        session.commit()

    with SessionLocal() as session:
        repo = GrievanceEscalationRepository(session)
        candidate = repo.list_due_candidates(limit=5)[0]
        assert candidate.grievance_id == grievance_id
        assert candidate.dispute_event_id == dispute_event_id

        dispute_transition = replace(
            _transition(grievance),
            transition_key=f"e07:{grievance_id}:dispute:{dispute_event_id}",
            reason_code=EscalationReasonCode.CITIZEN_DISPUTE,
            trigger_event_id=dispute_event_id,
            escalation_rule=EscalationRule.CITIZEN_DISPUTE,
            window_start_at=NOW,
            window_hours=0,
            window_due_at=NOW,
        )
        assert (
            repo.record_transition(dispute_transition)
            == EscalationTransitionWriteResult.RECORDED
        )
        candidate_after = repo.list_due_candidates(limit=5)[0]
        assert candidate_after.dispute_event_id is None


def test_target_resolution_requires_active_staff_membership_and_exact_role(
    session_factory,
):
    SessionLocal, _engine = session_factory
    grievance_id = uuid.uuid4()
    _seed(session_factory, _grievance(grievance_id))
    _seed_state(session_factory, grievance_id)

    with SessionLocal() as session:
        repo = GrievanceEscalationRepository(session)
        target = repo.resolve_target(
            department_id="D001",
            owner_role=EscalationRole.SUPERVISOR,
        )
        assert target is not None
        assert target.user_id == uuid.UUID(int=8001)
        assert target.membership_id == uuid.UUID(int=8002)
        assert target.owner_role == EscalationRole.SUPERVISOR
        assert repo.resolve_target(
            department_id="D001",
            owner_role=EscalationRole.SENIOR_OFFICER,
        ) is None


def test_transition_records_state_and_history_once(session_factory):
    SessionLocal, _engine = session_factory
    grievance_id = uuid.uuid4()
    grievance = _grievance(grievance_id)
    _seed(session_factory, grievance)
    _seed_state(session_factory, grievance_id)

    with SessionLocal() as session:
        repo = GrievanceEscalationRepository(session)
        transition = _transition(grievance)
        assert repo.record_transition(transition) == EscalationTransitionWriteResult.RECORDED
        assert repo.get_state(grievance_id).current_stage == EscalationStage.SUPERVISOR
        assert repo.get_state(grievance_id).state_version == 2
        history = session.scalars(select(GrievanceEscalationHistory)).all()
        assert len(history) == 1
        assert history[0].policy_version == "v9"
        assert history[0].policy_revision == "r3"
        assert history[0].outbox_id is None
        assert history[0].target_user_id == uuid.UUID(int=8001)
        assert history[0].target_membership_id == uuid.UUID(int=8002)
        assert history[0].escalation_level == 2
        assert history[0].escalation_status == EscalationStatus.ACTIVE.value
        assert history[0].window_hours == 9
        assert history[0].manual_assignment_required is False
        assert session.in_transaction()
        session.commit()


def test_ineligible_target_is_rejected_before_transition_write(session_factory):
    SessionLocal, _engine = session_factory
    grievance_id = uuid.uuid4()
    grievance = _grievance(grievance_id)
    _seed(session_factory, grievance)
    _seed_state(session_factory, grievance_id)

    with SessionLocal() as session:
        repo = GrievanceEscalationRepository(session)
        invalid_target = replace(
            _transition(grievance),
            target_user_id=uuid.UUID(int=9001),
            target_membership_id=uuid.UUID(int=9002),
        )
        with pytest.raises(EscalationAssignmentError):
            repo.record_transition(invalid_target)
        assert repo.get_state(grievance_id).state_version == 1
        assert session.scalar(
            select(func.count()).select_from(GrievanceEscalationHistory)
        ) == 0


def test_missing_supervisor_fallback_records_department_and_manual_assignment(
    session_factory,
):
    SessionLocal, _engine = session_factory
    grievance_id = uuid.uuid4()
    grievance = _grievance(grievance_id)
    _seed(session_factory, grievance)
    _seed_state(session_factory, grievance_id)
    transition = replace(
        _transition(grievance),
        to_stage=EscalationStage.HUMAN_INTERVENTION,
        owner_role=EscalationRole.HUMAN_INTERVENTION,
        escalation_level=4,
        target_user_id=None,
        target_membership_id=None,
        target_department_id="D001",
        manual_assignment_required=True,
    )

    with SessionLocal() as session:
        repo = GrievanceEscalationRepository(session)
        assert repo.record_transition(transition) == EscalationTransitionWriteResult.RECORDED
        current = repo.get_state(grievance_id)
        history = session.scalars(select(GrievanceEscalationHistory)).one()
        assert current.current_stage == EscalationStage.HUMAN_INTERVENTION
        assert current.target_department_id == "D001"
        assert current.manual_assignment_required is True
        assert history.target_user_id is None
        assert history.target_membership_id is None
        assert history.target_department_id == "D001"


def test_terminal_grievance_can_resolve_state_with_cas_without_commit(
    session_factory,
):
    SessionLocal, _engine = session_factory
    grievance_id = uuid.uuid4()
    _seed(
        session_factory,
        _grievance(grievance_id, status=GrievanceStatus.RESOLVED.value),
    )
    _seed_state(session_factory, grievance_id)

    with SessionLocal() as session:
        repo = GrievanceEscalationRepository(session)
        assert repo.mark_resolved(
            grievance_id=grievance_id,
            expected_state_version=1,
            resolved_at=NOW,
        )
        state = repo.get_state(grievance_id)
        assert state.escalation_status == EscalationStatus.RESOLVED
        assert state.resolved_at.replace(tzinfo=UTC) == NOW
        assert state.state_version == 2
        assert session.in_transaction()
        session.rollback()

    with SessionLocal() as session:
        state = GrievanceEscalationRepository(session).get_state(grievance_id)
        assert state.escalation_status == EscalationStatus.ACTIVE
        assert state.state_version == 1


def test_reopen_reactivates_state_without_changing_stage_or_history(session_factory):
    SessionLocal, _engine = session_factory
    grievance_id = uuid.uuid4()
    grievance = _grievance(grievance_id)
    _seed(session_factory, grievance)
    _seed_state(session_factory, grievance_id)

    with SessionLocal() as session:
        repo = GrievanceEscalationRepository(session)
        assert repo.record_transition(_transition(grievance)) == (
            EscalationTransitionWriteResult.RECORDED
        )
        transitioned = repo.get_state(grievance_id)
        history_before = session.scalars(
            select(GrievanceEscalationHistory)
        ).one()
        session.execute(
            update(Grievance)
            .where(Grievance.id == grievance_id)
            .values(status=GrievanceStatus.RESOLVED.value)
        )
        assert repo.resolve_state_for_terminal_grievance(
            grievance_id=grievance_id,
            resolved_at=NOW,
        )
        session.execute(
            update(Grievance)
            .where(Grievance.id == grievance_id)
            .values(status=GrievanceStatus.REOPENED.value)
        )

        assert repo.reactivate_state_for_reopened_grievance(
            grievance_id=grievance_id,
        )
        reactivated = repo.get_state(grievance_id)
        history_after = session.scalars(
            select(GrievanceEscalationHistory)
        ).one()

        assert transitioned.current_stage == EscalationStage.SUPERVISOR
        assert reactivated.current_stage == transitioned.current_stage
        assert reactivated.stage_entered_at == transitioned.stage_entered_at
        assert reactivated.state_version == transitioned.state_version + 2
        assert reactivated.policy_version == transitioned.policy_version
        assert reactivated.policy_revision == transitioned.policy_revision
        assert reactivated.escalation_status == EscalationStatus.ACTIVE
        assert reactivated.resolved_at is None
        assert history_after.id == history_before.id
        assert history_after.transition_key == history_before.transition_key
        assert session.in_transaction()
        session.rollback()


def test_duplicate_transition_key_does_not_add_history(session_factory):
    SessionLocal, _engine = session_factory
    grievance_id = uuid.uuid4()
    grievance = _grievance(grievance_id)
    _seed(session_factory, grievance)
    _seed_state(session_factory, grievance_id)

    with SessionLocal() as session:
        repo = GrievanceEscalationRepository(session)
        transition = _transition(grievance)
        assert repo.record_transition(transition) == EscalationTransitionWriteResult.RECORDED
        assert repo.record_transition(transition) == EscalationTransitionWriteResult.DUPLICATE
        assert session.scalar(select(func.count()).select_from(GrievanceEscalationHistory)) == 1
        assert repo.get_state(grievance_id).state_version == 2


def test_transition_key_payload_mismatch_and_stale_cas_are_visible(session_factory):
    SessionLocal, _engine = session_factory
    grievance_id = uuid.uuid4()
    grievance = _grievance(grievance_id)
    _seed(session_factory, grievance)
    _seed_state(session_factory, grievance_id)

    with SessionLocal() as session:
        repo = GrievanceEscalationRepository(session)
        transition = _transition(grievance)
        assert repo.record_transition(transition) == EscalationTransitionWriteResult.RECORDED
        with pytest.raises(EscalationTransitionConflictError):
            repo.record_transition(
                _transition(grievance, policy_revision="different-revision")
            )
        stale = _transition(
            grievance,
            transition_key="e07:stale",
            expected_state_version=1,
        )
        assert repo.record_transition(stale) == EscalationTransitionWriteResult.STALE_STATE
        assert session.scalar(select(func.count()).select_from(GrievanceEscalationHistory)) == 1
        assert repo.get_state(grievance_id).state_version == 2


def test_unique_key_race_resolves_matching_transition_as_duplicate(
    session_factory,
    monkeypatch,
):
    SessionLocal, _engine = session_factory
    grievance_id = uuid.uuid4()
    grievance = _grievance(grievance_id)
    transition = _transition(grievance)
    _seed(session_factory, grievance)
    _seed_state(
        session_factory,
        grievance_id,
        stage=EscalationStage.SUPERVISOR,
        version=2,
    )
    SessionLocal = session_factory[0]
    with SessionLocal() as session:
        session.add(
            GrievanceEscalationHistory(
                grievance_id=grievance_id,
                trigger_type="MISSED_DEADLINE",
                reason_code=EscalationReasonCode.SLA_DEADLINE_MISSED.value,
                from_stage=EscalationStage.DUTY_OFFICER.value,
                to_stage=EscalationStage.SUPERVISOR.value,
                owner_role=EscalationRole.SUPERVISOR.value,
                policy_version=transition.policy_version,
                policy_revision=transition.policy_revision,
                transition_key=transition.transition_key,
                transitioned_at=transition.transitioned_at,
                created_at=transition.transitioned_at,
                target_user_id=transition.target_user_id,
                target_membership_id=transition.target_membership_id,
                target_department_id=transition.target_department_id,
                escalation_level=transition.escalation_level,
                escalation_status=transition.escalation_status.value,
                escalation_rule=transition.escalation_rule.value,
                window_start_at=transition.window_start_at,
                window_hours=transition.window_hours,
                window_due_at=transition.window_due_at,
                manual_assignment_required=transition.manual_assignment_required,
            )
        )
        session.commit()

    with SessionLocal() as session:
        repo = GrievanceEscalationRepository(session)
        original_lookup = repo._get_history_by_key
        first_lookup = True

        def _miss_once(*args):
            nonlocal first_lookup
            if first_lookup:
                first_lookup = False
                return None
            return original_lookup(*args)

        monkeypatch.setattr(repo, "_get_history_by_key", _miss_once)
        assert repo.record_transition(transition) == EscalationTransitionWriteResult.DUPLICATE
        assert repo.get_state(grievance_id).state_version == 2
        assert session.scalar(select(func.count()).select_from(GrievanceEscalationHistory)) == 1


def test_savepoint_failure_rolls_back_state_and_history_without_commit(
    session_factory,
):
    SessionLocal, _engine = session_factory
    grievance_id = uuid.uuid4()
    grievance = _grievance(grievance_id)
    _seed(session_factory, grievance)
    _seed_state(session_factory, grievance_id)

    with SessionLocal() as session:
        repo = GrievanceEscalationRepository(session)
        transition = _transition(grievance)
        assert repo.record_transition(transition) == EscalationTransitionWriteResult.RECORDED
        assert repo.get_state(grievance_id).state_version == 2
        session.rollback()

    with SessionLocal() as session:
        repo = GrievanceEscalationRepository(session)
        assert repo.get_state(grievance_id).state_version == 1
        assert session.scalar(select(func.count()).select_from(GrievanceEscalationHistory)) == 0


def test_history_orm_updates_and_deletes_are_rejected(session_factory):
    SessionLocal, _engine = session_factory
    grievance_id = uuid.uuid4()
    grievance = _grievance(grievance_id)
    _seed(session_factory, grievance)
    _seed_state(session_factory, grievance_id)

    with SessionLocal() as session:
        repo = GrievanceEscalationRepository(session)
        repo.record_transition(_transition(grievance))
        session.commit()
        history = session.scalars(select(GrievanceEscalationHistory)).one()
        history.reason_code = EscalationReasonCode.SUPERVISOR_WINDOW_ELAPSED.value
        with pytest.raises(ValueError, match="append-only"):
            session.flush()
        session.rollback()

    with SessionLocal() as session:
        history = session.scalars(select(GrievanceEscalationHistory)).one()
        session.delete(history)
        with pytest.raises(ValueError, match="append-only"):
            session.flush()
        session.rollback()


def test_transition_rejects_non_authoritative_deadline_and_invalid_batch_limit(
    session_factory,
):
    SessionLocal, _engine = session_factory
    grievance_id = uuid.uuid4()
    grievance = _grievance(grievance_id)
    _seed(session_factory, grievance)
    _seed_state(session_factory, grievance_id)

    with SessionLocal() as session:
        repo = GrievanceEscalationRepository(session)
        invalid_deadline = _transition(grievance)
        invalid_deadline = replace(
            invalid_deadline,
            original_sla_due_at=(
                invalid_deadline.original_sla_due_at + timedelta(seconds=1)
            ),
        )
        with pytest.raises(EscalationDeadlineMismatchError):
            repo.record_transition(invalid_deadline)
        with pytest.raises(RepositoryValidationError):
            repo.list_due_candidates(limit=MAX_PAGE_SIZE + 1)


def test_terminal_grievance_is_rechecked_under_transition_write(session_factory):
    SessionLocal, _engine = session_factory
    grievance_id = uuid.uuid4()
    grievance = _grievance(grievance_id, status="CLOSED")
    _seed(session_factory, grievance)
    _seed_state(session_factory, grievance_id)

    with SessionLocal() as session:
        repo = GrievanceEscalationRepository(session)
        with pytest.raises(EscalationTerminalGrievanceError):
            repo.record_transition(_transition(grievance))
        assert repo.get_state(grievance_id).state_version == 1
        assert session.scalar(select(func.count()).select_from(GrievanceEscalationHistory)) == 0
