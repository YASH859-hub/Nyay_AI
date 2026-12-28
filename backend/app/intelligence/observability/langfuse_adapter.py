"""Fail-open Langfuse v5 SDK observability adapter with strict privacy allowlisting.

Key safety guarantees:
- Zero network calls on module import or when LANGFUSE_ENABLED=false.
- Uses an isolated OpenTelemetry TracerProvider (never mutates the global tracer provider).
- Never attaches unrestricted LangChain/LangGraph callback handlers.
- Sends ONLY strictly allowlisted metadata (never raw grievance text, prompts, model outputs,
  real user IDs, real grievance IDs, individual evidence references, credentials, or URLs).
- Every Langfuse SDK operation is fail-open so outages or bad config never break AI workflows
  or mandatory PostgreSQL AI_SYSTEM audit persistence.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any

from ...core.config import Settings, get_settings
from .base import AIObservabilityPort, ModelGenerationMetrics, ObservationHandle, TraceHandle
from .noop import NoOpObservabilityAdapter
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

logger = logging.getLogger(__name__)

_SINGLETON_LOCK = threading.Lock()
_OBSERVABILITY_INSTANCE: AIObservabilityPort | None = None
_OBSERVABILITY_FINGERPRINT: tuple[Any, ...] | None = None


def _settings_fingerprint(settings: Settings) -> tuple[Any, ...]:
    pub = settings.langfuse_public_key.get_secret_value().strip() if settings.langfuse_public_key else ""
    sec = settings.langfuse_secret_key.get_secret_value().strip() if settings.langfuse_secret_key else ""
    return (
        bool(settings.langfuse_enabled),
        bool(pub),
        bool(sec),
        settings.langfuse_base_url or "",
        settings.langfuse_environment,
        float(settings.langfuse_sample_rate),
        float(settings.langfuse_timeout_seconds),
        int(settings.langfuse_flush_at),
        float(settings.langfuse_flush_interval_seconds),
    )


class LangfuseObservabilityAdapter:
    """Official Langfuse SDK adapter emitting strictly sanitized, allowlisted observations."""

    def __init__(
        self,
        *,
        public_key: str,
        secret_key: str,
        base_url: str,
        environment: str = "development",
        sample_rate: float = 1.0,
        timeout_seconds: float = 5.0,
        flush_at: int = 20,
        flush_interval_seconds: float = 2.0,
        span_exporter: Any | None = None,
        otel_compression: str | None = None,
    ) -> None:
        self._environment = environment
        self._client: Any | None = None
        self._tracer_provider: Any | None = None
        self._enabled = False

        try:
            from langfuse import Langfuse
            from opentelemetry.sdk.trace import TracerProvider

            # Isolated provider: never alters global opentelemetry.trace.get_tracer_provider().
            self._tracer_provider = TracerProvider()
            init_kwargs: dict[str, Any] = {
                "public_key": public_key,
                "secret_key": secret_key,
                "base_url": base_url,
                "environment": environment,
                "sample_rate": float(sample_rate),
                "timeout": max(1, int(round(timeout_seconds))),
                "flush_at": int(flush_at),
                "flush_interval": float(flush_interval_seconds),
                "tracing_enabled": True,
                "tracer_provider": self._tracer_provider,
            }
            if span_exporter is not None:
                init_kwargs["span_exporter"] = span_exporter
            elif otel_compression is not None:
                init_kwargs["otel_compression"] = otel_compression

            self._client = Langfuse(**init_kwargs)
            self._enabled = True
        except Exception:
            logger.warning(
                "Langfuse observability initialization failed; continuing in fail-open NoOp mode."
            )
            self._client = None
            self._enabled = False

    @property
    def enabled(self) -> bool:
        return self._enabled and self._client is not None

    def _deterministic_trace_id(self, safe_trace_id: str) -> str | None:
        if self._client is None:
            return None
        try:
            return str(self._client.create_trace_id(seed=safe_trace_id))
        except Exception:
            return None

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
        norm_track = normalize_workflow_track(workflow_track)
        handle = TraceHandle(
            trace_id=safe_trace,
            logical_run_ref=logical_ref,
            workflow_track=norm_track,
        )
        if not self.enabled:
            return handle

        projected = project_langfuse_metadata(
            {
                **(metadata or {}),
                "trace_id": safe_trace,
                "logical_run_ref": logical_ref,
                "case_ref_hash": case_ref,
                "actor_type": AI_AUDIT_ACTOR_TYPE,
                "initiating_role": normalize_initiating_role(initiating_role),
                "workflow_track": norm_track,
                "orchestration_version": orchestration_version or ORCHESTRATION_VERSION,
                "policy_version": policy_version or POLICY_VERSION,
                "environment": self._environment,
            }
        )
        try:
            native_tid = self._deterministic_trace_id(logical_ref or safe_trace)
            trace_context = {"trace_id": native_tid} if native_tid else None
            span = self._client.start_observation(
                trace_context=trace_context,
                name=f"nyay.{norm_track.lower()}",
                as_type="chain",
                input=None,
                output=None,
                metadata=projected,
                version=orchestration_version or ORCHESTRATION_VERSION,
            )
            handle.native_span = span
            handle.native_trace_id = native_tid
        except Exception:
            logger.warning("Langfuse start_trace failed (fail-open).")
        return handle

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
        obs = ObservationHandle(
            trace_handle=trace_handle,
            name=f"{safe_agent}.{safe_action}",
            agent_id=safe_agent,
        )
        if not self.enabled:
            return obs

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
        try:
            parent = trace_handle.native_span
            if parent is not None:
                obs.native_span = parent.start_observation(
                    name=obs.name,
                    as_type="agent",
                    input=None,
                    output=None,
                    metadata=projected,
                )
            else:
                trace_context = (
                    {"trace_id": trace_handle.native_trace_id}
                    if trace_handle.native_trace_id
                    else None
                )
                obs.native_span = self._client.start_observation(
                    trace_context=trace_context,
                    name=obs.name,
                    as_type="agent",
                    input=None,
                    output=None,
                    metadata=projected,
                )
        except Exception:
            logger.warning("Langfuse start_agent_observation failed (fail-open).")
        return obs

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
        observation.closed = True
        if not self.enabled or observation.native_span is None:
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
        norm_outcome = normalize_outcome(outcome)
        safe_reason = sanitize_reason_code(reason_code)
        projected = project_langfuse_metadata(
            {
                **(metadata or {}),
                "outcome": norm_outcome,
                "reason_code": safe_reason,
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
        level = "WARNING" if (fallback_used or norm_outcome in {"DENIED", "VETOED", "ABSTAINED"}) else (
            "ERROR" if norm_outcome == "FAILED" else "DEFAULT"
        )
        try:
            observation.native_span.update(
                metadata=projected,
                level=level,
                status_message=safe_reason or norm_outcome,
            )
            observation.native_span.end()
        except Exception:
            logger.warning("Langfuse finish_agent_observation failed (fail-open).")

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
        if not self.enabled:
            return
        safe_agent = normalize_agent_id(agent_id) or "A01"
        safe_action = sanitize_action(action)
        safe_model = sanitize_model_token(metrics.model_name)
        safe_version = sanitize_model_token(metrics.model_version)
        in_tok = sanitize_non_negative_int(metrics.input_token_count)
        out_tok = sanitize_non_negative_int(metrics.output_token_count)
        dur_ms = sanitize_non_negative_int(metrics.duration_ms)
        safe_reason = sanitize_reason_code(metrics.reason_code)

        usage_details: dict[str, int] | None = None
        if in_tok is not None or out_tok is not None:
            usage_details = {}
            if in_tok is not None:
                usage_details["input"] = in_tok
            if out_tok is not None:
                usage_details["output"] = out_tok

        projected = project_langfuse_metadata(
            {
                "trace_id": trace_handle.trace_id,
                "logical_run_ref": trace_handle.logical_run_ref,
                "actor_type": AI_AUDIT_ACTOR_TYPE,
                "agent_id": safe_agent,
                "action": safe_action,
                "outcome": normalize_outcome(outcome),
                "model_name": safe_model,
                "model_version": safe_version,
                "duration_ms": dur_ms,
                "input_token_count": in_tok,
                "output_token_count": out_tok,
                "fallback_used": bool(metrics.fallback_used),
                "reason_code": safe_reason,
            }
        )
        try:
            parent_span = (
                parent_observation.native_span
                if parent_observation is not None and parent_observation.native_span is not None
                else trace_handle.native_span
            )
            gen_kwargs: dict[str, Any] = {
                "name": f"{safe_agent}.llm.{safe_action}",
                "as_type": "generation",
                "input": None,
                "output": None,
                "metadata": projected,
                "model": safe_model,
                "usage_details": usage_details,
                "level": "WARNING" if metrics.fallback_used else "DEFAULT",
                "status_message": safe_reason or normalize_outcome(outcome),
            }
            if parent_span is not None:
                gen = parent_span.start_observation(**gen_kwargs)
            else:
                trace_context = (
                    {"trace_id": trace_handle.native_trace_id}
                    if trace_handle.native_trace_id
                    else None
                )
                gen = self._client.start_observation(
                    trace_context=trace_context,
                    **gen_kwargs,
                )
            gen.end()
        except Exception:
            logger.warning("Langfuse record_model_generation failed (fail-open).")

    def record_fallback(
        self,
        trace_handle: TraceHandle,
        *,
        agent_id: str,
        action: str,
        reason_code: str,
        model_name: str | None = None,
    ) -> None:
        if not self.enabled:
            return
        safe_agent = normalize_agent_id(agent_id) or "A01"
        safe_action = sanitize_action(action)
        safe_reason = sanitize_reason_code(reason_code) or "MODEL_FALLBACK"
        projected = project_langfuse_metadata(
            {
                "trace_id": trace_handle.trace_id,
                "logical_run_ref": trace_handle.logical_run_ref,
                "agent_id": safe_agent,
                "action": safe_action,
                "event_type": "MODEL_FALLBACK",
                "outcome": "FALLBACK",
                "reason_code": safe_reason,
                "model_name": sanitize_model_token(model_name),
                "fallback_used": True,
            }
        )
        try:
            parent = trace_handle.native_span
            if parent is not None:
                parent.start_observation(
                    name=f"{safe_agent}.fallback.{safe_action}",
                    as_type="event",
                    input=None,
                    output=None,
                    metadata=projected,
                    level="WARNING",
                    status_message=safe_reason,
                )
        except Exception:
            logger.warning("Langfuse record_fallback failed (fail-open).")

    def record_failure(
        self,
        trace_handle: TraceHandle,
        *,
        reason_code: str,
        agent_id: str | None = None,
        action: str = "workflow_error",
    ) -> None:
        if not self.enabled:
            return
        safe_agent = normalize_agent_id(agent_id)
        safe_action = sanitize_action(action)
        safe_reason = sanitize_reason_code(reason_code) or "WORKFLOW_ERROR"
        projected = project_langfuse_metadata(
            {
                "trace_id": trace_handle.trace_id,
                "logical_run_ref": trace_handle.logical_run_ref,
                "agent_id": safe_agent,
                "action": safe_action,
                "event_type": "RUN_FAILED",
                "outcome": "FAILED",
                "reason_code": safe_reason,
            }
        )
        try:
            parent = trace_handle.native_span
            if parent is not None:
                parent.start_observation(
                    name=f"{safe_agent or 'workflow'}.failure.{safe_action}",
                    as_type="event",
                    input=None,
                    output=None,
                    metadata=projected,
                    level="ERROR",
                    status_message=safe_reason,
                )
        except Exception:
            logger.warning("Langfuse record_failure failed (fail-open).")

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
        trace_handle.closed = True
        if not self.enabled or trace_handle.native_span is None:
            return

        duration_ms = max(0, int((time.monotonic() - trace_handle.started_monotonic) * 1000))
        safe_reason = sanitize_reason_code(reason_code)
        projected = project_langfuse_metadata(
            {
                **(metadata or {}),
                "status": status,
                "submission_ready": bool(submission_ready),
                "human_review_required": bool(human_review_required),
                "reason_code": safe_reason,
                "duration_ms": duration_ms,
            }
        )
        level = "ERROR" if status in {"FAILED", "HALTED"} else "DEFAULT"
        try:
            trace_handle.native_span.update(
                metadata=projected,
                level=level,
                status_message=safe_reason or status,
            )
            trace_handle.native_span.end()
        except Exception:
            logger.warning("Langfuse finish_trace failed (fail-open).")

    def flush(self) -> None:
        if not self.enabled:
            return
        try:
            self._client.flush()
        except Exception:
            logger.warning("Langfuse flush failed (fail-open).")

    def shutdown(self) -> None:
        client = self._client
        provider = self._tracer_provider
        self._enabled = False
        self._client = None
        self._tracer_provider = None
        if client is not None:
            try:
                client.flush()
            except Exception:
                pass
            try:
                client.shutdown()
            except Exception:
                logger.warning("Langfuse shutdown failed (fail-open).")
        if provider is not None:
            try:
                provider.shutdown()
            except Exception:
                pass


def build_observability_adapter(
    settings: Settings | None = None,
    *,
    span_exporter: Any | None = None,
) -> AIObservabilityPort:
    """Create a fresh observability adapter from settings (NoOp when disabled or incomplete)."""
    cfg = settings or get_settings()
    if not cfg.langfuse_enabled:
        return NoOpObservabilityAdapter()
    if not cfg.langfuse_is_configured():
        logger.warning(
            "LANGFUSE_ENABLED=true but required Langfuse credentials or base URL are missing; "
            "falling back safely to NoOp observability."
        )
        return NoOpObservabilityAdapter()

    assert cfg.langfuse_public_key is not None
    assert cfg.langfuse_secret_key is not None
    assert cfg.langfuse_base_url is not None
    adapter = LangfuseObservabilityAdapter(
        public_key=cfg.langfuse_public_key.get_secret_value().strip(),
        secret_key=cfg.langfuse_secret_key.get_secret_value().strip(),
        base_url=cfg.langfuse_base_url.strip(),
        environment=cfg.langfuse_environment,
        sample_rate=cfg.langfuse_sample_rate,
        timeout_seconds=cfg.langfuse_timeout_seconds,
        flush_at=cfg.langfuse_flush_at,
        flush_interval_seconds=cfg.langfuse_flush_interval_seconds,
        span_exporter=span_exporter,
    )
    return adapter if adapter.enabled else NoOpObservabilityAdapter()


def get_observability_adapter(settings: Settings | None = None) -> AIObservabilityPort:
    """Lazily initialize and return the process-wide observability adapter."""
    global _OBSERVABILITY_INSTANCE, _OBSERVABILITY_FINGERPRINT
    cfg = settings or get_settings()
    fp = _settings_fingerprint(cfg)
    with _SINGLETON_LOCK:
        if _OBSERVABILITY_INSTANCE is not None and _OBSERVABILITY_FINGERPRINT == fp:
            return _OBSERVABILITY_INSTANCE
        previous = _OBSERVABILITY_INSTANCE
        _OBSERVABILITY_INSTANCE = build_observability_adapter(cfg)
        _OBSERVABILITY_FINGERPRINT = fp
    if previous is not None:
        try:
            previous.shutdown()
        except Exception:
            pass
    return _OBSERVABILITY_INSTANCE


def flush_observability() -> None:
    """Flush any buffered telemetry without raising."""
    with _SINGLETON_LOCK:
        instance = _OBSERVABILITY_INSTANCE
    if instance is not None:
        try:
            instance.flush()
        except Exception:
            pass


def shutdown_observability() -> None:
    """Flush and cleanly shut down the process-wide observability adapter."""
    global _OBSERVABILITY_INSTANCE, _OBSERVABILITY_FINGERPRINT
    with _SINGLETON_LOCK:
        instance = _OBSERVABILITY_INSTANCE
        _OBSERVABILITY_INSTANCE = None
        _OBSERVABILITY_FINGERPRINT = None
    if instance is not None:
        try:
            instance.flush()
        except Exception:
            pass
        try:
            instance.shutdown()
        except Exception:
            pass
