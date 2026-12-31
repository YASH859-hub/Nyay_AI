"""Offline CI-safe unit tests for D10: RRF fusion, reranker, and T25 fallback."""
from __future__ import annotations

import pytest

from backend.app.intelligence.retrieval.dense_search import DenseCandidate
from backend.app.intelligence.retrieval.hybrid_search import fuse_and_rerank, search_hybrid_local
from backend.app.intelligence.retrieval.reranker import CrossEncoderReranker
from backend.app.intelligence.retrieval.rrf import reciprocal_rank_fusion
from backend.app.intelligence.retrieval.scope import RetrievalScope
from backend.app.intelligence.retrieval.sparse_search import SparseCandidate
from backend.app.schemas.embedding import (
    DEFAULT_EMBEDDING_DIMENSION,
    DEFAULT_EMBEDDING_MODEL,
    DEFAULT_PREPROCESSING_VERSION,
)

PINNED_SHA = "0123456789abcdef0123456789abcdef01234567"


def _dense(gid: str, sim: float, taluka: str = "Hadgaon") -> DenseCandidate:
    return DenseCandidate(
        grievance_id=gid,
        category_id="C025",
        department_id="D015",
        taluka=taluka,
        cosine_distance=1.0 - sim,
        similarity_score=sim,
        evidence_reference=f"history:{gid}",
    )


def _sparse(gid: str, score: float, taluka: str = "Hadgaon") -> SparseCandidate:
    return SparseCandidate(
        grievance_id=gid,
        category_id="C025",
        department_id="D015",
        taluka=taluka,
        lexical_score=score,
        matched_terms=("ration",),
        evidence_reference=f"history:{gid}",
    )


def test_rrf_deduplicates_and_boosts_overlap():
    fused = reciprocal_rank_fusion(
        dense_candidates=[_dense("G1", 0.9), _dense("G2", 0.8), _dense("G3", 0.7)],
        lexical_candidates=[_sparse("G2", 5.0), _sparse("G4", 4.0)],
        rrf_k=60,
    )
    assert len(fused) == 4
    # G2 appears in both lists so it must outrank single-list items.
    assert fused[0].grievance_id == "G2"
    assert fused[0].dense_rank == 2
    assert fused[0].lexical_rank == 1
    assert fused[0].sources == ("dense", "lexical")
    assert fused[0].rrf_score == pytest.approx((1.0 / 62) + (1.0 / 61))


def test_hybrid_reranker_reorders_and_preserves_provenance():
    reranker = CrossEncoderReranker(
        scorer_fn=lambda pairs: [0.1 if "first" in doc else 0.9 for _, doc in pairs]
    )
    res = fuse_and_rerank(
        query="ration issue",
        dense_candidates=[_dense("G1", 0.95), _dense("G2", 0.70)],
        lexical_candidates=[_sparse("G1", 6.0)],
        document_texts={"G1": "first generic complaint", "G2": "exact ration shop match"},
        reranker=reranker,
        top_k=2,
    )
    assert res.abstained is False
    assert res.fallback_used is False
    assert res.items[0].grievance_id == "G2"
    assert res.items[0].score_type == "rerank_score"
    assert res.items[0].dense_rank == 2
    assert res.items[0].evidence_reference == "history:G2"


def test_t25_fallback_when_rerank_disabled_or_times_out():
    dense_hits = [_dense("G1", 0.9), _dense("G2", 0.8)]
    sparse_hits = [_sparse("G1", 5.0)]
    texts = {"G1": "ration issue", "G2": "water issue"}

    disabled = fuse_and_rerank(
        query="ration issue",
        dense_candidates=dense_hits,
        lexical_candidates=sparse_hits,
        document_texts=texts,
        reranker=CrossEncoderReranker(scorer_fn=lambda pairs: [0.5] * len(pairs)),
        enable_rerank=False,
    )
    assert disabled.fallback_used is True
    assert disabled.fallback_reason == "rerank_disabled"
    assert disabled.items[0].score_type == "rrf_rank_score"
    assert disabled.items[0].grievance_id == "G1"

    def _timeout(pairs):
        raise TimeoutError("reranker timed out")

    timed_out = fuse_and_rerank(
        query="ration issue",
        dense_candidates=dense_hits,
        lexical_candidates=sparse_hits,
        document_texts=texts,
        reranker=CrossEncoderReranker(scorer_fn=_timeout),
        enable_rerank=True,
    )
    assert timed_out.fallback_used is True
    assert timed_out.fallback_reason == "rerank_timeout_fallback"
    assert timed_out.items[0].grievance_id == "G1"


def test_hybrid_abstains_on_empty_candidates():
    res = fuse_and_rerank(
        query="unrelated query",
        dense_candidates=[],
        lexical_candidates=[],
    )
    assert res.abstained is True
    assert res.reason == "insufficient_evidence"
    assert res.items == ()


def test_search_hybrid_local_enforces_shared_scope():
    basis0 = [1.0] + [0.0] * (DEFAULT_EMBEDDING_DIMENSION - 1)
    records = [
        {
            "grievance_id": "G-ALLOWED",
            "category_id": "C025",
            "department_id": "D015",
            "broad_location_taluka": "Hadgaon",
            "status": "Closed",
            "sensitive": False,
            "identity_hiding": False,
            "complaint_text_redacted": "Ration distribution delayed in Hadgaon",
            "embedding_model": DEFAULT_EMBEDDING_MODEL,
            "model_version": PINNED_SHA,
            "preprocessing_version": DEFAULT_PREPROCESSING_VERSION,
            "embedding": basis0,
        },
        {
            "grievance_id": "G-SENSITIVE",
            "category_id": "C025",
            "department_id": "D015",
            "broad_location_taluka": "Hadgaon",
            "status": "Closed",
            "sensitive": True,
            "identity_hiding": False,
            "complaint_text_redacted": "Ration distribution delayed in Hadgaon",
            "embedding_model": DEFAULT_EMBEDDING_MODEL,
            "model_version": PINNED_SHA,
            "preprocessing_version": DEFAULT_PREPROCESSING_VERSION,
            "embedding": basis0,
        },
    ]
    res = search_hybrid_local(
        query="Ration distribution",
        query_embedding=basis0,
        records=records,
        model_version=PINNED_SHA,
        scope=RetrievalScope(
            allowed_departments=frozenset({"D015"}),
            include_sensitive=False,
            completed_only=True,
        ),
        enable_rerank=False,
    )
    assert [c.grievance_id for c in res.items] == ["G-ALLOWED"]
    assert res.fallback_used is True
    assert res.fallback_reason == "rerank_disabled"
