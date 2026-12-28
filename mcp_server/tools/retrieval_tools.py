"""A03 historical retrieval read-only MCP tools (D13)."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from backend.app.intelligence.agents.retrieval import retrieve_similar_grievances
from backend.app.intelligence.retrieval.scope import RetrievalScope, is_record_in_scope
from backend.app.intelligence.retrieval.sparse_search import search_sparse_local
from mcp_server.auth import CallerScope, ScopeDeniedError

MAX_K = 15


def _bound_k(raw_k: Any, default: int = 3) -> int:
    if raw_k is None:
        return default
    if isinstance(raw_k, bool) or not isinstance(raw_k, int):
        return default
    return max(1, min(MAX_K, raw_k))


def semantic_search(
    scope: CallerScope,
    arguments: Mapping[str, Any],
    *,
    embedder: Any = None,
    embedding_service: Any = None,
    records: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    # Always enforce completed_only=True and verified CallerScope (never trust caller include_sensitive).
    return retrieve_similar_grievances(
        str(arguments.get("query", "")),
        category_id=arguments.get("category_id"),
        taluka_name=arguments.get("taluka"),
        department_id=arguments.get("department_id"),
        top_k=_bound_k(arguments.get("k"), default=3),
        locale=str(arguments.get("locale", "en")),
        allowed_departments=scope.allowed_departments,
        allowed_talukas=scope.allowed_talukas,
        include_sensitive=scope.include_sensitive,
        embedder=embedder,
        embedding_service=embedding_service,
        records=records,
        enable_rerank=False,
    )


def lexical_search(
    scope: CallerScope,
    arguments: Mapping[str, Any],
    *,
    records: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    r_scope = RetrievalScope(
        category_id=arguments.get("category_id"),
        department_id=arguments.get("department_id"),
        taluka=arguments.get("taluka"),
        allowed_departments=scope.allowed_departments,
        allowed_talukas=scope.allowed_talukas,
        include_sensitive=scope.include_sensitive,
        completed_only=True,
    )
    hits = search_sparse_local(
        query=str(arguments.get("query", "")),
        records=records,
        scope=r_scope,
        top_k=_bound_k(arguments.get("k"), default=3),
    )
    if not hits:
        return {
            "results": [],
            "abstained": True,
            "reason": "insufficient_evidence",
        }
    return {
        "results": [
            {
                "history_id": h.grievance_id,
                "evidence_reference": h.evidence_reference,
                "category_id": h.category_id,
                "department_id": h.department_id,
                "taluka": h.taluka,
                "score_type": h.score_type,
                "score": round(float(h.lexical_score), 6),
                "meaningful_terms": list(h.meaningful_terms),
            }
            for h in hits
        ],
        "abstained": False,
        "reason": None,
    }


def get_historical_case(
    scope: CallerScope,
    arguments: Mapping[str, Any],
    *,
    history_by_id: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    history_id = str(arguments.get("history_id", "")).strip()
    record = history_by_id.get(history_id)
    if record is None:
        return {"status": "error", "error_code": "NOT_FOUND", "message": "Historical case not found."}

    r_scope = RetrievalScope(
        allowed_departments=scope.allowed_departments,
        allowed_talukas=scope.allowed_talukas,
        include_sensitive=scope.include_sensitive,
        completed_only=True,
    )
    if not is_record_in_scope(record, r_scope):
        raise ScopeDeniedError("Caller is not authorized to access this record.")

    return {
        "history_id": history_id,
        "category_id": record["category_id"],
        "department_id": record["department_id"],
        "taluka": record.get("taluka_name") or record.get("broad_location_taluka"),
        "status": record["status"],
        "complaint_text_redacted": record.get("complaint_text_redacted", ""),
        "resolution_text_redacted": record.get("resolution_text_redacted", ""),
        "resolution_actor": record.get("resolution_actor"),
        "data_origin": record.get("data_origin"),
    }
