"""Agent A06 — Resolution Verification & Accountability Guard."""

from __future__ import annotations

from typing import Any

from ..orchestration.contracts import Agent06ResolutionVerification, AgentId
from ..orchestration.redaction import redact_text
from ..orchestration.state import NyaySaathiGraphState
from .common import make_trace_entry, resolve_caller_scope


def run_a06_resolution(state: NyaySaathiGraphState) -> dict[str, Any]:
    """Verify resolution readiness using verified DB history while enforcing sensitive vetoes."""
    scope = resolve_caller_scope(state, AgentId.A06)
    a02 = state.get("a02") or {}
    a03 = state.get("a03") or {}
    verified_case = state.get("verified_case") or {}

    dept_id = verified_case.get("department_id") or a02.get("department_id")
    if scope.role in {"OFFICER", "SUPERVISOR"} and (
        not dept_id or dept_id not in scope.allowed_departments
    ):
        trace_entry = make_trace_entry(
            state,
            agent_id=AgentId.A06,
            action="resolution_verification",
            outcome="DENIED",
            summary="department jurisdiction denied on resolution review",
        )
        return {
            "a06": None,
            "halted_reason": "DEPARTMENT_SCOPE_DENIED",
            "trace": [trace_entry],
        }

    is_sensitive = bool(
        verified_case.get("is_sensitive", False) or a02.get("is_sensitive", True)
    )
    identity_hiding = bool(
        verified_case.get("identity_hiding", False) or a02.get("identity_hiding", True)
    )
    auto_allowed = (
        bool(a02.get("auto_resolution_allowed", False))
        and not is_sensitive
        and not identity_hiding
    )
    evidence_items = a03.get("results") or []
    evidence_refs = tuple(
        str(item.get("evidence_reference"))
        for item in evidence_items
        if isinstance(item, dict) and item.get("evidence_reference")
    )
    abstained = bool(a03.get("abstained", True))

    reopening_count = int(verified_case.get("reopening_count") or 0)
    resolution_cycle = verified_case.get("resolution_cycle")
    latest_feedback_decision = verified_case.get("latest_feedback_decision")

    veto_reasons: list[str] = []
    if is_sensitive or identity_hiding:
        veto_reasons.append("SENSITIVE_CASE_AUTO_CLOSE_FORBIDDEN")
    if not auto_allowed:
        veto_reasons.append("CATEGORY_AUTO_RESOLUTION_DISALLOWED")
    if bool(a02.get("survival_risk_detected") or state.get("survival_risk_detected") or state.get("risk_conflict_detected")):
        veto_reasons.append("SURVIVAL_RISK_REQUIRES_HUMAN_REVIEW")
    if reopening_count > 0 or latest_feedback_decision == "DISPUTED":
        veto_reasons.append("PREVIOUSLY_DISPUTED_OR_REOPENED_REQUIRES_REVIEW")
    if abstained or not evidence_refs:
        veto_reasons.append("INSUFFICIENT_HISTORICAL_EVIDENCE")
    if state.get("citizen_confirmed") is not True:
        veto_reasons.append("AWAITING_EXPLICIT_CITIZEN_CONFIRMATION")

    raw_proposal = (
        verified_case.get("public_resolution_summary")
        or state.get("proposed_resolution_summary")
        or "Officer verification and citizen confirmation required before closure."
    )
    proposed_redacted = redact_text(raw_proposal)[:400] or "Verification required."

    if is_sensitive or identity_hiding or not auto_allowed:
        proposal_status = "BLOCKED_SENSITIVE_AUTO_CLOSE"
        outcome = "VETOED"
    elif abstained or not evidence_refs:
        proposal_status = "INSUFFICIENT_EVIDENCE"
        outcome = "HUMAN_REVIEW"
    elif state.get("citizen_confirmed") is True:
        proposal_status = "READY_FOR_CITIZEN_REVIEW"
        outcome = "OK"
    else:
        proposal_status = "REQUIRES_HUMAN_REVIEW"
        outcome = "CONFIRMATION_REQUIRED"

    # V9 accountability: AI can never auto-close grievances.
    can_close = False

    verification = Agent06ResolutionVerification(
        grievance_id=verified_case.get("grievance_id") or state.get("existing_grievance_id"),
        proposal_status=proposal_status,  # type: ignore[arg-type]
        proposed_action_redacted=proposed_redacted,
        evidence_refs=evidence_refs,
        requires_human_review=bool(veto_reasons),
        requires_citizen_confirmation=True,
        can_close=can_close,
        dispute_rights_preserved=True,
        case_verified_from_db=bool(verified_case),
        resolution_cycle=int(resolution_cycle) if resolution_cycle is not None else None,
        reopening_count=reopening_count,
        latest_feedback_decision=(
            str(latest_feedback_decision) if latest_feedback_decision else None
        ),
        veto_reasons=tuple(veto_reasons),
    )

    trace_entry = make_trace_entry(
        state,
        agent_id=AgentId.A06,
        action="resolution_verification",
        outcome=outcome,
        abstained=abstained,
        policy_rules=tuple(a02.get("rules") or ()),
        evidence_refs=evidence_refs,
        summary=(
            f"status={proposal_status}; can_close={can_close}; "
            f"verified_db={bool(verified_case)}; vetoes={','.join(veto_reasons) or 'none'}"
        ),
    )
    return {
        "a06": verification.model_dump(mode="json"),
        "trace": [trace_entry],
    }
