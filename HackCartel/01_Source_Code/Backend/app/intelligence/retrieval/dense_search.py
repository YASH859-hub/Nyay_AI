"""Dense cosine-distance retrieval helper aligned with Phase 4A.1 (D07).

Supports both:
- ``search_dense_db``: Delegates pre-LIMIT filtered cosine search to Yash's
  ``HistoricalEmbeddingService.search_similar_cases``.
- ``search_dense_local``: Exact in-memory cosine scan over scoped cached vectors
  for offline evaluation, ablation, and unit tests.

Similarity scores (``1 - cosine_distance`` in ``[-1, 1]``) are ranking signals only,
never calibrated probabilities or policy decisions.
"""
from __future__ import annotations

import datetime
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from backend.app.intelligence.retrieval.embeddings import cosine_similarity
from backend.app.intelligence.retrieval.scope import RetrievalScope, is_record_in_scope, record_taluka
from backend.app.schemas.embedding import (
    DEFAULT_EMBEDDING_DIMENSION,
    DEFAULT_EMBEDDING_MODEL,
    DEFAULT_PREPROCESSING_VERSION,
    MAX_TOP_K,
    MIN_TOP_K,
    validate_embedding_vector,
)

DEFAULT_DENSE_TOP_K = 15


@dataclass(frozen=True)
class DenseCandidate:
    """Scoped dense retrieval candidate without raw text or raw vectors."""

    grievance_id: str
    category_id: str
    department_id: str
    taluka: str
    cosine_distance: float
    similarity_score: float
    evidence_reference: str
    score_type: str = "cosine_similarity"
    source: str = "dense"


def _validate_top_k(top_k: int) -> int:
    if isinstance(top_k, bool) or not isinstance(top_k, int):
        raise ValueError("top_k must be an integer.")
    if top_k < MIN_TOP_K or top_k > MAX_TOP_K:
        raise ValueError(f"top_k must be between {MIN_TOP_K} and {MAX_TOP_K}, got {top_k}.")
    return top_k


def search_dense_db(
    *,
    service: Any,
    query_embedding: Sequence[float],
    model_version: str,
    embedding_model: str = DEFAULT_EMBEDDING_MODEL,
    preprocessing_version: str = DEFAULT_PREPROCESSING_VERSION,
    top_k: int = DEFAULT_DENSE_TOP_K,
    min_similarity: float | None = None,
    category_id: str | None = None,
    department_id: str | None = None,
    taluka: str | None = None,
    allowed_departments: frozenset[str] | None = None,
    allowed_talukas: frozenset[str] | None = None,
    completed_only: bool = True,
    submission_date_from: datetime.date | None = None,
    submission_date_to: datetime.date | None = None,
) -> list[DenseCandidate]:
    """Query ``HistoricalEmbeddingService.search_similar_cases`` with cosine ordering."""
    validated_k = _validate_top_k(top_k)
    kwargs: dict[str, Any] = {
        "query_embedding": query_embedding,
        "embedding_model": embedding_model,
        "model_version": model_version,
        "preprocessing_version": preprocessing_version,
        "top_k": validated_k,
        "min_similarity": min_similarity,
        "category_id": category_id,
        "department_id": department_id,
        "taluka": taluka,
        "completed_only": completed_only,
        "submission_date_from": submission_date_from,
        "submission_date_to": submission_date_to,
        "require_normalized": True,
    }
    if allowed_departments is not None:
        kwargs["allowed_departments"] = allowed_departments
    if allowed_talukas is not None:
        kwargs["allowed_talukas"] = allowed_talukas

    response = service.search_similar_cases(**kwargs)
    candidates = [
        DenseCandidate(
            grievance_id=item.grievance_id,
            category_id=item.category_id,
            department_id=item.department_id,
            taluka=item.taluka,
            cosine_distance=float(item.cosine_distance),
            similarity_score=float(item.similarity_score),
            evidence_reference=item.evidence_reference,
        )
        for item in response.items
    ]
    candidates.sort(key=lambda c: (c.cosine_distance, c.grievance_id))
    return candidates


def search_dense_local(
    *,
    query_embedding: Sequence[float],
    records: Sequence[Mapping[str, Any]],
    model_version: str,
    embedding_model: str = DEFAULT_EMBEDDING_MODEL,
    preprocessing_version: str = DEFAULT_PREPROCESSING_VERSION,
    embedding_dimension: int = DEFAULT_EMBEDDING_DIMENSION,
    top_k: int = DEFAULT_DENSE_TOP_K,
    min_similarity: float | None = None,
    category_id: str | None = None,
    department_id: str | None = None,
    taluka: str | None = None,
    include_sensitive: bool = False,
    scope: RetrievalScope | None = None,
) -> list[DenseCandidate]:
    """Exact cosine-distance scan over scoped, contract-matched cached vector records."""
    validated_k = _validate_top_k(top_k)
    if min_similarity is not None and not (-1.0 <= min_similarity <= 1.0):
        raise ValueError("min_similarity must be between -1.0 and 1.0.")

    effective_scope = scope or RetrievalScope(
        category_id=category_id,
        department_id=department_id,
        taluka=taluka,
        include_sensitive=include_sensitive,
    )

    query_vec = validate_embedding_vector(
        query_embedding,
        expected_dimension=embedding_dimension,
        require_normalized=True,
    )

    scored: list[DenseCandidate] = []
    for rec in records:
        # Strict contract isolation.
        if (
            rec.get("embedding_model") != embedding_model
            or rec.get("model_version") != model_version
            or rec.get("preprocessing_version") != preprocessing_version
        ):
            continue

        # Fail-closed privacy & scope filtering BEFORE ranking / top-k truncation.
        if not is_record_in_scope(rec, effective_scope):
            continue
        rec_taluka = record_taluka(rec)

        vec = validate_embedding_vector(
            rec["embedding"],
            expected_dimension=embedding_dimension,
            require_normalized=True,
        )
        similarity = cosine_similarity(query_vec, vec)
        distance = max(0.0, min(2.0, 1.0 - similarity))
        if min_similarity is not None and similarity < min_similarity:
            continue

        gid = str(rec["grievance_id"])
        scored.append(
            DenseCandidate(
                grievance_id=gid,
                category_id=str(rec["category_id"]),
                department_id=str(rec["department_id"]),
                taluka=str(rec_taluka),
                cosine_distance=distance,
                similarity_score=similarity,
                evidence_reference=f"history:{gid}",
            )
        )

    scored.sort(key=lambda c: (c.cosine_distance, c.grievance_id))
    return scored[:validated_k]
