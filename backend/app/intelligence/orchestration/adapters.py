"""Concrete RetrievalSearchPort (A03) and IncidentSearchPort (A04) adapters."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import threading
from typing import Any

from ...repositories.grievance import GrievanceProjectionRow, GrievanceRepository
from ...repositories.history import HistoricalGrievanceRepository
from ...schemas.embedding import DEFAULT_EMBEDDING_MODEL
from ...services.embedding import HistoricalEmbeddingService
from ..agents.incident import match_incident_candidates
from ..agents.retrieval import retrieve_similar_grievances
from ..retrieval.embeddings import E5Embedder
from ..retrieval.grounding import PINNED_E5_BASE_SHA
from .contracts import (
    Agent03EvidencePackage,
    Agent04IncidentCandidates,
    CallerScope,
    HistoricalEvidenceItem,
)
from .redaction import redact_text

_EMBEDDER_LOCK = threading.Lock()
_SHARED_EMBEDDERS: dict[tuple[str, str], E5Embedder] = {}


def get_shared_e5_embedder(
    *,
    model_name: str = DEFAULT_EMBEDDING_MODEL,
    model_version: str = PINNED_E5_BASE_SHA,
) -> E5Embedder:
    """Return a cached lazy E5Embedder instance without loading model weights at import time."""
    key = (model_name, model_version)
    with _EMBEDDER_LOCK:
        embedder = _SHARED_EMBEDDERS.get(key)
        if embedder is None:
            embedder = E5Embedder(model_name=model_name, revision=model_version)
            _SHARED_EMBEDDERS[key] = embedder
        return embedder


class PgVectorRetrievalSearchAdapter:
    """Concrete RetrievalSearchPort wiring Deven's retrieve_similar_grievances to pgvector."""

    def __init__(
        self,
        embedding_service: HistoricalEmbeddingService,
        *,
        history_repository: HistoricalGrievanceRepository | None = None,
        embedder: E5Embedder | None = None,
        embedding_model: str = DEFAULT_EMBEDDING_MODEL,
        model_version: str = PINNED_E5_BASE_SHA,
    ) -> None:
        self._embedding_service = embedding_service
        self._history_repository = history_repository
        self._embedder = embedder
        self._embedding_model = embedding_model
        self._model_version = model_version

    def _load_approved_summaries(
        self, grievance_ids: list[str]
    ) -> dict[str, str]:
        if self._history_repository is None or not grievance_ids:
            return {}
        summaries: dict[str, str] = {}
        for gid in grievance_ids[:15]:
            row = self._history_repository.get_by_id(gid)
            if (
                row is not None
                and not row.sensitive
                and not row.identity_hiding
                and row.resolution_text
                and row.resolution_text.strip()
            ):
                summaries[gid] = redact_text(row.resolution_text)[:240]
        return summaries

    def search_historical_evidence(
        self,
        *,
        query_redacted: str,
        locale: str,
        category_id: str | None,
        taluka_name: str | None,
        top_k: int,
        scope: CallerScope,
    ) -> Agent03EvidencePackage:
        embedder = self._embedder or get_shared_e5_embedder(
            model_name=self._embedding_model,
            model_version=self._model_version,
        )
        allowed_departments = (
            frozenset(scope.allowed_departments)
            if scope.allowed_departments
            else None
        )
        allowed_talukas = (
            frozenset(scope.allowed_talukas)
            if scope.allowed_talukas
            else None
        )

        # Deven's retrieve_similar_grievances enforces pre-LIMIT authorization,
        # completed_only=True, similarity abstention, and fails safely on model errors.
        payload = retrieve_similar_grievances(
            query_text=query_redacted,
            category_id=category_id,
            taluka_name=taluka_name,
            department_id=None,
            top_k=max(1, min(top_k, 15)),
            locale=locale if locale in {"en", "hi", "mr"} else "en",
            allowed_departments=allowed_departments,
            allowed_talukas=allowed_talukas,
            include_sensitive=False,
            embedder=embedder,
            embedding_service=self._embedding_service,
            embedding_model=self._embedding_model,
            model_version=self._model_version,
        )

        if not payload.get("retrieval_available", False):
            return Agent03EvidencePackage(
                backend_available=False,
                results=(),
                abstained=True,
                reason=str(payload.get("reason") or "retrieval_unavailable"),
            )

        raw_matches = payload.get("matches") or []
        approved_summaries = self._load_approved_summaries(
            [str(m.get("reference_id")) for m in raw_matches if m.get("reference_id")]
        )
        items: list[HistoricalEvidenceItem] = []
        for match in raw_matches[:15]:
            ref_id = str(match.get("reference_id") or "")
            if not ref_id:
                continue
            why = redact_text(str(match.get("why_relevant") or "Historical precedent match."))
            if ref_id in approved_summaries:
                why = redact_text(f"{why} Outcome: {approved_summaries[ref_id]}")[:300]
            raw_score_type = str(match.get("score_type") or "cosine_similarity")
            score_type = (
                raw_score_type
                if raw_score_type in {"cosine_similarity", "lexical_score", "rerank_score"}
                else "cosine_similarity"
            )
            items.append(
                HistoricalEvidenceItem(
                    grievance_id=ref_id,
                    evidence_reference=str(
                        match.get("evidence_reference") or f"history:{ref_id}"
                    ),
                    category_id=str(match.get("category_id") or ""),
                    department_id=str(match.get("department_id") or ""),
                    taluka=str(match.get("taluka") or ""),
                    score_type=score_type,  # type: ignore[arg-type]
                    score=float(match.get("score") or 0.0),
                    why_relevant_redacted=why[:300] or "Scoped historical precedent.",
                )
            )

        return Agent03EvidencePackage(
            backend_available=True,
            results=tuple(items),
            abstained=bool(payload.get("abstained", len(items) == 0)),
            reason=payload.get("reason"),
        )


def _projection_to_incident_record(row: GrievanceProjectionRow) -> dict[str, Any]:
    return {
        "grievance_id": str(row.id),
        "tracking_number": row.tracking_number,
        "title": redact_text(row.title),
        "description": redact_text(row.description),
        "location_description": redact_text(row.location_description),
        "category_id": row.category_id,
        "department_id": row.department_id,
        "taluka_name": row.taluka_name,
        "status": row.status,
        "priority": row.priority,
        "submitted_at": row.submitted_at,
        "is_sensitive": bool(row.is_sensitive or row.current_category_sensitive),
        "identity_hiding": bool(row.identity_hiding or row.current_category_identity_hiding),
    }


class GrievanceIncidentSearchAdapter:
    """Concrete IncidentSearchPort connecting live active grievances to match_incident_candidates."""

    def __init__(self, grievance_repository: GrievanceRepository) -> None:
        self._grievance_repository = grievance_repository

    def find_active_candidates(
        self,
        *,
        query_redacted: str,
        category_id: str | None,
        taluka_name: str | None,
        days_window: int,
        scope: CallerScope,
        department_id: str | None = None,
        location_description: str | None = None,
        current_grievance_id: str | None = None,
    ) -> Agent04IncidentCandidates:
        # Citizens and staff must never read sensitive cases in A04 incident matching.
        allowed_departments = (
            frozenset(scope.allowed_departments)
            if scope.allowed_departments
            else None
        )
        allowed_talukas = (
            frozenset(scope.allowed_talukas)
            if scope.allowed_talukas
            else None
        )
        since_utc = datetime.now(UTC) - timedelta(days=days_window)

        try:
            active_rows = self._grievance_repository.list_active_for_incident_matching(
                since_utc=since_utc,
                authorized_department_ids=allowed_departments,
                taluka_name=taluka_name,
                category_id=category_id,
                limit=50,
            )
        except Exception:
            return Agent04IncidentCandidates(
                backend_available=False,
                abstained=True,
                reason="incident_backend_unavailable",
                days_window=days_window,
                review_recommendation="NONE",
                preserves_individual_rights=True,
                auto_merged=False,
            )

        resolved_department_id = department_id or (
            scope.allowed_departments[0]
            if len(scope.allowed_departments) == 1
            else None
        )
        current_record = {
            "grievance_id": current_grievance_id or str(scope.case_id or "DRAFT-ACTIVE-01"),
            "title": redact_text(query_redacted)[:200],
            "description": redact_text(query_redacted),
            "location_description": redact_text(location_description) if location_description else "",
            "category_id": category_id or "",
            "department_id": resolved_department_id,
            "taluka_name": taluka_name or "",
            "status": "SUBMITTED",
            "priority": "MEDIUM",
            "submitted_at": datetime.now(UTC),
            "is_sensitive": False,
            "identity_hiding": False,
        }
        candidate_records = [
            _projection_to_incident_record(row)
            for row in active_rows
            if str(row.id) != current_record["grievance_id"]
        ]

        result = match_incident_candidates(
            current_record,
            candidate_records=candidate_records,
            time_window_days=days_window,
            allowed_departments=allowed_departments,
            allowed_talukas=allowed_talukas,
            include_sensitive=False,
        )

        if not result.get("incident_matching_available", False):
            return Agent04IncidentCandidates(
                backend_available=False,
                abstained=True,
                reason=str(result.get("reason") or "incident_matching_unavailable"),
                days_window=days_window,
                review_recommendation="NONE",
                preserves_individual_rights=True,
                auto_merged=False,
            )

        group_proposal = result.get("group_proposal") or {}
        active_candidates = result.get("active_candidates") or []
        duplicate_retries = result.get("duplicate_retries") or []
        matching_factors: list[str] = []
        differences: list[str] = []
        for cand in active_candidates[:3]:
            for f in cand.get("matching_factors") or ():
                if f not in matching_factors:
                    matching_factors.append(str(f))
            for d in cand.get("differences") or ():
                if d not in differences:
                    differences.append(str(d))

        member_ids = tuple(
            str(gid)
            for gid in (group_proposal.get("member_grievance_ids") or ())
            if str(gid) != current_record["grievance_id"]
        )
        recommend = (
            "SUPERVISOR_CLUSTER_REVIEW"
            if bool(group_proposal) and bool(member_ids)
            else "NONE"
        )
        return Agent04IncidentCandidates(
            backend_available=True,
            abstained=bool(result.get("abstained", False)),
            reason=result.get("reason"),
            candidate_incident_id=result.get("candidate_incident_id"),
            matching_factors=tuple(matching_factors),
            differences=tuple(differences),
            days_window=days_window,
            member_grievance_refs=member_ids,
            duplicate_retry_count=len(duplicate_retries),
            review_recommendation=recommend,
            preserves_individual_rights=True,
            auto_merged=False,
        )
