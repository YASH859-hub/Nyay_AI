"""Atomic E07 transition, non-dispatchable inbox intent, and AI_SYSTEM audit writes."""

from __future__ import annotations

from hashlib import sha256
from typing import Protocol
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..intelligence.observability.privacy import POLICY_VERSION, sanitize_model_token
from ..intelligence.prediction.escalation import (
    EscalationAtomicWriteError,
    EscalationIntentMismatchError,
    EscalationNotificationIntent,
    EscalationTransition,
    EscalationTransitionClaim,
)
from ..models.notification import NotificationDelivery, NotificationOutbox
from ..repositories.ai_audit import (
    AIAuditRepository,
    AuditEventRecord,
    AuditRunRecord,
    NewAuditEvent,
)
from ..repositories.grievance_escalation import (
    EscalationTransitionWriteResult,
    GrievanceEscalationRepository,
)
from ..repositories.notification import NotificationRepository
from ..services.ai_audit import _build_sanitized_event
from ..services.notification_outbox import NotificationOutboxService


class _AuditRepository(Protocol):
    def create_or_get_run(
        self,
        *,
        run_id: UUID | None,
        trace_id: str,
        logical_run_key: str | None,
        initiating_role: str,
        workflow_track: str,
        grievance_id: UUID | None,
        orchestration_version: str,
        policy_version: str,
    ) -> tuple[AuditRunRecord, bool]: ...

    def append_event(
        self,
        event: NewAuditEvent,
    ) -> tuple[AuditEventRecord, bool]: ...


class SQLAlchemyEscalationTransitionPort:
    """Writes E07 state/history, a no-delivery outbox intent, and audit atomically.

    The legacy outbox schema requires an alias, so the intent uses the existing
    department alias only as a non-dispatchable record: no delivery rows are made.
    Staff inbox visibility is independently restricted through E07 history targets.
    """

    def __init__(
        self,
        session: Session,
        *,
        audit_repository: _AuditRepository | None = None,
    ) -> None:
        self._session = session
        self._escalations = GrievanceEscalationRepository(session)
        self._notifications = NotificationRepository(session)
        self._outbox = NotificationOutboxService(session, enabled=True)
        self._audit = (
            audit_repository
            if audit_repository is not None
            else AIAuditRepository(session)
        )

    def record_transition_with_intent(
        self,
        transition: EscalationTransition,
        intent: EscalationNotificationIntent,
    ) -> EscalationTransitionClaim:
        self._validate_transition_intent(transition, intent)
        with self._session.begin_nested():
            history = self._escalations.get_history_by_transition_key(
                transition.grievance_id,
                transition.transition_key,
            )
            outbox = self._notifications.get_outbox_by_action_key(
                intent.transition_key
            )
            if (history is None) != (outbox is None):
                raise EscalationIntentMismatchError(
                    "Transition history and outbox intent are inconsistent."
                )
            if outbox is not None:
                self._validate_outbox(
                    outbox,
                    intent,
                    source_event_id=transition.trigger_event_id,
                )
                self._require_no_deliveries(outbox.id)

            if outbox is None:
                outbox = self._outbox.enqueue_intent(
                    action_key=intent.transition_key,
                    grievance_id=intent.grievance_id,
                    source_event_id=transition.trigger_event_id,
                    event_type="GRIEVANCE_ASSIGNED",
                    recipient_alias="department-demo",
                    preferred_language="en",
                    template="grievance_assigned",
                    is_sensitive_masked=True,
                    trace_id=self._opaque("e07trace", intent.transition_key),
                    channels=(),
                    occurred_at=intent.occurred_at,
                )
                if outbox is None:
                    raise EscalationAtomicWriteError(
                        "E07 outbox intent was not created."
                    )
                self._validate_outbox(
                    outbox,
                    intent,
                    source_event_id=transition.trigger_event_id,
                )
                self._require_no_deliveries(outbox.id)

            result = self._escalations.record_transition(
                transition,
                outbox_id=outbox.id,
            )
            if result == EscalationTransitionWriteResult.STALE_STATE:
                raise EscalationAtomicWriteError(
                    "E07 state changed before the transition could be recorded."
                )
            self._write_audit(transition)

            if result == EscalationTransitionWriteResult.DUPLICATE:
                return EscalationTransitionClaim.DUPLICATE
            if result != EscalationTransitionWriteResult.RECORDED:
                raise EscalationAtomicWriteError(
                    "E07 repository returned an unsupported write result."
                )
            return EscalationTransitionClaim.RECORDED

    @staticmethod
    def _validate_transition_intent(
        transition: EscalationTransition,
        intent: EscalationNotificationIntent,
    ) -> None:
        if (
            intent.transition_key != transition.transition_key
            or intent.grievance_id != transition.grievance_id
            or intent.owner_role != transition.owner_role
            or intent.to_stage != transition.to_stage
            or intent.reason_code != transition.reason_code
            or intent.policy_version != transition.policy_version
            or intent.policy_revision != transition.policy_revision
            or intent.occurred_at != transition.transitioned_at
            or intent.target_user_id != transition.target_user_id
            or intent.target_membership_id != transition.target_membership_id
            or intent.target_department_id != transition.target_department_id
            or intent.manual_assignment_required
            != transition.manual_assignment_required
        ):
            raise EscalationIntentMismatchError(
                "E07 transition and notification intent do not match."
            )

    def _validate_outbox(
        self,
        outbox: NotificationOutbox,
        intent: EscalationNotificationIntent,
        *,
        source_event_id: UUID | None,
    ) -> None:
        if not (
            outbox.action_key == intent.transition_key
            and outbox.grievance_id == intent.grievance_id
            and outbox.source_event_id == source_event_id
            and outbox.event_type == "GRIEVANCE_ASSIGNED"
            and outbox.recipient_alias == "department-demo"
            and outbox.preferred_language == "en"
            and outbox.template == "grievance_assigned"
            and outbox.is_sensitive_masked is True
            and outbox.trace_id
            == self._opaque("e07trace", intent.transition_key)
            and self._same_time(outbox.created_at, intent.occurred_at)
        ):
            raise EscalationIntentMismatchError(
                "Existing outbox action key contains different intent data."
            )

    def _require_no_deliveries(self, outbox_id: UUID) -> None:
        delivery_id = self._session.scalar(
            select(NotificationDelivery.id)
            .where(NotificationDelivery.outbox_id == outbox_id)
            .limit(1)
        )
        if delivery_id is not None:
            raise EscalationIntentMismatchError(
                "E07 inbox intents must not have external delivery rows."
            )

    def _write_audit(self, transition: EscalationTransition) -> None:
        digest = sha256(
            f"e07:{transition.transition_key}".encode("utf-8")
        ).hexdigest()
        trace_id = f"e07trace-{digest[:24]}"
        logical_key = f"e07-run-{digest[:32]}"
        safe_policy_version = sanitize_model_token(transition.policy_version)
        policy_version = (
            safe_policy_version[:64] if safe_policy_version else POLICY_VERSION
        )
        run, _created = self._audit.create_or_get_run(
            run_id=None,
            trace_id=trace_id,
            logical_run_key=logical_key,
            initiating_role="AI_SYSTEM",
            workflow_track="OFFICER_COPILOT",
            grievance_id=transition.grievance_id,
            orchestration_version="nyay-e07-v1",
            policy_version=policy_version,
        )
        if not (
            run.trace_id == trace_id
            and run.logical_run_key == logical_key
            and run.actor_type == "AI_SYSTEM"
            and run.initiating_role == "AI_SYSTEM"
            and run.workflow_track == "OFFICER_COPILOT"
            and run.grievance_id == transition.grievance_id
            and run.orchestration_version == "nyay-e07-v1"
            and run.policy_version == policy_version
        ):
            raise EscalationAtomicWriteError(
                "Existing E07 audit run contains different metadata."
            )

        event = _build_sanitized_event(
            run_id=run.id,
            event_key=f"e07-transition-{digest[:32]}",
            event_type="POLICY_EVALUATED",
            action="e07_escalation_transition",
            outcome="COMPLETED",
            reason_code=transition.reason_code.value,
            policy_rule_codes=(
                f"E07_STAGE_{transition.to_stage.value}",
                f"E07_RULE_{transition.escalation_rule.value}",
                "E07_POLICY_PROVENANCE_RECORDED",
            ),
            extra_evidence_codes=(
                "E07_TRANSITION_METADATA_ONLY",
                "EVIDENCE_NOT_INCLUDED",
            ),
            fallback_used=transition.manual_assignment_required,
            human_review_required=True,
        )
        audit_event, _created = self._audit.append_event(event)
        if not self._same_audit_event(audit_event, event):
            raise EscalationAtomicWriteError(
                "Existing E07 audit event contains different metadata."
            )

    @staticmethod
    def _same_audit_event(
        record: AuditEventRecord,
        event: NewAuditEvent,
    ) -> bool:
        return all(
            getattr(record, field) == getattr(event, field)
            for field in (
                "run_id",
                "event_key",
                "event_type",
                "action",
                "outcome",
                "agent_id",
                "reason_code",
                "policy_rule_codes",
                "evidence_count",
                "evidence_summary_codes",
                "confidence",
                "fallback_used",
                "human_review_required",
                "abstained",
                "duration_ms",
                "model_name",
                "model_version",
                "input_token_count",
                "output_token_count",
            )
        ) and record.actor_type == "AI_SYSTEM"

    @staticmethod
    def _same_time(left, right) -> bool:
        if left is None or right is None:
            return left is right
        if left.tzinfo is None and right.tzinfo is not None:
            return left == right.replace(tzinfo=None)
        if right.tzinfo is None and left.tzinfo is not None:
            return left.replace(tzinfo=None) == right
        return left == right

    @staticmethod
    def _opaque(namespace: str, raw_value: str) -> str:
        digest = sha256(f"{namespace}:{raw_value}".encode("utf-8")).hexdigest()
        return f"{namespace}-{digest[:24]}"
