"""Reciprocal Rank Fusion (RRF) for combining dense and lexical candidate lists (D10).

RRF scores are rank-aggregation signals only — never calibrated probabilities or
policy confidence scores.
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

DEFAULT_RRF_K = 60


class RankedCandidate(Protocol):
    grievance_id: str
    category_id: str
    department_id: str
    taluka: str
    evidence_reference: str


@dataclass(frozen=True)
class FusedCandidate:
    """Deduplicated candidate combining dense and lexical ranks."""

    grievance_id: str
    category_id: str
    department_id: str
    taluka: str
    evidence_reference: str
    rrf_score: float
    dense_rank: int | None
    lexical_rank: int | None
    dense_similarity: float | None
    lexical_score: float | None
    sources: tuple[str, ...]
    score_type: str = "rrf_rank_score"


def reciprocal_rank_fusion(
    dense_candidates: Sequence[RankedCandidate],
    lexical_candidates: Sequence[RankedCandidate],
    *,
    rrf_k: int = DEFAULT_RRF_K,
    max_results: int | None = None,
) -> list[FusedCandidate]:
    """Fuse dense and lexical ranked lists by ``grievance_id`` using RRF.

    Formula: ``sum(1.0 / (rrf_k + rank))`` for 1-indexed ``rank`` in each list
    where the candidate appears. Ties break deterministically by ``grievance_id``.
    """
    if isinstance(rrf_k, bool) or not isinstance(rrf_k, int) or rrf_k < 1:
        raise ValueError(f"rrf_k must be a positive integer, got {rrf_k!r}.")
    if max_results is not None and (isinstance(max_results, bool) or max_results < 1):
        raise ValueError(f"max_results must be a positive integer, got {max_results!r}.")

    merged: dict[str, dict] = {}

    for rank, cand in enumerate(dense_candidates, start=1):
        gid = cand.grievance_id
        entry = merged.setdefault(
            gid,
            {
                "grievance_id": gid,
                "category_id": cand.category_id,
                "department_id": cand.department_id,
                "taluka": cand.taluka,
                "evidence_reference": cand.evidence_reference,
                "rrf_score": 0.0,
                "dense_rank": None,
                "lexical_rank": None,
                "dense_similarity": None,
                "lexical_score": None,
                "sources": [],
            },
        )
        # Only count the highest rank if a caller accidentally passes duplicates.
        if entry["dense_rank"] is None:
            entry["dense_rank"] = rank
            entry["dense_similarity"] = float(getattr(cand, "similarity_score", 0.0))
            entry["rrf_score"] += 1.0 / (rrf_k + rank)
            entry["sources"].append("dense")

    for rank, cand in enumerate(lexical_candidates, start=1):
        gid = cand.grievance_id
        entry = merged.setdefault(
            gid,
            {
                "grievance_id": gid,
                "category_id": cand.category_id,
                "department_id": cand.department_id,
                "taluka": cand.taluka,
                "evidence_reference": cand.evidence_reference,
                "rrf_score": 0.0,
                "dense_rank": None,
                "lexical_rank": None,
                "dense_similarity": None,
                "lexical_score": None,
                "sources": [],
            },
        )
        if entry["lexical_rank"] is None:
            entry["lexical_rank"] = rank
            entry["lexical_score"] = float(getattr(cand, "lexical_score", 0.0))
            entry["rrf_score"] += 1.0 / (rrf_k + rank)
            entry["sources"].append("lexical")

    fused = [
        FusedCandidate(
            grievance_id=entry["grievance_id"],
            category_id=entry["category_id"],
            department_id=entry["department_id"],
            taluka=entry["taluka"],
            evidence_reference=entry["evidence_reference"],
            rrf_score=entry["rrf_score"],
            dense_rank=entry["dense_rank"],
            lexical_rank=entry["lexical_rank"],
            dense_similarity=entry["dense_similarity"],
            lexical_score=entry["lexical_score"],
            sources=tuple(entry["sources"]),
        )
        for entry in merged.values()
    ]
    fused.sort(key=lambda c: (-c.rrf_score, c.grievance_id))
    return fused[:max_results] if max_results is not None else fused
