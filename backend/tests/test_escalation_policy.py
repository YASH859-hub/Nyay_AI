import asyncio
from dataclasses import FrozenInstanceError
from datetime import datetime, timedelta, timezone
from uuid import UUID

import pytest

from backend.app.intelligence.prediction.escalation import (
    AuthoritativeGrievance,
    EscalationAtomicWriteError,
    EscalationCandidate,
    EscalationCandidateSource,
    EscalationGrievanceSource,
    EscalationNotificationIntent,
    EscalationOrchestrator,
    EscalationIntentMismatchError,
    EscalationPolicy,
    EscalationPolicyChangedError,
    EscalationPolicyDeadlineMismatchError,
    EscalationPolicyInvalidError,
    EscalationPolicyInput,
    EscalationPolicyResolverError,
    EscalationPolicySource,
    EscalationPolicyUnavailableError,
    EscalationReasonCode,
    EscalationRule,
    EscalationRole,
    EscalationRunStatus,
    LivePolicyEscalationPolicySource,
    EscalationState,
    EscalationStatePort,
    EscalationStage,
    EscalationStateTransitionCoordinator,
    EscalationTarget,
    EscalationTargetSource,
    EscalationTransition,
    EscalationTransitionClaim,
    EscalationTransitionPort,
    ScheduledEscalationMonitor,
    decide_escalation,
)
from backend.app.policies.live.contracts import EffectivePolicy
from backend.app.schemas.grievance import GrievanceStatus


SUBMITTED_AT = datetime(2026, 1, 1, 9, 0, tzinfo=timezone.utc)
SLA_DUE_AT = datetime(2026, 1, 3, 9, 0, tzinfo=timezone.utc)
GRIEVANCE_ID = UUID("11111111-1111-1111-1111-111111111111")


def _policy() -> EscalationPolicy:
    return EscalationPolicy(
        policy_version="synthetic-e07-v1",
        policy_revision="synthetic-e07-rev-1",
        supervisor_window=timedelta(hours=12),
        senior_officer_window=timedelta(hours=18),
        effective_deadline=SLA_DUE_AT,
    )


class _SyntheticPolicySource:
    def resolve_for_grievance(self, grievance_id: UUID) -> EscalationPolicyInput:
        assert grievance_id == GRIEVANCE_ID
        return EscalationPolicyInput(
            policy_version="synthetic-e07-v2",
            policy_revision="synthetic-e07-rev-2",
            supervisor_window=timedelta(hours=9),
            senior_officer_window=timedelta(hours=15),
            original_deadline=SLA_DUE_AT,
            effective_deadline=SLA_DUE_AT,
            effective_department_id="D001",
        )


class _StaticPolicySource:
    def __init__(self, policy_input: EscalationPolicyInput) -> None:
        self.policy_input = policy_input

    def resolve_for_grievance(self, grievance_id: UUID) -> EscalationPolicyInput:
        assert grievance_id == GRIEVANCE_ID
        return self.policy_input


class _ChangingPolicySource:
    def __init__(
        self,
        first: EscalationPolicyInput,
        second: EscalationPolicyInput,
    ) -> None:
        self._responses = iter((first, second))

    def resolve_for_grievance(self, grievance_id: UUID) -> EscalationPolicyInput:
        assert grievance_id == GRIEVANCE_ID
        return next(self._responses)


class _UnavailablePolicySource:
    def resolve_for_grievance(self, grievance_id: UUID) -> EscalationPolicyInput:
        raise EscalationPolicyUnavailableError("Synthetic policy unavailable.")


class _FakeLivePolicyResolver:
    def __init__(self, effective_policy: EffectivePolicy) -> None:
        self.effective_policy = effective_policy
        self.grievance_ids: list[UUID] = []

    def get_effective_policy_for_grievance(
        self,
        *,
        grievance_id: UUID,
    ) -> EffectivePolicy:
        self.grievance_ids.append(grievance_id)
        return self.effective_policy


def _effective_policy_fixture(
    *,
    missing_field: str | None = None,
    **overrides: object,
) -> EffectivePolicy:
    values: dict[str, object] = {
        "policy_version": "synthetic-live-v3",
        "policy_revision": "synthetic-live-rev-8",
        "category_id": "C001",
        "category": "Synthetic category",
        "subcategory": "Synthetic subcategory",
        "taluka_name": "Synthetic taluka",
        "master_department_id": "D001",
        "effective_department_id": "D001",
        "effective_department_name": "Synthetic department",
        "effective_assignee": "Synthetic duty officer",
        "mock_webhook_id": None,
        "master_sla_days": 3,
        "effective_sla_days": 3,
        "original_submitted_at": SUBMITTED_AT,
        "original_deadline": SLA_DUE_AT,
        "effective_deadline": SLA_DUE_AT + timedelta(days=5),
        "local_rule_applied": False,
        "sensitive": False,
        "identity_hiding": False,
        "identity_protected": False,
        "master_auto_resolution_allowed": True,
        "human_review_required": True,
        "auto_resolution_eligible": False,
        "review_reasons": (),
        "required_fields": (),
        "missing_fields": (),
        "invalid_fields": (),
        "requires_follow_up": False,
        "evidence_mode": "ORIGINAL",
        "supervisor_hours": 6,
        "senior_officer_hours": 11,
        "resolved_at": SLA_DUE_AT,
    }
    if missing_field is not None:
        values.pop(missing_field)
    values.update(overrides)
    return EffectivePolicy.model_construct(**values)


class _FakeGrievanceSource(EscalationGrievanceSource):
    def __init__(self, grievance: AuthoritativeGrievance) -> None:
        self.grievance = grievance

    def load_authoritative_grievance(
        self,
        grievance_id: UUID,
    ) -> AuthoritativeGrievance | None:
        assert grievance_id == self.grievance.grievance_id
        return self.grievance


class _FakeStatePort(EscalationStatePort):
    def __init__(
        self,
        grievance_id: UUID,
        current_stage: EscalationStage,
    ) -> None:
        self.state = EscalationState(
            grievance_id=grievance_id,
            current_stage=current_stage,
            state_version=1,
        )

    def load_and_lock_state(self, grievance_id: UUID) -> EscalationState:
        assert grievance_id == self.state.grievance_id
        return self.state


class _FakeTargetSource(EscalationTargetSource):
    def __init__(self, eligible_roles: set[EscalationRole] | None = None) -> None:
        self.eligible_roles = (
            eligible_roles
            if eligible_roles is not None
            else {EscalationRole.SUPERVISOR}
        )
        self.requests: list[tuple[str, EscalationRole]] = []

    def resolve_target(
        self,
        *,
        department_id: str,
        owner_role: EscalationRole,
    ) -> EscalationTarget | None:
        self.requests.append((department_id, owner_role))
        if owner_role not in self.eligible_roles:
            return None
        return EscalationTarget(
            user_id=UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"),
            membership_id=UUID("bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"),
            department_id=department_id,
            owner_role=owner_role,
        )


class _FakeTransitionPort(EscalationTransitionPort):
    def __init__(self, state_port: _FakeStatePort) -> None:
        self.state_port = state_port
        self.claimed_keys: set[str] = set()
        self.transitions: list[EscalationTransition] = []
        self.intents: dict[str, EscalationNotificationIntent] = {}
        self.fail_enqueue = False

    def record_transition_with_intent(
        self,
        transition: EscalationTransition,
        intent: EscalationNotificationIntent,
    ) -> EscalationTransitionClaim:
        if transition.transition_key != intent.transition_key:
            raise EscalationIntentMismatchError(
                "Transition and outbox action keys differ."
            )
        existing_intent = self.intents.get(intent.transition_key)
        existing_transition = next(
            (
                item
                for item in self.transitions
                if item.transition_key == transition.transition_key
            ),
            None,
        )
        if existing_intent is not None:
            if existing_intent != intent:
                raise EscalationIntentMismatchError(
                    "Existing action key has different intent data."
                )
            if existing_transition is None:
                raise EscalationAtomicWriteError(
                    "Existing intent has no matching transition."
                )
            if existing_transition != transition:
                raise EscalationAtomicWriteError(
                    "Existing transition does not match the requested transition."
                )
            return EscalationTransitionClaim.DUPLICATE
        if transition.transition_key in self.claimed_keys:
            raise EscalationAtomicWriteError(
                "Existing transition has no matching outbox intent."
            )
        state = self.state_port.state
        if (
            state.current_stage != transition.from_stage
            or state.state_version != transition.expected_state_version
        ):
            raise EscalationAtomicWriteError("Escalation state changed.")
        previous_state = state
        self.claimed_keys.add(transition.transition_key)
        self.transitions.append(transition)
        self.state_port.state = EscalationState(
            grievance_id=transition.grievance_id,
            current_stage=transition.to_stage,
            state_version=state.state_version + 1,
        )
        self.intents[intent.transition_key] = intent
        if self.fail_enqueue:
            self.intents.pop(intent.transition_key, None)
            self.transitions.remove(transition)
            self.claimed_keys.remove(transition.transition_key)
            self.state_port.state = previous_state
            raise EscalationAtomicWriteError("Synthetic enqueue failure.")
        return EscalationTransitionClaim.RECORDED


class _SimulationClock:
    def __init__(self, now: datetime) -> None:
        self.now = now
        self.calls = 0

    def __call__(self) -> datetime:
        self.calls += 1
        return self.now


class _MappingPolicySource:
    def __init__(self, policies: dict[UUID, EscalationPolicyInput | Exception]) -> None:
        self.policies = policies

    def resolve_for_grievance(self, grievance_id: UUID) -> EscalationPolicyInput:
        value = self.policies[grievance_id]
        if isinstance(value, Exception):
            raise value
        return value


class _FakeCandidateSource(EscalationCandidateSource):
    def __init__(self, candidates: list[EscalationCandidate]) -> None:
        self.candidates = sorted(
            candidates,
            key=lambda candidate: candidate.grievance_id.int,
        )
        self.requests: list[tuple[UUID | None, int]] = []

    def list_candidates(
        self,
        *,
        after_grievance_id: UUID | None,
        limit: int,
    ) -> list[EscalationCandidate]:
        self.requests.append((after_grievance_id, limit))
        remaining = [
            candidate
            for candidate in self.candidates
            if after_grievance_id is None
            or candidate.grievance_id.int > after_grievance_id.int
        ]
        return remaining[:limit]


class _OrchestratorCoordinator(EscalationStateTransitionCoordinator):
    def __init__(
        self,
        grievances: dict[UUID, AuthoritativeGrievance],
        stages: dict[UUID, EscalationStage],
    ) -> None:
        self.grievance_sources = {
            grievance_id: _FakeGrievanceSource(grievance)
            for grievance_id, grievance in grievances.items()
        }
        self.state_ports = {
            grievance_id: _FakeStatePort(grievance_id, stage)
            for grievance_id, stage in stages.items()
        }
        self.transition_ports = {
            grievance_id: _FakeTransitionPort(self.state_ports[grievance_id])
            for grievance_id in grievances
        }
        self.calls: list[tuple[UUID, UUID | None, datetime]] = []

    def evaluate_candidate(
        self,
        grievance_id: UUID,
        *,
        dispute_event_id: UUID | None,
        policy_source: EscalationPolicySource,
        now: datetime,
    ):
        self.calls.append((grievance_id, dispute_event_id, now))
        orchestrator = EscalationOrchestrator(
            grievance_source=self.grievance_sources[grievance_id],
            state_port=self.state_ports[grievance_id],
            transition_port=self.transition_ports[grievance_id],
            policy_source=policy_source,
            target_source=_FakeTargetSource(),
            clock=lambda: now,
        )
        return orchestrator.evaluate(
            grievance_id,
            dispute_event_id=dispute_event_id,
        )


def _grievance(
    grievance_id: UUID,
    *,
    status: GrievanceStatus = GrievanceStatus.ASSIGNED,
    due_at: datetime = SLA_DUE_AT,
) -> AuthoritativeGrievance:
    return AuthoritativeGrievance(
        grievance_id=grievance_id,
        status=status,
        submitted_at=SUBMITTED_AT,
        sla_due_at=due_at,
    )


def _policy_input(
    *,
    original_deadline: datetime = SLA_DUE_AT,
    effective_deadline: datetime = SLA_DUE_AT,
    effective_department_id: str = "D001",
) -> EscalationPolicyInput:
    return EscalationPolicyInput(
        policy_version="synthetic-scheduler-v1",
        policy_revision="synthetic-scheduler-rev-1",
        supervisor_window=timedelta(hours=12),
        senior_officer_window=timedelta(hours=18),
        original_deadline=original_deadline,
        effective_deadline=effective_deadline,
        effective_department_id=effective_department_id,
    )


def _decide(**overrides):
    inputs = {
        "grievance_id": GRIEVANCE_ID,
        "grievance_status": GrievanceStatus.ASSIGNED,
        "submitted_at": SUBMITTED_AT,
        "sla_due_at": SLA_DUE_AT,
        "effective_deadline": SLA_DUE_AT,
        "current_stage": EscalationStage.DUTY_OFFICER,
        "dispute_state": False,
        "now": SLA_DUE_AT - timedelta(hours=1),
        "policy": _policy(),
    }
    inputs.update(overrides)
    return decide_escalation(**inputs)


def _orchestrator(
    *,
    status: GrievanceStatus = GrievanceStatus.ASSIGNED,
    current_stage: EscalationStage = EscalationStage.DUTY_OFFICER,
    now: datetime = SLA_DUE_AT - timedelta(hours=1),
    policy_source: EscalationPolicySource | None = None,
    policy_input: EscalationPolicyInput | None = None,
    target_source: EscalationTargetSource | None = None,
):
    grievance_source = _FakeGrievanceSource(
        AuthoritativeGrievance(
            grievance_id=GRIEVANCE_ID,
            status=status,
            submitted_at=SUBMITTED_AT,
            sla_due_at=SLA_DUE_AT,
        )
    )
    state_port = _FakeStatePort(GRIEVANCE_ID, current_stage)
    transition_port = _FakeTransitionPort(state_port)
    clock = _SimulationClock(now)
    if policy_source is None:
        policy_source = (
            _StaticPolicySource(policy_input)
            if policy_input is not None
            else _SyntheticPolicySource()
        )
    orchestrator = EscalationOrchestrator(
        grievance_source=grievance_source,
        state_port=state_port,
        transition_port=transition_port,
        policy_source=policy_source,
        target_source=target_source or _FakeTargetSource(),
        clock=clock,
    )
    return (
        orchestrator,
        grievance_source,
        state_port,
        transition_port,
        clock,
    )


def test_no_trigger_before_original_deadline() -> None:
    result = _decide()

    assert result.next_stage is None
    assert result.next_owner_role is None
    assert result.reason_code == EscalationReasonCode.NO_TRIGGER


def test_citizen_dispute_advances_exactly_one_stage() -> None:
    result = _decide(
        grievance_status=GrievanceStatus.ASSIGNED,
        dispute_state=True,
    )

    assert result.next_stage == EscalationStage.SUPERVISOR
    assert result.next_owner_role == EscalationRole.SUPERVISOR
    assert result.reason_code == EscalationReasonCode.CITIZEN_DISPUTE


def test_missed_deadline_advances_duty_officer_to_supervisor() -> None:
    result = _decide(
        now=SLA_DUE_AT + timedelta(hours=12),
    )

    assert result.next_stage == EscalationStage.SUPERVISOR
    assert result.reason_code == EscalationReasonCode.SLA_DEADLINE_MISSED


def test_supervisor_advances_after_configured_window() -> None:
    policy = _policy()
    before_window = _decide(
        current_stage=EscalationStage.SUPERVISOR,
        now=(
            SLA_DUE_AT
            + policy.supervisor_window
            + policy.senior_officer_window
            - timedelta(microseconds=1)
        ),
    )
    after_window = _decide(
        current_stage=EscalationStage.SUPERVISOR,
        now=SLA_DUE_AT + policy.supervisor_window + policy.senior_officer_window,
    )

    assert before_window.next_stage is None
    assert after_window.next_stage == EscalationStage.SENIOR_OFFICER
    assert after_window.reason_code == EscalationReasonCode.SUPERVISOR_WINDOW_ELAPSED


def test_senior_officer_advances_to_human_after_configured_windows() -> None:
    policy = _policy()
    threshold = (
        SLA_DUE_AT
        + policy.supervisor_window
        + policy.senior_officer_window
        + policy.senior_officer_window
    )
    result = _decide(
        current_stage=EscalationStage.SENIOR_OFFICER,
        now=threshold,
    )

    assert result.next_stage == EscalationStage.HUMAN_INTERVENTION
    assert result.next_owner_role == EscalationRole.HUMAN_INTERVENTION
    assert (
        result.reason_code
        == EscalationReasonCode.SENIOR_OFFICER_WINDOW_ELAPSED
    )


def test_timing_uses_effective_deadline_without_rewriting_original_deadline() -> None:
    effective_deadline = SLA_DUE_AT + timedelta(days=2)
    policy = EscalationPolicy(
        policy_version="synthetic-e07-v1",
        policy_revision="synthetic-e07-rev-1",
        supervisor_window=timedelta(hours=12),
        senior_officer_window=timedelta(hours=18),
        effective_deadline=effective_deadline,
    )
    result = _decide(
        policy=policy,
        effective_deadline=effective_deadline,
        now=effective_deadline + policy.supervisor_window,
    )

    assert result.next_stage == EscalationStage.SUPERVISOR
    assert result.original_sla_due_at is SLA_DUE_AT
    assert result.effective_deadline is effective_deadline
    assert result.window_start_at == effective_deadline
    assert result.window_hours == 12
    assert result.window_due_at == effective_deadline + timedelta(hours=12)


def test_in_progress_acknowledgement_suppresses_timed_escalation() -> None:
    result = _decide(
        grievance_status=GrievanceStatus.IN_PROGRESS,
        now=SLA_DUE_AT + timedelta(days=5),
    )

    assert result.next_stage is None
    assert result.reason_code == EscalationReasonCode.ACKNOWLEDGED


def test_terminal_grievance_is_not_escalated_even_with_dispute_signal() -> None:
    result = _decide(
        grievance_status=GrievanceStatus.CLOSED,
        dispute_state=True,
    )

    assert result.next_stage is None
    assert result.reason_code == EscalationReasonCode.TERMINAL_STATUS


def test_repeated_evaluation_of_same_stage_does_not_advance_twice() -> None:
    inputs = {
        "current_stage": EscalationStage.SUPERVISOR,
        "now": SLA_DUE_AT + timedelta(days=5),
    }

    first = _decide(**inputs)
    second = _decide(**inputs)

    assert first == second
    assert first.next_stage == EscalationStage.SENIOR_OFFICER


def test_missing_or_invalid_policy_is_rejected() -> None:
    with pytest.raises(ValueError, match="valid escalation policy"):
        _decide(policy=None)

    with pytest.raises(TypeError):
        EscalationPolicy(
            policy_version="synthetic-e07-v1",
            policy_revision="synthetic-e07-rev-1",
            supervisor_window=timedelta(hours=12),
            senior_officer_window=timedelta(hours=18),
        )

    with pytest.raises(ValueError, match="positive whole-hour timedelta"):
        EscalationPolicy(
            policy_version="synthetic-e07-v1",
            policy_revision="synthetic-e07-rev-1",
            supervisor_window=timedelta(0),
            senior_officer_window=timedelta(hours=18),
            effective_deadline=SLA_DUE_AT,
        )


def test_policy_source_returns_valid_synthetic_policy_input() -> None:
    source: EscalationPolicySource = _SyntheticPolicySource()
    resolved = source.resolve_for_grievance(GRIEVANCE_ID)

    assert resolved.policy_version == "synthetic-e07-v2"
    assert resolved.policy_revision == "synthetic-e07-rev-2"
    assert resolved.supervisor_window == timedelta(hours=9)
    assert resolved.senior_officer_window == timedelta(hours=15)
    assert resolved.original_deadline is SLA_DUE_AT
    assert resolved.effective_deadline is SLA_DUE_AT
    assert resolved.effective_department_id == "D001"
    with pytest.raises(FrozenInstanceError):
        resolved.policy_version = "mutated"


def test_live_policy_adapter_maps_versioned_windows_and_original_deadline() -> None:
    original_deadline = datetime(
        2026,
        1,
        3,
        14,
        30,
        tzinfo=timezone(timedelta(hours=5, minutes=30)),
    )
    resolver = _FakeLivePolicyResolver(
        _effective_policy_fixture(
            original_deadline=original_deadline,
            effective_deadline=original_deadline + timedelta(days=5),
        )
    )
    source: EscalationPolicySource = LivePolicyEscalationPolicySource(resolver)

    resolved = source.resolve_for_grievance(GRIEVANCE_ID)

    assert resolver.grievance_ids == [GRIEVANCE_ID]
    assert resolved.policy_version == "synthetic-live-v3"
    assert resolved.policy_revision == "synthetic-live-rev-8"
    assert resolved.supervisor_window == timedelta(hours=6)
    assert resolved.senior_officer_window == timedelta(hours=11)
    assert resolved.original_deadline is original_deadline
    assert resolved.effective_deadline is not original_deadline
    assert resolved.effective_department_id == "D001"
    assert not hasattr(resolved, "human_review_required")


@pytest.mark.parametrize(
    ("missing_field", "overrides"),
    [
        (None, {"policy_version": None}),
        (None, {"policy_revision": " "}),
        (None, {"supervisor_hours": 0}),
        (None, {"supervisor_hours": True}),
        (None, {"senior_officer_hours": -1}),
        (None, {"senior_officer_hours": 1.5}),
        (None, {"senior_officer_hours": 10**100}),
        (None, {"original_deadline": None}),
        (None, {"effective_deadline": None}),
        (None, {"effective_department_id": None}),
        ("policy_revision", {}),
    ],
)
def test_live_policy_adapter_rejects_invalid_or_missing_resolver_fields(
    missing_field: str | None,
    overrides: dict[str, object],
) -> None:
    resolver = _FakeLivePolicyResolver(
        _effective_policy_fixture(
            missing_field=missing_field,
            **overrides,
        )
    )
    source = LivePolicyEscalationPolicySource(resolver)

    with pytest.raises(EscalationPolicyInvalidError):
        source.resolve_for_grievance(GRIEVANCE_ID)


def test_live_policy_adapter_redacts_unexpected_resolver_failure() -> None:
    class _FailingResolver:
        def get_effective_policy_for_grievance(self, *, grievance_id):
            raise RuntimeError(
                f"private resolver payload for {grievance_id}: database-password"
            )

    source = LivePolicyEscalationPolicySource(_FailingResolver())

    with pytest.raises(EscalationPolicyResolverError) as exc_info:
        source.resolve_for_grievance(GRIEVANCE_ID)

    assert str(exc_info.value) == "Live policy resolver failed."
    assert "private resolver payload" not in str(exc_info.value)
    assert "database-password" not in repr(exc_info.value)


@pytest.mark.parametrize(
    "control_exception",
    [asyncio.CancelledError, KeyboardInterrupt],
)
def test_live_policy_adapter_preserves_control_flow_exceptions(
    control_exception,
) -> None:
    class _ControlFlowResolver:
        def get_effective_policy_for_grievance(self, *, grievance_id):
            raise control_exception()

    source = LivePolicyEscalationPolicySource(_ControlFlowResolver())

    with pytest.raises(control_exception):
        source.resolve_for_grievance(GRIEVANCE_ID)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("policy_version", ""),
        ("policy_version", "   "),
        ("policy_version", " synthetic-v1"),
        ("policy_revision", ""),
        ("policy_revision", "   "),
        ("policy_revision", "synthetic-rev-1 "),
    ],
)
def test_policy_input_rejects_blank_or_untrimmed_provenance(
    field: str,
    value: str,
) -> None:
    values = {
        "policy_version": "synthetic-v1",
        "policy_revision": "synthetic-rev-1",
        "supervisor_window": timedelta(hours=1),
        "senior_officer_window": timedelta(hours=2),
        "original_deadline": SLA_DUE_AT,
        "effective_deadline": SLA_DUE_AT,
        "effective_department_id": "D001",
    }
    values[field] = value

    with pytest.raises(ValueError):
        EscalationPolicyInput(**values)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("supervisor_window", timedelta(0)),
        ("supervisor_window", timedelta(seconds=-1)),
        ("supervisor_window", 3600),
        ("senior_officer_window", timedelta(0)),
        ("senior_officer_window", "2 hours"),
    ],
)
def test_policy_input_rejects_nonpositive_or_wrong_type_durations(
    field: str,
    value: object,
) -> None:
    values = {
        "policy_version": "synthetic-v1",
        "policy_revision": "synthetic-rev-1",
        "supervisor_window": timedelta(hours=1),
        "senior_officer_window": timedelta(hours=2),
        "original_deadline": SLA_DUE_AT,
        "effective_deadline": SLA_DUE_AT,
        "effective_department_id": "D001",
    }
    values[field] = value

    with pytest.raises(ValueError, match="positive whole-hour timedelta"):
        EscalationPolicyInput(**values)


def test_policy_input_rejects_naive_original_deadline() -> None:
    with pytest.raises(ValueError, match="Timezone-aware"):
        EscalationPolicyInput(
            policy_version="synthetic-v1",
            policy_revision="synthetic-rev-1",
            supervisor_window=timedelta(hours=1),
            senior_officer_window=timedelta(hours=2),
            original_deadline=datetime(2026, 1, 3, 9, 0),
            effective_deadline=SLA_DUE_AT,
            effective_department_id="D001",
        )


def test_decision_preserves_grievance_id_and_original_deadline_object() -> None:
    original_due = datetime(
        2026,
        1,
        3,
        14,
        30,
        tzinfo=timezone(timedelta(hours=5, minutes=30)),
    )
    result = _decide(
        grievance_id=GRIEVANCE_ID,
        sla_due_at=original_due,
        dispute_state=True,
    )

    assert result.grievance_id is GRIEVANCE_ID
    assert result.original_sla_due_at is original_due


def test_decision_preserves_policy_version_and_revision() -> None:
    policy = EscalationPolicy(
        policy_version="synthetic-e07-v7",
        policy_revision="synthetic-e07-rev-19",
        supervisor_window=timedelta(hours=12),
        senior_officer_window=timedelta(hours=18),
        effective_deadline=SLA_DUE_AT,
    )

    result = _decide(policy=policy, dispute_state=True)

    assert result.policy_version == "synthetic-e07-v7"
    assert result.policy_revision == "synthetic-e07-rev-19"


def test_orchestrator_records_transition_and_intent_exactly_once() -> None:
    orchestrator, _, state_port, transition_port, clock = _orchestrator()
    dispute_event_id = UUID("22222222-2222-2222-2222-222222222222")

    result = orchestrator.evaluate(
        GRIEVANCE_ID,
        dispute_event_id=dispute_event_id,
    )

    assert result.status == EscalationRunStatus.TRANSITION_RECORDED
    assert result.decision.reason_code == EscalationReasonCode.CITIZEN_DISPUTE
    assert result.decision.grievance_id == GRIEVANCE_ID
    assert result.decision.original_sla_due_at is SLA_DUE_AT
    assert state_port.state.current_stage == EscalationStage.SUPERVISOR
    assert len(transition_port.transitions) == 1
    transition = transition_port.transitions[0]
    assert transition.transition_key == (
        f"e07:{GRIEVANCE_ID}:dispute:{dispute_event_id}"
    )
    assert transition.trigger_event_id == dispute_event_id
    assert transition.original_sla_due_at is SLA_DUE_AT
    assert transition_port.intents == {
        transition.transition_key: EscalationNotificationIntent(
            transition_key=transition.transition_key,
            grievance_id=GRIEVANCE_ID,
            owner_role=EscalationRole.SUPERVISOR,
            to_stage=EscalationStage.SUPERVISOR,
            reason_code=EscalationReasonCode.CITIZEN_DISPUTE,
            policy_version="synthetic-e07-v2",
            policy_revision="synthetic-e07-rev-2",
            occurred_at=clock.now,
            target_user_id=UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"),
            target_membership_id=UUID("bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"),
            target_department_id=None,
            manual_assignment_required=False,
        )
    }
    assert clock.calls == 1


def test_orchestrator_records_overdue_transition_using_original_deadline_key() -> None:
    orchestrator, _, _, transition_port, _ = _orchestrator(
        now=SLA_DUE_AT + timedelta(hours=9),
    )

    result = orchestrator.evaluate(GRIEVANCE_ID)

    assert result.status == EscalationRunStatus.TRANSITION_RECORDED
    assert result.decision.reason_code == EscalationReasonCode.SLA_DEADLINE_MISSED
    assert transition_port.transitions[0].transition_key == (
        f"e07:{GRIEVANCE_ID}:deadline:{SLA_DUE_AT.isoformat()}:DUTY_OFFICER"
    )
    assert len(transition_port.intents) == 1


def test_missing_supervisor_fails_closed_to_manual_human_intervention() -> None:
    orchestrator, _, state_port, transition_port, _ = _orchestrator(
        now=SLA_DUE_AT + timedelta(hours=9),
        target_source=_FakeTargetSource(eligible_roles=set()),
    )

    result = orchestrator.evaluate(GRIEVANCE_ID)

    assert result.status == EscalationRunStatus.TRANSITION_RECORDED
    transition = transition_port.transitions[0]
    assert transition.from_stage == EscalationStage.DUTY_OFFICER
    assert transition.to_stage == EscalationStage.HUMAN_INTERVENTION
    assert transition.owner_role == EscalationRole.HUMAN_INTERVENTION
    assert transition.target_user_id is None
    assert transition.target_membership_id is None
    assert transition.target_department_id == "D001"
    assert transition.manual_assignment_required is True
    assert state_port.state.current_stage == EscalationStage.HUMAN_INTERVENTION


def test_duplicate_transition_does_not_add_a_new_intent() -> None:
    orchestrator, _, _, transition_port, _ = _orchestrator()
    dispute_event_id = UUID("33333333-3333-3333-3333-333333333333")

    result = orchestrator.evaluate(
        GRIEVANCE_ID,
        dispute_event_id=dispute_event_id,
    )
    transition = transition_port.transitions[0]
    intent = transition_port.intents[transition.transition_key]
    duplicate = transition_port.record_transition_with_intent(
        transition,
        intent,
    )

    assert result.status == EscalationRunStatus.TRANSITION_RECORDED
    assert duplicate == EscalationTransitionClaim.DUPLICATE
    assert len(transition_port.transitions) == 1
    assert len(transition_port.intents) == 1


def test_enqueue_failure_rolls_back_transition_and_intent_together() -> None:
    orchestrator, _, state_port, transition_port, _ = _orchestrator()
    transition_port.fail_enqueue = True

    with pytest.raises(EscalationAtomicWriteError, match="Synthetic enqueue failure"):
        orchestrator.evaluate(
            GRIEVANCE_ID,
            dispute_event_id=UUID("44444444-4444-4444-4444-444444444444"),
        )

    assert state_port.state.current_stage == EscalationStage.DUTY_OFFICER
    assert state_port.state.state_version == 1
    assert transition_port.transitions == []
    assert transition_port.intents == {}
    assert transition_port.claimed_keys == set()


def test_existing_action_key_payload_mismatch_fails_before_transition_write() -> None:
    orchestrator, _, state_port, transition_port, clock = _orchestrator()
    dispute_event_id = UUID("55555555-5555-5555-5555-555555555555")
    key = f"e07:{GRIEVANCE_ID}:dispute:{dispute_event_id}"
    transition_port.intents[key] = EscalationNotificationIntent(
        transition_key=key,
        grievance_id=GRIEVANCE_ID,
        owner_role=EscalationRole.SENIOR_OFFICER,
        to_stage=EscalationStage.SENIOR_OFFICER,
        reason_code=EscalationReasonCode.CITIZEN_DISPUTE,
        policy_version="synthetic-e07-v2",
        policy_revision="synthetic-e07-rev-2",
        occurred_at=clock.now,
        target_user_id=None,
        target_membership_id=None,
        target_department_id=None,
        manual_assignment_required=False,
    )

    with pytest.raises(EscalationIntentMismatchError):
        orchestrator.evaluate(
            GRIEVANCE_ID,
            dispute_event_id=dispute_event_id,
        )

    assert state_port.state.current_stage == EscalationStage.DUTY_OFFICER
    assert transition_port.transitions == []
    assert set(transition_port.intents) == {key}


def test_orchestrator_rejects_policy_deadline_mismatch_before_writes() -> None:
    policy_input = EscalationPolicyInput(
        policy_version="synthetic-e07-v3",
        policy_revision="synthetic-e07-rev-3",
        supervisor_window=timedelta(hours=4),
        senior_officer_window=timedelta(hours=8),
        original_deadline=SLA_DUE_AT + timedelta(minutes=1),
        effective_deadline=SLA_DUE_AT,
        effective_department_id="D001",
    )
    orchestrator, _, _, transition_port, _ = _orchestrator(
        policy_input=policy_input,
        now=SLA_DUE_AT + timedelta(minutes=1),
    )

    with pytest.raises(EscalationPolicyDeadlineMismatchError):
        orchestrator.evaluate(GRIEVANCE_ID)

    assert transition_port.transitions == []
    assert transition_port.intents == {}


def test_orchestrator_surfaces_unavailable_policy_before_writes() -> None:
    orchestrator, _, _, transition_port, _ = _orchestrator(
        policy_source=_UnavailablePolicySource(),
        now=SLA_DUE_AT + timedelta(minutes=1),
    )

    with pytest.raises(EscalationPolicyUnavailableError):
        orchestrator.evaluate(GRIEVANCE_ID)

    assert transition_port.transitions == []
    assert transition_port.intents == {}


def test_orchestrator_rechecks_active_policy_before_writing() -> None:
    first = _policy_input()
    changed = EscalationPolicyInput(
        policy_version=first.policy_version,
        policy_revision="new-active-revision",
        supervisor_window=first.supervisor_window,
        senior_officer_window=first.senior_officer_window,
        original_deadline=first.original_deadline,
        effective_deadline=first.effective_deadline,
        effective_department_id=first.effective_department_id,
    )
    orchestrator, _, _, transition_port, _ = _orchestrator(
        policy_source=_ChangingPolicySource(first, changed),
        now=SLA_DUE_AT + timedelta(hours=12),
    )

    with pytest.raises(EscalationPolicyChangedError):
        orchestrator.evaluate(GRIEVANCE_ID)

    assert transition_port.transitions == []
    assert transition_port.intents == {}


def test_orchestrator_does_not_transition_terminal_grievance() -> None:
    orchestrator, grievance_source, _, transition_port, _ = (
        _orchestrator(status=GrievanceStatus.CLOSED, now=SLA_DUE_AT + timedelta(days=5))
    )

    result = orchestrator.evaluate(GRIEVANCE_ID)

    assert result.status == EscalationRunStatus.NO_TRANSITION
    assert result.decision is None
    assert grievance_source.grievance.status == GrievanceStatus.CLOSED
    assert transition_port.transitions == []
    assert transition_port.intents == {}


def test_orchestrator_uses_full_senior_window_before_human_intervention() -> None:
    orchestrator, _, _, transition_port, _ = _orchestrator(
        current_stage=EscalationStage.SENIOR_OFFICER,
        now=SLA_DUE_AT + timedelta(hours=12 + 18 + 18),
    )

    result = orchestrator.evaluate(GRIEVANCE_ID)

    assert result.status == EscalationRunStatus.TRANSITION_RECORDED
    assert result.decision.next_stage == EscalationStage.HUMAN_INTERVENTION
    transition = transition_port.transitions[0]
    assert transition.escalation_rule == EscalationRule.HUMAN_INTERVENTION_WINDOW
    assert transition.window_hours == 15
    assert transition.manual_assignment_required is True
    assert transition.target_department_id is None


def test_orchestrator_does_not_close_grievance_for_citizen_silence() -> None:
    orchestrator, grievance_source, _, transition_port, _ = _orchestrator(
        status=GrievanceStatus.IN_PROGRESS,
    )

    result = orchestrator.evaluate(GRIEVANCE_ID, dispute_event_id=None)

    assert result.status == EscalationRunStatus.NO_TRANSITION
    assert grievance_source.grievance.status == GrievanceStatus.IN_PROGRESS
    assert transition_port.transitions == []
    assert transition_port.intents == {}


def test_scheduled_monitor_pages_in_order_with_one_injected_run_time() -> None:
    grievance_ids = [UUID(int=value) for value in (101, 102, 103)]
    candidates = [EscalationCandidate(grievance_id) for grievance_id in grievance_ids]
    grievances = {
        grievance_id: _grievance(
            grievance_id,
            due_at=SLA_DUE_AT + timedelta(days=index),
        )
        for index, grievance_id in enumerate(grievance_ids)
    }
    policies = {
        grievance_id: _policy_input(
            original_deadline=grievances[grievance_id].sla_due_at
        )
        for grievance_id in grievance_ids
    }
    candidate_source = _FakeCandidateSource(candidates)
    coordinator = _OrchestratorCoordinator(
        grievances,
        {grievance_id: EscalationStage.DUTY_OFFICER for grievance_id in grievance_ids},
    )
    clock = _SimulationClock(SLA_DUE_AT - timedelta(hours=1))
    monitor = ScheduledEscalationMonitor(
        candidate_source=candidate_source,
        coordinator=coordinator,
        policy_source=_MappingPolicySource(policies),
        clock=clock,
        batch_size=2,
    )

    summary = monitor.run_once()

    assert summary.scanned == 3
    assert summary.transitioned == 0
    assert summary.skipped == 3
    assert [call[0] for call in coordinator.calls] == grievance_ids
    assert all(call[2] == clock.now for call in coordinator.calls)
    assert clock.calls == 1
    assert candidate_source.requests == [
        (None, 2),
        (grievance_ids[1], 2),
        (grievance_ids[2], 2),
    ]


def test_scheduled_monitor_prioritizes_dispute_and_preserves_original_deadline() -> None:
    grievance_id = UUID(int=201)
    dispute_event_id = UUID(int=202)
    original_deadline = SLA_DUE_AT + timedelta(days=3)
    candidate = EscalationCandidate(grievance_id, dispute_event_id)
    grievance = _grievance(
        grievance_id,
        status=GrievanceStatus.REOPENED,
        due_at=original_deadline,
    )
    candidate_source = _FakeCandidateSource([candidate])
    coordinator = _OrchestratorCoordinator(
        {grievance_id: grievance},
        {grievance_id: EscalationStage.DUTY_OFFICER},
    )
    now = SLA_DUE_AT + timedelta(days=2)
    monitor = ScheduledEscalationMonitor(
        candidate_source=candidate_source,
        coordinator=coordinator,
        policy_source=_MappingPolicySource(
            {
                grievance_id: _policy_input(
                    original_deadline=original_deadline,
                    effective_deadline=SLA_DUE_AT,
                )
            }
        ),
        clock=_SimulationClock(now),
        batch_size=1,
    )

    summary = monitor.run_once()

    transition_port = coordinator.transition_ports[grievance_id]
    assert summary.transitioned == 1
    assert summary.scanned == 1
    assert len(coordinator.calls) == 1
    assert transition_port.transitions[0].reason_code == (
        EscalationReasonCode.CITIZEN_DISPUTE
    )
    assert transition_port.transitions[0].original_sla_due_at is original_deadline
    assert transition_port.transitions[0].trigger_event_id == dispute_event_id


def test_scheduled_monitor_records_one_overdue_transition() -> None:
    grievance_id = UUID(int=301)
    candidate_source = _FakeCandidateSource(
        [EscalationCandidate(grievance_id)]
    )
    coordinator = _OrchestratorCoordinator(
        {grievance_id: _grievance(grievance_id)},
        {grievance_id: EscalationStage.DUTY_OFFICER},
    )
    monitor = ScheduledEscalationMonitor(
        candidate_source=candidate_source,
        coordinator=coordinator,
        policy_source=_MappingPolicySource({grievance_id: _policy_input()}),
        clock=_SimulationClock(SLA_DUE_AT + timedelta(hours=12)),
        batch_size=1,
    )

    summary = monitor.run_once()

    transition_port = coordinator.transition_ports[grievance_id]
    assert summary.transitioned == 1
    assert len(coordinator.calls) == 1
    assert len(transition_port.transitions) == 1
    assert transition_port.transitions[0].reason_code == (
        EscalationReasonCode.SLA_DEADLINE_MISSED
    )
    assert transition_port.transitions[0].original_sla_due_at is SLA_DUE_AT


def test_scheduled_monitor_does_not_miss_earlier_effective_deadline() -> None:
    grievance_id = UUID(int=351)
    original_deadline = SLA_DUE_AT + timedelta(days=2)
    effective_deadline = SLA_DUE_AT - timedelta(days=1)
    grievance = _grievance(grievance_id, due_at=original_deadline)
    candidate_source = _FakeCandidateSource([EscalationCandidate(grievance_id)])
    coordinator = _OrchestratorCoordinator(
        {grievance_id: grievance},
        {grievance_id: EscalationStage.DUTY_OFFICER},
    )
    policy_source = _MappingPolicySource(
        {
            grievance_id: _policy_input(
                original_deadline=original_deadline,
                effective_deadline=effective_deadline,
            )
        }
    )
    monitor = ScheduledEscalationMonitor(
        candidate_source=candidate_source,
        coordinator=coordinator,
        policy_source=policy_source,
        clock=_SimulationClock(effective_deadline + timedelta(hours=12)),
        batch_size=1,
    )

    summary = monitor.run_once()

    assert summary.scanned == 1
    assert summary.transitioned == 1
    transition = coordinator.transition_ports[grievance_id].transitions[0]
    assert transition.original_sla_due_at is original_deadline
    assert transition.effective_deadline is effective_deadline
    assert transition.window_start_at is effective_deadline
    assert transition.reason_code == EscalationReasonCode.SLA_DEADLINE_MISSED


def test_scheduled_monitor_skips_terminal_grievances() -> None:
    grievance_id = UUID(int=401)
    candidate_source = _FakeCandidateSource(
        [EscalationCandidate(grievance_id)]
    )
    coordinator = _OrchestratorCoordinator(
        {
            grievance_id: _grievance(
                grievance_id,
                status=GrievanceStatus.CLOSED,
            )
        },
        {grievance_id: EscalationStage.DUTY_OFFICER},
    )
    monitor = ScheduledEscalationMonitor(
        candidate_source=candidate_source,
        coordinator=coordinator,
        policy_source=_MappingPolicySource({grievance_id: _policy_input()}),
        clock=_SimulationClock(SLA_DUE_AT + timedelta(days=2)),
        batch_size=1,
    )

    summary = monitor.run_once()

    assert summary.scanned == 1
    assert summary.skipped == 1
    assert summary.transitioned == 0
    assert coordinator.transition_ports[grievance_id].transitions == []


def test_scheduled_monitor_counts_atomic_duplicate_without_second_transition() -> None:
    grievance_id = UUID(int=501)
    dispute_event_id = UUID(int=502)
    candidate = EscalationCandidate(grievance_id, dispute_event_id)
    coordinator = _OrchestratorCoordinator(
        {grievance_id: _grievance(grievance_id)},
        {grievance_id: EscalationStage.DUTY_OFFICER},
    )
    policy_source = _MappingPolicySource({grievance_id: _policy_input()})
    now = SLA_DUE_AT - timedelta(hours=1)

    coordinator.evaluate_candidate(
        grievance_id,
        dispute_event_id=dispute_event_id,
        policy_source=policy_source,
        now=now,
    )
    coordinator.state_ports[grievance_id].state = EscalationState(
        grievance_id=grievance_id,
        current_stage=EscalationStage.DUTY_OFFICER,
        state_version=1,
    )
    coordinator.calls.clear()
    monitor = ScheduledEscalationMonitor(
        candidate_source=_FakeCandidateSource([candidate]),
        coordinator=coordinator,
        policy_source=policy_source,
        clock=_SimulationClock(now),
        batch_size=1,
    )

    summary = monitor.run_once()

    transition_port = coordinator.transition_ports[grievance_id]
    assert summary.duplicate == 1
    assert summary.transitioned == 0
    assert len(coordinator.calls) == 1
    assert len(transition_port.transitions) == 1
    assert len(transition_port.intents) == 1


def test_scheduled_monitor_counts_unavailable_invalid_and_mismatched_policy() -> None:
    grievance_ids = [UUID(int=value) for value in (601, 602, 603, 604)]
    candidates = [EscalationCandidate(grievance_id) for grievance_id in grievance_ids]
    grievances = {
        grievance_id: _grievance(grievance_id)
        for grievance_id in grievance_ids
    }
    policies: dict[UUID, EscalationPolicyInput | Exception] = {
        grievance_ids[0]: EscalationPolicyUnavailableError(
            "Synthetic active policy missing."
        ),
        grievance_ids[1]: EscalationPolicyInvalidError(
            "Synthetic policy values are invalid."
        ),
        grievance_ids[2]: _policy_input(
            original_deadline=SLA_DUE_AT + timedelta(seconds=1)
        ),
        grievance_ids[3]: _policy_input(),
    }
    coordinator = _OrchestratorCoordinator(
        grievances,
        {
            grievance_id: (
                EscalationStage.SENIOR_OFFICER
                if grievance_id == grievance_ids[3]
                else EscalationStage.DUTY_OFFICER
            )
            for grievance_id in grievance_ids
        },
    )
    monitor = ScheduledEscalationMonitor(
        candidate_source=_FakeCandidateSource(candidates),
        coordinator=coordinator,
        policy_source=_MappingPolicySource(policies),
        clock=_SimulationClock(SLA_DUE_AT + timedelta(days=3)),
        batch_size=2,
    )

    summary = monitor.run_once()

    assert summary.scanned == 4
    assert summary.policy_unavailable == 3
    assert summary.transitioned == 1
    assert all(
        coordinator.transition_ports[grievance_id].transitions == []
        for grievance_id in grievance_ids[:3]
    )


def test_scheduled_monitor_continues_after_redacted_live_resolver_failure() -> None:
    failed_id, next_id = UUID(int=701), UUID(int=702)
    candidates = [
        EscalationCandidate(failed_id),
        EscalationCandidate(next_id),
    ]
    coordinator = _OrchestratorCoordinator(
        {
            failed_id: _grievance(failed_id),
            next_id: _grievance(next_id),
        },
        {
            failed_id: EscalationStage.DUTY_OFFICER,
            next_id: EscalationStage.DUTY_OFFICER,
        },
    )

    class _FailFirstLiveResolver:
        def get_effective_policy_for_grievance(self, *, grievance_id):
            if grievance_id == failed_id:
                raise RuntimeError("private identity and credential payload")
            return _effective_policy_fixture()

    monitor = ScheduledEscalationMonitor(
        candidate_source=_FakeCandidateSource(candidates),
        coordinator=coordinator,
        policy_source=LivePolicyEscalationPolicySource(
            _FailFirstLiveResolver()
        ),
        clock=_SimulationClock(SLA_DUE_AT + timedelta(days=7)),
        batch_size=2,
    )

    summary = monitor.run_once()

    assert summary.scanned == 2
    assert summary.policy_unavailable == 1
    assert summary.policy_unavailable_reason_counts == (
        ("live_policy_resolver_failure", 1),
    )
    assert summary.transitioned == 1
    assert coordinator.transition_ports[failed_id].transitions == []
    assert len(coordinator.transition_ports[next_id].transitions) == 1
    assert "private identity" not in repr(summary)
    assert "credential payload" not in repr(summary)


def test_transition_key_length_bound_determinism_and_uniqueness_for_microseconds() -> None:
    from datetime import UTC
    from backend.app.intelligence.prediction.escalation import _make_transition_key

    gid_a = UUID("ffffffff-ffff-ffff-ffff-ffffffffffff")
    gid_b = UUID("eeeeeeee-eeee-eeee-eeee-eeeeeeeeeeee")
    t1 = datetime(2026, 12, 31, 23, 59, 59, 123456, tzinfo=UTC)
    t2 = datetime(2026, 12, 31, 23, 59, 59, 123457, tzinfo=UTC)

    keys: set[str] = set()
    for gid in (gid_a, gid_b):
        for deadline in (t1, t2):
            for stage in EscalationStage:
                key = _make_transition_key(
                    grievance_id=gid,
                    original_deadline=deadline,
                    from_stage=stage,
                    dispute_event_id=None,
                )
                assert key.startswith("e07:")
                assert key == key.strip()
                assert 1 <= len(key) <= 100
                # Deterministic on repeated calls
                assert key == _make_transition_key(
                    grievance_id=gid,
                    original_deadline=deadline,
                    from_stage=stage,
                    dispute_event_id=None,
                )
                assert key not in keys
                keys.add(key)

    # HUMAN_INTERVENTION with microsecond UTC timestamp previously exceeded 100 chars (101)
    hi_key = _make_transition_key(
        grievance_id=gid_a,
        original_deadline=t1,
        from_stage=EscalationStage.HUMAN_INTERVENTION,
        dispute_event_id=None,
    )
    assert hi_key.startswith("e07:")
    assert len(hi_key) == 68  # "e07:" + 64-char SHA-256 hex digest

    # Existing readable format preserved for keys already <= 100 chars
    duty_key = _make_transition_key(
        grievance_id=gid_a,
        original_deadline=t1,
        from_stage=EscalationStage.DUTY_OFFICER,
        dispute_event_id=None,
    )
    assert duty_key == f"e07:{gid_a}:deadline:{t1.isoformat()}:DUTY_OFFICER"
    assert len(duty_key) == 95


def test_orchestrator_duplicate_prevention_with_microsecond_deadline() -> None:
    micro_deadline = SLA_DUE_AT.replace(microsecond=999999)
    orchestrator, _, _, transition_port, _ = _orchestrator(
        status=GrievanceStatus.ASSIGNED,
        policy_input=_policy_input(
            original_deadline=SLA_DUE_AT,
            effective_deadline=micro_deadline,
        ),
        now=micro_deadline + timedelta(hours=25),
    )

    first = orchestrator.evaluate(GRIEVANCE_ID)
    second = orchestrator.evaluate(GRIEVANCE_ID)

    assert first.status == EscalationRunStatus.TRANSITION_RECORDED
    assert second.status == EscalationRunStatus.NO_TRANSITION
    assert len(transition_port.transitions) == 1
    assert transition_port.transitions[0].transition_key == (
        f"e07:{GRIEVANCE_ID}:deadline:{SLA_DUE_AT.isoformat()}:DUTY_OFFICER"
    )
    assert len(transition_port.transitions[0].transition_key) <= 100
