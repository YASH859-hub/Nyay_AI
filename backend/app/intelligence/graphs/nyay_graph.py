"""Compiled LangGraph multi-agent StateGraph coordinating V9 agents A01-A06."""

from __future__ import annotations

from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from ..agents import (
    run_a01_intake,
    run_a02_policy,
    run_a03_evidence,
    run_a04_incidents,
    run_a05_triage_sla,
    run_a06_resolution,
)
from ..agents.common import make_trace_entry, resolve_caller_scope
from ..llm.base import StructuredLLMClient
from ..orchestration.contracts import (
    AgentId,
    IncidentSearchPort,
    PolicyMasterPort,
    RetrievalSearchPort,
    WorkflowTrack,
)
from ..orchestration.redaction import redact_text
from ..orchestration.state import NyaySaathiGraphState


def _dispatch_track(state: NyaySaathiGraphState) -> dict[str, Any]:
    return {}


def _route_from_dispatch(state: NyaySaathiGraphState) -> str:
    track = WorkflowTrack(state.get("track") or WorkflowTrack.INTAKE_DRAFT)
    if track in {WorkflowTrack.INTAKE_DRAFT, WorkflowTrack.FULL_LIFECYCLE}:
        return "a01_intake"
    return "a02_policy"


def _route_after_a03(state: NyaySaathiGraphState) -> str:
    track = WorkflowTrack(state.get("track") or WorkflowTrack.INTAKE_DRAFT)
    if track == WorkflowTrack.RESOLUTION_REVIEW:
        return "a06_resolution"
    return "a04_incidents"


def _route_after_a04(state: NyaySaathiGraphState) -> str:
    track = WorkflowTrack(state.get("track") or WorkflowTrack.INTAKE_DRAFT)
    if track == WorkflowTrack.INTAKE_DRAFT:
        return "confirmation_gate"
    return "a05_triage_sla"


def _route_after_a05(state: NyaySaathiGraphState) -> str:
    if state.get("halted_reason"):
        return END
    track = WorkflowTrack(state.get("track") or WorkflowTrack.INTAKE_DRAFT)
    if track == WorkflowTrack.FULL_LIFECYCLE:
        return "a06_resolution"
    return END


def _route_after_a06(state: NyaySaathiGraphState) -> str:
    track = WorkflowTrack(state.get("track") or WorkflowTrack.INTAKE_DRAFT)
    if track == WorkflowTrack.FULL_LIFECYCLE and state.get("requires_confirmation", True):
        return "confirmation_gate"
    return END


def build_nyay_saathi_graph(
    *,
    master_port: PolicyMasterPort,
    llm_client: StructuredLLMClient | None = None,
    retrieval_port: RetrievalSearchPort | None = None,
    incident_port: IncidentSearchPort | None = None,
    checkpointer: BaseCheckpointSaver | None = None,
):
    """Build and compile the LangGraph StateGraph supporting all six V9 agents (A01-A06)."""

    def node_a01(state: NyaySaathiGraphState) -> dict[str, Any]:
        return run_a01_intake(
            state,
            master_port=master_port,
            llm_client=llm_client,
        )

    def node_a02(state: NyaySaathiGraphState) -> dict[str, Any]:
        return run_a02_policy(
            state,
            master_port=master_port,
        )

    def node_a03(state: NyaySaathiGraphState) -> dict[str, Any]:
        return run_a03_evidence(
            state,
            retrieval_port=retrieval_port,
        )

    def node_a04(state: NyaySaathiGraphState) -> dict[str, Any]:
        return run_a04_incidents(
            state,
            incident_port=incident_port,
        )

    def node_a05(state: NyaySaathiGraphState) -> dict[str, Any]:
        return run_a05_triage_sla(state)

    def node_a06(state: NyaySaathiGraphState) -> dict[str, Any]:
        return run_a06_resolution(state)

    def node_confirmation_gate(state: NyaySaathiGraphState) -> dict[str, Any]:
        """Pause graph execution via LangGraph interrupt until explicit citizen confirmation."""
        resolve_caller_scope(state, AgentId.A01)
        a01 = dict(state.get("a01") or {})
        a02 = dict(state.get("a02") or {})
        a03 = dict(state.get("a03") or {})
        a04 = dict(state.get("a04") or {})

        interrupt_payload: dict[str, Any] = {
            "kind": "EXPLICIT_CITIZEN_CONFIRMATION",
            "requires_clarification": bool(state.get("requires_clarification", False)),
            "clarification_questions": list(a01.get("clarification_questions") or ()),
            "missing_fields": list(a01.get("missing_fields") or ()),
            "draft_preview": {
                "title": a01.get("title"),
                "description_redacted": a01.get("description_redacted"),
                "category_id": a02.get("category_id") or a01.get("category_id"),
                "taluka_name": a01.get("taluka_name"),
                "preferred_language": a01.get("preferred_language"),
                "department_id": a02.get("department_id"),
                "department_name": a02.get("department_name"),
                "priority": a02.get("priority"),
                "sla_days": a02.get("sla_days"),
                "is_sensitive": a02.get("is_sensitive"),
                "identity_hiding": a02.get("identity_hiding"),
                "policy_decision": a02.get("decision"),
                "policy_rules": a02.get("rules"),
            },
            "evidence_refs": [
                item.get("evidence_reference")
                for item in (a03.get("results") or ())
                if isinstance(item, dict) and item.get("evidence_reference")
            ],
            "incident_review_recommendation": a04.get("review_recommendation", "NONE"),
        }

        if state.get("citizen_confirmed") is True and not state.get("requires_clarification"):
            trace_entry = make_trace_entry(
                state,
                agent_id=AgentId.A01,
                action="explicit_confirmation_gate",
                outcome="OK",
                policy_rules=tuple(a02.get("rules") or ()),
                summary="preconfirmed_clean_submission_ready",
            )
            return {
                "confirmation_payload": interrupt_payload,
                "submission_ready": True,
                "halted_reason": None,
                "trace": [trace_entry],
            }

        resume_value = interrupt(interrupt_payload)
        if not isinstance(resume_value, dict):
            resume_value = {"confirmed": False}

        clarifications = resume_value.get("clarifications")
        updated_state: dict[str, Any] = dict(state)
        if isinstance(clarifications, dict):
            if isinstance(clarifications.get("title"), str):
                updated_state["title"] = clarifications["title"]
            if isinstance(clarifications.get("description"), str):
                updated_state["raw_text"] = clarifications["description"]
            if isinstance(clarifications.get("category_id"), str):
                updated_state["category_id_hint"] = clarifications["category_id"]
            if isinstance(clarifications.get("taluka_name"), str):
                updated_state["taluka_hint"] = clarifications["taluka_name"]
            if isinstance(clarifications.get("location_description"), str):
                updated_state["location_description"] = clarifications["location_description"]
            if clarifications.get("survival_risk") is not None:
                updated_state["survival_risk_hint"] = bool(clarifications["survival_risk"])
            if isinstance(clarifications.get("locale"), str):
                updated_state["locale"] = clarifications["locale"]

            # Recheck A01 extraction slots & A02 current master deterministically before acceptance!
            a01_recheck = run_a01_intake(
                updated_state,  # type: ignore[arg-type]
                master_port=master_port,
                llm_client=None,
            )
            updated_state["a01"] = a01_recheck["a01"]
            updated_state["requires_clarification"] = a01_recheck["requires_clarification"]
            a02_recheck = run_a02_policy(
                updated_state,  # type: ignore[arg-type]
                master_port=master_port,
            )
            updated_state["a02"] = a02_recheck["a02"]
            updated_state["human_review_required"] = a02_recheck["human_review_required"]
        else:
            # Even without edits, always recheck the current master policy before confirmation completion.
            a02_recheck = run_a02_policy(
                updated_state,  # type: ignore[arg-type]
                master_port=master_port,
            )
            updated_state["a02"] = a02_recheck["a02"]
            updated_state["human_review_required"] = a02_recheck["human_review_required"]

        confirmed = resume_value.get("confirmed") is True
        still_missing = bool(updated_state.get("requires_clarification", False))

        if confirmed and not still_missing:
            trace_entry = make_trace_entry(
                updated_state,  # type: ignore[arg-type]
                agent_id=AgentId.A01,
                action="explicit_confirmation_gate",
                outcome="OK",
                policy_rules=tuple((updated_state.get("a02") or {}).get("rules") or ()),
                summary="citizen_confirmed_master_rechecked_ready",
            )
            return {
                "a01": updated_state.get("a01"),
                "a02": updated_state.get("a02"),
                "human_review_required": updated_state.get("human_review_required", False),
                "requires_clarification": False,
                "citizen_confirmed": True,
                "confirmation_payload": interrupt_payload,
                "submission_ready": True,
                "halted_reason": None,
                "trace": [trace_entry],
            }

        reason = (
            "CLARIFICATION_INCOMPLETE"
            if confirmed and still_missing
            else "CITIZEN_DECLINED_CONFIRMATION"
        )
        summary_text = redact_text(f"halted={reason}")
        trace_entry = make_trace_entry(
            updated_state,  # type: ignore[arg-type]
            agent_id=AgentId.A01,
            action="explicit_confirmation_gate",
            outcome="CLARIFICATION_REQUIRED" if reason == "CLARIFICATION_INCOMPLETE" else "VETOED",
            policy_rules=tuple((updated_state.get("a02") or {}).get("rules") or ()),
            summary=summary_text,
        )
        return {
            "a01": updated_state.get("a01"),
            "a02": updated_state.get("a02"),
            "human_review_required": updated_state.get("human_review_required", False),
            "requires_clarification": still_missing,
            "citizen_confirmed": False,
            "confirmation_payload": interrupt_payload,
            "submission_ready": False,
            "halted_reason": reason,
            "trace": [trace_entry],
        }

    builder = StateGraph(NyaySaathiGraphState)
    builder.add_node("dispatch_track", _dispatch_track)
    builder.add_node("a01_intake", node_a01)
    builder.add_node("a02_policy", node_a02)
    builder.add_node("a03_evidence", node_a03)
    builder.add_node("a04_incidents", node_a04)
    builder.add_node("a05_triage_sla", node_a05)
    builder.add_node("a06_resolution", node_a06)
    builder.add_node("confirmation_gate", node_confirmation_gate)

    builder.add_edge(START, "dispatch_track")
    builder.add_conditional_edges(
        "dispatch_track",
        _route_from_dispatch,
        {
            "a01_intake": "a01_intake",
            "a02_policy": "a02_policy",
        },
    )
    builder.add_edge("a01_intake", "a02_policy")
    builder.add_edge("a02_policy", "a03_evidence")
    builder.add_conditional_edges(
        "a03_evidence",
        _route_after_a03,
        {
            "a04_incidents": "a04_incidents",
            "a06_resolution": "a06_resolution",
        },
    )
    builder.add_conditional_edges(
        "a04_incidents",
        _route_after_a04,
        {
            "confirmation_gate": "confirmation_gate",
            "a05_triage_sla": "a05_triage_sla",
        },
    )
    builder.add_conditional_edges(
        "a05_triage_sla",
        _route_after_a05,
        {
            "a06_resolution": "a06_resolution",
            END: END,
        },
    )
    builder.add_conditional_edges(
        "a06_resolution",
        _route_after_a06,
        {
            "confirmation_gate": "confirmation_gate",
            END: END,
        },
    )
    builder.add_edge("confirmation_gate", END)

    resolved_checkpointer = checkpointer if checkpointer is not None else MemorySaver()
    return builder.compile(checkpointer=resolved_checkpointer)
