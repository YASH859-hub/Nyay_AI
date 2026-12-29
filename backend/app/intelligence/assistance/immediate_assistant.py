"""Phase 6.7 — Grounded, fail-safe immediate citizen assistance orchestrator.

Combines:
- Verified current master policy (SLA days, department, sensitivity flags)
- Relevant historical precedents (optional retrieval output or callable)
- Deterministic EN/HI/MR safety guidance, required documents, and procedure
- Deterministic urgency & survival-risk detection
- Strict human-review escalation for sensitive, uncertain, or urgent cases
- Anti-hallucination guardrails (never claims official decisions, approvals, or closure)

Pure Python at import time (CI-safe). Works fully offline when Ollama/LLM is unavailable.
"""
from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from typing import Any

from backend.app.intelligence.assistance.guidance_catalog import resolve_guidance
from backend.app.intelligence.assistance.urgency import detect_urgency
from backend.app.schemas.embedding import sanitize_grievance_text

MIN_CONFIDENCE_FOR_ROUTINE = 0.90

# Blocks hallucinated official decisions, approvals, liability determinations, or closures.
_FORBIDDEN_DECISION_CLAIMS_RE = re.compile(
    r"\b(?:officially\s+resolved|has\s+been\s+resolved|case\s+is\s+closed|officially\s+closed|"
    r"automatically\s+closed|claim\s+(?:is\s+)?approved|officially\s+approved|"
    r"claim\s+(?:is\s+)?rejected|rejected\s+automatically|found\s+liable|determined\s+liability)\b",
    flags=re.IGNORECASE,
)


def _safe_historical_block(
    historical_matches: Mapping[str, Any] | None,
) -> dict[str, Any]:
    if historical_matches is None:
        return {
            "retrieval_available": False,
            "abstained": True,
            "reason": "retrieval_not_configured",
            "matches": [],
        }

    available = bool(historical_matches.get("retrieval_available", False))
    abstained = bool(historical_matches.get("abstained", True))
    raw_matches = historical_matches.get("matches") or []
    safe_matches: list[dict[str, Any]] = []
    for item in raw_matches:
        if not isinstance(item, Mapping):
            continue
        summary = item.get("resolution_summary")
        safe_summary: str | None = None
        if isinstance(summary, str) and summary.strip():
            cleaned = sanitize_grievance_text(summary)
            # Strip any prompt-like or decision-claim text from untrusted historical summaries.
            if not _FORBIDDEN_DECISION_CLAIMS_RE.search(cleaned):
                safe_summary = cleaned
        safe_matches.append(
            {
                "reference_id": item.get("reference_id"),
                "evidence_reference": item.get("evidence_reference"),
                "category_id": item.get("category_id"),
                "department_id": item.get("department_id"),
                "similarity_score": item.get("similarity_score"),
                "why_relevant": item.get("why_relevant"),
                "resolution_summary": safe_summary,
                "is_verified_diagnosis": False,
            }
        )

    return {
        "retrieval_available": available,
        "abstained": abstained or not safe_matches,
        "reason": historical_matches.get("reason") if (abstained or not safe_matches) else None,
        "matches": safe_matches,
    }


def _build_deterministic_summary(
    *,
    locale: str,
    domain: str,
    department_name: str | None,
    expected_sla_days: int | None,
    urgent: bool,
    requires_human_review: bool,
) -> str:
    norm = (locale or "en").strip().lower()[:2]
    dept_label = department_name or (
        "सक्षम विभाग" if norm == "hi" else ("सक्षम विभाग" if norm == "mr" else "the authorized department")
    )
    if norm == "hi":
        sla_part = (
            f"पॉलिसी के अनुसार अपेक्षित समयसीमा {expected_sla_days} दिन है।"
            if expected_sla_days is not None
            else "सत्यापित समयसीमा उपलब्ध नहीं है; समीक्षा के बाद तय होगी।"
        )
        urg_part = "इसे तत्काल मानवीय समीक्षा के लिए चिह्नित किया गया है।" if urgent or requires_human_review else ""
        return f"आपकी {domain} शिकायत के लिए तत्काल मार्गदर्शन तैयार है ({dept_label})। {sla_part} {urg_part} यह आधिकारिक निर्णय नहीं है।".strip()
    if norm == "mr":
        sla_part = (
            f"धोरणानुसार अपेक्षित कालावधी {expected_sla_days} दिवस आहे."
            if expected_sla_days is not None
            else "पडताळलेली वेळमर्यादा सध्या उपलब्ध नाही; पुनरावलोकनानंतर निश्चित होईल."
        )
        urg_part = "ही केस तातडीच्या मानवी पुनरावलोकनासाठी चिन्हांकित केली आहे." if urgent or requires_human_review else ""
        return f"तुमच्या {domain} तक्रारीसाठी तात्काळ मार्गदर्शन तयार आहे ({dept_label}). {sla_part} {urg_part} हा अधिकृत निर्णय नाही.".strip()

    sla_part = (
        f"Expected timeline per verified policy is {expected_sla_days} day(s)."
        if expected_sla_days is not None
        else "Verified SLA timeline is not yet available and will be confirmed after review."
    )
    urg_part = "Flagged for human review." if requires_human_review else "Ready for formal registration after your confirmation."
    return f"Immediate {domain} guidance prepared for routing to {dept_label}. {sla_part} {urg_part} This is guidance only, not an official decision."


def generate_immediate_assistance(
    complaint_text: str,
    *,
    locale: str = "en",
    category_policy: Mapping[str, Any] | None = None,
    historical_matches: Mapping[str, Any] | None = None,
    retrieval_fn: Callable[..., Mapping[str, Any]] | None = None,
    upstream_survival_risk: bool | None = None,
    upstream_confidence: float | None = None,
    llm_rewriter: Callable[[str], str] | None = None,
) -> dict[str, Any]:
    """Produce grounded, immediate citizen assistance without hallucinated decisions."""
    safe_text = sanitize_grievance_text(complaint_text) if (complaint_text or "").strip() else ""

    # Read verified master flags strictly (fail closed when missing or unknown).
    has_policy = isinstance(category_policy, Mapping) and bool(category_policy.get("category_id"))
    category_id = str(category_policy["category_id"]) if has_policy else None
    category_name = str(category_policy.get("category", "")) if has_policy else None
    subcategory_name = str(category_policy.get("subcategory", "")) if has_policy else None
    department_id = str(category_policy["responsible_department_id"]) if (has_policy and category_policy.get("responsible_department_id")) else None
    department_name = str(category_policy["department_name"]) if (has_policy and category_policy.get("department_name")) else None

    raw_sla = category_policy.get("sla_days") if has_policy else None
    expected_sla_days = int(raw_sla) if isinstance(raw_sla, int) and not isinstance(raw_sla, bool) and raw_sla > 0 else None

    is_sensitive = True if not has_policy else (category_policy.get("sensitive") is not False)
    identity_hiding = True if not has_policy else (category_policy.get("identity_hiding") is not False)
    default_priority = str(category_policy["default_priority"]) if (has_policy and category_policy.get("default_priority")) else None

    # Deterministic urgency / survival detection (never downgrades upstream survival_risk=True).
    urgency = detect_urgency(
        safe_text,
        upstream_survival_risk=upstream_survival_risk,
        default_priority=default_priority,
    )

    # Human-review escalation rules (V9 deterministic safety gates).
    escalation_reasons: list[str] = []
    if not has_policy:
        escalation_reasons.append("R3_UNKNOWN_CATEGORY")
    if has_policy and is_sensitive:
        escalation_reasons.append("R1_SENSITIVE")
    if has_policy and identity_hiding:
        escalation_reasons.append("R5_HIDE_IDENTITY")
    if urgency.survival_risk:
        escalation_reasons.append("R2_SURVIVAL")
    if upstream_confidence is None or upstream_confidence < MIN_CONFIDENCE_FOR_ROUTINE:
        escalation_reasons.append("R3_UNCERTAIN")

    requires_human_review = bool(escalation_reasons)
    hide_identity = is_sensitive or identity_hiding or not has_policy

    # Optional historical retrieval (never crashes immediate guidance if retrieval fails).
    raw_hist = historical_matches
    if raw_hist is None and retrieval_fn is not None and safe_text:
        try:
            raw_hist = retrieval_fn(
                safe_text,
                category_id=category_id,
                locale=locale,
                top_k=3,
            )
        except Exception:
            raw_hist = {
                "retrieval_available": False,
                "abstained": True,
                "reason": "retrieval_unavailable",
                "matches": [],
            }
    historical_evidence = _safe_historical_block(raw_hist)

    domain, guidance = resolve_guidance(
        complaint_text=safe_text,
        category_name=category_name,
        subcategory_name=subcategory_name,
        is_sensitive=is_sensitive if has_policy else False,
        locale=locale,
    )

    summary = _build_deterministic_summary(
        locale=locale,
        domain=domain,
        department_name=department_name,
        expected_sla_days=expected_sla_days,
        urgent=urgency.urgent_detected,
        requires_human_review=requires_human_review,
    )

    llm_fallback_used = False
    if llm_rewriter is not None:
        try:
            candidate = str(llm_rewriter(summary) or "").strip()
            if not candidate or _FORBIDDEN_DECISION_CLAIMS_RE.search(candidate):
                llm_fallback_used = True
            else:
                summary = sanitize_grievance_text(candidate)
        except Exception:
            llm_fallback_used = True

    return {
        "locale": locale,
        "guidance_domain": domain,
        "summary": summary,
        "immediate_actions": guidance["immediate_actions"],
        "required_documents": guidance["required_documents"],
        "applicable_procedure": guidance["applicable_procedure"],
        "timeline": {
            "expected_sla_days": expected_sla_days,
            "department_id": department_id,
            "department_name": department_name,
            "source": "verified_category_master" if expected_sla_days is not None else "unavailable",
        },
        "urgency": {
            "urgent_detected": urgency.urgent_detected,
            "survival_risk": urgency.survival_risk,
            "signals": list(urgency.signals),
            "recommended_priority": urgency.recommended_priority,
        },
        "escalation": {
            "requires_human_review": requires_human_review,
            "hide_identity": hide_identity,
            "escalation_reasons": escalation_reasons,
        },
        "historical_evidence": historical_evidence,
        "safety": {
            "is_official_decision": False,
            "is_resolved": False,
            "can_close": False,
            "requires_citizen_confirmation": True,
            "llm_fallback_used": llm_fallback_used,
        },
    }
