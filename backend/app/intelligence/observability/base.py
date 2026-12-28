"""Observability abstraction for Nyay Saathi AI orchestration (NoOp, InMemory, Langfuse)."""

from __future__ import annotations

from dataclasses import dataclass, field
import time
from typing import Any, Protocol


@dataclass
class TraceHandle:
    """Opaque handle representing one active observability trace span."""

    trace_id: str
    logical_run_ref: str | None = None
    workflow_track: str = "INTAKE_DRAFT"
    started_monotonic: float = field(default_factory=time.monotonic)
    native_span: Any = None
    native_trace_id: str | None = None
    closed: bool = False


@dataclass
class ObservationHandle:
    """Opaque handle representing one active agent or step observation."""

    trace_handle: TraceHandle
    name: str
    agent_id: str | None = None
    started_monotonic: float = field(default_factory=time.monotonic)
    native_span: Any = None
    closed: bool = False


@dataclass(frozen=True)
class ModelGenerationMetrics:
    """Genuine observed metrics from an LLM invocation (None when unavailable; never invented)."""

    model_name: str | None = None
    model_version: str | None = None
    duration_ms: int | None = None
    input_token_count: int | None = None
    output_token_count: int | None = None
    fallback_used: bool = False
    reason_code: str | None = None


class AIObservabilityPort(Protocol):
    """Fail-open telemetry port decoupled from LangGraph and database audit persistence."""

    @property
    def enabled(self) -> bool: ...

    def start_trace(
        self,
        *,
        trace_id: str,
        workflow_track: str,
        initiating_role: str,
        logical_run_key: str | None = None,
        grievance_id: str | None = None,
        orchestration_version: str | None = None,
        policy_version: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> TraceHandle: ...

    def start_agent_observation(
        self,
        trace_handle: TraceHandle,
        *,
        agent_id: str,
        action: str,
        metadata: dict[str, Any] | None = None,
    ) -> ObservationHandle: ...

    def finish_agent_observation(
        self,
        observation: ObservationHandle,
        *,
        outcome: str,
        reason_code: str | None = None,
        policy_rule_codes: tuple[str, ...] = (),
        evidence_refs: tuple[str, ...] = (),
        confidence: float | None = None,
        fallback_used: bool = False,
        human_review_required: bool = True,
        abstained: bool = False,
        duration_ms: int | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> None: ...

    def record_model_generation(
        self,
        trace_handle: TraceHandle,
        *,
        agent_id: str,
        action: str,
        metrics: ModelGenerationMetrics,
        outcome: str = "OK",
        parent_observation: ObservationHandle | None = None,
    ) -> None: ...

    def record_fallback(
        self,
        trace_handle: TraceHandle,
        *,
        agent_id: str,
        action: str,
        reason_code: str,
        model_name: str | None = None,
    ) -> None: ...

    def record_failure(
        self,
        trace_handle: TraceHandle,
        *,
        reason_code: str,
        agent_id: str | None = None,
        action: str = "workflow_error",
    ) -> None: ...

    def finish_trace(
        self,
        trace_handle: TraceHandle,
        *,
        status: str,
        submission_ready: bool = False,
        human_review_required: bool = True,
        reason_code: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> None: ...

    def flush(self) -> None: ...

    def shutdown(self) -> None: ...
