"""Orchestration runtime managing checkpointed LangGraph threads across agents A01-A06."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
import uuid

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command
from pydantic import BaseModel, ConfigDict, Field

from ...core.exceptions import AuthorizationError
from ...services.exceptions import ResourceNotFoundError, ServiceValidationError
from ..llm.base import StructuredLLMClient
from .redaction import (
    prepare_initial_checkpoint_state,
    prepare_resume_clarifications,
    redact_text,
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
    trace: tuple[RedactedTraceEntry, ...] = ()


def _parse_agent(model_cls, payload):
    return model_cls.model_validate(payload) if payload is not None else None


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
    ) -> None:
        from ..graphs.nyay_graph import build_nyay_saathi_graph

        self._master_port = master_port
        self._checkpointer = checkpointer if checkpointer is not None else MemorySaver()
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
        return OrchestrationRunResult(
            thread_id=thread_id,
            trace_id=str(raw_output.get("trace_id") or "trace-unset"),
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
            trace=trace_items,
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
        config = {"configurable": {"thread_id": resolved_thread_id}}
        initial_state = prepare_initial_checkpoint_state(
            trace_id=caller_scope.trace_id,
            track_value=WorkflowTrack(track).value,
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
        output = self._graph.invoke(initial_state, config=config)
        return self._to_result(thread_id=resolved_thread_id, raw_output=output)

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
        config = {"configurable": {"thread_id": resolved_thread_id}}
        initial_state = prepare_initial_checkpoint_state(
            trace_id=caller_scope.trace_id,
            track_value=WorkflowTrack(track).value,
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
        output = self._graph.invoke(initial_state, config=config)
        return self._to_result(thread_id=resolved_thread_id, raw_output=output)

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
        if not thread_id or not thread_id.strip():
            raise ServiceValidationError("thread_id is required.")
        if not is_active:
            raise AuthorizationError("Deactivated users cannot resume protected workflows.")
        if caller_scope is not None and caller_scope.caller_id != caller_id:
            raise AuthorizationError("Caller scope identity mismatch on workflow resume.")

        config = {"configurable": {"thread_id": thread_id.strip()}}
        snapshot = self._graph.get_state(config)
        values = snapshot.values if snapshot is not None else None
        if not values:
            raise ResourceNotFoundError("Orchestration session thread was not found.")
        stored_scope = values.get("caller_scope") or {}
        if stored_scope.get("caller_id") != caller_id:
            raise AuthorizationError("Caller is not authorized to resume this orchestration thread.")

        if caller_scope is not None:
            stored_role = stored_scope.get("role")
            if caller_scope.role != stored_role:
                raise AuthorizationError("Caller role is no longer authorized to resume this workflow.")
            stored_depts = set(stored_scope.get("allowed_departments") or ())
            if stored_role in {"OFFICER", "SUPERVISOR"} and (
                not caller_scope.allowed_departments
                or not stored_depts.issubset(set(caller_scope.allowed_departments))
            ):
                raise AuthorizationError("Caller department membership is no longer authorized to resume.")

        if not snapshot.next:
            raise ServiceValidationError("Orchestration thread has no pending confirmation interrupt.")

        resume_payload: dict[str, Any] = {"confirmed": bool(confirmed)}
        if clarifications is not None:
            sanitized_clarifications = prepare_resume_clarifications(
                clarifications,
                master_port=self._master_port,
            )
            if sanitized_clarifications is not None:
                resume_payload["clarifications"] = sanitized_clarifications
        output = self._graph.invoke(Command(resume=resume_payload), config=config)
        return self._to_result(thread_id=thread_id.strip(), raw_output=output)
