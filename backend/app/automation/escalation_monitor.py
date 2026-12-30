"""Database adapters and composition for the scheduled E07 escalation monitor."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import datetime
from uuid import UUID

from sqlalchemy.orm import Session

from ..core.config import Settings, get_settings
from ..intelligence.prediction.escalation import (
    EscalationCandidate,
    EscalationCandidateSource,
    EscalationOrchestrator,
    EscalationPolicyInput,
    EscalationPolicySource,
    EscalationPolicyUnavailableError,
    EscalationRunStatus,
    EscalationRunResult,
    EscalationStateTransitionCoordinator,
    LivePolicyEscalationPolicySource,
    ScheduledEscalationMonitor,
)
from ..policies.live.contracts import EffectivePolicy, LivePolicyResolverPort
from ..repositories.grievance_escalation import GrievanceEscalationRepository
from ..schemas.grievance import GrievanceStatus
from ..services.escalation_transition import SQLAlchemyEscalationTransitionPort
from ..services.grievance_policy import Clock, utc_now
from ..services.live_policy import DatabaseLivePolicyResolver

_ELIGIBLE_GRIEVANCE_STATUSES = frozenset(
    {
        GrievanceStatus.SUBMITTED.value,
        GrievanceStatus.ASSIGNED.value,
        GrievanceStatus.IN_PROGRESS.value,
        GrievanceStatus.REOPENED.value,
    }
)


class SessionFactoryLivePolicyResolver:
    """Open a fresh read session for each authoritative E01 policy resolution."""

    def __init__(
        self,
        session_factory: Callable[[], Session],
        *,
        resolver_factory: Callable[[Session], LivePolicyResolverPort] = (
            DatabaseLivePolicyResolver
        ),
    ) -> None:
        self._session_factory = session_factory
        self._resolver_factory = resolver_factory

    def get_effective_policy_for_grievance(
        self,
        *,
        grievance_id: UUID,
    ) -> EffectivePolicy:
        session = self._session_factory()
        try:
            return self._resolver_factory(session).get_effective_policy_for_grievance(
                grievance_id=grievance_id,
            )
        finally:
            session.close()


class DatabaseEscalationCandidateSource(EscalationCandidateSource):
    """Read bounded pages of eligible grievances and unhandled citizen disputes."""

    def __init__(
        self,
        session_factory: Callable[[], Session],
        *,
        repository_factory: Callable[
            [Session], GrievanceEscalationRepository
        ] = GrievanceEscalationRepository,
    ) -> None:
        self._session_factory = session_factory
        self._repository_factory = repository_factory

    def list_candidates(
        self,
        *,
        after_grievance_id: UUID | None,
        limit: int,
    ) -> Sequence[EscalationCandidate]:
        session = self._session_factory()
        try:
            rows = self._repository_factory(session).list_due_candidates(
                after_grievance_id=after_grievance_id,
                limit=limit,
            )
            return tuple(
                EscalationCandidate(
                    grievance_id=row.grievance_id,
                    dispute_event_id=row.dispute_event_id,
                )
                for row in rows
            )
        finally:
            session.close()


class DatabaseEscalationCoordinator(EscalationStateTransitionCoordinator):
    """Evaluate one candidate and commit its transition bundle as caller."""

    def __init__(
        self,
        session_factory: Callable[[], Session],
        *,
        repository_factory: Callable[
            [Session], GrievanceEscalationRepository
        ] = GrievanceEscalationRepository,
        transition_port_factory: Callable[
            [Session], SQLAlchemyEscalationTransitionPort
        ] = SQLAlchemyEscalationTransitionPort,
        orchestrator_factory: Callable[..., EscalationOrchestrator] = (
            EscalationOrchestrator
        ),
    ) -> None:
        self._session_factory = session_factory
        self._repository_factory = repository_factory
        self._transition_port_factory = transition_port_factory
        self._orchestrator_factory = orchestrator_factory

    def evaluate_candidate(
        self,
        grievance_id: UUID,
        *,
        dispute_event_id: UUID | None,
        policy_source: EscalationPolicySource,
        now: datetime,
    ) -> EscalationRunResult:
        session = self._session_factory()
        try:
            with session.begin():
                repository = self._repository_factory(session)
                grievance = repository.load_and_lock_authoritative_grievance(
                    grievance_id,
                )
                if grievance is None:
                    raise ValueError(
                        "E07 candidate no longer has an authoritative grievance."
                    )
                if grievance.status.value not in _ELIGIBLE_GRIEVANCE_STATUSES:
                    return EscalationRunResult(
                        grievance_id=grievance_id,
                        status=EscalationRunStatus.NO_TRANSITION,
                        decision=None,
                    )

                state = repository.get_state(grievance_id)
                if state is None:
                    policy_input = policy_source.resolve_for_grievance(
                        grievance_id,
                    )
                    if not isinstance(policy_input, EscalationPolicyInput):
                        raise EscalationPolicyUnavailableError(
                            "Policy source did not return validated E07 policy inputs."
                        )
                    state = repository.ensure_initial_state(
                        grievance_id=grievance_id,
                        stage_entered_at=now,
                        policy_version=policy_input.policy_version,
                        policy_revision=policy_input.policy_revision,
                    )
                    if state is None:
                        return EscalationRunResult(
                            grievance_id=grievance_id,
                            status=EscalationRunStatus.NO_TRANSITION,
                            decision=None,
                        )
                orchestrator = self._orchestrator_factory(
                    grievance_source=repository,
                    state_port=repository,
                    transition_port=self._transition_port_factory(session),
                    policy_source=policy_source,
                    target_source=repository,
                    clock=lambda: now,
                )
                return orchestrator.evaluate(
                    grievance_id,
                    dispute_event_id=dispute_event_id,
                )
        finally:
            session.close()


def build_scheduled_escalation_monitor(
    session_factory: Callable[[], Session],
    *,
    settings: Settings | None = None,
    clock: Clock = utc_now,
    resolver_factory: Callable[[Session], LivePolicyResolverPort] = (
        DatabaseLivePolicyResolver
    ),
    candidate_source: EscalationCandidateSource | None = None,
    coordinator: EscalationStateTransitionCoordinator | None = None,
) -> ScheduledEscalationMonitor:
    resolved_settings = settings or get_settings()
    policy_source = LivePolicyEscalationPolicySource(
        SessionFactoryLivePolicyResolver(
            session_factory,
            resolver_factory=resolver_factory,
        )
    )
    return ScheduledEscalationMonitor(
        candidate_source=(
            candidate_source
            if candidate_source is not None
            else DatabaseEscalationCandidateSource(session_factory)
        ),
        coordinator=(
            coordinator
            if coordinator is not None
            else DatabaseEscalationCoordinator(session_factory)
        ),
        policy_source=policy_source,
        clock=clock,
        batch_size=resolved_settings.escalation_monitor_batch_size,
    )
