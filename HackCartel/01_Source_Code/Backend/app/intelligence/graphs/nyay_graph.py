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
from ..agents.common import append_local_trace, make_trace_entry, resolve_caller_scope
from ..llm.base import StructuredLLMClient
from ..orchestration.contracts import (
    Agent03EvidencePackage,
    Agent04IncidentCandidates,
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


def _route_after_authorize(state: NyaySaathiGraphState) -> str:
    if state.get("halted_reason"):
        return END
    return "a03_evidence"


def _route_after_a03(state: NyaySaathiGraphState) -> str:
    return "a04_incidents"


def _route_after_a04(state: NyaySaathiGraphState) -> str:
    track = WorkflowTrack(state.get("track") or WorkflowTrack.INTAKE_DRAFT)
    if track == WorkflowTrack.INTAKE_DRAFT:
        return "confirmation_gate"
    if track == WorkflowTrack.RESOLUTION_REVIEW:
        return "a06_resolution"
    return "a05_triage_sla"


def _route_after_a05(state: NyaySaathiGraphState) -> str:
    if state.get("halted_reason"):
        return END
    track = WorkflowTrack(state.get("track") or WorkflowTrack.INTAKE_DRAFT)
    if track == WorkflowTrack.FULL_LIFECYCLE:
        return "a06_resolution"
    return END


def _route_after_a06(state: NyaySaathiGraphState) -> str:
    if state.get("halted_reason"):
        return END
    track = WorkflowTrack(state.get("track") or WorkflowTrack.INTAKE_DRAFT)
    if track == WorkflowTrack.FULL_LIFECYCLE and state.get("requires_confirmation", True):
        return "confirmation_gate"
    return END


def _route_after_confirmation(state: NyaySaathiGraphState) -> str:
    if state.get("halted_reason"):
        return END
    if state.get("submission_ready") is True:
        return END
    if state.get("requires_clarification") is True or state.get("requires_confirmation") is True:
        return "confirmation_gate"
    return END


def _build_confirmation_payload(state: NyaySaathiGraphState | dict[str, Any]) -> dict[str, Any]:
    """Build privacy-safe citizen confirmation preview using an explicit allowlist."""
    a01 = dict(state.get("a01") or {})
    a02 = dict(state.get("a02") or {})
    return {
        "kind": "EXPLICIT_CITIZEN_CONFIRMATION",
        "requires_clarification": bool(state.get("requires_clarification", False)),
        "clarification_questions": list(a01.get("clarification_questions") or ()),
        "missing_fields": list(a01.get("missing_fields") or ()),
        "draft_preview": {
            "title": a01.get("title"),
            "description_redacted": a01.get("description_redacted"),
            "category_id": a02.get("category_id") or a01.get("category_id"),
            "category_name": a02.get("category_name"),
            "taluka_name": a01.get("taluka_name"),
            "location_description_redacted": a01.get("location_description_redacted"),
            "preferred_language": a01.get("preferred_language"),
            "department_id": a02.get("department_id"),
            "department_name": a02.get("department_name"),
            "priority": a02.get("effective_review_priority") or a02.get("priority"),
            "sla_days": a02.get("sla_days"),
        },
    }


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

    def node_authorize_scope(state: NyaySaathiGraphState) -> dict[str, Any]:
        """Enforce department & master-resolution authorization before any retrieval or workflow step."""
        scope = resolve_caller_scope(state, AgentId.A02)
        track = WorkflowTrack(state.get("track") or WorkflowTrack.INTAKE_DRAFT)
        a02 = state.get("a02") or {}
        verified_case = state.get("verified_case") or {}

        dept_id = verified_case.get("department_id") or a02.get("department_id")
        cat_id = verified_case.get("category_id") or a02.get("category_id")

        if track in {WorkflowTrack.OFFICER_COPILOT, WorkflowTrack.RESOLUTION_REVIEW} or scope.role in {
            "OFFICER",
            "SUPERVISOR",
        }:
            if not cat_id or not dept_id:
                trace_entry = make_trace_entry(
                    state,
                    agent_id=AgentId.A02,
                    action="pre_retrieval_authorization",
                    outcome="DENIED",
                    policy_rules=tuple(a02.get("rules") or ()),
                    summary="halted=POLICY_CATEGORY_UNRESOLVED prior to retrieval",
                )
                return {
                    "authorization_checked": True,
                    "halted_reason": "POLICY_CATEGORY_UNRESOLVED",
                    "trace": [trace_entry],
                }

        if scope.role in {"OFFICER", "SUPERVISOR"}:
            role_in_dept = scope.role_for_department(str(dept_id)) if dept_id else None
            authorized = (
                bool(dept_id)
                and str(dept_id) in scope.allowed_departments
                and (not scope.department_roles or role_in_dept is not None)
            )
            if not authorized:
                trace_entry = make_trace_entry(
                    state,
                    agent_id=AgentId.A02,
                    action="pre_retrieval_authorization",
                    outcome="DENIED",
                    policy_rules=tuple(a02.get("rules") or ()),
                    summary="halted=DEPARTMENT_SCOPE_DENIED prior to retrieval",
                )
                return {
                    "authorization_checked": True,
                    "halted_reason": "DEPARTMENT_SCOPE_DENIED",
                    "trace": [trace_entry],
                }

        return {"authorization_checked": True}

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
        return run_a06_resolution(state, llm_client=llm_client)

    def node_confirmation_gate(state: NyaySaathiGraphState) -> dict[str, Any]:
        """Pause graph execution via LangGraph interrupt until explicit citizen confirmation."""
        scope = resolve_caller_scope(state, AgentId.A01)
        prior_a01 = dict(state.get("a01") or {})
        prior_a02 = dict(state.get("a02") or {})
        prior_a03 = dict(state.get("a03") or {})
        prior_a04 = dict(state.get("a04") or {})
        interrupt_payload = _build_confirmation_payload(state)

        prior_unresolved = (
            prior_a02.get("category_id") is None
            or prior_a02.get("department_id") is None
            or "R3_UNKNOWN_CATEGORY" in (prior_a02.get("rules") or ())
        )
        if (
            state.get("citizen_confirmed") is True
            and not state.get("requires_clarification")
            and not prior_unresolved
        ):
            trace_entry = make_trace_entry(
                state,
                agent_id=AgentId.A01,
                action="explicit_confirmation_gate",
                outcome="OK",
                policy_rules=tuple(prior_a02.get("rules") or ()),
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

        confirmed = resume_value.get("confirmed") is True
        clarifications = resume_value.get("clarifications")
        updated_state: dict[str, Any] = dict(state)
        # Clear transient initial client hints when absent from clarifications so preserved prior_a01 wins
        # unless caller supplied explicit clarification overrides.
        for hint_key in (
            "title",
            "category_id_hint",
            "taluka_hint",
            "location_description",
            "survival_risk_hint",
            "locale",
        ):
            updated_state[hint_key] = None
        updated_state["category_hint_invalid"] = False
        updated_state["taluka_hint_invalid"] = False

        material_edit = False
        location_edit_only = False
        if isinstance(clarifications, dict):
            if isinstance(clarifications.get("title"), str):
                updated_state["title"] = redact_text(clarifications["title"])
            if isinstance(clarifications.get("description"), str):
                red_desc = redact_text(clarifications["description"])
                if red_desc != prior_a01.get("description_redacted"):
                    material_edit = True
                updated_state["raw_text"] = red_desc
            if "category_id" in clarifications:
                if clarifications.get("category_hint_invalid"):
                    updated_state["category_hint_invalid"] = True
                    updated_state["category_id_hint"] = None
                    material_edit = True
                elif isinstance(clarifications.get("category_id"), str):
                    if clarifications["category_id"].strip() != prior_a01.get("category_id"):
                        material_edit = True
                    updated_state["category_id_hint"] = clarifications["category_id"]
            if "taluka_name" in clarifications:
                if clarifications.get("taluka_hint_invalid"):
                    updated_state["taluka_hint_invalid"] = True
                    updated_state["taluka_hint"] = None
                    material_edit = True
                elif isinstance(clarifications.get("taluka_name"), str):
                    if clarifications["taluka_name"].strip() != prior_a01.get("taluka_name"):
                        material_edit = True
                    updated_state["taluka_hint"] = clarifications["taluka_name"]
            if isinstance(clarifications.get("location_description"), str):
                red_loc = redact_text(clarifications["location_description"])
                if red_loc != prior_a01.get("location_description_redacted"):
                    location_edit_only = True
                updated_state["location_description"] = red_loc
            if clarifications.get("survival_risk") is not None:
                updated_state["survival_risk_hint"] = bool(clarifications["survival_risk"])
            if isinstance(clarifications.get("locale"), str):
                if clarifications["locale"].strip().casefold() != str(prior_a01.get("preferred_language") or "").casefold():
                    material_edit = True
                updated_state["locale"] = clarifications["locale"]

        # Always re-validate intake slots (preserving prior corrected fields) & recheck current master.
        extra_traces: list[dict[str, Any]] = []
        updated_state["a01_already_extracted"] = True
        a01_recheck = run_a01_intake(
            updated_state,  # type: ignore[arg-type]
            master_port=master_port,
            llm_client=None,
        )
        updated_state["a01"] = a01_recheck["a01"]
        updated_state["raw_text"] = a01_recheck["raw_text"]
        updated_state["locale"] = a01_recheck["locale"]
        updated_state["requires_clarification"] = a01_recheck["requires_clarification"]
        updated_state["risk_conflict_detected"] = a01_recheck["risk_conflict_detected"]
        if a01_recheck.get("security_assessment") is not None:
            updated_state["security_assessment"] = a01_recheck["security_assessment"]
        append_local_trace(updated_state, list(a01_recheck.get("trace") or ()), extra_traces)

        a02_recheck = run_a02_policy(
            updated_state,  # type: ignore[arg-type]
            master_port=master_port,
        )
        updated_state["a02"] = a02_recheck["a02"]
        updated_state["human_review_required"] = a02_recheck["human_review_required"]
        updated_state["survival_risk_detected"] = a02_recheck["survival_risk_detected"]
        updated_state["risk_conflict_detected"] = a02_recheck["risk_conflict_detected"]
        append_local_trace(updated_state, list(a02_recheck.get("trace") or ()), extra_traces)

        a01_after = updated_state.get("a01") or {}
        a02_after = updated_state.get("a02") or {}

        if (
            (a02_after.get("category_id") != prior_a02.get("category_id"))
            or (a02_after.get("department_id") != prior_a02.get("department_id"))
            or (bool(a02_after.get("is_sensitive")) != bool(prior_a02.get("is_sensitive")))
            or (bool(a02_after.get("identity_hiding")) != bool(prior_a02.get("identity_hiding")))
            or (a01_after.get("taluka_name") != prior_a01.get("taluka_name"))
            or (a01_after.get("description_redacted") != prior_a01.get("description_redacted"))
            or (a01_after.get("preferred_language") != prior_a01.get("preferred_language"))
        ):
            material_edit = True
        if a01_after.get("location_description_redacted") != prior_a01.get("location_description_redacted"):
            location_edit_only = True

        master_unresolved = (
            a02_after.get("category_id") is None
            or a02_after.get("department_id") is None
            or "R3_UNKNOWN_CATEGORY" in (a02_after.get("rules") or ())
        )
        still_missing = bool(updated_state.get("requires_clarification", False)) or master_unresolved

        track = WorkflowTrack(state.get("track") or WorkflowTrack.INTAKE_DRAFT)

        # FIX-11: Re-check department authorization BEFORE any downstream retrieval or matching.
        new_dept_id = a02_after.get("department_id")
        if scope.role in {"OFFICER", "SUPERVISOR"} and (
            not new_dept_id or new_dept_id not in scope.allowed_departments
        ):
            denied_trace = make_trace_entry(
                updated_state,  # type: ignore[arg-type]
                agent_id=AgentId.A02,
                action="post_edit_authorization",
                outcome="DENIED",
                policy_rules=tuple(a02_after.get("rules") or ()),
                summary="halted=DEPARTMENT_SCOPE_DENIED prior to downstream recomputation",
            )
            return {
                "a01": updated_state.get("a01"),
                "a02": updated_state.get("a02"),
                "a03": None,
                "a04": None,
                "a05": None,
                "a06": None,
                "raw_text": updated_state.get("raw_text"),
                "locale": updated_state.get("locale"),
                "human_review_required": True,
                "risk_conflict_detected": updated_state.get("risk_conflict_detected", False),
                "requires_clarification": still_missing,
                "citizen_confirmed": False,
                "confirmation_payload": _build_confirmation_payload(updated_state),
                "submission_ready": False,
                "halted_reason": "DEPARTMENT_SCOPE_DENIED",
                "security_assessment": updated_state.get("security_assessment"),
                "trace": [*extra_traces, denied_trace],
            }

        # Clear stale evidence/incidents when category becomes unresolved (never leave stale refs!).
        if master_unresolved and (material_edit or location_edit_only or prior_a03 or prior_a04):
            updated_state["a03"] = Agent03EvidencePackage(
                backend_available=bool(prior_a03.get("backend_available", retrieval_port is not None)),
                results=(),
                abstained=True,
                reason="category_unresolved",
            ).model_dump(mode="json")
            updated_state["a04"] = Agent04IncidentCandidates(
                backend_available=bool(prior_a04.get("backend_available", incident_port is not None)),
                abstained=True,
                reason="category_unresolved",
                days_window=int(prior_a04.get("days_window") or state.get("days_window") or 14),
            ).model_dump(mode="json")
        elif confirmed and (material_edit or location_edit_only):
            # Trigger recomputation only when citizen did not decline
            if material_edit:
                updated_state["a03"] = None
                a03_recheck = run_a03_evidence(
                    updated_state,  # type: ignore[arg-type]
                    retrieval_port=retrieval_port,
                )
                updated_state["a03"] = a03_recheck["a03"]
                if a03_recheck.get("security_assessment") is not None:
                    updated_state["security_assessment"] = a03_recheck["security_assessment"]
                append_local_trace(updated_state, list(a03_recheck.get("trace") or ()), extra_traces)
            updated_state["a04"] = None
            a04_recheck = run_a04_incidents(
                updated_state,  # type: ignore[arg-type]
                incident_port=incident_port,
            )
            updated_state["a04"] = a04_recheck["a04"]
            append_local_trace(updated_state, list(a04_recheck.get("trace") or ()), extra_traces)

            if (
                material_edit
                and (
                    track == WorkflowTrack.FULL_LIFECYCLE
                    or state.get("a05") is not None
                )
            ):
                a05_recheck = run_a05_triage_sla(updated_state)  # type: ignore[arg-type]
                updated_state["a05"] = a05_recheck.get("a05")
                append_local_trace(updated_state, list(a05_recheck.get("trace") or ()), extra_traces)

            if (
                material_edit
                and (
                    track == WorkflowTrack.FULL_LIFECYCLE
                    or state.get("a06") is not None
                )
            ):
                a06_recheck = run_a06_resolution(updated_state, llm_client=llm_client)  # type: ignore[arg-type]
                updated_state["a06"] = a06_recheck.get("a06")
                if a06_recheck.get("security_assessment") is not None:
                    updated_state["security_assessment"] = a06_recheck["security_assessment"]
                append_local_trace(updated_state, list(a06_recheck.get("trace") or ()), extra_traces)

        refreshed_payload = _build_confirmation_payload(updated_state)
        persisted_core = {
            "a01": updated_state.get("a01"),
            "a02": updated_state.get("a02"),
            "a03": updated_state.get("a03"),
            "a04": updated_state.get("a04"),
            "a05": updated_state.get("a05"),
            "a06": updated_state.get("a06"),
            "raw_text": updated_state.get("raw_text"),
            "locale": updated_state.get("locale"),
            "title": a01_after.get("title"),
            "location_description": a01_after.get("location_description_redacted"),
            "category_hint_invalid": updated_state.get("category_hint_invalid", False),
            "taluka_hint_invalid": updated_state.get("taluka_hint_invalid", False),
            "risk_conflict_detected": updated_state.get("risk_conflict_detected", False),
            "survival_risk_detected": updated_state.get("survival_risk_detected", False),
            "security_assessment": updated_state.get("security_assessment"),
            "confirmation_payload": refreshed_payload,
        }

        prior_was_ready = not prior_unresolved and not bool(
            state.get("requires_clarification", False)
        )
        substantial_preview_change = prior_was_ready and (
            (a02_after.get("category_id") != prior_a02.get("category_id"))
            or (a02_after.get("department_id") != prior_a02.get("department_id"))
            or (bool(a02_after.get("is_sensitive")) != bool(prior_a02.get("is_sensitive")))
            or (a01_after.get("taluka_name") != prior_a01.get("taluka_name"))
        )

        if confirmed and not still_missing and substantial_preview_change:
            trace_entry = make_trace_entry(
                updated_state,  # type: ignore[arg-type]
                agent_id=AgentId.A01,
                action="explicit_confirmation_gate",
                outcome="CONFIRMATION_REQUIRED",
                policy_rules=tuple(a02_after.get("rules") or ()),
                summary="material_preview_changed_awaiting_reconfirmation",
            )
            return {
                **persisted_core,
                "human_review_required": updated_state.get("human_review_required", True),
                "requires_clarification": False,
                "requires_confirmation": True,
                "citizen_confirmed": False,
                "submission_ready": False,
                "halted_reason": None,
                "trace": [*extra_traces, trace_entry],
            }

        if confirmed and not still_missing:
            trace_entry = make_trace_entry(
                updated_state,  # type: ignore[arg-type]
                agent_id=AgentId.A01,
                action="explicit_confirmation_gate",
                outcome="OK",
                policy_rules=tuple(a02_after.get("rules") or ()),
                summary="citizen_confirmed_master_rechecked_ready",
            )
            return {
                **persisted_core,
                "human_review_required": updated_state.get("human_review_required", False),
                "requires_clarification": False,
                "requires_confirmation": False,
                "citizen_confirmed": True,
                "submission_ready": True,
                "halted_reason": None,
                "trace": [*extra_traces, trace_entry],
            }

        if not confirmed:
            trace_entry = make_trace_entry(
                updated_state,  # type: ignore[arg-type]
                agent_id=AgentId.A01,
                action="explicit_confirmation_gate",
                outcome="VETOED",
                policy_rules=tuple(a02_after.get("rules") or ()),
                summary=redact_text("halted=CITIZEN_DECLINED_CONFIRMATION"),
            )
            return {
                **persisted_core,
                "human_review_required": updated_state.get("human_review_required", True),
                "requires_clarification": still_missing,
                "citizen_confirmed": False,
                "submission_ready": False,
                "halted_reason": "CITIZEN_DECLINED_CONFIRMATION",
                "trace": [*extra_traces, trace_entry],
            }

        # Confirmed attempted while required fields or master data remain invalid -> keep paused cleanly!
        trace_entry = make_trace_entry(
            updated_state,  # type: ignore[arg-type]
            agent_id=AgentId.A01,
            action="explicit_confirmation_gate",
            outcome="CLARIFICATION_REQUIRED",
            policy_rules=tuple(a02_after.get("rules") or ()),
            summary="clarification_incomplete_awaiting_correction",
        )
        return {
            **persisted_core,
            "human_review_required": True,
            "requires_clarification": True,
            "citizen_confirmed": False,
            "submission_ready": False,
            "halted_reason": None,
            "trace": [*extra_traces, trace_entry],
        }

    builder = StateGraph(NyaySaathiGraphState)
    builder.add_node("dispatch_track", _dispatch_track)
    builder.add_node("a01_intake", node_a01)
    builder.add_node("a02_policy", node_a02)
    builder.add_node("authorize_scope", node_authorize_scope)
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
    builder.add_edge("a02_policy", "authorize_scope")
    builder.add_conditional_edges(
        "authorize_scope",
        _route_after_authorize,
        {
            "a03_evidence": "a03_evidence",
            END: END,
        },
    )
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
            "a06_resolution": "a06_resolution",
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
    builder.add_conditional_edges(
        "confirmation_gate",
        _route_after_confirmation,
        {
            "confirmation_gate": "confirmation_gate",
            END: END,
        },
    )

    resolved_checkpointer = checkpointer if checkpointer is not None else MemorySaver()
    return builder.compile(checkpointer=resolved_checkpointer)
