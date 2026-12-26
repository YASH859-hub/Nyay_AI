"""Evidence grounding, rationale formatting, and abstention rules for Agent 03 (D12/D22).

Never turns a historical resolution into a verified current diagnosis, and never
exposes raw text unless explicitly supplied via an approved redacted projection map.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from backend.app.intelligence.retrieval.hybrid_search import HybridCandidate, HybridSearchResponse
from backend.app.schemas.embedding import sanitize_grievance_text

# Initial calibrated floor based on live Google Colab e5-base run (unrelated ~0.75-0.80,
# relevant EN/HI/MR ~0.90-0.92). Re-calibrate on the full 435-row corpus in evaluation.
DEFAULT_ABSTENTION_SIMILARITY = 0.83

# Pinned immutable HuggingFace commit SHA for intfloat/multilingual-e5-base (Colab 2026-12-24).
PINNED_E5_BASE_SHA = "d128750597153bb5987e10b1c3493a34e5a4502a"


def build_relevance_rationale(
    candidate: HybridCandidate,
    *,
    query_category_id: str | None = None,
    query_taluka: str | None = None,
) -> str:
    """Create a concise, deterministic, evidence-based explanation for a match."""
    reasons: list[str] = []
    if query_category_id and candidate.category_id == query_category_id:
        reasons.append(f"same category ({candidate.category_id})")
    if query_taluka and candidate.taluka == query_taluka:
        reasons.append(f"same taluka ({candidate.taluka})")
    if candidate.sources:
        joined = "+".join(candidate.sources)
        reasons.append(f"matched via {joined}")
    if candidate.dense_rank is not None:
        reasons.append(f"dense rank #{candidate.dense_rank}")
    if candidate.lexical_rank is not None:
        reasons.append(f"lexical rank #{candidate.lexical_rank}")
    if not reasons:
        reasons.append("matched scoped historical record")
    return "Historical precedent: " + ", ".join(reasons) + ". Past outcome is not a verified current diagnosis."


def ground_hybrid_response(
    response: HybridSearchResponse,
    *,
    query_category_id: str | None = None,
    query_taluka: str | None = None,
    resolution_summaries: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Convert a ``HybridSearchResponse`` into grounded, privacy-safe evidence payload."""
    if response.abstained or not response.items:
        return {
            "matches": [],
            "abstained": True,
            "reason": response.reason or "insufficient_evidence",
            "blocker_status": "unknown",
            "fallback_used": response.fallback_used,
            "fallback_reason": response.fallback_reason,
            "elapsed_ms": response.elapsed_ms,
        }

    approved_summaries = resolution_summaries or {}
    matches: list[dict[str, Any]] = []
    for item in response.items:
        raw_summary = approved_summaries.get(item.grievance_id)
        safe_summary: str | None = None
        if isinstance(raw_summary, str) and raw_summary.strip():
            safe_summary = sanitize_grievance_text(raw_summary)

        matches.append(
            {
                "reference_id": item.grievance_id,
                "evidence_reference": item.evidence_reference,
                "category_id": item.category_id,
                "department_id": item.department_id,
                "taluka": item.taluka,
                "score": round(float(item.score), 6),
                "score_type": item.score_type,
                "similarity_score": (
                    round(float(item.dense_similarity), 6)
                    if item.dense_similarity is not None
                    else None
                ),
                "dense_rank": item.dense_rank,
                "lexical_rank": item.lexical_rank,
                "sources": list(item.sources),
                "why_relevant": build_relevance_rationale(
                    item,
                    query_category_id=query_category_id,
                    query_taluka=query_taluka,
                ),
                "resolution_summary": safe_summary,
                "is_verified_diagnosis": False,
                "can_close": False,
            }
        )

    return {
        "matches": matches,
        "abstained": False,
        "reason": None,
        "blocker_status": "candidate_only",
        "fallback_used": response.fallback_used,
        "fallback_reason": response.fallback_reason,
        "elapsed_ms": response.elapsed_ms,
    }
