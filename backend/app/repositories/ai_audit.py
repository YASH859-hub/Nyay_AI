"""Repository for append-only AI_SYSTEM execution runs and events."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
import threading
from typing import Any
import uuid

from sqlalchemy import asc, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from ..models.ai_audit import AIExecutionEvent, AIExecutionRun


@dataclass(frozen=True)
class AuditRunRecord:
    """Immutable view of an AI_SYSTEM execution run."""

    id: uuid.UUID
    trace_id: str
    logical_run_key: str | None
    actor_type: str
    initiating_role: str
    workflow_track: str
    grievance_id: uuid.UUID | None
    orchestration_version: str
    policy_version: str
    started_at: datetime


@dataclass(frozen=True)
class AuditEventRecord:
    """Immutable view of an AI_SYSTEM execution event."""

    id: uuid.UUID
    run_id: uuid.UUID
    event_key: str
    sequence_number: int
    actor_type: str
    agent_id: str | None
    event_type: str
    action: str
    outcome: str
    reason_code: str | None
    policy_rule_codes: tuple[str, ...]
    evidence_count: int
    evidence_summary_codes: tuple[str, ...]
    confidence: float | None
    fallback_used: bool
    human_review_required: bool
    abstained: bool
    duration_ms: int | None
    model_name: str | None
    model_version: str | None
    input_token_count: int | None
    output_token_count: int | None
    created_at: datetime


@dataclass(frozen=True)
class NewAuditEvent:
    """Typed, pre-sanitized event payload for append-only insertion."""

    run_id: uuid.UUID
    event_key: str
    event_type: str
    action: str
    outcome: str
    agent_id: str | None = None
    reason_code: str | None = None
    policy_rule_codes: tuple[str, ...] = ()
    evidence_count: int = 0
    evidence_summary_codes: tuple[str, ...] = ()
    confidence: float | None = None
    fallback_used: bool = False
    human_review_required: bool = True
    abstained: bool = False
    duration_ms: int | None = None
    model_name: str | None = None
    model_version: str | None = None
    input_token_count: int | None = None
    output_token_count: int | None = None


def _run_to_record(row: AIExecutionRun) -> AuditRunRecord:
    return AuditRunRecord(
        id=row.id,
        trace_id=row.trace_id,
        logical_run_key=row.logical_run_key,
        actor_type=row.actor_type,
        initiating_role=row.initiating_role,
        workflow_track=row.workflow_track,
        grievance_id=row.grievance_id,
        orchestration_version=row.orchestration_version,
        policy_version=row.policy_version,
        started_at=row.started_at,
    )


def _event_to_record(row: AIExecutionEvent) -> AuditEventRecord:
    return AuditEventRecord(
        id=row.id,
        run_id=row.run_id,
        event_key=row.event_key,
        sequence_number=int(row.sequence_number),
        actor_type=row.actor_type,
        agent_id=row.agent_id,
        event_type=row.event_type,
        action=row.action,
        outcome=row.outcome,
        reason_code=row.reason_code,
        policy_rule_codes=tuple(row.policy_rule_codes or ()),
        evidence_count=int(row.evidence_count),
        evidence_summary_codes=tuple(row.evidence_summary_codes or ()),
        confidence=float(row.confidence) if row.confidence is not None else None,
        fallback_used=bool(row.fallback_used),
        human_review_required=bool(row.human_review_required),
        abstained=bool(row.abstained),
        duration_ms=int(row.duration_ms) if row.duration_ms is not None else None,
        model_name=row.model_name,
        model_version=row.model_version,
        input_token_count=(
            int(row.input_token_count) if row.input_token_count is not None else None
        ),
        output_token_count=(
            int(row.output_token_count) if row.output_token_count is not None else None
        ),
        created_at=row.created_at,
    )


class AIAuditRepository:
    """PostgreSQL append-only repository for `app.ai_execution_runs` and `app.ai_execution_events`."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def create_or_get_run(
        self,
        *,
        run_id: uuid.UUID | None,
        trace_id: str,
        logical_run_key: str | None,
        initiating_role: str,
        workflow_track: str,
        grievance_id: uuid.UUID | None,
        orchestration_version: str,
        policy_version: str,
    ) -> tuple[AuditRunRecord, bool]:
        """Insert a run idempotently by logical_run_key/trace_id; return (record, created)."""
        if logical_run_key is not None:
            existing = self.get_run_by_logical_key(logical_run_key)
            if existing is not None:
                return existing, False

        existing_by_trace = self.get_run_by_trace_id(trace_id)
        if existing_by_trace is not None:
            return existing_by_trace, False

        assigned_id = run_id or uuid.uuid4()
        stmt = (
            pg_insert(AIExecutionRun)
            .values(
                id=assigned_id,
                trace_id=trace_id,
                logical_run_key=logical_run_key,
                actor_type="AI_SYSTEM",
                initiating_role=initiating_role,
                workflow_track=workflow_track,
                grievance_id=grievance_id,
                orchestration_version=orchestration_version,
                policy_version=policy_version,
            )
            .on_conflict_do_nothing()
            .returning(AIExecutionRun)
        )
        inserted = self._session.scalars(stmt).first()
        if inserted is not None:
            return _run_to_record(inserted), True

        # Concurrent writer won the unique conflict — re-fetch deterministically.
        if logical_run_key is not None:
            existing = self.get_run_by_logical_key(logical_run_key)
            if existing is not None:
                return existing, False
        existing_by_trace = self.get_run_by_trace_id(trace_id)
        if existing_by_trace is not None:
            return existing_by_trace, False
        existing_by_id = self.get_run_by_id(assigned_id)
        if existing_by_id is not None:
            return existing_by_id, False
        raise RuntimeError("Failed to create or retrieve AI_SYSTEM audit run.")

    def append_event(self, event: NewAuditEvent) -> tuple[AuditEventRecord, bool]:
        """Append one event idempotently by (run_id, event_key).

        Passes `sequence_number=None` so PostgreSQL's BEFORE INSERT trigger assigns
        a concurrency-safe gapless per-run sequence under pg_advisory_xact_lock.
        """
        stmt = (
            pg_insert(AIExecutionEvent)
            .values(
                id=uuid.uuid4(),
                run_id=event.run_id,
                event_key=event.event_key,
                sequence_number=None,
                actor_type="AI_SYSTEM",
                agent_id=event.agent_id,
                event_type=event.event_type,
                action=event.action,
                outcome=event.outcome,
                reason_code=event.reason_code,
                policy_rule_codes=list(event.policy_rule_codes),
                evidence_count=int(event.evidence_count),
                evidence_summary_codes=list(event.evidence_summary_codes),
                confidence=event.confidence,
                fallback_used=bool(event.fallback_used),
                human_review_required=bool(event.human_review_required),
                abstained=bool(event.abstained),
                duration_ms=event.duration_ms,
                model_name=event.model_name,
                model_version=event.model_version,
                input_token_count=event.input_token_count,
                output_token_count=event.output_token_count,
            )
            .on_conflict_do_nothing(
                constraint="ai_execution_events_run_event_key_key"
            )
            .returning(AIExecutionEvent)
        )
        inserted = self._session.scalars(stmt).first()
        if inserted is not None:
            return _event_to_record(inserted), True

        existing = self._session.scalars(
            select(AIExecutionEvent).where(
                AIExecutionEvent.run_id == event.run_id,
                AIExecutionEvent.event_key == event.event_key,
            )
        ).first()
        if existing is None:
            raise RuntimeError("Failed to insert or resolve duplicate AI_SYSTEM audit event.")
        return _event_to_record(existing), False

    def get_run_by_id(self, run_id: uuid.UUID) -> AuditRunRecord | None:
        row = self._session.get(AIExecutionRun, run_id)
        return _run_to_record(row) if row is not None else None

    def get_run_by_trace_id(self, trace_id: str) -> AuditRunRecord | None:
        row = self._session.scalars(
            select(AIExecutionRun).where(AIExecutionRun.trace_id == trace_id)
        ).first()
        return _run_to_record(row) if row is not None else None

    def get_run_by_logical_key(self, logical_run_key: str) -> AuditRunRecord | None:
        row = self._session.scalars(
            select(AIExecutionRun).where(
                AIExecutionRun.logical_run_key == logical_run_key
            )
        ).first()
        return _run_to_record(row) if row is not None else None

    def list_events_for_run(self, run_id: uuid.UUID) -> tuple[AuditEventRecord, ...]:
        rows = self._session.scalars(
            select(AIExecutionEvent)
            .where(AIExecutionEvent.run_id == run_id)
            .order_by(asc(AIExecutionEvent.sequence_number), asc(AIExecutionEvent.created_at))
        ).all()
        return tuple(_event_to_record(r) for r in rows)

    def audit_tables_present(self) -> bool:
        result = self._session.execute(
            text(
                "SELECT pg_catalog.to_regclass('app.ai_execution_runs') IS NOT NULL "
                "AND pg_catalog.to_regclass('app.ai_execution_events') IS NOT NULL"
            )
        ).scalar_one()
        return bool(result)


class InMemoryAIAuditStore:
    """Thread-safe append-only in-memory store mirroring Migration 012 semantics for offline tests."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._runs: dict[uuid.UUID, AuditRunRecord] = {}
        self._by_trace_id: dict[str, uuid.UUID] = {}
        self._by_logical_key: dict[str, uuid.UUID] = {}
        self._events_by_run: dict[uuid.UUID, list[AuditEventRecord]] = {}
        self._event_keys_by_run: dict[uuid.UUID, dict[str, AuditEventRecord]] = {}

    def create_or_get_run(
        self,
        *,
        run_id: uuid.UUID | None,
        trace_id: str,
        logical_run_key: str | None,
        initiating_role: str,
        workflow_track: str,
        grievance_id: uuid.UUID | None,
        orchestration_version: str,
        policy_version: str,
    ) -> tuple[AuditRunRecord, bool]:
        with self._lock:
            if logical_run_key and logical_run_key in self._by_logical_key:
                return self._runs[self._by_logical_key[logical_run_key]], False
            if trace_id in self._by_trace_id:
                return self._runs[self._by_trace_id[trace_id]], False
            assigned = run_id or uuid.uuid4()
            if assigned in self._runs:
                return self._runs[assigned], False
            rec = AuditRunRecord(
                id=assigned,
                trace_id=trace_id,
                logical_run_key=logical_run_key,
                actor_type="AI_SYSTEM",
                initiating_role=initiating_role,
                workflow_track=workflow_track,
                grievance_id=grievance_id,
                orchestration_version=orchestration_version,
                policy_version=policy_version,
                started_at=datetime.now(UTC),
            )
            self._runs[assigned] = rec
            self._by_trace_id[trace_id] = assigned
            if logical_run_key:
                self._by_logical_key[logical_run_key] = assigned
            self._events_by_run[assigned] = []
            self._event_keys_by_run[assigned] = {}
            return rec, True

    def append_event(self, event: NewAuditEvent) -> tuple[AuditEventRecord, bool]:
        with self._lock:
            if event.run_id not in self._runs:
                raise KeyError(f"Unknown audit run_id: {event.run_id}")
            existing_map = self._event_keys_by_run[event.run_id]
            if event.event_key in existing_map:
                return existing_map[event.event_key], False
            seq = len(self._events_by_run[event.run_id]) + 1
            rec = AuditEventRecord(
                id=uuid.uuid4(),
                run_id=event.run_id,
                event_key=event.event_key,
                sequence_number=seq,
                actor_type="AI_SYSTEM",
                agent_id=event.agent_id,
                event_type=event.event_type,
                action=event.action,
                outcome=event.outcome,
                reason_code=event.reason_code,
                policy_rule_codes=tuple(event.policy_rule_codes),
                evidence_count=int(event.evidence_count),
                evidence_summary_codes=tuple(event.evidence_summary_codes),
                confidence=event.confidence,
                fallback_used=bool(event.fallback_used),
                human_review_required=bool(event.human_review_required),
                abstained=bool(event.abstained),
                duration_ms=event.duration_ms,
                model_name=event.model_name,
                model_version=event.model_version,
                input_token_count=event.input_token_count,
                output_token_count=event.output_token_count,
                created_at=datetime.now(UTC),
            )
            self._events_by_run[event.run_id].append(rec)
            existing_map[event.event_key] = rec
            return rec, True

    def get_run_by_id(self, run_id: uuid.UUID) -> AuditRunRecord | None:
        with self._lock:
            return self._runs.get(run_id)

    def get_run_by_trace_id(self, trace_id: str) -> AuditRunRecord | None:
        with self._lock:
            rid = self._by_trace_id.get(trace_id)
            return self._runs.get(rid) if rid else None

    def get_run_by_logical_key(self, logical_run_key: str) -> AuditRunRecord | None:
        with self._lock:
            rid = self._by_logical_key.get(logical_run_key)
            return self._runs.get(rid) if rid else None

    def list_runs(self) -> tuple[AuditRunRecord, ...]:
        with self._lock:
            return tuple(self._runs.values())

    def list_events_for_run(self, run_id: uuid.UUID) -> tuple[AuditEventRecord, ...]:
        with self._lock:
            return tuple(self._events_by_run.get(run_id, ()))

    def list_all_events(self) -> tuple[AuditEventRecord, ...]:
        with self._lock:
            out: list[AuditEventRecord] = []
            for evs in self._events_by_run.values():
                out.extend(evs)
            return tuple(out)
