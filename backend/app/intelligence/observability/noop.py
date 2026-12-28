"""Zero-I/O NoOp observability adapter used when Langfuse is disabled or unconfigured."""

from __future__ import annotations

from typing import Any

from .base import ModelGenerationMetrics, ObservationHandle, TraceHandle
from .privacy import opaque_correlation_id, sanitize_trace_id


class NoOpObservabilityAdapter:
    """Safe no-op implementation with zero network calls and zero SDK side effects."""

    @property
    def enabled(self) -> bool:
        return False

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
    ) -> TraceHandle:
        return TraceHandle(
            trace_id=sanitize_trace_id(trace_id),
            logical_run_ref=opaque_correlation_id(logical_run_key, namespace="run"),
            workflow_track=workflow_track,
        )

    def start_agent_observation(
        self,
        trace_handle: TraceHandle,
        *,
        agent_id: str,
        action: str,
        metadata: dict[str, Any] | None = None,
    ) -> ObservationHandle:
        return ObservationHandle(
            trace_handle=trace_handle,
            name=f"{agent_id}:{action}",
            agent_id=agent_id,
        )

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
    ) -> None:
        observation.closed = True

    def record_model_generation(
        self,
        trace_handle: TraceHandle,
        *,
        agent_id: str,
        action: str,
        metrics: ModelGenerationMetrics,
        outcome: str = "OK",
        parent_observation: ObservationHandle | None = None,
    ) -> None:
        return None

    def record_fallback(
        self,
        trace_handle: TraceHandle,
        *,
        agent_id: str,
        action: str,
        reason_code: str,
        model_name: str | None = None,
    ) -> None:
        return None

    def record_failure(
        self,
        trace_handle: TraceHandle,
        *,
        reason_code: str,
        agent_id: str | None = None,
        action: str = "workflow_error",
    ) -> None:
        return None

    def finish_trace(
        self,
        trace_handle: TraceHandle,
        *,
        status: str,
        submission_ready: bool = False,
        human_review_required: bool = True,
        reason_code: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        trace_handle.closed = True

    def flush(self) -> None:
        return None

    def shutdown(self) -> None:
        return None
