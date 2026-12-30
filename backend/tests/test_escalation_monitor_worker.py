from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest

from backend.app.automation.escalation_monitor import (
    DatabaseEscalationCoordinator,
    SessionFactoryLivePolicyResolver,
    build_scheduled_escalation_monitor,
)
from backend.app.api.v1.grievances import _build_grievance_service
from backend.app.core.config import Settings
from backend.app.intelligence.prediction.escalation import (
    EscalationCandidate,
    EscalationPolicyInput,
    EscalationPolicyUnavailableError,
    EscalationRunResult,
    EscalationRunStatus,
    LivePolicyEscalationPolicySource,
)
from backend.app.schemas.grievance import GrievanceStatus
from backend.app.repositories.grievance_escalation import (
    GrievanceEscalationRepository,
)
from scripts.run_escalation_monitor import (
    EscalationSchemaMissingError,
    release_worker_lock,
    require_escalation_tables,
    try_acquire_worker_lock,
)

NOW = datetime(2026, 12, 30, 11, 0, tzinfo=UTC)
GRIEVANCE_ID = uuid4()


class _FakeSession:
    def __init__(self) -> None:
        self.closed = False
        self.committed = False
        self.rolled_back = False
        self.invalidated = False
        self.transaction_entered = False

    def begin(self):
        session = self

        class _Transaction:
            def __enter__(self):
                session.transaction_entered = True
                return self

            def __exit__(self, exc_type, _exc, _traceback):
                if exc_type is None:
                    session.committed = True
                else:
                    session.rolled_back = True
                return False

        return _Transaction()

    def close(self) -> None:
        self.closed = True

    def invalidate(self) -> None:
        self.invalidated = True

    def execute(self, statement, params=None):
        self.statement = str(statement)
        self.params = params or {}
        return self.result

    def commit(self) -> None:
        self.committed = True


class _FakeResult:
    def __init__(self, *, scalar=None, row=None) -> None:
        self._scalar = scalar
        self._row = row

    def scalar_one(self):
        return self._scalar

    def one(self):
        return self._row


def _effective_policy():
    return SimpleNamespace(
        policy_version="V9",
        policy_revision="r12",
        supervisor_hours=8,
        senior_officer_hours=16,
        original_deadline=NOW + timedelta(days=2),
        effective_deadline=NOW + timedelta(days=1),
        effective_department_id="D001",
    )


class _FakePolicyResolver:
    def __init__(self, session, effective_policy=None) -> None:
        self.session = session
        self.effective_policy = effective_policy or _effective_policy()
        self.grievance_ids = []

    def get_effective_policy_for_grievance(self, *, grievance_id):
        self.grievance_ids.append(grievance_id)
        return self.effective_policy


def test_session_factory_resolver_uses_fresh_session_and_closes_it():
    sessions = []
    resolver_sessions = []

    def session_factory():
        session = _FakeSession()
        sessions.append(session)
        return session

    def resolver_factory(session):
        resolver_sessions.append(session)
        return _FakePolicyResolver(session)

    source = LivePolicyEscalationPolicySource(
        SessionFactoryLivePolicyResolver(
            session_factory,
            resolver_factory=resolver_factory,
        )
    )

    policy = source.resolve_for_grievance(GRIEVANCE_ID)

    assert policy.policy_version == "V9"
    assert policy.policy_revision == "r12"
    assert policy.original_deadline == NOW + timedelta(days=2)
    assert sessions == resolver_sessions
    assert sessions[0].closed is True


def test_database_coordinator_keeps_all_transition_ports_in_one_transaction():
    session = _FakeSession()
    observed = {}
    repository = _LegacyRepository(
        SimpleNamespace(
            grievance_id=GRIEVANCE_ID,
            status=GrievanceStatus.ASSIGNED,
            submitted_at=NOW - timedelta(days=3),
            sla_due_at=NOW + timedelta(days=1),
        )
    )
    repository.state = SimpleNamespace(grievance_id=GRIEVANCE_ID)
    transition_port = object()

    def orchestrator_factory(**ports):
        observed.update(ports)

        class _FakeOrchestrator:
            def evaluate(self, grievance_id, *, dispute_event_id):
                observed["grievance_id"] = grievance_id
                observed["dispute_event_id"] = dispute_event_id
                observed["now"] = ports["clock"]()
                return EscalationRunResult(
                    grievance_id=grievance_id,
                    status=EscalationRunStatus.TRANSITION_RECORDED,
                    decision=None,
                )

        return _FakeOrchestrator()

    coordinator = DatabaseEscalationCoordinator(
        lambda: session,
        repository_factory=lambda supplied_session: (
            observed.update(repository_session=supplied_session) or repository
        ),
        transition_port_factory=lambda supplied_session: (
            observed.update(transition_session=supplied_session) or transition_port
        ),
        orchestrator_factory=orchestrator_factory,
    )
    policy_source = object()
    dispute_event_id = uuid4()

    result = coordinator.evaluate_candidate(
        GRIEVANCE_ID,
        dispute_event_id=dispute_event_id,
        policy_source=policy_source,
        now=NOW,
    )

    assert result.status == EscalationRunStatus.TRANSITION_RECORDED
    assert session.transaction_entered is True
    assert session.committed is True
    assert session.closed is True
    assert observed["repository_session"] is session
    assert observed["transition_session"] is session
    assert observed["grievance_source"] is repository
    assert observed["state_port"] is repository
    assert observed["transition_port"] is transition_port
    assert observed["policy_source"] is policy_source
    assert observed["grievance_id"] == GRIEVANCE_ID
    assert observed["dispute_event_id"] == dispute_event_id
    assert observed["now"] == NOW


def test_database_coordinator_lazily_initializes_legacy_state_from_live_policy():
    session = _FakeSession()
    grievance = SimpleNamespace(
        grievance_id=GRIEVANCE_ID,
        status=GrievanceStatus.REOPENED,
        submitted_at=NOW - timedelta(days=3),
        sla_due_at=NOW + timedelta(days=1),
    )
    repository = _LegacyRepository(grievance)
    policy_source = _FakeE07PolicySource(
        original_deadline=grievance.sla_due_at,
    )
    observed = {}

    def orchestrator_factory(**ports):
        observed.update(ports)

        class _FakeOrchestrator:
            def evaluate(self, grievance_id, *, dispute_event_id):
                assert repository.state is not None
                assert dispute_event_id is None
                return EscalationRunResult(
                    grievance_id=grievance_id,
                    status=EscalationRunStatus.NO_TRANSITION,
                    decision=None,
                )

        return _FakeOrchestrator()

    result = DatabaseEscalationCoordinator(
        lambda: session,
        repository_factory=lambda _session: repository,
        transition_port_factory=lambda _session: object(),
        orchestrator_factory=orchestrator_factory,
    ).evaluate_candidate(
        GRIEVANCE_ID,
        dispute_event_id=None,
        policy_source=policy_source,
        now=NOW,
    )

    assert result.status == EscalationRunStatus.NO_TRANSITION
    assert repository.initialization == {
        "grievance_id": GRIEVANCE_ID,
        "stage_entered_at": NOW,
        "policy_version": "V9",
        "policy_revision": "r12",
    }
    assert repository.state is not None
    assert policy_source.calls == [GRIEVANCE_ID]
    assert session.committed is True
    assert session.closed is True
    assert observed["grievance_source"] is repository


def test_database_coordinator_leaves_legacy_row_uninitialized_when_policy_unavailable():
    session = _FakeSession()
    grievance = SimpleNamespace(
        grievance_id=GRIEVANCE_ID,
        status=GrievanceStatus.SUBMITTED,
        submitted_at=NOW - timedelta(days=3),
        sla_due_at=NOW + timedelta(days=1),
    )
    repository = _LegacyRepository(grievance)

    with pytest.raises(EscalationPolicyUnavailableError):
        DatabaseEscalationCoordinator(
            lambda: session,
            repository_factory=lambda _session: repository,
        ).evaluate_candidate(
            GRIEVANCE_ID,
            dispute_event_id=None,
            policy_source=_UnavailableE07PolicySource(),
            now=NOW,
        )

    assert repository.state is None
    assert repository.initialization is None
    assert session.rolled_back is True
    assert session.closed is True


def test_monitor_builder_wires_configured_batch_clock_policy_and_ports():
    session = _FakeSession()
    fake_resolver = _FakePolicyResolver(session)
    batches = []
    coordinator_calls = []

    class _CandidateSource:
        def list_candidates(self, *, after_grievance_id, limit):
            batches.append((after_grievance_id, limit))
            if after_grievance_id is None:
                return (EscalationCandidate(GRIEVANCE_ID),)
            return ()

    class _Coordinator:
        def evaluate_candidate(
            self,
            grievance_id,
            *,
            dispute_event_id,
            policy_source,
            now,
        ):
            coordinator_calls.append((grievance_id, dispute_event_id, now))
            assert policy_source.resolve_for_grievance(grievance_id).policy_revision == "r12"
            return EscalationRunResult(
                grievance_id=grievance_id,
                status=EscalationRunStatus.TRANSITION_RECORDED,
                decision=None,
            )

    monitor = build_scheduled_escalation_monitor(
        lambda: session,
        settings=Settings(
            _env_file=None,
            escalation_monitor_batch_size=7,
        ),
        clock=lambda: NOW,
        resolver_factory=lambda _session: fake_resolver,
        candidate_source=_CandidateSource(),
        coordinator=_Coordinator(),
    )

    summary = monitor.run_once()

    assert summary.scanned == 1
    assert summary.transitioned == 1
    assert batches == [(None, 7), (GRIEVANCE_ID, 7)]
    assert coordinator_calls == [(GRIEVANCE_ID, None, NOW)]
    assert fake_resolver.grievance_ids == [GRIEVANCE_ID]
    assert session.closed is True


def test_submission_service_wires_state_initializer_only_when_e07_is_enabled(
    monkeypatch,
):
    settings = Settings(_env_file=None, escalation_monitor_enabled=True)
    monkeypatch.setattr(
        "backend.app.api.v1.grievances.get_settings",
        lambda: settings,
    )

    service = _build_grievance_service(object())

    assert isinstance(service._escalation, GrievanceEscalationRepository)


class _LegacyRepository:
    def __init__(self, grievance) -> None:
        self.grievance = grievance
        self.state = None
        self.initialization = None

    def load_and_lock_authoritative_grievance(self, _grievance_id):
        return self.grievance

    def get_state(self, _grievance_id):
        return self.state

    def ensure_initial_state(self, **values):
        self.initialization = values
        self.state = SimpleNamespace(grievance_id=values["grievance_id"])
        return self.state


class _FakeE07PolicySource:
    def __init__(self, *, original_deadline):
        self.calls = []
        self.policy = EscalationPolicyInput(
            policy_version="V9",
            policy_revision="r12",
            supervisor_window=timedelta(hours=8),
            senior_officer_window=timedelta(hours=16),
            original_deadline=original_deadline,
            effective_deadline=NOW + timedelta(days=1),
            effective_department_id="D001",
        )

    def resolve_for_grievance(self, grievance_id):
        self.calls.append(grievance_id)
        return self.policy


class _UnavailableE07PolicySource:
    def resolve_for_grievance(self, _grievance_id):
        raise EscalationPolicyUnavailableError("synthetic unavailable E01 policy")


def test_worker_schema_guard_fails_without_migration_019_tables():
    session = _FakeSession()
    session.result = _FakeResult(
        row=SimpleNamespace(state_present=True, history_present=False)
    )

    with pytest.raises(EscalationSchemaMissingError, match="history"):
        require_escalation_tables(session)
    assert "to_regclass" in session.statement


def test_worker_lock_is_singleton_and_released_explicitly():
    session = _FakeSession()
    session.result = _FakeResult(scalar=True)
    assert try_acquire_worker_lock(session) is True
    assert "pg_try_advisory_lock" in session.statement

    session.result = _FakeResult(scalar=True)
    release_worker_lock(session)
    assert "pg_advisory_unlock" in session.statement
    assert session.closed is True
