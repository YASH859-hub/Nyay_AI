"""Orchestration runtime managing checkpointed LangGraph threads across agents A01-A06."""

from __future__ import annotations

from datetime import datetime
import time
from typing import Any, Literal
import uuid

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command
from pydantic import BaseModel, ConfigDict, Field

from ...core.exceptions import AuthorizationError
from ...services.ai_audit import AIAuditServiceProtocol, NoOpAIAuditService
from ...services.exceptions import ResourceNotFoundError, ServiceValidationError
from ..llm.base import StructuredLLMClient
from ..observability.base import (
    AIObservabilityPort,
    ModelGenerationMetrics,
    TraceHandle,
)
from ..observability.noop import NoOpObservabilityAdapter
from ..observability.privacy import (
    ORCHESTRATION_VERSION,
    POLICY_VERSION,
    sanitize_reason_code,
    sanitize_trace_id,
)
from .contracts import (
    Agent01Extraction,
    Agent02PolicyAssessment,
    Agent03EvidencePackage,
    Agent04IncidentCandidates,
    Agent05QueueAssessment,
    Agent06ResolutionVerification,
    CallerScope,
    IncidentSearchPort,
    PolicyMasterPort,
    RedactedTraceEntry,
    RetrievalSearchPort,
    WorkflowTrack,
)
from .redaction import (
    prepare_initial_checkpoint_state,
    prepare_resume_clarifications,
)


class OrchestrationRunResult(BaseModel):
    """Typed, PII-safe result envelope from any LangGraph track execution."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    thread_id: str = Field(min_length=1)
    trace_id: str = Field(min_length=1)
    track: WorkflowTrack
    status: Literal[
        "AWAITING_CONFIRMATION",
        "CLARIFICATION_REQUIRED",
        "COMPLETED",
        "DECLINED",
        "HALTED",
    ]
    submission_ready: bool = False
    human_review_required: bool = True
    halted_reason: str | None = None
    interrupt_payload: dict[str, Any] | None = None
    a01: Agent01Extraction | None = None
    a02: Agent02PolicyAssessment | None = None
    a03: Agent03EvidencePackage | None = None
    a04: Agent04IncidentCandidates | None = None
    a05: Agent05QueueAssessment | None = None
    a06: Agent06ResolutionVerification | None = None
    security_notices: tuple[str, ...] = ()
    security_reason_codes: tuple[str, ...] = ()
    trace: tuple[RedactedTraceEntry, ...] = ()


def _parse_agent(model_cls, payload):
    return model_cls.model_validate(payload) if payload is not None else None


def _derive_reason_code_from_entry(
    entry: RedactedTraceEntry,
    raw_output: dict[str, Any],
) -> str | None:
    if entry.outcome == "DENIED":
        if entry.action == "indirect_injection_guard":
            return "INDIRECT_PROMPT_INJECTION_NEUTRALIZED"
        if entry.action == "resolution_injection_guard":
            return "ADVERSARIAL_CLOSURE_ATTEMPT_BLOCKED"
        if entry.action == "adversarial_input_guard":
            summary_text = entry.summary_redacted or ""
            marker = "denied_actions="
            if marker in summary_text:
                after = summary_text.split(marker, 1)[1].split(";", 1)[0].strip()
                first_code = after.split(",", 1)[0].strip()
                if first_code:
                    return sanitize_reason_code(first_code)
            sec = raw_output.get("security_assessment")
            if isinstance(sec, dict):
                codes = sec.get("reason_codes") or ()
                if codes:
                    return sanitize_reason_code(str(codes[0]))
        return sanitize_reason_code(raw_output.get("halted_reason") or "AUTHORIZATION_DENIED")
    if entry.action == "explicit_confirmation_gate":
        if entry.outcome == "VETOED":
            return "CITIZEN_DECLINED_CONFIRMATION"
        if entry.outcome == "OK":
            return "CITIZEN_CONFIRMED"
        if entry.outcome == "CLARIFICATION_REQUIRED":
            return "CLARIFICATION_REQUIRED"
        if entry.outcome == "CONFIRMATION_REQUIRED":
            return "RECONFIRMATION_REQUIRED"
    if entry.agent_id.value == "A01" and entry.outcome == "FALLBACK":
        metrics = raw_output.get("a01_preextracted_llm_metrics")
        if isinstance(metrics, dict) and metrics.get("reason_code"):
            return sanitize_reason_code(str(metrics["reason_code"]))
        return "LLM_FALLBACK"
    if entry.agent_id.value == "A03":
        a03 = raw_output.get("a03") or {}
        if a03.get("reason"):
            return sanitize_reason_code(str(a03["reason"]))
    if entry.agent_id.value == "A04":
        a04 = raw_output.get("a04") or {}
        if a04.get("reason"):
            return sanitize_reason_code(str(a04["reason"]))
    if entry.agent_id.value == "A05":
        a05 = raw_output.get("a05") or {}
        if a05.get("prediction_reason"):
            return sanitize_reason_code(str(a05["prediction_reason"]))
    if entry.agent_id.value == "A06":
        a06 = raw_output.get("a06") or {}
        if a06.get("proposal_status"):
            return sanitize_reason_code(str(a06["proposal_status"]))
    return None


def _entry_fallback_used(
    entry: RedactedTraceEntry,
    raw_output: dict[str, Any],
    llm_metrics_dict: dict[str, Any] | None,
) -> bool:
    is_real_a01_extract = (
        entry.agent_id.value == "A01" and entry.action == "intake_extract"
    )
    return bool(
        (
            is_real_a01_extract
            and (
                entry.outcome == "FALLBACK"
                or bool(llm_metrics_dict and llm_metrics_dict.get("fallback_used"))
            )
        )
        or (
            entry.agent_id.value == "A03"
            and (
                entry.outcome == "FALLBACK"
                or (raw_output.get("a03") or {}).get("backend_available") is False
            )
        )
        or (
            entry.agent_id.value == "A04"
            and (
                entry.outcome == "FALLBACK"
                or (raw_output.get("a04") or {}).get("backend_available") is False
            )
        )
        or (
            entry.agent_id.value == "A05"
            and bool((raw_output.get("a05") or {}).get("fallback_used"))
        )
    )


def _classify_trace_event_type(entry: RedactedTraceEntry) -> str:
    if entry.outcome == "DENIED":
        return "AUTHORIZATION_DENIED"
    if entry.action == "explicit_confirmation_gate":
        if entry.outcome == "OK":
            return "CITIZEN_CONFIRMED"
        if entry.outcome == "VETOED":
            return "CITIZEN_DECLINED"
        if entry.outcome == "CLARIFICATION_REQUIRED":
            return "CLARIFICATION_REQUIRED"
        return "CONFIRMATION_REQUIRED"
    if entry.agent_id.value == "A01" and entry.action == "intake_extract" and entry.outcome == "FALLBACK":
        return "MODEL_FALLBACK"
    if entry.agent_id.value == "A01" and entry.outcome == "CLARIFICATION_REQUIRED":
        return "CLARIFICATION_REQUIRED"
    if entry.agent_id.value == "A02":
        return "POLICY_EVALUATED"
    if entry.outcome == "HUMAN_REVIEW":
        return "HUMAN_REVIEW_REQUIRED"
    return "AGENT_COMPLETED"


def _parse_uuid_or_none(raw: Any) -> uuid.UUID | None:
    if isinstance(raw, uuid.UUID):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            return uuid.UUID(raw.strip())
        except ValueError:
            return None
    return None


class NyaySaathiOrchestrator:
    """High-level runtime for invoking and resuming checkpointed V9 LangGraph workflows."""

    def __init__(
        self,
        *,
        master_port: PolicyMasterPort,
        llm_client: StructuredLLMClient | None = None,
        retrieval_port: RetrievalSearchPort | None = None,
        incident_port: IncidentSearchPort | None = None,
        checkpointer: BaseCheckpointSaver | None = None,
        audit_service: AIAuditServiceProtocol | None = None,
        observability: AIObservabilityPort | None = None,
    ) -> None:
        from ..graphs.nyay_graph import build_nyay_saathi_graph

        self._master_port = master_port
        self._checkpointer = checkpointer if checkpointer is not None else MemorySaver()
        self._audit = audit_service if audit_service is not None else NoOpAIAuditService()
        self._obs = observability if observability is not None else NoOpObservabilityAdapter()
        self._graph = build_nyay_saathi_graph(
            master_port=master_port,
            llm_client=llm_client,
            retrieval_port=retrieval_port,
            incident_port=incident_port,
            checkpointer=self._checkpointer,
        )

    def _to_result(
        self,
        *,
        thread_id: str,
        raw_output: dict[str, Any],
    ) -> OrchestrationRunResult:
        interrupts = raw_output.get("__interrupt__")
        interrupt_payload: dict[str, Any] | None = None
        if interrupts:
            first = interrupts[0]
            interrupt_payload = getattr(first, "value", first)

        halted_reason = raw_output.get("halted_reason")
        submission_ready = bool(raw_output.get("submission_ready", False))
        requires_clarification = bool(raw_output.get("requires_clarification", False))

        if interrupt_payload is not None:
            status: Literal[
                "AWAITING_CONFIRMATION",
                "CLARIFICATION_REQUIRED",
                "COMPLETED",
                "DECLINED",
                "HALTED",
            ] = (
                "CLARIFICATION_REQUIRED"
                if requires_clarification
                else "AWAITING_CONFIRMATION"
            )
        elif halted_reason == "CITIZEN_DECLINED_CONFIRMATION":
            status = "DECLINED"
        elif halted_reason is not None:
            status = "HALTED"
        else:
            status = "COMPLETED"

        trace_items = tuple(
            RedactedTraceEntry.model_validate(item)
            for item in (raw_output.get("trace") or ())
        )
        logical_trace = (
            raw_output.get("logical_trace_id")
            or raw_output.get("trace_id")
            or "trace-unset"
        )
        sec = raw_output.get("security_assessment")
        sec_notices: tuple[str, ...] = ()
        sec_codes: tuple[str, ...] = ()
        if isinstance(sec, dict):
            sec_notices = tuple(
                str(n) for n in (sec.get("user_notices") or ()) if isinstance(n, str) and n
            )
            sec_codes = tuple(
                str(c) for c in (sec.get("reason_codes") or ()) if isinstance(c, str) and c
            )
        return OrchestrationRunResult(
            thread_id=thread_id,
            trace_id=str(logical_trace),
            track=WorkflowTrack(raw_output.get("track") or WorkflowTrack.INTAKE_DRAFT),
            status=status,
            submission_ready=submission_ready,
            human_review_required=bool(raw_output.get("human_review_required", True)),
            halted_reason=halted_reason,
            interrupt_payload=interrupt_payload,
            a01=_parse_agent(Agent01Extraction, raw_output.get("a01")),
            a02=_parse_agent(Agent02PolicyAssessment, raw_output.get("a02")),
            a03=_parse_agent(Agent03EvidencePackage, raw_output.get("a03")),
            a04=_parse_agent(Agent04IncidentCandidates, raw_output.get("a04")),
            a05=_parse_agent(Agent05QueueAssessment, raw_output.get("a05")),
            a06=_parse_agent(Agent06ResolutionVerification, raw_output.get("a06")),
            security_notices=sec_notices,
            security_reason_codes=sec_codes,
            trace=trace_items,
        )

    def _record_standalone_denial(
        self,
        *,
        initiating_role: str,
        action: str,
        reason_code: str,
        grievance_id: str | None = None,
    ) -> None:
        """Record an isolated denial run without ever touching another user's audit run."""
        denial_trace_id = f"trace-deny-{uuid.uuid4().hex[:16]}"
        run_rec = None
        if self._audit.enabled:
            run_rec = self._audit.start_run(
                trace_id=denial_trace_id,
                initiating_role=initiating_role,
                workflow_track="AUTHORIZATION_DENIAL",
                logical_run_key=None,
                grievance_id=grievance_id,
                orchestration_version=ORCHESTRATION_VERSION,
                policy_version=POLICY_VERSION,
            )
            if run_rec is not None:
                self._audit.record_denial(
                    run_id=run_rec.id,
                    event_key=f"deny:{action}:{reason_code}",
                    action=action,
                    reason_code=reason_code,
                    agent_id=None,
                )
                self._audit.complete_run(
                    run_id=run_rec.id,
                    event_key="lifecycle:complete:denied",
                    outcome="DENIED",
                    reason_code=reason_code,
                    human_review_required=True,
                )

        if self._obs.enabled:
            handle = self._obs.start_trace(
                trace_id=denial_trace_id,
                workflow_track="AUTHORIZATION_DENIAL",
                initiating_role=initiating_role,
                logical_run_key=None,
                grievance_id=grievance_id,
                orchestration_version=ORCHESTRATION_VERSION,
                policy_version=POLICY_VERSION,
            )
            self._obs.record_failure(
                handle,
                reason_code=reason_code,
                agent_id=None,
                action=action,
            )
            self._obs.finish_trace(
                handle,
                status="HALTED",
                submission_ready=False,
                human_review_required=True,
                reason_code=reason_code,
            )

    def finalize_segment_telemetry(
        self,
        *,
        audit_run_id: uuid.UUID | None,
        trace_handle: TraceHandle,
        raw_output: dict[str, Any],
        result: OrchestrationRunResult,
        prev_trace_count: int,
        segment_started_monotonic: float,
    ) -> None:
        """Persist new trace steps to mandatory DB audit and emit fail-open Langfuse observations."""
        new_entries = result.trace[prev_trace_count:]
        a01_data = raw_output.get("a01") or {}
        a02_data = raw_output.get("a02") or {}
        llm_metrics_raw = raw_output.get("a01_preextracted_llm_metrics")
        llm_metrics_dict = llm_metrics_raw if isinstance(llm_metrics_raw, dict) else None
        is_sensitive_flag = bool(
            a02_data.get("is_sensitive", False) or a02_data.get("identity_hiding", False)
        )

        # 1. Mandatory DB audit persistence (fail-closed when enabled)
        if self._audit.enabled and audit_run_id is not None:
            for entry in new_entries:
                ev_type = _classify_trace_event_type(entry)
                reason_code = _derive_reason_code_from_entry(entry, raw_output)
                ev_key = f"step:{entry.step_index}:{entry.agent_id.value}:{entry.action}"
                is_real_a01_extract = (
                    entry.agent_id.value == "A01" and entry.action == "intake_extract"
                )
                conf = a01_data.get("confidence") if entry.agent_id.value == "A01" else None
                fallback_flag = _entry_fallback_used(entry, raw_output, llm_metrics_dict)
                model_name = (
                    llm_metrics_dict.get("model_name")
                    if is_real_a01_extract and llm_metrics_dict
                    else (a01_data.get("model_name") if is_real_a01_extract else None)
                )
                model_version = (
                    llm_metrics_dict.get("model_version")
                    if is_real_a01_extract and llm_metrics_dict
                    else None
                )
                dur_ms = (
                    llm_metrics_dict.get("duration_ms")
                    if is_real_a01_extract and llm_metrics_dict
                    else None
                )
                in_tok = (
                    llm_metrics_dict.get("input_token_count")
                    if is_real_a01_extract and llm_metrics_dict
                    else None
                )
                out_tok = (
                    llm_metrics_dict.get("output_token_count")
                    if is_real_a01_extract and llm_metrics_dict
                    else None
                )

                if ev_type == "AUTHORIZATION_DENIED":
                    self._audit.record_denial(
                        run_id=audit_run_id,
                        event_key=ev_key,
                        action=entry.action,
                        reason_code=reason_code or "AUTHORIZATION_DENIED",
                        agent_id=entry.agent_id.value,
                        policy_rule_codes=entry.policy_rules,
                    )
                elif ev_type == "POLICY_EVALUATED":
                    self._audit.record_policy_event(
                        run_id=audit_run_id,
                        event_key=ev_key,
                        action=entry.action,
                        outcome=entry.outcome,
                        policy_rule_codes=entry.policy_rules,
                        reason_code=reason_code,
                        human_review_required=bool(a02_data.get("decision") == "HUMAN_REVIEW" or result.human_review_required),
                        duration_ms=dur_ms,
                    )
                elif entry.action == "explicit_confirmation_gate":
                    self._audit.record_confirmation_event(
                        run_id=audit_run_id,
                        event_key=ev_key,
                        event_type=ev_type,
                        action=entry.action,
                        outcome=entry.outcome,
                        reason_code=reason_code,
                        policy_rule_codes=entry.policy_rules,
                        human_review_required=result.human_review_required,
                    )
                else:
                    self._audit.record_agent_event(
                        run_id=audit_run_id,
                        event_key=ev_key,
                        agent_id=entry.agent_id.value,
                        action=entry.action,
                        outcome=entry.outcome,
                        event_type=ev_type,
                        reason_code=reason_code,
                        policy_rule_codes=entry.policy_rules,
                        evidence_refs=entry.evidence_refs,
                        confidence=conf,
                        fallback_used=fallback_flag,
                        human_review_required=result.human_review_required,
                        abstained=bool(entry.abstained),
                        duration_ms=dur_ms,
                        model_name=model_name,
                        model_version=model_version,
                        input_token_count=in_tok,
                        output_token_count=out_tok,
                    )

            total_steps = len(result.trace)
            segment_ms = max(0, int((time.monotonic() - segment_started_monotonic) * 1000))
            if result.status in {"AWAITING_CONFIRMATION", "CLARIFICATION_REQUIRED"}:
                gate_ev_type = (
                    "CLARIFICATION_REQUIRED"
                    if result.status == "CLARIFICATION_REQUIRED"
                    else "CONFIRMATION_REQUIRED"
                )
                self._audit.record_confirmation_event(
                    run_id=audit_run_id,
                    event_key=f"gate:await:{total_steps}:{result.status.lower()}",
                    event_type=gate_ev_type,
                    action="await_citizen_confirmation",
                    outcome=result.status if result.status == "CLARIFICATION_REQUIRED" else "CONFIRMATION_REQUIRED",
                    reason_code=result.status,
                    policy_rule_codes=tuple(a02_data.get("rules") or ()),
                    human_review_required=result.human_review_required,
                )
                self._audit.pause_run(
                    run_id=audit_run_id,
                    event_key=f"lifecycle:pause:{total_steps}:{result.status.lower()}",
                    reason_code=result.status,
                    requires_clarification=(result.status == "CLARIFICATION_REQUIRED"),
                    human_review_required=result.human_review_required,
                )
            else:
                final_outcome = (
                    "DECLINED"
                    if result.status == "DECLINED"
                    else ("DENIED" if result.halted_reason == "DEPARTMENT_SCOPE_DENIED" else "COMPLETED")
                )
                self._audit.complete_run(
                    run_id=audit_run_id,
                    event_key=f"lifecycle:complete:{total_steps}:{result.status.lower()}",
                    outcome=final_outcome,
                    reason_code=result.halted_reason or result.status,
                    human_review_required=result.human_review_required,
                    duration_ms=segment_ms,
                )

        # 2. Fail-open Langfuse / observability telemetry (strictly allowlisted, closed before wait)
        if self._obs.enabled:
            for entry in new_entries:
                reason_code = _derive_reason_code_from_entry(entry, raw_output)
                is_real_a01_extract = (
                    entry.agent_id.value == "A01" and entry.action == "intake_extract"
                )
                conf = a01_data.get("confidence") if entry.agent_id.value == "A01" else None
                fallback_flag = _entry_fallback_used(entry, raw_output, llm_metrics_dict)
                obs = self._obs.start_agent_observation(
                    trace_handle,
                    agent_id=entry.agent_id.value,
                    action=entry.action,
                    metadata={"is_sensitive_flag": is_sensitive_flag},
                )
                if is_real_a01_extract and llm_metrics_dict and llm_metrics_dict.get("invoked_llm"):
                    gen_metrics = ModelGenerationMetrics(
                        model_name=llm_metrics_dict.get("model_name"),
                        model_version=llm_metrics_dict.get("model_version"),
                        duration_ms=llm_metrics_dict.get("duration_ms"),
                        input_token_count=llm_metrics_dict.get("input_token_count"),
                        output_token_count=llm_metrics_dict.get("output_token_count"),
                        fallback_used=bool(llm_metrics_dict.get("fallback_used", False)),
                        reason_code=llm_metrics_dict.get("reason_code"),
                    )
                    self._obs.record_model_generation(
                        trace_handle,
                        agent_id="A01",
                        action="intake_extract",
                        metrics=gen_metrics,
                        outcome="FALLBACK" if gen_metrics.fallback_used else "OK",
                        parent_observation=obs,
                    )
                    if gen_metrics.fallback_used:
                        self._obs.record_fallback(
                            trace_handle,
                            agent_id="A01",
                            action="intake_extract",
                            reason_code=gen_metrics.reason_code or "LLM_FALLBACK",
                            model_name=gen_metrics.model_name,
                        )
                self._obs.finish_agent_observation(
                    obs,
                    outcome=entry.outcome,
                    reason_code=reason_code,
                    policy_rule_codes=entry.policy_rules,
                    evidence_refs=entry.evidence_refs,
                    confidence=conf,
                    fallback_used=fallback_flag,
                    human_review_required=result.human_review_required,
                    abstained=bool(entry.abstained),
                    duration_ms=(
                        llm_metrics_dict.get("duration_ms")
                        if is_real_a01_extract and llm_metrics_dict
                        else None
                    ),
                )

            self._obs.finish_trace(
                trace_handle,
                status=result.status,
                submission_ready=result.submission_ready,
                human_review_required=result.human_review_required,
                reason_code=result.halted_reason or result.status,
                metadata={
                    "requires_clarification": result.status == "CLARIFICATION_REQUIRED",
                    "requires_confirmation": result.status in {
                        "AWAITING_CONFIRMATION",
                        "CLARIFICATION_REQUIRED",
                    },
                    "is_sensitive_flag": is_sensitive_flag,
                },
            )

    def start_workflow(
        self,
        *,
        track: WorkflowTrack,
        caller_scope: CallerScope,
        raw_text: str = "",
        locale: str | None = None,
        title: str | None = None,
        category_id_hint: str | None = None,
        taluka_hint: str | None = None,
        location_description: str | None = None,
        survival_risk_hint: bool | None = None,
        existing_grievance_id: str | None = None,
        existing_status: str | None = None,
        submitted_at: datetime | None = None,
        sla_due_at: datetime | None = None,
        proposed_resolution_summary: str | None = None,
        prediction_cohort: list[dict[str, Any]] | None = None,
        top_k: int = 3,
        days_window: int = 14,
        citizen_confirmed: bool | None = None,
        requires_confirmation: bool = True,
        thread_id: str | None = None,
    ) -> OrchestrationRunResult:
        resolved_thread_id = thread_id or uuid.uuid4().hex
        logical_trace_id = sanitize_trace_id(caller_scope.trace_id)
        track_val = WorkflowTrack(track).value
        grievance_ref = existing_grievance_id or caller_scope.case_id

        run_rec = (
            self._audit.start_run(
                trace_id=logical_trace_id,
                initiating_role=caller_scope.role,
                workflow_track=track_val,
                logical_run_key=resolved_thread_id,
                grievance_id=grievance_ref,
                orchestration_version=ORCHESTRATION_VERSION,
                policy_version=POLICY_VERSION,
            )
            if self._audit.enabled
            else None
        )
        audit_run_id = run_rec.id if run_rec is not None else None
        trace_handle = self._obs.start_trace(
            trace_id=logical_trace_id,
            workflow_track=track_val,
            initiating_role=caller_scope.role,
            logical_run_key=resolved_thread_id,
            grievance_id=grievance_ref,
            orchestration_version=ORCHESTRATION_VERSION,
            policy_version=POLICY_VERSION,
        )

        config = {"configurable": {"thread_id": resolved_thread_id}}
        initial_state = prepare_initial_checkpoint_state(
            trace_id=logical_trace_id,
            logical_trace_id=logical_trace_id,
            audit_run_id=str(audit_run_id) if audit_run_id is not None else None,
            track_value=track_val,
            caller_scope_dump=caller_scope.model_dump(mode="json"),
            master_port=self._master_port,
            raw_text=raw_text,
            locale=locale,
            title=title,
            category_id_hint=category_id_hint,
            taluka_hint=taluka_hint,
            location_description=location_description,
            survival_risk_hint=survival_risk_hint,
            verified_case=None,
            existing_grievance_id=existing_grievance_id,
            existing_status=existing_status,
            submitted_at=submitted_at.isoformat() if isinstance(submitted_at, datetime) else submitted_at,
            sla_due_at=sla_due_at.isoformat() if isinstance(sla_due_at, datetime) else sla_due_at,
            proposed_resolution_summary=proposed_resolution_summary,
            prediction_cohort=prediction_cohort,
            top_k=top_k,
            days_window=days_window,
            citizen_confirmed=citizen_confirmed,
            requires_confirmation=requires_confirmation,
        )
        started = time.monotonic()
        try:
            output = self._graph.invoke(initial_state, config=config)
        except Exception as exc:
            err_code = sanitize_reason_code(type(exc).__name__) or "WORKFLOW_ERROR"
            elapsed_ms = max(0, int((time.monotonic() - started) * 1000))
            if self._audit.enabled and audit_run_id is not None:
                self._audit.fail_run(
                    run_id=audit_run_id,
                    event_key=f"lifecycle:fail:{err_code}",
                    reason_code=err_code,
                    duration_ms=elapsed_ms,
                )
            self._obs.record_failure(trace_handle, reason_code=err_code)
            self._obs.finish_trace(
                trace_handle,
                status="FAILED",
                submission_ready=False,
                human_review_required=True,
                reason_code=err_code,
            )
            raise

        result = self._to_result(thread_id=resolved_thread_id, raw_output=output)
        self.finalize_segment_telemetry(
            audit_run_id=audit_run_id,
            trace_handle=trace_handle,
            raw_output=output,
            result=result,
            prev_trace_count=0,
            segment_started_monotonic=started,
        )
        return result

    def start_workflow_with_verified_case(
        self,
        *,
        track: WorkflowTrack,
        caller_scope: CallerScope,
        verified_case: dict[str, Any] | None = None,
        raw_text: str = "",
        locale: str | None = None,
        title: str | None = None,
        category_id_hint: str | None = None,
        taluka_hint: str | None = None,
        location_description: str | None = None,
        survival_risk_hint: bool | None = None,
        proposed_resolution_summary: str | None = None,
        prediction_cohort: list[dict[str, Any]] | None = None,
        top_k: int = 3,
        days_window: int = 14,
        citizen_confirmed: bool | None = None,
        requires_confirmation: bool = False,
        thread_id: str | None = None,
    ) -> OrchestrationRunResult:
        resolved_thread_id = thread_id or uuid.uuid4().hex
        logical_trace_id = sanitize_trace_id(caller_scope.trace_id)
        track_val = WorkflowTrack(track).value
        grievance_ref = (
            str(verified_case.get("grievance_id"))
            if verified_case and verified_case.get("grievance_id")
            else caller_scope.case_id
        )

        run_rec = (
            self._audit.start_run(
                trace_id=logical_trace_id,
                initiating_role=caller_scope.role,
                workflow_track=track_val,
                logical_run_key=resolved_thread_id,
                grievance_id=grievance_ref,
                orchestration_version=ORCHESTRATION_VERSION,
                policy_version=POLICY_VERSION,
            )
            if self._audit.enabled
            else None
        )
        audit_run_id = run_rec.id if run_rec is not None else None
        trace_handle = self._obs.start_trace(
            trace_id=logical_trace_id,
            workflow_track=track_val,
            initiating_role=caller_scope.role,
            logical_run_key=resolved_thread_id,
            grievance_id=grievance_ref,
            orchestration_version=ORCHESTRATION_VERSION,
            policy_version=POLICY_VERSION,
        )

        config = {"configurable": {"thread_id": resolved_thread_id}}
        initial_state = prepare_initial_checkpoint_state(
            trace_id=logical_trace_id,
            logical_trace_id=logical_trace_id,
            audit_run_id=str(audit_run_id) if audit_run_id is not None else None,
            track_value=track_val,
            caller_scope_dump=caller_scope.model_dump(mode="json"),
            master_port=self._master_port,
            raw_text=raw_text,
            locale=locale,
            title=title or (verified_case.get("title") if verified_case else None),
            category_id_hint=category_id_hint,
            taluka_hint=taluka_hint,
            location_description=location_description or (
                verified_case.get("location_description_redacted") if verified_case else None
            ),
            survival_risk_hint=survival_risk_hint,
            verified_case=verified_case,
            proposed_resolution_summary=proposed_resolution_summary,
            prediction_cohort=prediction_cohort,
            top_k=top_k,
            days_window=days_window,
            citizen_confirmed=citizen_confirmed,
            requires_confirmation=requires_confirmation,
        )
        started = time.monotonic()
        try:
            output = self._graph.invoke(initial_state, config=config)
        except Exception as exc:
            err_code = sanitize_reason_code(type(exc).__name__) or "WORKFLOW_ERROR"
            elapsed_ms = max(0, int((time.monotonic() - started) * 1000))
            if self._audit.enabled and audit_run_id is not None:
                self._audit.fail_run(
                    run_id=audit_run_id,
                    event_key=f"lifecycle:fail:{err_code}",
                    reason_code=err_code,
                    duration_ms=elapsed_ms,
                )
            self._obs.record_failure(trace_handle, reason_code=err_code)
            self._obs.finish_trace(
                trace_handle,
                status="FAILED",
                submission_ready=False,
                human_review_required=True,
                reason_code=err_code,
            )
            raise

        result = self._to_result(thread_id=resolved_thread_id, raw_output=output)
        self.finalize_segment_telemetry(
            audit_run_id=audit_run_id,
            trace_handle=trace_handle,
            raw_output=output,
            result=result,
            prev_trace_count=0,
            segment_started_monotonic=started,
        )
        return result

    def resume_confirmation(
        self,
        *,
        thread_id: str,
        caller_id: str,
        confirmed: bool,
        clarifications: dict[str, Any] | None = None,
        caller_scope: CallerScope | None = None,
        is_active: bool = True,
    ) -> OrchestrationRunResult:
        caller_role = caller_scope.role if caller_scope is not None else "CITIZEN"
        if not thread_id or not thread_id.strip():
            raise ServiceValidationError("thread_id is required.")
        if not is_active:
            self._record_standalone_denial(
                initiating_role=caller_role,
                action="resume_confirmation_auth",
                reason_code="INACTIVE_CALLER",
            )
            raise AuthorizationError("Deactivated users cannot resume protected workflows.")
        if caller_scope is not None and caller_scope.caller_id != caller_id:
            self._record_standalone_denial(
                initiating_role=caller_role,
                action="resume_confirmation_auth",
                reason_code="CALLER_IDENTITY_MISMATCH",
            )
            raise AuthorizationError("Caller scope identity mismatch on workflow resume.")

        cleaned_thread_id = thread_id.strip()
        config = {"configurable": {"thread_id": cleaned_thread_id}}
        snapshot = self._graph.get_state(config)
        values = snapshot.values if snapshot is not None else None
        if not values:
            raise ResourceNotFoundError("Orchestration session thread was not found.")

        # Validate thread ownership BEFORE attaching any event to the existing audit run!
        stored_scope = values.get("caller_scope") or {}
        if stored_scope.get("caller_id") != caller_id:
            self._record_standalone_denial(
                initiating_role=caller_role,
                action="resume_confirmation_auth",
                reason_code="THREAD_OWNERSHIP_DENIED",
            )
            raise AuthorizationError("Caller is not authorized to resume this orchestration thread.")

        if caller_scope is not None:
            stored_role = stored_scope.get("role")
            if caller_scope.role != stored_role:
                self._record_standalone_denial(
                    initiating_role=caller_role,
                    action="resume_confirmation_auth",
                    reason_code="CALLER_ROLE_MISMATCH",
                )
                raise AuthorizationError("Caller role is no longer authorized to resume this workflow.")
            stored_depts = set(stored_scope.get("allowed_departments") or ())
            if stored_role in {"OFFICER", "SUPERVISOR"} and (
                not caller_scope.allowed_departments
                or not stored_depts.issubset(set(caller_scope.allowed_departments))
            ):
                self._record_standalone_denial(
                    initiating_role=caller_role,
                    action="resume_confirmation_auth",
                    reason_code="CALLER_DEPARTMENT_REVOKED",
                )
                raise AuthorizationError("Caller department membership is no longer authorized to resume.")

        if not snapshot.next:
            raise ServiceValidationError("Orchestration thread has no pending confirmation interrupt.")

        # Authorized caller -> attach cleanly to the original server-owned logical run & trace!
        logical_trace_id = sanitize_trace_id(
            str(values.get("logical_trace_id") or values.get("trace_id") or "trace-resume")
        )
        track_val = WorkflowTrack(values.get("track") or WorkflowTrack.INTAKE_DRAFT).value
        existing_gid = values.get("existing_grievance_id")
        prev_trace_count = len(values.get("trace") or ())

        stored_run_uuid = _parse_uuid_or_none(values.get("audit_run_id"))
        audit_run_id: uuid.UUID | None = None
        if self._audit.enabled:
            run_rec = self._audit.start_run(
                run_id=stored_run_uuid,
                trace_id=logical_trace_id,
                initiating_role=caller_role,
                workflow_track=track_val,
                logical_run_key=cleaned_thread_id,
                grievance_id=existing_gid,
                orchestration_version=ORCHESTRATION_VERSION,
                policy_version=POLICY_VERSION,
            )
            audit_run_id = run_rec.id if run_rec is not None else stored_run_uuid
            if audit_run_id is not None:
                self._audit.resume_run(
                    run_id=audit_run_id,
                    event_key=f"lifecycle:resume:{prev_trace_count}:{'confirm' if confirmed else 'decline'}",
                    reason_code="CITIZEN_CONFIRMATION_RESUME" if confirmed else "CITIZEN_DECLINE_RESUME",
                )

        trace_handle = self._obs.start_trace(
            trace_id=logical_trace_id,
            workflow_track="INTAKE_CONFIRMATION",
            initiating_role=caller_role,
            logical_run_key=cleaned_thread_id,
            grievance_id=existing_gid,
            orchestration_version=ORCHESTRATION_VERSION,
            policy_version=POLICY_VERSION,
        )

        resume_payload: dict[str, Any] = {"confirmed": bool(confirmed)}
        if clarifications is not None:
            sanitized_clarifications = prepare_resume_clarifications(
                clarifications,
                master_port=self._master_port,
            )
            if sanitized_clarifications is not None:
                resume_payload["clarifications"] = sanitized_clarifications

        started = time.monotonic()
        try:
            output = self._graph.invoke(Command(resume=resume_payload), config=config)
        except Exception as exc:
            err_code = sanitize_reason_code(type(exc).__name__) or "WORKFLOW_RESUME_ERROR"
            elapsed_ms = max(0, int((time.monotonic() - started) * 1000))
            if self._audit.enabled and audit_run_id is not None:
                self._audit.fail_run(
                    run_id=audit_run_id,
                    event_key=f"lifecycle:fail:{prev_trace_count}:{err_code}",
                    reason_code=err_code,
                    duration_ms=elapsed_ms,
                )
            self._obs.record_failure(trace_handle, reason_code=err_code)
            self._obs.finish_trace(
                trace_handle,
                status="FAILED",
                submission_ready=False,
                human_review_required=True,
                reason_code=err_code,
            )
            raise

        result = self._to_result(thread_id=cleaned_thread_id, raw_output=output)
        self.finalize_segment_telemetry(
            audit_run_id=audit_run_id,
            trace_handle=trace_handle,
            raw_output=output,
            result=result,
            prev_trace_count=prev_trace_count,
            segment_started_monotonic=started,
        )
        return result
