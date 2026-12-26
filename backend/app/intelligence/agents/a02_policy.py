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
    """Read current master policy (and verified DB case if present) to enforce V9 gates."""
    resolve_caller_scope(state, AgentId.A02)
    a01 = state.get("a01") or {}
    verified_case = state.get("verified_case") or {}
    risk_conflict = bool(state.get("risk_conflict_detected", False))

    # Verified DB category takes strict precedence over any intake/client hint.
    category_id = (
        verified_case.get("category_id")
        or a01.get("category_id")
        or state.get("category_id_hint")
    )
    cleaned_category_id = str(category_id).strip() if category_id else ""

    if risk_conflict:
        survival_risk: bool | None = True
    elif "survival_risk_signal" in a01:
        survival_risk = a01.get("survival_risk_signal")
    else:
        survival_risk = state.get("survival_risk_hint")

    survival_risk_detected = bool(
        risk_conflict
        or survival_risk is True
        or state.get("survival_risk_detected", False)
    )
    if survival_risk_detected and survival_risk is False:
        risk_conflict = True
    if survival_risk_detected:
        survival_risk = True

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

    rules_list = [str(r) for r in gate_result["rules"]]
    if risk_conflict and "R3_RISK_SIGNAL_CONFLICT" not in rules_list:
        rules_list.append("R3_RISK_SIGNAL_CONFLICT")
    if survival_risk_detected and "R2_SURVIVAL" not in rules_list:
        rules_list.append("R2_SURVIVAL")
    decision = (
        "HUMAN_REVIEW"
        if (risk_conflict or survival_risk_detected)
        else gate_result["decision"]
    )

    department_id = verified_case.get("department_id") or gate_result["department_id"]
    department_name = (
        verified_case.get("department_name")
        or (
            master_port.get_department_name(department_id)
            if department_id is not None
            else None
        )
    )
    category_name = (
        f"{policy.category} - {policy.subcategory}"
        if policy is not None
        else None
    )
    is_sensitive = (
        bool(verified_case.get("is_sensitive"))
        or (bool(policy.sensitive) if policy is not None else True)
    )
    identity_hiding = (
        bool(verified_case.get("identity_hiding"))
        or (bool(policy.identity_hiding) if policy is not None else True)
    )
    auto_res = (
        bool(policy.auto_resolution_allowed)
        and not is_sensitive
        and not identity_hiding
        if policy is not None
        else False
    )

    stored_priority = (
        str(verified_case["priority"])
        if verified_case.get("priority")
        else None
    )
    effective_review_priority = (
        "CRITICAL"
        if survival_risk_detected
        else (stored_priority or gate_result["priority"])
    )
    output_priority = (
        stored_priority
        if (stored_priority is not None and not risk_conflict)
        else effective_review_priority
    )

    assessment = Agent02PolicyAssessment(
        decision=decision,  # type: ignore[arg-type]
        rules=tuple(rules_list),
        category_id=policy.category_id if policy is not None else None,
        category_name=category_name,
        department_id=department_id,
        department_name=department_name,
        default_assignee=gate_result["default_assignee"],
        sla_days=(
            int(verified_case["sla_days"])
            if verified_case.get("sla_days") is not None
            else gate_result["sla_days"]
        ),
        priority=output_priority,
        stored_priority=stored_priority,
        effective_review_priority=effective_review_priority,
        survival_risk_detected=survival_risk_detected,
        risk_conflict_detected=risk_conflict,
        is_sensitive=is_sensitive,
        identity_hiding=identity_hiding,
        auto_resolution_allowed=auto_res,
        hide_identity=bool(gate_result["hide_identity"] or is_sensitive or identity_hiding),
        can_close=False,
        policy_source="CURRENT_MASTER",
    )

    human_review = assessment.decision == "HUMAN_REVIEW" or survival_risk_detected
    trace_entry = make_trace_entry(
        state,
        agent_id=AgentId.A02,
        action="master_policy_gate",
        outcome="HUMAN_REVIEW" if human_review else "OK",
        policy_rules=assessment.rules,
        summary=(
            f"decision={assessment.decision}; dept={assessment.department_id or 'NONE'}; "
            f"sensitive={assessment.is_sensitive}; hide_identity={assessment.hide_identity}; "
            f"survival_risk={survival_risk_detected}; risk_conflict={risk_conflict}"
        ),
    )

    return {
        "a02": assessment.model_dump(mode="json"),
        "human_review_required": human_review,
        "survival_risk_detected": survival_risk_detected,
        "risk_conflict_detected": risk_conflict,
        "trace": [trace_entry],
    }
