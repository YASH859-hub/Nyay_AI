from __future__ import annotations

import datetime as dt
import math
from typing import Any
import uuid

from backend.app.database.catalog import load_catalog
from backend.app.intelligence.orchestration import (
    AgentId,
    CallerScope,
    PgVectorRetrievalSearchAdapter,
)
from backend.app.schemas.embedding import (
    DEFAULT_EMBEDDING_MODEL,
    EmbeddingSearchResponse,
    EmbeddingSearchResult,
)


class _FakeEmbedder:
    def __init__(self, *, should_fail: bool = False) -> None:
        self._fail = should_fail

    def embed_query(self, text_value: str, *, sanitize: bool = True) -> list[float]:
        if self._fail:
            raise RuntimeError("offline model init blocked")
        return [0.1] * 768


class _FakeEmbeddingService:
    def __init__(self, results: tuple[EmbeddingSearchResult, ...]) -> None:
        self._results = results

    def search_similar_cases(self, **kwargs: Any) -> EmbeddingSearchResponse:
        return EmbeddingSearchResponse(
            items=self._results,
            returned_count=len(self._results),
            requested_top_k=max(1, len(self._results)),
            embedding_model=DEFAULT_EMBEDDING_MODEL,
            model_version="pinned-sha",
            preprocessing_version="v1",
            completed_only=True,
        )


def _staff_scope(dept_id: str) -> CallerScope:
    return CallerScope(
        caller_id=str(uuid.uuid4()),
        role="OFFICER",
        agent_id=AgentId.A03,
        allowed_departments=(dept_id,),
        department_roles={dept_id: "OFFICER"},
        allowed_talukas=(),
        include_sensitive=False,
        trace_id="trace-ret-score",
    )


def _routine_cat():
    catalog = load_catalog()
    return next(c for c in catalog.categories.values() if not c.sensitive)


def test_pgvector_adapter_preserves_cosine_similarity_and_rrf_score_types() -> None:
    cat = _routine_cat()
    svc = _FakeEmbeddingService(
        (
            EmbeddingSearchResult(
                grievance_id="HIST-DENSE-01",
                category_id=cat.category_id,
                category=cat.category,
                subcategory=cat.subcategory,
                department_id=cat.responsible_department_id,
                taluka="Hadgaon",
                similarity_score=0.85,
                cosine_distance=0.15,
                submission_date=dt.date(2025, 1, 10),
                resolution_date=dt.date(2025, 1, 12),
                resolution_days=2,
                sla_days=cat.sla_days,
                resolution_status="COMPLETED",
                priority="MEDIUM",
                has_resolution_evidence=True,
                evidence_reference="HIST-DENSE-01",
            ),
        )
    )
    adapter = PgVectorRetrievalSearchAdapter(svc, embedder=_FakeEmbedder())  # type: ignore[arg-type]
    pkg = adapter.search_historical_evidence(
        query_redacted="Water pump breakdown near Ward 4 primary school",
        locale="en",
        category_id=cat.category_id,
        taluka_name="Hadgaon",
        top_k=3,
        scope=_staff_scope(cat.responsible_department_id),
    )
    assert pkg.backend_available is True
    assert pkg.abstained is False
    assert len(pkg.results) == 1
    item = pkg.results[0]
    # Live DB path goes through fuse_and_rerank -> preserves rrf_rank_score AND raw cosine_similarity=0.85
    assert item.score_type == "rrf_rank_score"
    assert item.ranking_score is not None and item.ranking_score < 0.1
    assert item.cosine_similarity is not None and math.isclose(item.cosine_similarity, 0.85, rel_tol=1e-6)
    assert item.dense_rank == 1


def test_pgvector_adapter_preserves_rrf_rerank_and_lexical_score_types_without_relabeling(
    monkeypatch: Any,
) -> None:
    cat = _routine_cat()
    scope = _staff_scope(cat.responsible_department_id)

    for raw_match, expected_type in (
        (
            {
                "reference_id": "HIST-RRF-01",
                "score": 0.016393,
                "score_type": "rrf_rank_score",
                "similarity_score": 0.85,
                "dense_rank": 1,
                "lexical_rank": 2,
                "sources": ["dense", "lexical"],
                "category_id": cat.category_id,
                "department_id": cat.responsible_department_id,
                "taluka": "Hadgaon",
                "why_relevant": "Hybrid RRF precedent",
            },
            "rrf_rank_score",
        ),
        (
            {
                "reference_id": "HIST-RERANK-01",
                "score": 0.77,
                "score_type": "rerank_score",
                "similarity_score": 0.85,
                "dense_rank": 2,
                "sources": ["dense", "reranker"],
                "category_id": cat.category_id,
                "department_id": cat.responsible_department_id,
                "taluka": "Hadgaon",
                "why_relevant": "Reranked precedent",
            },
            "rerank_score",
        ),
        (
            {
                "reference_id": "HIST-LEX-01",
                "score": 0.62,
                "score_type": "lexical_score",
                "similarity_score": None,
                "lexical_rank": 1,
                "sources": ["lexical"],
                "category_id": cat.category_id,
                "department_id": cat.responsible_department_id,
                "taluka": "Hadgaon",
                "why_relevant": "Lexical match",
            },
            "lexical_score",
        ),
    ):
        monkeypatch.setattr(
            "backend.app.intelligence.orchestration.adapters.retrieve_similar_grievances",
            lambda **kwargs: {
                "retrieval_available": True,
                "abstained": False,
                "matches": [raw_match],
            },
        )
        adapter = PgVectorRetrievalSearchAdapter(_FakeEmbeddingService([]), embedder=_FakeEmbedder())  # type: ignore[arg-type]
        pkg = adapter.search_historical_evidence(
            query_redacted="Broken pump",
            locale="en",
            category_id=cat.category_id,
            taluka_name="Hadgaon",
            top_k=3,
            scope=scope,
        )
        assert pkg.abstained is False
        assert len(pkg.results) == 1
        item = pkg.results[0]
        assert item.score_type == expected_type
        assert math.isclose(item.ranking_score, raw_match["score"], rel_tol=1e-6)
        assert item.cosine_similarity == raw_match["similarity_score"]
        assert item.dense_rank == raw_match.get("dense_rank")
        assert item.lexical_rank == raw_match.get("lexical_rank")


def test_pgvector_adapter_rejects_invalid_or_non_finite_scores_and_handles_empty_or_unavailable(
    monkeypatch: Any,
) -> None:
    cat = _routine_cat()
    scope = _staff_scope(cat.responsible_department_id)
    adapter = PgVectorRetrievalSearchAdapter(_FakeEmbeddingService([]), embedder=_FakeEmbedder())  # type: ignore[arg-type]

    # Empty
    monkeypatch.setattr(
        "backend.app.intelligence.orchestration.adapters.retrieve_similar_grievances",
        lambda **kwargs: {"retrieval_available": True, "abstained": True, "reason": "no_matches", "matches": []},
    )
    empty_pkg = adapter.search_historical_evidence(
        query_redacted="Pump", locale="en", category_id=cat.category_id, taluka_name="Hadgaon", top_k=3, scope=scope
    )
    assert empty_pkg.backend_available is True
    assert empty_pkg.abstained is True
    assert empty_pkg.results == ()

    # Unavailable
    monkeypatch.setattr(
        "backend.app.intelligence.orchestration.adapters.retrieve_similar_grievances",
        lambda **kwargs: {"retrieval_available": False, "abstained": True, "reason": "embedder_failed", "matches": []},
    )
    unavail_pkg = adapter.search_historical_evidence(
        query_redacted="Pump", locale="en", category_id=cat.category_id, taluka_name="Hadgaon", top_k=3, scope=scope
    )
    assert unavail_pkg.backend_available is False
    assert unavail_pkg.abstained is True

    # Invalid score_type
    monkeypatch.setattr(
        "backend.app.intelligence.orchestration.adapters.retrieve_similar_grievances",
        lambda **kwargs: {
            "retrieval_available": True,
            "matches": [{"reference_id": "X1", "score": 0.5, "score_type": "mystery_metric"}],
        },
    )
    bad_type = adapter.search_historical_evidence(
        query_redacted="Pump", locale="en", category_id=cat.category_id, taluka_name="Hadgaon", top_k=3, scope=scope
    )
    assert bad_type.abstained is True
    assert bad_type.reason == "invalid_retrieval_score_type"

    # Non-finite NaN score
    monkeypatch.setattr(
        "backend.app.intelligence.orchestration.adapters.retrieve_similar_grievances",
        lambda **kwargs: {
            "retrieval_available": True,
            "matches": [{"reference_id": "X2", "score": float("nan"), "score_type": "cosine_similarity"}],
        },
    )
    bad_num = adapter.search_historical_evidence(
        query_redacted="Pump", locale="en", category_id=cat.category_id, taluka_name="Hadgaon", top_k=3, scope=scope
    )
    assert bad_num.abstained is True
    assert bad_num.reason == "invalid_retrieval_score"
