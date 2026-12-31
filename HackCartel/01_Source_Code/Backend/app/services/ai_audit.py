"""Application service for mandatory, append-only AI_SYSTEM audit persistence."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import contextmanager
from typing import Any, Protocol
import uuid

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from ..core.config import Settings, get_settings
from ..database.session import get_session_factory
from ..intelligence.observability.privacy import (
    ORCHESTRATION_VERSION,
    POLICY_VERSION,
    normalize_agent_id,
    normalize_event_type,
    normalize_initiating_role,
    normalize_outcome,
    normalize_workflow_track,
    project_evidence_summary_codes,
    sanitize_action,
    sanitize_code_list,
    sanitize_confidence,
    sanitize_event_key,
    sanitize_logical_run_key,
    sanitize_model_token,
    sanitize_non_negative_int,
    sanitize_reason_code,
    sanitize_trace_id,
)
from ..repositories.ai_audit import (
    AIAuditRepository,
    AuditEventRecord,
    AuditRunRecord,
    InMemoryAIAuditStore,
    NewAuditEvent,
)
from .exceptions import ServiceUnavailableError


class AIAuditPersistenceError(ServiceUnavailableError):
    """Sanitized fail-closed error raised when mandatory AI_SYSTEM audit persistence fails."""

    def __init__(
        self,
        message: str = "Mandatory AI_SYSTEM audit persistence is currently unavailable.",
    ) -> None:
        super().__init__(message)


class AIAuditServiceProtocol(Protocol):
    """Contract implemented by PostgreSQL, in-memory, and rollout-disabled NoOp audit services."""

    @property
    def enabled(self) -> bool: ...

    def start_run(
        self,
        *,
        trace_id: str,
        initiating_role: str,
        workflow_track: str,
        logical_run_key: str | None = None,
        grievance_id: uuid.UUID | str | None = None,
        run_id: uuid.UUID | None = None,
        orchestration_version: str = ORCHESTRATION_VERSION,
        policy_version: str = POLICY_VERSION,
    ) -> AuditRunRecord | None: ...

    def record_agent_event(
        self,
        *,
        run_id: uuid.UUID,
        event_key: str,
        agent_id: str,
        action: str,
        outcome: str,
        event_type: str = "AGENT_COMPLETED",
        reason_code: str | None = None,
        policy_rule_codes: tuple[str, ...] = (),
        evidence_refs: tuple[str, ...] = (),
        confidence: float | None = None,
        fallback_used: bool = False,
        human_review_required: bool = True,
        abstained: bool = False,
        duration_ms: int | None = None,
        model_name: str | None = None,
        model_version: str | None = None,
        input_token_count: int | None = None,
        output_token_count: int | None = None,
    ) -> AuditEventRecord | None: ...

    def record_policy_event(
        self,
        *,
        run_id: uuid.UUID,
        event_key: str,
        action: str,
        outcome: str,
        policy_rule_codes: tuple[str, ...] = (),
        reason_code: str | None = None,
        human_review_required: bool = True,
        duration_ms: int | None = None,
    ) -> AuditEventRecord | None: ...

    def record_confirmation_event(
        self,
        *,
        run_id: uuid.UUID,
        event_key: str,
        event_type: str,
        action: str,
        outcome: str,
        reason_code: str | None = None,
        policy_rule_codes: tuple[str, ...] = (),
        human_review_required: bool = True,
    ) -> AuditEventRecord | None: ...

    def record_denial(
        self,
        *,
        run_id: uuid.UUID,
        event_key: str,
        action: str,
        reason_code: str,
        agent_id: str | None = None,
        policy_rule_codes: tuple[str, ...] = (),
    ) -> AuditEventRecord | None: ...

    def pause_run(
        self,
        *,
        run_id: uuid.UUID,
        event_key: str,
        reason_code: str,
        requires_clarification: bool = False,
        human_review_required: bool = True,
    ) -> AuditEventRecord | None: ...

    def resume_run(
        self,
        *,
        run_id: uuid.UUID,
        event_key: str,
        reason_code: str = "CITIZEN_CONFIRMATION_RESUME",
    ) -> AuditEventRecord | None: ...

    def complete_run(
        self,
        *,
        run_id: uuid.UUID,
        event_key: str,
        outcome: str = "COMPLETED",
        reason_code: str | None = None,
        human_review_required: bool = True,
        duration_ms: int | None = None,
    ) -> AuditEventRecord | None: ...

    def fail_run(
        self,
        *,
        run_id: uuid.UUID,
        event_key: str,
        reason_code: str,
        agent_id: str | None = None,
        duration_ms: int | None = None,
    ) -> AuditEventRecord | None: ...

    def list_events(self, run_id: uuid.UUID) -> tuple[AuditEventRecord, ...]: ...


def _parse_optional_uuid(value: uuid.UUID | str | None) -> uuid.UUID | None:
    if value is None:
        return None
    if isinstance(value, uuid.UUID):
        return value
    cleaned = str(value).strip()
    if not cleaned:
        return None
    try:
        return uuid.UUID(cleaned)
    except ValueError:
        return None


def _build_sanitized_event(
    *,
    run_id: uuid.UUID,
    event_key: str,
    event_type: str,
    action: str,
    outcome: str,
    agent_id: str | None = None,
    reason_code: str | None = None,
    policy_rule_codes: tuple[str, ...] = (),
    evidence_refs: tuple[str, ...] = (),
    extra_evidence_codes: tuple[str, ...] = (),
    confidence: float | None = None,
    fallback_used: bool = False,
    human_review_required: bool = True,
    abstained: bool = False,
    duration_ms: int | None = None,
    model_name: str | None = None,
    model_version: str | None = None,
    input_token_count: int | None = None,
    output_token_count: int | None = None,
) -> NewAuditEvent:
    ev_count, ev_codes = project_evidence_summary_codes(
        evidence_refs,
        abstained=bool(abstained),
        extra_codes=extra_evidence_codes,
        for_langfuse=False,
    )
    return NewAuditEvent(
        run_id=run_id,
        event_key=sanitize_event_key(event_key),
        event_type=normalize_event_type(event_type),
        action=sanitize_action(action),
        outcome=normalize_outcome(outcome),
        agent_id=normalize_agent_id(agent_id),
        reason_code=sanitize_reason_code(reason_code),
        policy_rule_codes=sanitize_code_list(policy_rule_codes, max_items=32),
        evidence_count=ev_count,
        evidence_summary_codes=ev_codes,
        confidence=sanitize_confidence(confidence),
        fallback_used=bool(fallback_used),
        human_review_required=bool(human_review_required),
        abstained=bool(abstained),
        duration_ms=sanitize_non_negative_int(duration_ms),
        model_name=sanitize_model_token(model_name),
        model_version=sanitize_model_token(model_version),
        input_token_count=sanitize_non_negative_int(input_token_count),
        output_token_count=sanitize_non_negative_int(output_token_count),
    )


class AIAuditService:
    """Short-transaction mandatory AI_SYSTEM audit service backed by PostgreSQL or in-memory store.

    Every write opens a short-lived DB session, commits, and closes immediately so no
    PostgreSQL connection is ever held open across LLM inference, Sarvam speech,
    Langfuse export, or human confirmation waits.
    """

    def __init__(
        self,
        *,
        session_factory: Callable[[], Session] | None = None,
        memory_store: InMemoryAIAuditStore | None = None,
        fail_closed: bool = True,
    ) -> None:
        self._session_factory = session_factory
        self._memory_store = memory_store
        self._fail_closed = bool(fail_closed)
        if self._session_factory is None and self._memory_store is None:
            self._session_factory = get_session_factory()

    @property
    def enabled(self) -> bool:
        return True

    @property
    def memory_store(self) -> InMemoryAIAuditStore | None:
        return self._memory_store

    @contextmanager
    def _short_write_repo(self):
        assert self._session_factory is not None
        session = self._session_factory()
        try:
            yield AIAuditRepository(session)
            session.commit()
        except BaseException:
            session.rollback()
            raise
        finally:
            session.close()

    def _run_write(self, fn: Callable[[Any], Any]) -> Any:
        try:
            if self._memory_store is not None:
                return fn(self._memory_store)
            with self._short_write_repo() as repo:
                return fn(repo)
        except AIAuditPersistenceError:
            raise
        except (SQLAlchemyError, RuntimeError, ValueError, KeyError, OSError) as exc:
            if self._fail_closed:
                raise AIAuditPersistenceError() from exc
            return None

    def start_run(
        self,
        *,
        trace_id: str,
        initiating_role: str,
        workflow_track: str,
        logical_run_key: str | None = None,
        grievance_id: uuid.UUID | str | None = None,
        run_id: uuid.UUID | None = None,
        orchestration_version: str = ORCHESTRATION_VERSION,
        policy_version: str = POLICY_VERSION,
    ) -> AuditRunRecord:
        safe_trace = sanitize_trace_id(trace_id)
        safe_logical_key = sanitize_logical_run_key(logical_run_key)
        safe_role = normalize_initiating_role(initiating_role)
        safe_track = normalize_workflow_track(workflow_track)
        parsed_gid = _parse_optional_uuid(grievance_id)
        orch_ver = (orchestration_version or ORCHESTRATION_VERSION).strip()[:64] or ORCHESTRATION_VERSION
        pol_ver = (policy_version or POLICY_VERSION).strip()[:64] or POLICY_VERSION

        def _op(repo: Any) -> AuditRunRecord:
            run_rec, created = repo.create_or_get_run(
                run_id=run_id,
                trace_id=safe_trace,
                logical_run_key=safe_logical_key,
                initiating_role=safe_role,
                workflow_track=safe_track,
                grievance_id=parsed_gid,
                orchestration_version=orch_ver,
                policy_version=pol_ver,
            )
            if created:
                repo.append_event(
                    _build_sanitized_event(
                        run_id=run_rec.id,
                        event_key="lifecycle:run_started",
                        event_type="RUN_STARTED",
                        action="workflow_start",
                        outcome="STARTED",
                        reason_code=safe_track,
                        human_review_required=True,
                    )
                )
            return run_rec

        return self._run_write(_op)

    def _append_sanitized(self, new_event: NewAuditEvent) -> AuditEventRecord:
        def _op(repo: Any) -> AuditEventRecord:
            rec, _ = repo.append_event(new_event)
            return rec

        return self._run_write(_op)

    def record_agent_event(
        self,
        *,
        run_id: uuid.UUID,
        event_key: str,
        agent_id: str,
        action: str,
        outcome: str,
        event_type: str = "AGENT_COMPLETED",
        reason_code: str | None = None,
        policy_rule_codes: tuple[str, ...] = (),
        evidence_refs: tuple[str, ...] = (),
        confidence: float | None = None,
        fallback_used: bool = False,
        human_review_required: bool = True,
        abstained: bool = False,
        duration_ms: int | None = None,
        model_name: str | None = None,
        model_version: str | None = None,
        input_token_count: int | None = None,
        output_token_count: int | None = None,
    ) -> AuditEventRecord:
        ev = _build_sanitized_event(
            run_id=run_id,
            event_key=event_key,
            event_type=event_type,
            action=action,
            outcome=outcome,
            agent_id=agent_id,
            reason_code=reason_code,
            policy_rule_codes=policy_rule_codes,
            evidence_refs=evidence_refs,
            confidence=confidence,
            fallback_used=fallback_used,
            human_review_required=human_review_required,
            abstained=abstained,
            duration_ms=duration_ms,
            model_name=model_name,
            model_version=model_version,
            input_token_count=input_token_count,
            output_token_count=output_token_count,
        )
        return self._append_sanitized(ev)

    def record_policy_event(
        self,
        *,
        run_id: uuid.UUID,
        event_key: str,
        action: str,
        outcome: str,
        policy_rule_codes: tuple[str, ...] = (),
        reason_code: str | None = None,
        human_review_required: bool = True,
        duration_ms: int | None = None,
    ) -> AuditEventRecord:
        ev = _build_sanitized_event(
            run_id=run_id,
            event_key=event_key,
            event_type="POLICY_EVALUATED",
            action=action,
            outcome=outcome,
            agent_id="A02",
            reason_code=reason_code,
            policy_rule_codes=policy_rule_codes,
            human_review_required=human_review_required,
            duration_ms=duration_ms,
        )
        return self._append_sanitized(ev)

    def record_confirmation_event(
        self,
        *,
        run_id: uuid.UUID,
        event_key: str,
        event_type: str,
        action: str,
        outcome: str,
        reason_code: str | None = None,
        policy_rule_codes: tuple[str, ...] = (),
        human_review_required: bool = True,
    ) -> AuditEventRecord:
        ev = _build_sanitized_event(
            run_id=run_id,
            event_key=event_key,
            event_type=event_type,
            action=action,
            outcome=outcome,
            agent_id="A01",
            reason_code=reason_code,
            policy_rule_codes=policy_rule_codes,
            human_review_required=human_review_required,
        )
        return self._append_sanitized(ev)

    def record_denial(
        self,
        *,
        run_id: uuid.UUID,
        event_key: str,
        action: str,
        reason_code: str,
        agent_id: str | None = None,
        policy_rule_codes: tuple[str, ...] = (),
    ) -> AuditEventRecord:
        ev = _build_sanitized_event(
            run_id=run_id,
            event_key=event_key,
            event_type="AUTHORIZATION_DENIED",
            action=action,
            outcome="DENIED",
            agent_id=agent_id,
            reason_code=reason_code,
            policy_rule_codes=policy_rule_codes,
            human_review_required=True,
        )
        return self._append_sanitized(ev)

    def pause_run(
        self,
        *,
        run_id: uuid.UUID,
        event_key: str,
        reason_code: str,
        requires_clarification: bool = False,
        human_review_required: bool = True,
    ) -> AuditEventRecord:
        ev = _build_sanitized_event(
            run_id=run_id,
            event_key=event_key,
            event_type="RUN_PAUSED",
            action="workflow_pause",
            outcome="CLARIFICATION_REQUIRED" if requires_clarification else "PAUSED",
            reason_code=reason_code,
            human_review_required=human_review_required,
        )
        return self._append_sanitized(ev)

    def resume_run(
        self,
        *,
        run_id: uuid.UUID,
        event_key: str,
        reason_code: str = "CITIZEN_CONFIRMATION_RESUME",
    ) -> AuditEventRecord:
        ev = _build_sanitized_event(
            run_id=run_id,
            event_key=event_key,
            event_type="RUN_RESUMED",
            action="workflow_resume",
            outcome="RESUMED",
            reason_code=reason_code,
            human_review_required=True,
        )
        return self._append_sanitized(ev)

    def complete_run(
        self,
        *,
        run_id: uuid.UUID,
        event_key: str,
        outcome: str = "COMPLETED",
        reason_code: str | None = None,
        human_review_required: bool = True,
        duration_ms: int | None = None,
    ) -> AuditEventRecord:
        ev = _build_sanitized_event(
            run_id=run_id,
            event_key=event_key,
            event_type="RUN_COMPLETED",
            action="workflow_complete",
            outcome=outcome,
            reason_code=reason_code,
            human_review_required=human_review_required,
            duration_ms=duration_ms,
        )
        return self._append_sanitized(ev)

    def fail_run(
        self,
        *,
        run_id: uuid.UUID,
        event_key: str,
        reason_code: str,
        agent_id: str | None = None,
        duration_ms: int | None = None,
    ) -> AuditEventRecord:
        ev = _build_sanitized_event(
            run_id=run_id,
            event_key=event_key,
            event_type="RUN_FAILED",
            action="workflow_fail",
            outcome="FAILED",
            agent_id=agent_id,
            reason_code=reason_code,
            human_review_required=True,
            duration_ms=duration_ms,
        )
        return self._append_sanitized(ev)

    def list_events(self, run_id: uuid.UUID) -> tuple[AuditEventRecord, ...]:
        if self._memory_store is not None:
            return self._memory_store.list_events_for_run(run_id)
        assert self._session_factory is not None
        session = self._session_factory()
        try:
            return AIAuditRepository(session).list_events_for_run(run_id)
        finally:
            session.close()


class NoOpAIAuditService:
    """Safe rollout adapter used when AI_AUDIT_ENABLED=false (zero DB queries)."""

    @property
    def enabled(self) -> bool:
        return False

    def start_run(self, **kwargs: Any) -> None:
        return None

    def record_agent_event(self, **kwargs: Any) -> None:
        return None

    def record_policy_event(self, **kwargs: Any) -> None:
        return None

    def record_confirmation_event(self, **kwargs: Any) -> None:
        return None

    def record_denial(self, **kwargs: Any) -> None:
        return None

    def pause_run(self, **kwargs: Any) -> None:
        return None

    def resume_run(self, **kwargs: Any) -> None:
        return None

    def complete_run(self, **kwargs: Any) -> None:
        return None

    def fail_run(self, **kwargs: Any) -> None:
        return None

    def list_events(self, run_id: uuid.UUID) -> tuple[AuditEventRecord, ...]:
        return ()


def build_ai_audit_service(
    settings: Settings | None = None,
    *,
    session_factory: Callable[[], Session] | None = None,
) -> AIAuditServiceProtocol:
    """Return active PostgreSQL AIAuditService when enabled, else safe NoOpAIAuditService."""
    cfg = settings or get_settings()
    if not cfg.ai_audit_enabled:
        return NoOpAIAuditService()
    return AIAuditService(session_factory=session_factory, fail_closed=True)
