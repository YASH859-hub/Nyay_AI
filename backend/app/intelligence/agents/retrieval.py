"""Agent 03: Historical evidence retrieval interface (P3 / D12 / D22).

Provides ``retrieve_similar_grievances(...)`` as a stable, fail-safe callable for
Phase 6 integration. Never raises on backend/model failures so intake triage and
urgent survival checks are never blocked.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from backend.app.intelligence.retrieval.dense_search import search_dense_db
from backend.app.intelligence.retrieval.embeddings import E5Embedder
from backend.app.intelligence.retrieval.grounding import (
    DEFAULT_ABSTENTION_SIMILARITY,
    PINNED_E5_BASE_SHA,
    ground_hybrid_response,
)
from backend.app.intelligence.retrieval.hybrid_search import (
    fuse_and_rerank,
    search_hybrid_local,
)
from backend.app.intelligence.retrieval.reranker import CrossEncoderReranker
from backend.app.intelligence.retrieval.scope import RetrievalScope
from backend.app.schemas.embedding import (
    DEFAULT_EMBEDDING_MODEL,
    MAX_TOP_K,
    MIN_TOP_K,
    sanitize_grievance_text,
)


def _unavailable_response(
    *,
    reason: str,
    embedding_model: str,
    model_version: str,
) -> dict[str, Any]:
    return {
        "matches": [],
        "retrieval_available": False,
        "abstained": True,
        "reason": reason,
        "blocker_status": "unknown",
        "fallback_used": True,
        "fallback_reason": reason,
        "embedding_model": embedding_model,
        "model_version": model_version,
    }


def _validate_top_k(top_k: int) -> int:
    if isinstance(top_k, bool) or not isinstance(top_k, int):
        raise ValueError("top_k must be an integer.")
    if top_k < MIN_TOP_K or top_k > MAX_TOP_K:
        raise ValueError(f"top_k must be between {MIN_TOP_K} and {MAX_TOP_K}, got {top_k}.")
    return top_k


def retrieve_similar_grievances(
    query_text: str,
    *,
    category_id: str | None = None,
    taluka_name: str | None = None,
    department_id: str | None = None,
    top_k: int = 5,
    locale: str = "en",
    allowed_departments: frozenset[str] | None = None,
    allowed_talukas: frozenset[str] | None = None,
    include_sensitive: bool = False,
    min_dense_similarity: float | None = DEFAULT_ABSTENTION_SIMILARITY,
    min_lexical_score: float | None = 0.5,
    require_meaningful_lexical: bool = True,
    embedder: E5Embedder | None = None,
    embedding_service: Any | None = None,
    records: Sequence[Mapping[str, Any]] | None = None,
    reranker: CrossEncoderReranker | None = None,
    enable_rerank: bool = True,
    candidate_k: int = 15,
    embedding_model: str = DEFAULT_EMBEDDING_MODEL,
    model_version: str = PINNED_E5_BASE_SHA,
    resolution_summaries: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Retrieve grounded, privacy-safe historical grievance precedents.

    Modes:
    - ``embedding_service`` provided: delegates cosine search to Yash's
      ``HistoricalEmbeddingService.search_similar_cases`` with pre-LIMIT filters.
    - ``records`` provided: runs scoped local hybrid search (dense + lexical + RRF +
      optional reranker fallback).
    - Neither provided: fails safely with ``retrieval_available=False``.

    Treats ``query_text`` and retrieved content strictly as untrusted data.
    """
    validated_k = _validate_top_k(top_k)

    try:
        safe_query = sanitize_grievance_text(query_text)
    except ValueError:
        return {
            "matches": [],
            "retrieval_available": True,
            "abstained": True,
            "reason": "invalid_query",
            "blocker_status": "unknown",
            "fallback_used": False,
            "fallback_reason": None,
            "embedding_model": embedding_model,
            "model_version": model_version,
            "locale": locale,
        }

    if embedding_service is None and records is None:
        return _unavailable_response(
            reason="retrieval_backend_unconfigured",
            embedding_model=embedding_model,
            model_version=model_version,
        )

    # Fail closed immediately on empty allowlists or explicit filter outside allowlist (FIX-01).
    if allowed_departments is not None and (
        not allowed_departments or (department_id is not None and department_id not in allowed_departments)
    ):
        return {
            "matches": [],
            "retrieval_available": True,
            "abstained": True,
            "reason": "unauthorized_scope",
            "blocker_status": "unknown",
            "fallback_used": False,
            "fallback_reason": None,
            "embedding_model": embedding_model,
            "model_version": model_version,
            "locale": locale,
        }
    if allowed_talukas is not None and (
        not allowed_talukas or (taluka_name is not None and taluka_name not in allowed_talukas)
    ):
        return {
            "matches": [],
            "retrieval_available": True,
            "abstained": True,
            "reason": "unauthorized_scope",
            "blocker_status": "unknown",
            "fallback_used": False,
            "fallback_reason": None,
            "embedding_model": embedding_model,
            "model_version": model_version,
            "locale": locale,
        }

    scope = RetrievalScope(
        category_id=category_id,
        department_id=department_id,
        taluka=taluka_name,
        allowed_departments=allowed_departments,
        allowed_talukas=allowed_talukas,
        include_sensitive=include_sensitive,
        completed_only=True,
    )

    try:
        active_embedder = embedder or E5Embedder(
            model_name=embedding_model,
            revision=model_version,
        )
        query_embedding = active_embedder.embed_query(safe_query, sanitize=True)

        if embedding_service is not None:
            dense_hits = search_dense_db(
                service=embedding_service,
                query_embedding=query_embedding,
                model_version=model_version,
                embedding_model=embedding_model,
                top_k=validated_k,
                min_similarity=min_dense_similarity,
                category_id=category_id,
                department_id=department_id,
                taluka=taluka_name,
                allowed_departments=allowed_departments,
                allowed_talukas=allowed_talukas,
                completed_only=True,
            )
            # Defensive safeguard after DB-side pre-ranking authorization (FIX-01).
            if allowed_departments is not None:
                dense_hits = [h for h in dense_hits if h.department_id in allowed_departments]
            if allowed_talukas is not None:
                dense_hits = [h for h in dense_hits if h.taluka in allowed_talukas]

            hybrid = fuse_and_rerank(
                query=safe_query,
                dense_candidates=dense_hits,
                lexical_candidates=[],
                reranker=reranker,
                enable_rerank=False,  # DB mode currently returns metadata without raw text.
                top_k=validated_k,
            )
        else:
            assert records is not None
            hybrid = search_hybrid_local(
                query=safe_query,
                query_embedding=query_embedding,
                records=records,
                model_version=model_version,
                scope=scope,
                reranker=reranker,
                enable_rerank=enable_rerank,
                candidate_k=candidate_k,
                top_k=validated_k,
                min_dense_similarity=min_dense_similarity,
                min_lexical_score=min_lexical_score,
                require_meaningful_lexical=require_meaningful_lexical,
            )
    except TimeoutError:
        return _unavailable_response(
            reason="retrieval_timeout",
            embedding_model=embedding_model,
            model_version=model_version,
        )
    except Exception:
        return _unavailable_response(
            reason="retrieval_unavailable",
            embedding_model=embedding_model,
            model_version=model_version,
        )

    grounded = ground_hybrid_response(
        hybrid,
        query_category_id=category_id,
        query_taluka=taluka_name,
        resolution_summaries=resolution_summaries,
    )
    grounded["retrieval_available"] = True
    grounded["embedding_model"] = embedding_model
    grounded["model_version"] = model_version
    grounded["locale"] = locale
    return grounded
