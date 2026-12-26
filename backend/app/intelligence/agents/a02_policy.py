"""Agent A02 — Deterministic Policy & Sensitive/Hardship Gatekeeper."""

from __future__ import annotations

from typing import Any

from ...policies.master_gate import evaluate as evaluate_master_gate
from ...schemas.grievance import Preview
from ..orchestration.contracts import (
    Agent02PolicyAssessment,
    AgentId,
    PolicyMasterPort,
)
from ..orchestration.state import NyaySaathiGraphState
from .common import make_trace_entry, resolve_caller_scope


def run_a02_policy(
    state: NyaySaathiGraphState,
    *,
    master_port: PolicyMasterPort,
) -> dict[str, Any]:
    """Read current master policy and produce deterministic V9 rules (never trusting client/LLM policy overrides)."""
    resolve_caller_scope(state, AgentId.A02)
    a01 = state.get("a01") or {}

    category_id = (
        a01.get("category_id")
        or state.get("category_id_hint")
    )
    cleaned_category_id = str(category_id).strip() if category_id else ""

    survival_risk = (
        a01.get("survival_risk_signal")
        if "survival_risk_signal" in a01
        else state.get("survival_risk_hint")
    )
    confidence = a01.get("confidence") if "confidence" in a01 else None

    policy = (
        master_port.get_category(cleaned_category_id)
        if cleaned_category_id
        else None
    )
    preview_cat_id = cleaned_category_id or "__UNSPECIFIED__"
    gate_result = evaluate_master_gate(
        Preview(
            category_id=preview_cat_id,
            confidence=confidence,
            survival_risk=survival_risk,
        ),
        policy,
    )

    department_id = gate_result["department_id"]
    department_name = (
        master_port.get_department_name(department_id)
        if department_id is not None
        else None
    )
    is_sensitive = bool(policy.sensitive) if policy is not None else True
    identity_hiding = bool(policy.identity_hiding) if policy is not None else True
    auto_res = bool(policy.auto_resolution_allowed) if policy is not None else False
    rules = tuple(str(r) for r in gate_result["rules"])

    assessment = Agent02PolicyAssessment(
        decision=gate_result["decision"],
        rules=rules,
        category_id=policy.category_id if policy is not None else None,
        department_id=department_id,
        department_name=department_name,
        default_assignee=gate_result["default_assignee"],
        sla_days=gate_result["sla_days"],
        priority=gate_result["priority"],
        is_sensitive=is_sensitive,
        identity_hiding=identity_hiding,
        auto_resolution_allowed=auto_res,
        hide_identity=bool(gate_result["hide_identity"]),
        can_close=False,
        policy_source="CURRENT_MASTER",
    )

    human_review = assessment.decision == "HUMAN_REVIEW"
    trace_entry = make_trace_entry(
        state,
        agent_id=AgentId.A02,
        action="master_policy_gate",
        outcome="HUMAN_REVIEW" if human_review else "OK",
        policy_rules=assessment.rules,
        summary=(
            f"decision={assessment.decision}; dept={assessment.department_id or 'NONE'}; "
            f"sensitive={assessment.is_sensitive}; hide_identity={assessment.hide_identity}"
        ),
    )

    return {
        "a02": assessment.model_dump(mode="json"),
        "human_review_required": human_review,
        "trace": [trace_entry],
    }
