"""Hybrid retrieval pipeline: dense + lexical -> RRF -> optional rerank (D10 / T25).

Enforces identical ``RetrievalScope`` on both lists before ranking, caps reranking to
the top ``rerank_top_n`` fused candidates (default 10), returns up to ``top_k`` (default 3),
and falls back cleanly to filtered RRF order when reranking is disabled or fails.
"""
from __future__ import annotations

import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from backend.app.intelligence.retrieval.dense_search import DenseCandidate
from backend.app.intelligence.retrieval.reranker import (
    DEFAULT_RERANK_TOP_N,
    CrossEncoderReranker,
)
from backend.app.intelligence.retrieval.rrf import DEFAULT_RRF_K, FusedCandidate, reciprocal_rank_fusion
from backend.app.intelligence.retrieval.scope import RetrievalScope
from backend.app.intelligence.retrieval.sparse_search import SparseCandidate

DEFAULT_FINAL_TOP_K = 3


@dataclass(frozen=True)
class HybridCandidate:
    """Final ranked historical evidence candidate (no raw text or vectors)."""

    grievance_id: str
    category_id: str
    department_id: str
    taluka: str
    evidence_reference: str
    score: float
    score_type: str  # "rerank_score" or "rrf_rank_score"
    rrf_score: float
    rerank_score: float | None
    dense_rank: int | None
    lexical_rank: int | None
    dense_similarity: float | None
    lexical_score: float | None
    sources: tuple[str, ...]


@dataclass(frozen=True)
class HybridSearchResponse:
    """Complete hybrid search result with explicit abstention and fallback metadata."""

    items: tuple[HybridCandidate, ...]
    abstained: bool
    reason: str | None
    fallback_used: bool
    fallback_reason: str | None
    rrf_k: int
    dense_count: int
    lexical_count: int
    elapsed_ms: float


def _to_hybrid_rrf(fused: Sequence[FusedCandidate]) -> list[HybridCandidate]:
    return [
        HybridCandidate(
            grievance_id=c.grievance_id,
            category_id=c.category_id,
            department_id=c.department_id,
            taluka=c.taluka,
            evidence_reference=c.evidence_reference,
            score=c.rrf_score,
            score_type="rrf_rank_score",
            rrf_score=c.rrf_score,
            rerank_score=None,
            dense_rank=c.dense_rank,
            lexical_rank=c.lexical_rank,
            dense_similarity=c.dense_similarity,
            lexical_score=c.lexical_score,
            sources=c.sources,
        )
        for c in fused
    ]


def fuse_and_rerank(
    *,
    query: str,
    dense_candidates: Sequence[DenseCandidate],
    lexical_candidates: Sequence[SparseCandidate],
    document_texts: Mapping[str, str] | None = None,
    reranker: CrossEncoderReranker | None = None,
    enable_rerank: bool = True,
    rrf_k: int = DEFAULT_RRF_K,
    rerank_top_n: int = DEFAULT_RERANK_TOP_N,
    top_k: int = DEFAULT_FINAL_TOP_K,
    min_lexical_score: float | None = None,
    require_meaningful_lexical: bool = True,
) -> HybridSearchResponse:
    """Fuse dense and lexical candidates with RRF, optionally rerank, and return top-k."""
    t0 = time.perf_counter()
    if isinstance(top_k, bool) or top_k < 1:
        raise ValueError(f"top_k must be a positive integer, got {top_k!r}.")
    if isinstance(rerank_top_n, bool) or rerank_top_n < 1:
        raise ValueError(f"rerank_top_n must be a positive integer, got {rerank_top_n!r}.")

    filtered_lexical = list(lexical_candidates)
    dense_ids = {c.grievance_id for c in dense_candidates}
    if min_lexical_score is not None:
        filtered_lexical = [
            c
            for c in filtered_lexical
            if c.grievance_id in dense_ids or c.lexical_score >= min_lexical_score
        ]
    if require_meaningful_lexical:
        filtered_lexical = [
            c
            for c in filtered_lexical
            if c.grievance_id in dense_ids or bool(getattr(c, "meaningful_terms", ()))
        ]

    fused = reciprocal_rank_fusion(
        dense_candidates,
        filtered_lexical,
        rrf_k=rrf_k,
    )
    if not fused:
        return HybridSearchResponse(
            items=(),
            abstained=True,
            reason="insufficient_evidence",
            fallback_used=False,
            fallback_reason=None,
            rrf_k=rrf_k,
            dense_count=len(dense_candidates),
            lexical_count=len(lexical_candidates),
            elapsed_ms=round((time.perf_counter() - t0) * 1000.0, 3),
        )

    if not enable_rerank or reranker is None:
        reason = "rerank_disabled" if not enable_rerank else "reranker_unavailable"
        return HybridSearchResponse(
            items=tuple(_to_hybrid_rrf(fused[:top_k])),
            abstained=False,
            reason=None,
            fallback_used=True,
            fallback_reason=reason,
            rrf_k=rrf_k,
            dense_count=len(dense_candidates),
            lexical_count=len(lexical_candidates),
            elapsed_ms=round((time.perf_counter() - t0) * 1000.0, 3),
        )

    to_rerank = fused[:rerank_top_n]
    texts_map = document_texts or {}
    pairs = [(query, str(texts_map.get(c.grievance_id, ""))) for c in to_rerank]

    if not any(doc.strip() for _, doc in pairs):
        return HybridSearchResponse(
            items=tuple(_to_hybrid_rrf(fused[:top_k])),
            abstained=False,
            reason=None,
            fallback_used=True,
            fallback_reason="rerank_texts_missing",
            rrf_k=rrf_k,
            dense_count=len(dense_candidates),
            lexical_count=len(lexical_candidates),
            elapsed_ms=round((time.perf_counter() - t0) * 1000.0, 3),
        )

    try:
        scores = reranker.score_pairs(pairs)
    except TimeoutError:
        return HybridSearchResponse(
            items=tuple(_to_hybrid_rrf(fused[:top_k])),
            abstained=False,
            reason=None,
            fallback_used=True,
            fallback_reason="rerank_timeout_fallback",
            rrf_k=rrf_k,
            dense_count=len(dense_candidates),
            lexical_count=len(lexical_candidates),
            elapsed_ms=round((time.perf_counter() - t0) * 1000.0, 3),
        )
    except Exception:
        return HybridSearchResponse(
            items=tuple(_to_hybrid_rrf(fused[:top_k])),
            abstained=False,
            reason=None,
            fallback_used=True,
            fallback_reason="rerank_error_fallback",
            rrf_k=rrf_k,
            dense_count=len(dense_candidates),
            lexical_count=len(lexical_candidates),
            elapsed_ms=round((time.perf_counter() - t0) * 1000.0, 3),
        )

    reranked = [
        HybridCandidate(
            grievance_id=cand.grievance_id,
            category_id=cand.category_id,
            department_id=cand.department_id,
            taluka=cand.taluka,
            evidence_reference=cand.evidence_reference,
            score=float(rscore),
            score_type="rerank_score",
            rrf_score=cand.rrf_score,
            rerank_score=float(rscore),
            dense_rank=cand.dense_rank,
            lexical_rank=cand.lexical_rank,
            dense_similarity=cand.dense_similarity,
            lexical_score=cand.lexical_score,
            sources=cand.sources,
        )
        for cand, rscore in zip(to_rerank, scores)
    ]
    reranked.sort(key=lambda c: (-c.score, -c.rrf_score, c.grievance_id))

    return HybridSearchResponse(
        items=tuple(reranked[:top_k]),
        abstained=False,
        reason=None,
        fallback_used=False,
        fallback_reason=None,
        rrf_k=rrf_k,
        dense_count=len(dense_candidates),
        lexical_count=len(lexical_candidates),
        elapsed_ms=round((time.perf_counter() - t0) * 1000.0, 3),
    )


def search_hybrid_local(
    *,
    query: str,
    query_embedding: Sequence[float],
    records: Sequence[Mapping[str, Any]],
    model_version: str,
    scope: RetrievalScope,
    reranker: CrossEncoderReranker | None = None,
    enable_rerank: bool = True,
    candidate_k: int = 15,
    rerank_top_n: int = DEFAULT_RERANK_TOP_N,
    top_k: int = DEFAULT_FINAL_TOP_K,
    rrf_k: int = DEFAULT_RRF_K,
    min_dense_similarity: float | None = None,
    min_lexical_score: float | None = None,
    require_meaningful_lexical: bool = True,
) -> HybridSearchResponse:
    """Run scoped dense + sparse local searches, fuse with RRF, and optionally rerank."""
    from backend.app.intelligence.retrieval.dense_search import search_dense_local
    from backend.app.intelligence.retrieval.sparse_search import search_sparse_local

    dense_hits = search_dense_local(
        query_embedding=query_embedding,
        records=records,
        model_version=model_version,
        scope=scope,
        top_k=candidate_k,
        min_similarity=min_dense_similarity,
    )
    sparse_hits = search_sparse_local(
        query=query,
        records=records,
        scope=scope,
        top_k=candidate_k,
    )
    # Build redacted text map strictly from candidate IDs returned by scoped searches.
    allowed_ids = {c.grievance_id for c in dense_hits} | {c.grievance_id for c in sparse_hits}
    text_map = {
        str(rec["grievance_id"]): str(rec.get("complaint_text_redacted", ""))
        for rec in records
        if str(rec.get("grievance_id")) in allowed_ids
    }
    return fuse_and_rerank(
        query=query,
        dense_candidates=dense_hits,
        lexical_candidates=sparse_hits,
        document_texts=text_map,
        reranker=reranker,
        enable_rerank=enable_rerank,
        rrf_k=rrf_k,
        rerank_top_n=rerank_top_n,
        top_k=top_k,
        min_lexical_score=min_lexical_score,
        require_meaningful_lexical=require_meaningful_lexical,
    )
