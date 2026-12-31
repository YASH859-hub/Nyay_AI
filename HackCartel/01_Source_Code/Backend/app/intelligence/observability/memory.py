"""In-memory observability adapter applying identical Langfuse privacy projections for offline tests."""

from __future__ import annotations

import threading
import time
from typing import Any

from .base import ModelGenerationMetrics, ObservationHandle, TraceHandle
from .privacy import (
    AI_AUDIT_ACTOR_TYPE,
    ORCHESTRATION_VERSION,
    POLICY_VERSION,
    normalize_agent_id,
    normalize_initiating_role,
    normalize_outcome,
    normalize_workflow_track,
    opaque_correlation_id,
    project_evidence_summary_codes,
    project_langfuse_metadata,
    sanitize_action,
    sanitize_code_list,
    sanitize_confidence,
    sanitize_model_token,
    sanitize_non_negative_int,
    sanitize_reason_code,
    sanitize_trace_id,
)


class InMemoryObservabilityAdapter:
    """Thread-safe in-memory telemetry recorder using the exact allowlisted Langfuse projection."""

    def __init__(self, *, environment: str = "test") -> None:
        self._lock = threading.Lock()
        self._environment = environment
        self.traces: list[dict[str, Any]] = []
        self.observations: list[dict[str, Any]] = []
        self.generations: list[dict[str, Any]] = []
        self.fallbacks: list[dict[str, Any]] = []
        self.failures: list[dict[str, Any]] = []
        self.flush_count: int = 0
        self.shutdown_count: int = 0

    @property
    def enabled(self) -> bool:
        return True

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
        safe_trace = sanitize_trace_id(trace_id)
        logical_ref = opaque_correlation_id(logical_run_key, namespace="run")
        case_ref = opaque_correlation_id(grievance_id, namespace="case")
        raw_meta = {
            **(metadata or {}),
            "trace_id": safe_trace,
            "logical_run_ref": logical_ref,
            "case_ref_hash": case_ref,
            "actor_type": AI_AUDIT_ACTOR_TYPE,
            "initiating_role": normalize_initiating_role(initiating_role),
            "workflow_track": normalize_workflow_track(workflow_track),
            "orchestration_version": orchestration_version or ORCHESTRATION_VERSION,
            "policy_version": policy_version or POLICY_VERSION,
            "environment": self._environment,
        }
        projected = project_langfuse_metadata(raw_meta)
        record = {
            "trace_id": safe_trace,
            "name": f"nyay.{normalize_workflow_track(workflow_track).lower()}",
            "metadata": projected,
            "status": "STARTED",
            "closed": False,
        }
        with self._lock:
            self.traces.append(record)
        return TraceHandle(
            trace_id=safe_trace,
            logical_run_ref=logical_ref,
            workflow_track=normalize_workflow_track(workflow_track),
            native_span=record,
        )

    def start_agent_observation(
        self,
        trace_handle: TraceHandle,
        *,
        agent_id: str,
        action: str,
        metadata: dict[str, Any] | None = None,
    ) -> ObservationHandle:
        safe_agent = normalize_agent_id(agent_id) or "A01"
        safe_action = sanitize_action(action)
        projected = project_langfuse_metadata(
            {
                **(metadata or {}),
                "trace_id": trace_handle.trace_id,
                "logical_run_ref": trace_handle.logical_run_ref,
                "actor_type": AI_AUDIT_ACTOR_TYPE,
                "agent_id": safe_agent,
                "action": safe_action,
            }
        )
        record = {
            "trace_id": trace_handle.trace_id,
            "name": f"{safe_agent}.{safe_action}",
            "agent_id": safe_agent,
            "action": safe_action,
            "metadata": projected,
            "closed": False,
        }
        with self._lock:
            self.observations.append(record)
        return ObservationHandle(
            trace_handle=trace_handle,
            name=record["name"],
            agent_id=safe_agent,
            native_span=record,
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
        if observation.closed:
            return
        computed_ms = (
            sanitize_non_negative_int(duration_ms)
            if duration_ms is not None
            else max(0, int((time.monotonic() - observation.started_monotonic) * 1000))
        )
        ev_count, ev_codes = project_evidence_summary_codes(
            evidence_refs,
            abstained=abstained,
            for_langfuse=True,
        )
        projected = project_langfuse_metadata(
            {
                **(metadata or {}),
                "outcome": normalize_outcome(outcome),
                "reason_code": sanitize_reason_code(reason_code),
                "policy_rule_codes": list(sanitize_code_list(policy_rule_codes, forbid_uuids=True)),
                "evidence_count": ev_count,
                "evidence_summary_codes": list(ev_codes),
                "confidence": sanitize_confidence(confidence),
                "fallback_used": bool(fallback_used),
                "human_review_required": bool(human_review_required),
                "abstained": bool(abstained),
                "duration_ms": computed_ms,
            }
        )
        with self._lock:
            if isinstance(observation.native_span, dict):
                observation.native_span["metadata"].update(projected)
                observation.native_span["closed"] = True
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
        safe_agent = normalize_agent_id(agent_id) or "A01"
        safe_action = sanitize_action(action)
        projected = project_langfuse_metadata(
            {
                "trace_id": trace_handle.trace_id,
                "logical_run_ref": trace_handle.logical_run_ref,
                "actor_type": AI_AUDIT_ACTOR_TYPE,
                "agent_id": safe_agent,
                "action": safe_action,
                "outcome": normalize_outcome(outcome),
                "model_name": sanitize_model_token(metrics.model_name),
                "model_version": sanitize_model_token(metrics.model_version),
                "duration_ms": sanitize_non_negative_int(metrics.duration_ms),
                "input_token_count": sanitize_non_negative_int(metrics.input_token_count),
                "output_token_count": sanitize_non_negative_int(metrics.output_token_count),
                "fallback_used": bool(metrics.fallback_used),
                "reason_code": sanitize_reason_code(metrics.reason_code),
            }
        )
        with self._lock:
            self.generations.append(
                {
                    "trace_id": trace_handle.trace_id,
                    "name": f"{safe_agent}.llm.{safe_action}",
                    "metadata": projected,
                }
            )

    def record_fallback(
        self,
        trace_handle: TraceHandle,
        *,
        agent_id: str,
        action: str,
        reason_code: str,
        model_name: str | None = None,
    ) -> None:
        projected = project_langfuse_metadata(
            {
                "trace_id": trace_handle.trace_id,
                "logical_run_ref": trace_handle.logical_run_ref,
                "agent_id": normalize_agent_id(agent_id),
                "action": sanitize_action(action),
                "event_type": "MODEL_FALLBACK",
                "outcome": "FALLBACK",
                "reason_code": sanitize_reason_code(reason_code),
                "model_name": sanitize_model_token(model_name),
                "fallback_used": True,
            }
        )
        with self._lock:
            self.fallbacks.append({"trace_id": trace_handle.trace_id, "metadata": projected})

    def record_failure(
        self,
        trace_handle: TraceHandle,
        *,
        reason_code: str,
        agent_id: str | None = None,
        action: str = "workflow_error",
    ) -> None:
        projected = project_langfuse_metadata(
            {
                "trace_id": trace_handle.trace_id,
                "logical_run_ref": trace_handle.logical_run_ref,
                "agent_id": normalize_agent_id(agent_id),
                "action": sanitize_action(action),
                "event_type": "RUN_FAILED",
                "outcome": "FAILED",
                "reason_code": sanitize_reason_code(reason_code),
            }
        )
        with self._lock:
            self.failures.append({"trace_id": trace_handle.trace_id, "metadata": projected})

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
        if trace_handle.closed:
            return
        duration_ms = max(0, int((time.monotonic() - trace_handle.started_monotonic) * 1000))
        projected = project_langfuse_metadata(
            {
                **(metadata or {}),
                "status": status,
                "submission_ready": bool(submission_ready),
                "human_review_required": bool(human_review_required),
                "reason_code": sanitize_reason_code(reason_code),
                "duration_ms": duration_ms,
            }
        )
        with self._lock:
            if isinstance(trace_handle.native_span, dict):
                trace_handle.native_span["status"] = status
                trace_handle.native_span["metadata"].update(projected)
                trace_handle.native_span["closed"] = True
        trace_handle.closed = True

    def flush(self) -> None:
        with self._lock:
            self.flush_count += 1

    def shutdown(self) -> None:
        with self._lock:
            self.shutdown_count += 1
