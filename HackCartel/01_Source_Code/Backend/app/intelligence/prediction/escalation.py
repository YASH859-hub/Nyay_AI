"""Pure SLA alert logic and persistence-agnostic E07 escalation contracts."""
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from enum import StrEnum
from hashlib import sha256
from typing import Protocol
from uuid import UUID

from ...policies.live.contracts import LivePolicyResolverPort
from ...schemas.grievance import GrievanceStatus
from .deadline import Alert, DeadlineResult, utc


class EscalationStage(StrEnum):
    DUTY_OFFICER = "DUTY_OFFICER"
    SUPERVISOR = "SUPERVISOR"
    SENIOR_OFFICER = "SENIOR_OFFICER"
    HUMAN_INTERVENTION = "HUMAN_INTERVENTION"


class EscalationRole(StrEnum):
    DUTY_OFFICER = "DUTY_OFFICER"
    SUPERVISOR = "SUPERVISOR"
    SENIOR_OFFICER = "SENIOR_OFFICER"
    HUMAN_INTERVENTION = "HUMAN_INTERVENTION"


class EscalationReasonCode(StrEnum):
    CITIZEN_DISPUTE = "CITIZEN_DISPUTE"
    SLA_DEADLINE_MISSED = "SLA_DEADLINE_MISSED"
    SUPERVISOR_WINDOW_ELAPSED = "SUPERVISOR_WINDOW_ELAPSED"
    SENIOR_OFFICER_WINDOW_ELAPSED = "SENIOR_OFFICER_WINDOW_ELAPSED"
    ACKNOWLEDGED = "ACKNOWLEDGED"
    POLICY_RULE_UNAVAILABLE = "POLICY_RULE_UNAVAILABLE"
    NO_TRIGGER = "NO_TRIGGER"
    TERMINAL_STATUS = "TERMINAL_STATUS"
    HUMAN_INTERVENTION_ALREADY_REACHED = "HUMAN_INTERVENTION_ALREADY_REACHED"


class EscalationRule(StrEnum):
    CITIZEN_DISPUTE = "CITIZEN_DISPUTE"
    SUPERVISOR_WINDOW = "SUPERVISOR_WINDOW"
    SENIOR_OFFICER_WINDOW = "SENIOR_OFFICER_WINDOW"
    HUMAN_INTERVENTION_WINDOW = "HUMAN_INTERVENTION_WINDOW"


class EscalationStatus(StrEnum):
    ACTIVE = "ACTIVE"
    RESOLVED = "RESOLVED"


class EscalationPolicyInvalidError(ValueError):
    """Raised when injected E07 policy values are invalid."""


@dataclass(frozen=True, slots=True)
class EscalationPolicyInput:
    """Validated policy values supplied to E07 without a concrete resolver dependency."""

    policy_version: str
    policy_revision: str
    supervisor_window: timedelta
    senior_officer_window: timedelta
    original_deadline: datetime
    effective_deadline: datetime
    effective_department_id: str

    def __post_init__(self) -> None:
        _validate_policy_identifier(self.policy_version, "policy_version")
        _validate_policy_identifier(self.policy_revision, "policy_revision")
        _validate_policy_identifier(
            self.effective_department_id,
            "effective_department_id",
        )
        for name, value in (
            ("supervisor_window", self.supervisor_window),
            ("senior_officer_window", self.senior_officer_window),
        ):
            if (
                not isinstance(value, timedelta)
                or value <= timedelta(0)
                or value.seconds % 3600 != 0
                or value.microseconds != 0
            ):
                raise EscalationPolicyInvalidError(
                    f"{name} must be a positive whole-hour timedelta."
                )
        if not isinstance(self.original_deadline, datetime):
            raise EscalationPolicyInvalidError(
                "original_deadline must be a datetime."
            )
        try:
            utc(self.original_deadline)
        except ValueError as exc:
            raise EscalationPolicyInvalidError(
                "Timezone-aware original_deadline is required."
            ) from exc
        if not isinstance(self.effective_deadline, datetime):
            raise EscalationPolicyInvalidError(
                "effective_deadline must be a datetime."
            )
        try:
            utc(self.effective_deadline)
        except ValueError as exc:
            raise EscalationPolicyInvalidError(
                "Timezone-aware effective_deadline is required."
            ) from exc


class EscalationPolicySource(Protocol):
    """Injected source for effective, grievance-specific E07 policy inputs."""

    def resolve_for_grievance(
        self,
        grievance_id: UUID,
    ) -> EscalationPolicyInput: ...


class LivePolicyEscalationPolicySource(EscalationPolicySource):
    """Adapt the injected E01 resolver contract to E07 policy inputs."""

    def __init__(self, resolver: LivePolicyResolverPort) -> None:
        self._resolver = resolver

    def resolve_for_grievance(
        self,
        grievance_id: UUID,
    ) -> EscalationPolicyInput:
        try:
            effective_policy = self._resolver.get_effective_policy_for_grievance(
                grievance_id=grievance_id,
            )
        except Exception:
            raise EscalationPolicyResolverError(
                "Live policy resolver failed."
            ) from None
        missing = object()
        policy_version = getattr(effective_policy, "policy_version", missing)
        policy_revision = getattr(effective_policy, "policy_revision", missing)
        supervisor_hours = getattr(effective_policy, "supervisor_hours", missing)
        senior_officer_hours = getattr(
            effective_policy,
            "senior_officer_hours",
            missing,
        )
        original_deadline = getattr(effective_policy, "original_deadline", missing)
        effective_deadline = getattr(effective_policy, "effective_deadline", missing)
        effective_department_id = getattr(
            effective_policy,
            "effective_department_id",
            missing,
        )

        for name, value in (
            ("policy_version", policy_version),
            ("policy_revision", policy_revision),
            ("supervisor_hours", supervisor_hours),
            ("senior_officer_hours", senior_officer_hours),
            ("original_deadline", original_deadline),
            ("effective_deadline", effective_deadline),
            ("effective_department_id", effective_department_id),
        ):
            if value is missing:
                raise EscalationPolicyInvalidError(
                    f"Live policy is missing required field {name}."
                )
        if not isinstance(policy_version, str):
            raise EscalationPolicyInvalidError(
                "Live policy policy_version must be a string."
            )
        if not isinstance(policy_revision, str):
            raise EscalationPolicyInvalidError(
                "Live policy policy_revision must be a string."
            )
        if not isinstance(original_deadline, datetime):
            raise EscalationPolicyInvalidError(
                "Live policy original_deadline must be a datetime."
            )
        if not isinstance(effective_deadline, datetime):
            raise EscalationPolicyInvalidError(
                "Live policy effective_deadline must be a datetime."
            )
        if not isinstance(effective_department_id, str):
            raise EscalationPolicyInvalidError(
                "Live policy effective_department_id must be a string."
            )
        if (
            not isinstance(supervisor_hours, int)
            or isinstance(supervisor_hours, bool)
            or supervisor_hours <= 0
        ):
            raise EscalationPolicyInvalidError(
                "Live policy supervisor_hours must be a positive integer."
            )
        if (
            not isinstance(senior_officer_hours, int)
            or isinstance(senior_officer_hours, bool)
            or senior_officer_hours <= 0
        ):
            raise EscalationPolicyInvalidError(
                "Live policy senior_officer_hours must be a positive integer."
            )
        try:
            supervisor_window = timedelta(hours=supervisor_hours)
            senior_officer_window = timedelta(hours=senior_officer_hours)
        except OverflowError as exc:
            raise EscalationPolicyInvalidError(
                "Live policy escalation hours exceed the supported duration."
            ) from exc

        return EscalationPolicyInput(
            policy_version=policy_version,
            policy_revision=policy_revision,
            supervisor_window=supervisor_window,
            senior_officer_window=senior_officer_window,
            original_deadline=original_deadline,
            effective_deadline=effective_deadline,
            effective_department_id=effective_department_id,
        )


def _validate_policy_identifier(value: str, name: str) -> None:
    if (
        not isinstance(value, str)
        or not value
        or value != value.strip()
    ):
        raise EscalationPolicyInvalidError(
            f"A non-empty, trimmed {name} is required."
        )


@dataclass(frozen=True, slots=True)
class EscalationPolicy:
    """Explicit versioned windows anchored to E01's effective deadline."""

    policy_version: str
    policy_revision: str
    supervisor_window: timedelta
    senior_officer_window: timedelta
    effective_deadline: datetime

    def __post_init__(self) -> None:
        _validate_policy_identifier(self.policy_version, "policy_version")
        _validate_policy_identifier(self.policy_revision, "policy_revision")
        for name, value in (
            ("supervisor_window", self.supervisor_window),
            ("senior_officer_window", self.senior_officer_window),
        ):
            if (
                not isinstance(value, timedelta)
                or value <= timedelta(0)
                or value.seconds % 3600 != 0
                or value.microseconds != 0
            ):
                raise ValueError(f"{name} must be a positive whole-hour timedelta.")
        if not isinstance(self.effective_deadline, datetime):
            raise ValueError("effective_deadline must be a datetime.")
        utc(self.effective_deadline)


@dataclass(frozen=True, slots=True)
class EscalationDecision:
    grievance_id: UUID
    policy_version: str
    policy_revision: str
    current_stage: EscalationStage
    next_stage: EscalationStage | None
    next_owner_role: EscalationRole | None
    reason_code: EscalationReasonCode
    original_sla_due_at: datetime
    effective_deadline: datetime
    escalation_level: int | None
    escalation_rule: EscalationRule | None
    window_start_at: datetime | None
    window_hours: int | None
    window_due_at: datetime | None


_NEXT_STAGE: dict[EscalationStage, EscalationStage] = {
    EscalationStage.DUTY_OFFICER: EscalationStage.SUPERVISOR,
    EscalationStage.SUPERVISOR: EscalationStage.SENIOR_OFFICER,
    EscalationStage.SENIOR_OFFICER: EscalationStage.HUMAN_INTERVENTION,
}
_TERMINAL_STATUSES = frozenset(
    {GrievanceStatus.RESOLVED, GrievanceStatus.CLOSED}
)


def decide_escalation(
    *,
    grievance_id: UUID,
    grievance_status: GrievanceStatus | str,
    submitted_at: datetime,
    sla_due_at: datetime,
    effective_deadline: datetime,
    current_stage: EscalationStage | str,
    dispute_state: bool,
    now: datetime,
    policy: EscalationPolicy,
) -> EscalationDecision:
    """Return at most one next stage using windows anchored to E01's effective deadline."""
    if not isinstance(policy, EscalationPolicy):
        raise ValueError("A valid escalation policy is required.")
    if not isinstance(grievance_id, UUID):
        raise ValueError("A valid grievance ID is required.")
    if type(dispute_state) is not bool:
        raise ValueError("dispute_state must be a boolean.")
    for name, value in (
        ("submitted_at", submitted_at),
        ("sla_due_at", sla_due_at),
        ("effective_deadline", effective_deadline),
        ("now", now),
    ):
        if not isinstance(value, datetime):
            raise ValueError(f"{name} must be a datetime.")
    try:
        status = GrievanceStatus(grievance_status)
    except (TypeError, ValueError):
        raise ValueError("A supported grievance status is required.") from None
    try:
        stage = EscalationStage(current_stage)
    except (TypeError, ValueError):
        raise ValueError("A supported escalation stage is required.") from None

    submitted_utc = utc(submitted_at)
    due_utc = utc(sla_due_at)
    effective_due_utc = utc(effective_deadline)
    current_utc = utc(now)
    if effective_due_utc != utc(policy.effective_deadline):
        raise ValueError(
            "effective_deadline must match the deadline in the resolved policy."
        )
    if due_utc <= submitted_utc:
        raise ValueError("Original SLA deadline must follow grievance submission.")
    if effective_due_utc <= submitted_utc:
        raise ValueError("Effective policy deadline must follow grievance submission.")
    if current_utc < submitted_utc:
        raise ValueError("now must not precede grievance submission.")

    next_stage: EscalationStage | None = None
    reason = EscalationReasonCode.NO_TRIGGER
    rule: EscalationRule | None = None
    window_start: datetime | None = None
    window_hours: int | None = None
    window_due: datetime | None = None
    if status in _TERMINAL_STATUSES:
        reason = EscalationReasonCode.TERMINAL_STATUS
    elif stage == EscalationStage.HUMAN_INTERVENTION:
        reason = EscalationReasonCode.HUMAN_INTERVENTION_ALREADY_REACHED
    elif dispute_state:
        next_stage = _NEXT_STAGE[stage]
        reason = EscalationReasonCode.CITIZEN_DISPUTE
        rule = EscalationRule.CITIZEN_DISPUTE
        window_start = current_utc
        window_hours = 0
        window_due = current_utc
    elif status == GrievanceStatus.IN_PROGRESS:
        reason = EscalationReasonCode.ACKNOWLEDGED
    elif (
        stage == EscalationStage.DUTY_OFFICER
        and current_utc >= effective_due_utc + policy.supervisor_window
    ):
        next_stage = _NEXT_STAGE[stage]
        reason = EscalationReasonCode.SLA_DEADLINE_MISSED
        rule = EscalationRule.SUPERVISOR_WINDOW
        window_start = effective_due_utc
        window_hours = int(policy.supervisor_window.total_seconds() // 3600)
        window_due = effective_due_utc + policy.supervisor_window
    elif (
        stage == EscalationStage.SUPERVISOR
        and current_utc
        >= effective_due_utc + policy.supervisor_window + policy.senior_officer_window
    ):
        next_stage = _NEXT_STAGE[stage]
        reason = EscalationReasonCode.SUPERVISOR_WINDOW_ELAPSED
        rule = EscalationRule.SENIOR_OFFICER_WINDOW
        window_start = effective_due_utc + policy.supervisor_window
        window_hours = int(policy.senior_officer_window.total_seconds() // 3600)
        window_due = window_start + policy.senior_officer_window
    elif (
        stage == EscalationStage.SENIOR_OFFICER
        and current_utc
        >= effective_due_utc
        + policy.supervisor_window
        + policy.senior_officer_window
        + policy.senior_officer_window
    ):
        next_stage = _NEXT_STAGE[stage]
        reason = EscalationReasonCode.SENIOR_OFFICER_WINDOW_ELAPSED
        rule = EscalationRule.HUMAN_INTERVENTION_WINDOW
        window_start = (
            effective_due_utc
            + policy.supervisor_window
            + policy.senior_officer_window
        )
        window_hours = int(policy.senior_officer_window.total_seconds() // 3600)
        window_due = window_start + policy.senior_officer_window

    return EscalationDecision(
        grievance_id=grievance_id,
        policy_version=policy.policy_version,
        policy_revision=policy.policy_revision,
        current_stage=stage,
        next_stage=next_stage,
        next_owner_role=(
            EscalationRole(next_stage.value) if next_stage is not None else None
        ),
        reason_code=reason,
        original_sla_due_at=sla_due_at,
        effective_deadline=effective_deadline,
        escalation_level=_stage_level(next_stage) if next_stage is not None else None,
        escalation_rule=rule,
        window_start_at=window_start,
        window_hours=window_hours,
        window_due_at=window_due,
    )


class EscalationPolicyUnavailableError(RuntimeError):
    """Raised by an injected policy source when no valid grievance policy is available."""


class EscalationPolicyResolverError(EscalationPolicyUnavailableError):
    """Raised when an unexpected failure prevents resolving live policy."""


class EscalationPolicyChangedError(EscalationPolicyUnavailableError):
    """Raised when the active policy changes during one transition evaluation."""


class EscalationGrievanceUnavailableError(RuntimeError):
    """Raised when the authoritative grievance source cannot resolve the requested grievance."""


class EscalationPolicyDeadlineMismatchError(ValueError):
    """Raised when resolved policy and authoritative grievance deadlines disagree."""


class EscalationAtomicWriteError(RuntimeError):
    """Signals an atomic transition/outbox failure that leaves neither new write persisted."""


class EscalationIntentMismatchError(EscalationAtomicWriteError):
    """Raised when an existing outbox action key has different intent data."""


@dataclass(frozen=True, slots=True)
class AuthoritativeGrievance:
    grievance_id: UUID
    status: GrievanceStatus | str
    submitted_at: datetime
    sla_due_at: datetime

    def __post_init__(self) -> None:
        if not isinstance(self.grievance_id, UUID):
            raise ValueError("A valid grievance ID is required.")
        if not isinstance(self.submitted_at, datetime):
            raise ValueError("submitted_at must be a datetime.")
        if not isinstance(self.sla_due_at, datetime):
            raise ValueError("sla_due_at must be a datetime.")
        submitted = utc(self.submitted_at)
        due = utc(self.sla_due_at)
        if due <= submitted:
            raise ValueError("Original SLA deadline must follow grievance submission.")
        try:
            status = GrievanceStatus(self.status)
        except (TypeError, ValueError):
            raise ValueError("A supported grievance status is required.") from None
        object.__setattr__(self, "status", status)


@dataclass(frozen=True, slots=True)
class EscalationState:
    grievance_id: UUID
    current_stage: EscalationStage
    state_version: int
    status: EscalationStatus = EscalationStatus.ACTIVE

    def __post_init__(self) -> None:
        if not isinstance(self.grievance_id, UUID):
            raise ValueError("A valid escalation-state grievance ID is required.")
        try:
            stage = EscalationStage(self.current_stage)
        except (TypeError, ValueError):
            raise ValueError("A supported escalation stage is required.") from None
        if type(self.state_version) is not int or self.state_version < 1:
            raise ValueError("state_version must be a positive integer.")
        object.__setattr__(self, "current_stage", stage)
        try:
            status = EscalationStatus(self.status)
        except (TypeError, ValueError):
            raise ValueError("A supported escalation status is required.") from None
        object.__setattr__(self, "status", status)


class EscalationGrievanceSource(Protocol):
    """Loads authoritative grievance fields inside the caller-managed transaction."""

    def load_authoritative_grievance(
        self,
        grievance_id: UUID,
    ) -> AuthoritativeGrievance | None: ...


class EscalationStatePort(Protocol):
    """Loads and locks the current escalation stage and version in the caller transaction."""

    def load_and_lock_state(self, grievance_id: UUID) -> EscalationState: ...


@dataclass(frozen=True, slots=True)
class EscalationTarget:
    """An active, authorized staff membership resolved for one owner role."""

    user_id: UUID = field(repr=False)
    membership_id: UUID = field(repr=False)
    department_id: str
    owner_role: EscalationRole

    def __post_init__(self) -> None:
        if not isinstance(self.user_id, UUID) or not isinstance(
            self.membership_id,
            UUID,
        ):
            raise ValueError("Resolved staff target IDs must be UUIDs.")
        _validate_policy_identifier(self.department_id, "target department_id")
        try:
            owner_role = EscalationRole(self.owner_role)
        except (TypeError, ValueError):
            raise ValueError("A supported target owner role is required.") from None
        object.__setattr__(self, "owner_role", owner_role)


class EscalationTargetSource(Protocol):
    """Resolves active staff membership IDs for a policy-authorized department."""

    def resolve_target(
        self,
        *,
        department_id: str,
        owner_role: EscalationRole,
    ) -> EscalationTarget | None: ...


@dataclass(frozen=True, slots=True)
class EscalationTransition:
    transition_key: str
    grievance_id: UUID
    from_stage: EscalationStage
    to_stage: EscalationStage
    expected_state_version: int
    reason_code: EscalationReasonCode
    owner_role: EscalationRole
    policy_version: str
    policy_revision: str
    original_submitted_at: datetime
    original_sla_due_at: datetime
    transitioned_at: datetime
    trigger_event_id: UUID | None
    effective_deadline: datetime
    escalation_level: int
    escalation_rule: EscalationRule
    window_start_at: datetime
    window_hours: int
    window_due_at: datetime
    escalation_status: EscalationStatus
    target_user_id: UUID | None = field(repr=False)
    target_membership_id: UUID | None = field(repr=False)
    target_department_id: str | None
    manual_assignment_required: bool
    effective_department_id: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class EscalationNotificationIntent:
    """Role and resolved membership target; delivery remains an adapter concern."""

    transition_key: str
    grievance_id: UUID
    owner_role: EscalationRole
    to_stage: EscalationStage
    reason_code: EscalationReasonCode
    policy_version: str
    policy_revision: str
    occurred_at: datetime
    target_user_id: UUID | None = field(repr=False)
    target_membership_id: UUID | None = field(repr=False)
    target_department_id: str | None = field(repr=False)
    manual_assignment_required: bool


class EscalationTransitionClaim(StrEnum):
    RECORDED = "RECORDED"
    DUPLICATE = "DUPLICATE"


class EscalationTransitionPort(Protocol):
    """Atomically claims a transition and enqueues its intent without committing.

    RECORDED means new transition/history and new outbox intent were both created.
    DUPLICATE means neither was newly created; the existing transition and intent
    must match. ``intent.transition_key`` is the outbox action key and must match
    ``transition.transition_key``. Existing action keys must be compared against
    all intent fields; mismatches and inconsistent partial records raise visibly.

    Any raised failure must roll back both attempted writes through a savepoint
    or the caller's transaction. If rollback is delegated to the caller, the
    caller must roll back the encompassing transaction and must not commit it.
    This port never commits.
    """

    def record_transition_with_intent(
        self,
        transition: EscalationTransition,
        intent: EscalationNotificationIntent,
    ) -> EscalationTransitionClaim: ...


class EscalationRunStatus(StrEnum):
    TRANSITION_RECORDED = "TRANSITION_RECORDED"
    DUPLICATE_TRANSITION = "DUPLICATE_TRANSITION"
    NO_TRANSITION = "NO_TRANSITION"
    POLICY_RULE_UNAVAILABLE = "POLICY_RULE_UNAVAILABLE"


@dataclass(frozen=True, slots=True)
class EscalationRunResult:
    grievance_id: UUID
    status: EscalationRunStatus
    decision: EscalationDecision | None
    transition_key: str | None = None


class EscalationOrchestrator:
    """Coordinate one policy decision and its atomic persistence/outbox intent.

    All ports must participate in the caller-managed transaction. The caller owns
    commit/rollback. The transition port atomically records state/history and
    enqueues the notification intent; failures propagate without partial writes.
    """

    def __init__(
        self,
        *,
        grievance_source: EscalationGrievanceSource,
        state_port: EscalationStatePort,
        transition_port: EscalationTransitionPort,
        policy_source: EscalationPolicySource,
        target_source: EscalationTargetSource | None = None,
        clock: Callable[[], datetime],
    ) -> None:
        self._grievance_source = grievance_source
        self._state_port = state_port
        self._transition_port = transition_port
        self._policy_source = policy_source
        self._target_source = target_source
        self._clock = clock

    def evaluate(
        self,
        grievance_id: UUID,
        *,
        dispute_event_id: UUID | None = None,
    ) -> EscalationRunResult:
        if not isinstance(grievance_id, UUID):
            raise ValueError("A valid grievance ID is required.")
        if dispute_event_id is not None and not isinstance(dispute_event_id, UUID):
            raise ValueError("dispute_event_id must be a UUID when provided.")

        grievance = self._grievance_source.load_authoritative_grievance(grievance_id)
        if grievance is None:
            raise EscalationGrievanceUnavailableError(
                "Authoritative grievance was not found."
            )
        if grievance.grievance_id != grievance_id:
            raise ValueError("Grievance source returned a different grievance ID.")
        if grievance.status in _TERMINAL_STATUSES:
            return EscalationRunResult(
                grievance_id=grievance_id,
                status=EscalationRunStatus.NO_TRANSITION,
                decision=None,
            )

        state = self._state_port.load_and_lock_state(grievance_id)
        if state.grievance_id != grievance_id:
            raise ValueError("Escalation state belongs to a different grievance.")
        if state.status == EscalationStatus.RESOLVED:
            return EscalationRunResult(
                grievance_id=grievance_id,
                status=EscalationRunStatus.NO_TRANSITION,
                decision=None,
            )

        policy_input = self._policy_source.resolve_for_grievance(grievance_id)
        if not isinstance(policy_input, EscalationPolicyInput):
            raise EscalationPolicyUnavailableError(
                "Policy source did not return validated E07 policy inputs."
            )
        if utc(policy_input.original_deadline) != utc(grievance.sla_due_at):
            raise EscalationPolicyDeadlineMismatchError(
                "Resolved policy deadline does not match the grievance SLA deadline."
            )

        try:
            policy = EscalationPolicy(
                policy_version=policy_input.policy_version,
                policy_revision=policy_input.policy_revision,
                supervisor_window=policy_input.supervisor_window,
                senior_officer_window=policy_input.senior_officer_window,
                effective_deadline=policy_input.effective_deadline,
            )
        except ValueError as exc:
            raise EscalationPolicyInvalidError(
                "Resolved E07 policy inputs are invalid."
            ) from exc
        now = self._clock()
        decision = decide_escalation(
            grievance_id=grievance.grievance_id,
            grievance_status=grievance.status,
            submitted_at=grievance.submitted_at,
            sla_due_at=grievance.sla_due_at,
            effective_deadline=policy.effective_deadline,
            current_stage=state.current_stage,
            dispute_state=dispute_event_id is not None,
            now=now,
            policy=policy,
        )
        if decision.reason_code == EscalationReasonCode.POLICY_RULE_UNAVAILABLE:
            return EscalationRunResult(
                grievance_id=grievance_id,
                status=EscalationRunStatus.POLICY_RULE_UNAVAILABLE,
                decision=decision,
            )
        if decision.next_stage is None:
            return EscalationRunResult(
                grievance_id=grievance_id,
                status=EscalationRunStatus.NO_TRANSITION,
                decision=decision,
            )
        if (
            _NEXT_STAGE.get(state.current_stage) != decision.next_stage
            and decision.next_stage != EscalationStage.HUMAN_INTERVENTION
        ):
            raise ValueError("Escalation decision did not select an adjacent stage.")
        if (
            decision.escalation_rule is None
            or decision.window_start_at is None
            or decision.window_hours is None
            or decision.window_due_at is None
            or decision.escalation_level is None
        ):
            raise ValueError("A transition decision must include its exact policy window.")

        transition_key = _make_transition_key(
            grievance_id=grievance_id,
            original_deadline=grievance.sla_due_at,
            from_stage=state.current_stage,
            dispute_event_id=dispute_event_id,
        )
        owner_role = decision.next_owner_role
        if owner_role is None:
            raise ValueError("A next-stage transition requires an owner role.")
        requested_stage = decision.next_stage
        target: EscalationTarget | None = None
        target_department_id: str | None = None
        manual_assignment_required = False
        if requested_stage in (
            EscalationStage.SUPERVISOR,
            EscalationStage.SENIOR_OFFICER,
        ):
            if self._target_source is not None:
                target = self._target_source.resolve_target(
                    department_id=policy_input.effective_department_id,
                    owner_role=owner_role,
                )
            if target is not None and not isinstance(target, EscalationTarget):
                raise ValueError("Target source returned an invalid staff target.")
            if target is None:
                manual_assignment_required = True
                target_department_id = policy_input.effective_department_id
                decision = replace(
                    decision,
                    next_stage=EscalationStage.HUMAN_INTERVENTION,
                    next_owner_role=EscalationRole.HUMAN_INTERVENTION,
                    escalation_level=_stage_level(
                        EscalationStage.HUMAN_INTERVENTION
                    ),
                )
                owner_role = EscalationRole.HUMAN_INTERVENTION
            elif (
                target.owner_role != owner_role
                or target.department_id != policy_input.effective_department_id
            ):
                raise ValueError(
                    "Resolved staff target does not match the active policy department and role."
                )
        else:
            manual_assignment_required = True

        rechecked_policy = self._policy_source.resolve_for_grievance(grievance_id)
        if not isinstance(rechecked_policy, EscalationPolicyInput):
            raise EscalationPolicyUnavailableError(
                "Policy source did not return validated E07 policy inputs."
            )
        if rechecked_policy != policy_input:
            raise EscalationPolicyChangedError(
                "Active E01 policy changed during escalation evaluation."
            )

        transition = EscalationTransition(
            transition_key=transition_key,
            grievance_id=grievance_id,
            from_stage=state.current_stage,
            to_stage=decision.next_stage,
            expected_state_version=state.state_version,
            reason_code=decision.reason_code,
            owner_role=owner_role,
            policy_version=policy.policy_version,
            policy_revision=policy.policy_revision,
            original_submitted_at=grievance.submitted_at,
            original_sla_due_at=grievance.sla_due_at,
            transitioned_at=now,
            trigger_event_id=dispute_event_id,
            effective_deadline=policy.effective_deadline,
            escalation_level=decision.escalation_level or _stage_level(decision.next_stage),
            escalation_rule=decision.escalation_rule,
            window_start_at=decision.window_start_at,
            window_hours=decision.window_hours,
            window_due_at=decision.window_due_at,
            escalation_status=EscalationStatus.ACTIVE,
            target_user_id=target.user_id if target is not None else None,
            target_membership_id=(
                target.membership_id if target is not None else None
            ),
            target_department_id=target_department_id,
            manual_assignment_required=manual_assignment_required,
            effective_department_id=policy_input.effective_department_id,
        )
        intent = EscalationNotificationIntent(
            transition_key=transition_key,
            grievance_id=grievance_id,
            owner_role=owner_role,
            to_stage=decision.next_stage,
            reason_code=decision.reason_code,
            policy_version=policy.policy_version,
            policy_revision=policy.policy_revision,
            occurred_at=now,
            target_user_id=target.user_id if target is not None else None,
            target_membership_id=(
                target.membership_id if target is not None else None
            ),
            target_department_id=target_department_id,
            manual_assignment_required=manual_assignment_required,
        )
        claim = self._transition_port.record_transition_with_intent(
            transition,
            intent,
        )
        if claim == EscalationTransitionClaim.DUPLICATE:
            return EscalationRunResult(
                grievance_id=grievance_id,
                status=EscalationRunStatus.DUPLICATE_TRANSITION,
                decision=decision,
                transition_key=transition_key,
            )
        if claim != EscalationTransitionClaim.RECORDED:
            raise ValueError("Transition port returned an unsupported claim result.")

        return EscalationRunResult(
            grievance_id=grievance_id,
            status=EscalationRunStatus.TRANSITION_RECORDED,
            decision=decision,
            transition_key=transition_key,
        )


@dataclass(frozen=True, slots=True)
class EscalationCandidate:
    """One grievance eligible for an unresolved dispute or deadline check."""

    grievance_id: UUID
    dispute_event_id: UUID | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.grievance_id, UUID):
            raise ValueError("A valid candidate grievance ID is required.")
        if (
            self.dispute_event_id is not None
            and not isinstance(self.dispute_event_id, UUID)
        ):
            raise ValueError("dispute_event_id must be a UUID when provided.")


class EscalationCandidateSource(Protocol):
    """Returns unique, grievance-ID-ordered pages of active E07 candidates.

    Do not filter by the original SLA deadline: each candidate's active policy
    and effective deadline are resolved by the decision coordinator. Include
    dispute-trigger candidates regardless of deadline and attach their stable
    event identity when present. Return at most ``limit`` candidates after
    ``after_grievance_id``; each grievance appears once.
    """

    def list_candidates(
        self,
        *,
        after_grievance_id: UUID | None,
        limit: int,
    ) -> Sequence[EscalationCandidate]: ...


class EscalationStateTransitionCoordinator(Protocol):
    """Coordinates one candidate using the existing orchestrator and its ports.

    Implementations load authoritative grievance/deadline data and locked
    escalation state, then invoke ``EscalationOrchestrator`` with the provided
    policy source and fixed run time. Per-candidate transaction ownership stays
    with the coordinator/caller; this interface does not commit.
    """

    def evaluate_candidate(
        self,
        grievance_id: UUID,
        *,
        dispute_event_id: UUID | None,
        policy_source: EscalationPolicySource,
        now: datetime,
    ) -> EscalationRunResult: ...


@dataclass(frozen=True, slots=True)
class ScheduledEscalationRunSummary:
    """Safe aggregate counters; contains no grievance IDs or recipient data."""

    scanned: int
    transitioned: int
    duplicate: int
    policy_unavailable: int
    skipped: int
    policy_unavailable_reason_counts: tuple[tuple[str, int], ...] = ()


class ScheduledEscalationMonitor:
    """Run bounded, deterministic pages through the injected escalation ports."""

    def __init__(
        self,
        *,
        candidate_source: EscalationCandidateSource,
        coordinator: EscalationStateTransitionCoordinator,
        policy_source: EscalationPolicySource,
        clock: Callable[[], datetime],
        batch_size: int,
    ) -> None:
        if type(batch_size) is not int or batch_size <= 0:
            raise ValueError("batch_size must be a positive integer.")
        self._candidate_source = candidate_source
        self._coordinator = coordinator
        self._policy_source = policy_source
        self._clock = clock
        self._batch_size = batch_size

    def run_once(self) -> ScheduledEscalationRunSummary:
        now = self._clock()
        if not isinstance(now, datetime):
            raise ValueError("The injected clock must return a datetime.")
        utc(now)

        scanned = transitioned = duplicate = policy_unavailable = skipped = 0
        policy_unavailable_reasons: dict[str, int] = {}
        cursor: UUID | None = None
        while True:
            candidates = self._candidate_source.list_candidates(
                after_grievance_id=cursor,
                limit=self._batch_size,
            )
            if not isinstance(candidates, Sequence):
                raise ValueError("Candidate source must return a bounded sequence.")
            if len(candidates) > self._batch_size:
                raise ValueError("Candidate source exceeded the requested batch size.")

            previous_id = cursor
            for candidate in candidates:
                if not isinstance(candidate, EscalationCandidate):
                    raise ValueError("Candidate source returned an invalid candidate.")
                current_id = candidate.grievance_id
                if previous_id is not None and current_id.int <= previous_id.int:
                    raise ValueError(
                        "Candidate pages must be strictly ordered by grievance ID."
                    )
                previous_id = current_id

            if not candidates:
                break

            for candidate in candidates:
                scanned += 1
                try:
                    result = self._coordinator.evaluate_candidate(
                        candidate.grievance_id,
                        dispute_event_id=candidate.dispute_event_id,
                        policy_source=self._policy_source,
                        now=now,
                    )
                except (
                    EscalationPolicyDeadlineMismatchError,
                    EscalationPolicyInvalidError,
                    EscalationPolicyUnavailableError,
                ) as exc:
                    policy_unavailable += 1
                    if isinstance(exc, EscalationPolicyResolverError):
                        reason = "live_policy_resolver_failure"
                    elif isinstance(exc, EscalationPolicyDeadlineMismatchError):
                        reason = "policy_deadline_mismatch"
                    elif isinstance(exc, EscalationPolicyInvalidError):
                        reason = "policy_input_invalid"
                    else:
                        reason = "policy_unavailable"
                    policy_unavailable_reasons[reason] = (
                        policy_unavailable_reasons.get(reason, 0) + 1
                    )
                    continue

                if result.grievance_id != candidate.grievance_id:
                    raise ValueError(
                        "Coordinator returned a result for a different grievance."
                    )
                if result.status == EscalationRunStatus.TRANSITION_RECORDED:
                    transitioned += 1
                elif result.status == EscalationRunStatus.DUPLICATE_TRANSITION:
                    duplicate += 1
                elif result.status == EscalationRunStatus.POLICY_RULE_UNAVAILABLE:
                    policy_unavailable += 1
                    policy_unavailable_reasons["policy_rule_unavailable"] = (
                        policy_unavailable_reasons.get(
                            "policy_rule_unavailable",
                            0,
                        )
                        + 1
                    )
                elif result.status == EscalationRunStatus.NO_TRANSITION:
                    skipped += 1
                else:
                    raise ValueError("Coordinator returned an unsupported run status.")

            cursor = candidates[-1].grievance_id

        return ScheduledEscalationRunSummary(
            scanned=scanned,
            transitioned=transitioned,
            duplicate=duplicate,
            policy_unavailable=policy_unavailable,
            skipped=skipped,
            policy_unavailable_reason_counts=tuple(
                sorted(policy_unavailable_reasons.items())
            ),
        )


_MAX_TRANSITION_KEY_LENGTH = 100


def _make_transition_key(
    *,
    grievance_id: UUID,
    original_deadline: datetime,
    from_stage: EscalationStage,
    dispute_event_id: UUID | None,
) -> str:
    if dispute_event_id is not None:
        key = f"e07:{grievance_id}:dispute:{dispute_event_id}"
    else:
        key = (
            f"e07:{grievance_id}:deadline:{utc(original_deadline).isoformat()}:"
            f"{from_stage.value}"
        )
    if len(key) <= _MAX_TRANSITION_KEY_LENGTH:
        return key
    digest = sha256(key.encode("utf-8")).hexdigest()
    return f"e07:{digest}"


def _stage_level(stage: EscalationStage | None) -> int:
    if stage is None:
        raise ValueError("A transition stage is required to determine escalation level.")
    return {
        EscalationStage.DUTY_OFFICER: 1,
        EscalationStage.SUPERVISOR: 2,
        EscalationStage.SENIOR_OFFICER: 3,
        EscalationStage.HUMAN_INTERVENTION: 4,
    }[stage]


class AlertStore(Protocol):
    def claim(self, case_id: str, deadline_iso: str, threshold: str) -> bool:
        """Atomically insert a unique key. Return False if it already exists."""
        ...


def alert_intent(case_id: str, result: DeadlineResult, store: AlertStore) -> dict | None:
    if not case_id:
        raise ValueError("Case ID required")
    if result.alert == Alert.NONE:
        return None
    deadline = result.deadline.isoformat()
    if not store.claim(case_id, deadline, result.alert.value):
        return None
    return {"case_id": case_id, "deadline": deadline, "threshold": result.alert.value,
            "recipient_alias": "supervisor-demo", "rule_id": "SLA_" + result.alert.value.upper()}


class SQLiteAlertStore:
    """Local persistent test/development store. Production requires the shared outbox."""
    def __init__(self, connection):
        self.connection = connection
        connection.execute("""CREATE TABLE IF NOT EXISTS sla_alert_claim (
            case_id TEXT NOT NULL, deadline TEXT NOT NULL, threshold TEXT NOT NULL,
            PRIMARY KEY(case_id, deadline, threshold))""")
        connection.commit()

    def claim(self, case_id: str, deadline_iso: str, threshold: str) -> bool:
        with self.connection:
            result = self.connection.execute(
                "INSERT OR IGNORE INTO sla_alert_claim VALUES (?,?,?)",
                (case_id, deadline_iso, threshold))
        return result.rowcount == 1
