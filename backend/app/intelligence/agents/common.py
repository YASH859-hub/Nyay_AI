"""Shared non-PII AI_SYSTEM trace and scope helpers for LangGraph agent nodes."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from ..orchestration.contracts import AgentId, CallerScope, RedactedTraceEntry
from ..orchestration.redaction import redact_text
from ..orchestration.state import NyaySaathiGraphState


def next_step_index(state: NyaySaathiGraphState) -> int:
    return len(state.get("trace") or ()) + 1


def resolve_caller_scope(
    state: NyaySaathiGraphState,
    agent_id: AgentId,
) -> CallerScope:
    raw = state.get("caller_scope")
    if not raw:
        raise ValueError("Server-derived caller_scope is required for LangGraph execution.")
    scope = CallerScope.model_validate(raw)
    return scope.with_agent(agent_id)


def make_trace_entry(
    state: NyaySaathiGraphState,
    *,
    agent_id: AgentId,
    action: str,
    outcome: str,
    summary: str,
    abstained: bool = False,
    policy_rules: tuple[str, ...] = (),
    evidence_refs: tuple[str, ...] = (),
) -> dict[str, Any]:
    entry = RedactedTraceEntry(
        step_index=next_step_index(state),
        agent_id=agent_id,
        action=action,
        outcome=outcome,  # type: ignore[arg-type]
        abstained=abstained,
        policy_rules=policy_rules,
        evidence_refs=evidence_refs,
        summary_redacted=redact_text(summary)[:300] or "step_completed",
        trace_id=str(state.get("trace_id") or "trace-unset"),
        timestamp_utc=datetime.now(UTC),
    )
    return entry.model_dump(mode="json")
