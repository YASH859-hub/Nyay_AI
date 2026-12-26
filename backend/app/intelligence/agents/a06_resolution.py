"""Agent A06 — Resolution Verification & Accountability Guard."""

from __future__ import annotations

from typing import Any

from ..orchestration.contracts import Agent06ResolutionVerification, AgentId
from ..orchestration.redaction import redact_text
from ..orchestration.state import NyaySaathiGraphState
from .common import make_trace_entry, resolve_caller_scope


def run_a06_resolution(state: NyaySaathiGraphState) -> dict[str, Any]:
    """Verify resolution readiness while enforcing V9 sensitive auto-close vetoes & dispute rights."""
    resolve_caller_scope(state, AgentId.A06)
    a02 = state.get("a02") or {}
    a03 = state.get("a03") or {}

    is_sensitive = bool(a02.get("is_sensitive", True))
    identity_hiding = bool(a02.get("identity_hiding", True))
    auto_allowed = bool(a02.get("auto_resolution_allowed", False))
    evidence_items = a03.get("results") or []
    evidence_refs = tuple(
        str(item.get("evidence_reference"))
        for item in evidence_items
        if isinstance(item, dict) and item.get("evidence_reference")
    )
    abstained = bool(a03.get("abstained", True))

    veto_reasons: list[str] = []
    if is_sensitive or identity_hiding:
        veto_reasons.append("SENSITIVE_CASE_AUTO_CLOSE_FORBIDDEN")
    if not auto_allowed:
        veto_reasons.append("CATEGORY_AUTO_RESOLUTION_DISALLOWED")
    if abstained or not evidence_refs:
        veto_reasons.append("INSUFFICIENT_HISTORICAL_EVIDENCE")
    if state.get("citizen_confirmed") is not True:
        veto_reasons.append("AWAITING_EXPLICIT_CITIZEN_CONFIRMATION")

    raw_proposal = state.get("proposed_resolution_summary") or (
        "Officer verification and citizen confirmation required before closure."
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

    # V9 accountability: can_close stays False when sensitive/auto-disallowed or unconfirmed.
    can_close = False

    verification = Agent06ResolutionVerification(
        grievance_id=state.get("existing_grievance_id"),
        proposal_status=proposal_status,  # type: ignore[arg-type]
        proposed_action_redacted=proposed_redacted,
        evidence_refs=evidence_refs,
        requires_human_review=True if veto_reasons else False,
        requires_citizen_confirmation=True,
        can_close=can_close,
        dispute_rights_preserved=True,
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
            f"vetoes={','.join(veto_reasons) or 'none'}"
        ),
    )
    return {
        "a06": verification.model_dump(mode="json"),
        "trace": [trace_entry],
    }
