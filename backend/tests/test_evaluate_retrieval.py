"""Offline CI-safe unit tests for D11 retrieval stage-ablation evaluator."""
from __future__ import annotations

from backend.app.intelligence.retrieval.grounding import PINNED_E5_BASE_SHA
from backend.app.intelligence.retrieval.reranker import CrossEncoderReranker
from backend.app.schemas.embedding import (
    DEFAULT_EMBEDDING_DIMENSION,
    DEFAULT_EMBEDDING_MODEL,
    DEFAULT_PREPROCESSING_VERSION,
)
from scripts.evaluate_retrieval import evaluate_stages, load_eval_queries
from scripts.index_history import profile_and_split


def _basis(idx: int) -> list[float]:
    vec = [0.0] * DEFAULT_EMBEDDING_DIMENSION
    vec[idx] = 1.0
    return vec


def test_lexical_only_eval_on_real_fixture():
    queries = load_eval_queries()
    eligible = profile_and_split().eligible_evidence
    report = evaluate_stages(queries=queries, records=eligible, top_k=3)

    lex = report["stages"]["lexical_only"]
    assert lex["match_queries"] == 5
    assert lex["abstain_queries"] == 2
    assert lex["correct_abstentions"] == 2
    assert lex["abstention_accuracy"] == 1.0
    # Both English positive matches must hit@3; cross-language Devanagari misses lexical-only as expected.
    by_id = {r["query_id"]: r for r in lex["results"]}
    assert by_id["RET-Q01"]["hit_at_k"] is True
    assert by_id["RET-Q02"]["hit_at_k"] is True
    assert by_id["RET-Q06"]["abstained"] is True
    assert by_id["RET-Q07"]["abstained"] is True


def test_stage_ablation_dense_rrf_and_reranked():
    records = [
        {
            "grievance_id": "G1",
            "category_id": "C025",
            "department_id": "D015",
            "broad_location_taluka": "Hadgaon",
            "status": "Closed",
            "sensitive": False,
            "identity_hiding": False,
            "complaint_text_redacted": "Ration distribution delayed in Hadgaon",
            "embedding_model": DEFAULT_EMBEDDING_MODEL,
            "model_version": PINNED_E5_BASE_SHA,
            "preprocessing_version": DEFAULT_PREPROCESSING_VERSION,
            "embedding": _basis(0),
        },
        {
            "grievance_id": "G2",
            "category_id": "C015",
            "department_id": "D007",
            "broad_location_taluka": "Dharmabad",
            "status": "Closed",
            "sensitive": False,
            "identity_hiding": False,
            "complaint_text_redacted": "Community water point needs maintenance",
            "embedding_model": DEFAULT_EMBEDDING_MODEL,
            "model_version": PINNED_E5_BASE_SHA,
            "preprocessing_version": DEFAULT_PREPROCESSING_VERSION,
            "embedding": _basis(1),
        },
    ]
    queries = [
        {
            "query_id": "Q1",
            "locale": "hi",
            "query_text": "राशन वितरण समस्या",
            "scope": {"category_id": "C025", "taluka": "Hadgaon"},
            "expected_behavior": "match",
            "expected_grievance_ids": ["G1"],
        },
        {
            "query_id": "Q2",
            "locale": "en",
            "query_text": "orbital satellite launch refund",
            "scope": {},
            "expected_behavior": "abstain",
            "expected_grievance_ids": [],
        },
    ]
    q_embs = {"Q1": _basis(0), "Q2": _basis(2)}
    reranker = CrossEncoderReranker(scorer_fn=lambda pairs: [0.95] * len(pairs))

    report = evaluate_stages(
        queries=queries,
        records=records,
        query_embeddings=q_embs,
        reranker=reranker,
        top_k=3,
    )
    for stage in ("lexical_only", "dense_only", "hybrid_rrf", "hybrid_reranked"):
        assert stage in report["stages"]
        assert report["stages"][stage]["abstention_accuracy"] == 1.0
    assert report["stages"]["dense_only"]["hit_at_3"] == 1.0
    assert report["stages"]["hybrid_rrf"]["hit_at_3"] == 1.0
    assert report["stages"]["hybrid_reranked"]["hit_at_3"] == 1.0


def test_load_query_embeddings_json(tmp_path):
    import json
    from scripts.evaluate_retrieval import _load_query_embeddings

    qfile = tmp_path / "queries.json"
    qfile.write_text(json.dumps({"Q1": _basis(0)}), encoding="utf-8")
    loaded = _load_query_embeddings(qfile)
    assert loaded is not None and len(loaded["Q1"]) == DEFAULT_EMBEDDING_DIMENSION


def test_fix06_cli_missing_file_and_reranker_validation(tmp_path):
    import pytest
    from scripts.evaluate_retrieval import evaluate_stages, main

    # Missing explicit query embeddings file returns nonzero exit code.
    rc = main(["--query-embeddings", str(tmp_path / "missing.json"), "--stages", "dense_only"])
    assert rc == 1

    # Empty / unknown stage rejected.
    assert main(["--stages"]) == 1
    assert main(["--stages", "nonexistent_stage"]) == 1

    # Explicitly requested hybrid_reranked without reranker fails closed unless allow_degraded=True.
    queries = load_eval_queries()[:1]
    q_embs = {queries[0]["query_id"]: _basis(0)}
    with pytest.raises(ValueError, match="requires a configured reranker"):
        evaluate_stages(
            queries=queries,
            records=profile_and_split().eligible_evidence[:2],
            query_embeddings=q_embs,
            stages=["hybrid_reranked"],
        )

    # With allow_degraded=True it explicitly reports unavailable_stages instead of pretending success.
    degraded = evaluate_stages(
        queries=queries,
        records=profile_and_split().eligible_evidence[:2],
        query_embeddings=q_embs,
        stages=["lexical_only", "hybrid_reranked"],
        allow_degraded=True,
    )
    assert "hybrid_reranked" in degraded["unavailable_stages"]
    assert "hybrid_reranked" not in degraded["executed_stages"]
