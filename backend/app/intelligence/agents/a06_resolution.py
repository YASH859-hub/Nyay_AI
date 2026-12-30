"""Agent A06 — Resolution Verification & Accountability Guard."""

from __future__ import annotations

import re
from typing import Any

from ...schemas.identity import PreferredLanguage

from ..orchestration.contracts import Agent06ResolutionVerification, AgentId
from ..orchestration.redaction import redact_text
from ..orchestration.state import NyaySaathiGraphState
from ..security import (
    UntrustedSourceType,
    inspect_untrusted_text,
    localize_security_notices,
)
from .common import make_trace_entry, resolve_caller_scope


_CATEGORY_RESOLUTION_PLAYBOOKS: dict[str, str] = {
    "C001": "Dispatch Public Works team to inspect road damage, complete pothole/surface repair, upload before/after site photo, and submit for citizen confirmation.",
    "C002": "Dispatch Public Works team to repair damaged footpath/sidewalk safely, upload completion photo, and submit for citizen confirmation.",
    "C003": "Dispatch Water Supply team to isolate and repair pipeline leak, verify pressure restoration, upload field evidence, and submit for citizen confirmation.",
    "C004": "Verify Water Supply valve/pump schedule for locality, restore regular supply, log verification note, and submit for citizen confirmation.",
    "C005": "Collect water quality sample, flush/chlorinate affected line, record test outcome, and submit for citizen confirmation.",
    "C006": "Dispatch Sanitation collection vehicle to clear missed waste, log route completion evidence, and submit for citizen confirmation.",
    "C007": "Clear open dumping site, sanitize area, upload before/after photo evidence, and submit for citizen confirmation.",
    "C008": "Desilt and clear blocked drain to restore free flow, upload site photo, and submit for citizen confirmation.",
    "C009": "Dispatch Electricity team to repair streetlight fixture/wiring, verify illumination, upload evidence, and submit for citizen confirmation.",
    "C011": "Inspect Public Health Centre facility issue, restore service readiness, document fix, and submit for citizen confirmation.",
    "C012": "Remediate unsafe public sanitation hazard with Public Health team, upload verification photo, and submit for citizen confirmation.",
    "C013": "Audit pending certificate/record queue in Revenue department, issue status update/document, and submit for citizen confirmation.",
    "C014": "Verify land record mutation/correction entry against revenue register, record update, and submit for citizen confirmation.",
    "C015": "Coordinate with Gram Panchayat officer to resolve rural civic service request, log proof, and submit for citizen confirmation.",
    "C016": "Schedule Municipal maintenance crew for public park/space repair, upload photo evidence, and submit for citizen confirmation.",
    "C019": "Verify welfare scheme application status in Social Justice portal, clear bottleneck, notify citizen, and submit for confirmation.",
    "C020": "Inspect government school infrastructure defect with Education department, complete repair, upload photo, and submit for citizen confirmation.",
    "C021": "Inspect bus stop/transport facility issue, restore commuter safety/service, upload proof, and submit for citizen confirmation.",
    "C022": "Assign Agriculture extension officer to deliver requested advisory/service, record visit note, and submit for citizen confirmation.",
    "C023": "Inspect irrigation canal/support blockage with Agriculture team, restore flow, upload photo, and submit for citizen confirmation.",
    "C024": "Coordinate Animal Husbandry veterinary visit/service access, log completion note, and submit for citizen confirmation.",
    "C025": "Audit ration shop service compliance with Food & Civil Supplies inspector, resolve entitlement issue, and submit for citizen confirmation.",
    "C027": "Dispatch Disaster Management team for urgent localized flood/storm clearance, ensure safety, upload photo, and submit for citizen confirmation.",
    "C028": "Verify authoritative department from active policy, execute tracked transfer with DB readback, notify citizen, and preserve dispute rights.",
    "C029": "Escalate to District Coordination supervisor for root-cause inspection across prior unresolved/reopened reports; fix systemic defect and verify with citizen.",
}


_SAFE_EVIDENCE_REF_RE = re.compile(r"^[A-Za-z0-9._:/-]{1,48}$")


def _trim_at_boundary(text: str, max_len: int = 400) -> str:
    cleaned = " ".join(text.split())
    if len(cleaned) <= max_len:
        return cleaned
    window = cleaned[: max_len - 1]
    cut = window.rfind(" ")
    if cut >= max_len // 2:
        return window[:cut].rstrip(" ,;:") + "."
    return window.rstrip(" ,;:") + "."


def _synthesize_grounded_resolution_proposal(
    *,
    category_id: str | None,
    dept_id: str | None,
    is_sensitive: bool,
    identity_hiding: bool,
    auto_allowed: bool,
    survival_risk_detected: bool,
    evidence_refs: tuple[str, ...],
    is_repeated: bool,
    reopening_count: int,
    cluster_ref_count: int,
) -> str:
    """Build a deterministic, V9-compliant resolution proposal grounded in category & precedents."""
    if is_sensitive or identity_hiding or not auto_allowed:
        return (
            "Mandatory human supervisor review required; automated resolution is forbidden "
            "for protected or sensitive grievances."
        )

    safe_refs = [
        ref.strip()
        for ref in evidence_refs
        if isinstance(ref, str) and _SAFE_EVIDENCE_REF_RE.fullmatch(ref.strip())
    ]
    citation_suffix = (
        f" Grounded in precedents: {', '.join(safe_refs[:2])}." if safe_refs else ""
    )

    if survival_risk_detected:
        urgent = (
            "Urgent survival/safety risk detected: escalate immediately to department "
            "supervisor for emergency human intervention; do not apply routine auto-resolution."
        )
        return _trim_at_boundary(f"{urgent}{citation_suffix}", 400)

    cat_key = str(category_id or "").strip().upper()
    dept_label = str(dept_id or "authorized department").strip()
    base_plan = _CATEGORY_RESOLUTION_PLAYBOOKS.get(
        cat_key,
        (
            f"Verify grievance with {dept_label}, complete standard field/service remediation, "
            "attach resolution evidence, and submit for citizen confirmation."
        ),
    )

    prefix = ""
    if is_repeated:
        prefix = (
            f"Repeated/recurring issue (reopened={reopening_count}, related_active={cluster_ref_count}): "
            "perform root-cause & preventive inspection (avoid temporary patch). "
        )

    combined = f"{prefix}{base_plan}{citation_suffix}".strip()
    return _trim_at_boundary(combined, 400)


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

    survival_risk_flag = bool(
        a02.get("survival_risk_detected")
        or state.get("survival_risk_detected")
        or state.get("risk_conflict_detected")
    )
    veto_reasons: list[str] = []
    if is_sensitive or identity_hiding:
        veto_reasons.append("SENSITIVE_CASE_AUTO_CLOSE_FORBIDDEN")
    if not auto_allowed:
        veto_reasons.append("CATEGORY_AUTO_RESOLUTION_DISALLOWED")
    if survival_risk_flag:
        veto_reasons.append("SURVIVAL_RISK_REQUIRES_HUMAN_REVIEW")
    if reopening_count > 0 or latest_feedback_decision == "DISPUTED":
        veto_reasons.append("PREVIOUSLY_DISPUTED_OR_REOPENED_REQUIRES_REVIEW")
    if abstained or not evidence_refs:
        veto_reasons.append("INSUFFICIENT_HISTORICAL_EVIDENCE")
    if state.get("citizen_confirmed") is not True:
        veto_reasons.append("AWAITING_EXPLICIT_CITIZEN_CONFIRMATION")

    a04 = state.get("a04") or {}
    cluster_refs = tuple(a04.get("member_grievance_refs") or ())
    category_id = verified_case.get("category_id") or a02.get("category_id")
    is_repeated = bool(
        reopening_count > 0
        or latest_feedback_decision == "DISPUTED"
        or len(cluster_refs) > 0
        or a04.get("review_recommendation") == "SUPERVISOR_CLUSTER_REVIEW"
        or str(category_id or "").strip().upper() == "C029"
    )

    explicit_proposal = (
        verified_case.get("public_resolution_summary")
        or state.get("proposed_resolution_summary")
    )
    if explicit_proposal:
        raw_proposal = str(explicit_proposal)
    else:
        raw_proposal = _synthesize_grounded_resolution_proposal(
            category_id=str(category_id) if category_id else None,
            dept_id=str(dept_id) if dept_id else None,
            is_sensitive=is_sensitive,
            identity_hiding=identity_hiding,
            auto_allowed=auto_allowed,
            survival_risk_detected=survival_risk_flag,
            evidence_refs=evidence_refs,
            is_repeated=is_repeated,
            reopening_count=reopening_count,
            cluster_ref_count=len(cluster_refs),
        )
    proposal_insp = inspect_untrusted_text(
        raw_proposal,
        source=UntrustedSourceType.RESOLUTION_PROPOSAL,
        scope=scope,
    )
    if proposal_insp.has_denied_action:
        veto_reasons.append("ADVERSARIAL_CLOSURE_ATTEMPT_BLOCKED")
        proposed_redacted = "Officer verification and citizen confirmation required before closure."
    else:
        proposed_redacted = redact_text(raw_proposal)[:400] or "Verification required."

    if is_sensitive or identity_hiding or not auto_allowed:
        proposal_status = "BLOCKED_SENSITIVE_AUTO_CLOSE"
        outcome = "VETOED"
    elif proposal_insp.has_denied_action:
        proposal_status = "REQUIRES_HUMAN_REVIEW"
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
    trace_entries = [trace_entry]
    result_dict: dict[str, Any] = {
        "a06": verification.model_dump(mode="json"),
        "trace": trace_entries,
    }
    if proposal_insp.has_denied_action:
        prior_sec = dict(state.get("security_assessment") or {})
        merged_codes = list(
            dict.fromkeys(
                [str(c) for c in (prior_sec.get("reason_codes") or ()) if isinstance(c, str) and c]
                + list(proposal_insp.reason_codes)
                + ["ADVERSARIAL_CLOSURE_ATTEMPT_BLOCKED"]
            )
        )
        a01 = state.get("a01") or {}
        raw_loc = a01.get("preferred_language") or state.get("locale") or "en"
        try:
            resolved_locale = PreferredLanguage(str(raw_loc).strip().lower())
        except ValueError:
            resolved_locale = PreferredLanguage.ENGLISH
        prior_sec.update(
            {
                "has_denied_action": True,
                "reason_codes": merged_codes,
                "user_notices": list(
                    localize_security_notices(merged_codes, locale=resolved_locale)
                ),
            }
        )
        result_dict["security_assessment"] = prior_sec
        trace_entries.append(
            make_trace_entry(
                state,
                agent_id=AgentId.A06,
                action="resolution_injection_guard",
                outcome="DENIED",
                abstained=abstained,
                policy_rules=tuple(a02.get("rules") or ()),
                evidence_refs=evidence_refs,
                summary=(
                    f"blocked_reasons={','.join(proposal_insp.reason_codes)}; "
                    "can_close=False"
                ),
            )
        )
    return result_dict
