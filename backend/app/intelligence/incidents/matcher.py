"""Active incident matcher separating active groups from resolved recurrence (D14 / D24 / Phase 5C).

Enforces department/taluka authorization and fail-closed privacy *before* similarity scoring
and ranking, abstains cleanly on weak matches, distinguishes Phase 5C active statuses
(``SUBMITTED``, ``ASSIGNED``, ``IN_PROGRESS``, ``REOPENED``) from resolved occurrences
(``RESOLVED``, ``CLOSED``), and flags duplicate retries separately so they never inflate counts.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from backend.app.intelligence.incidents.similarity import (
    DEFAULT_TIME_WINDOW_DAYS,
    assess_pair_similarity,
    extract_grievance_id,
    extract_taluka,
)
from backend.app.intelligence.retrieval.scope import _normalize_status, is_privacy_safe_record

ACTIVE_STATUSES = frozenset({"SUBMITTED", "ASSIGNED", "IN_PROGRESS", "REOPENED"})
RESOLVED_STATUSES = frozenset({"RESOLVED", "CLOSED"})
DEFAULT_MIN_CANDIDATE_SCORE = 0.40


@dataclass(frozen=True)
class IncidentCandidate:
    """Proposed link between an active grievance and another active report."""

    grievance_id: str
    category_id: str
    department_id: str
    taluka: str
    status: str
    priority: str
    confidence_score: float
    matching_factors: tuple[str, ...]
    differences: tuple[str, ...]
    days_apart: int | None
    time_window_days: int
    review_recommendation: str  # "REVIEW_GROUP_CANDIDATE" or "KEEP_SEPARATE"
    is_possible_retry: bool


@dataclass(frozen=True)
class PriorResolvedOccurrence:
    """Prior resolved match handed off separately to Raj for recurrence analysis."""

    grievance_id: str
    category_id: str
    department_id: str
    taluka: str
    resolution_date: str | None
    matching_factors: tuple[str, ...]
    similarity_score: float


@dataclass(frozen=True)
class IncidentMatchResult:
    """Separated active incident candidates, retries, and prior resolved occurrences."""

    source_grievance_id: str
    active_candidates: tuple[IncidentCandidate, ...]
    duplicate_retries: tuple[IncidentCandidate, ...]
    prior_resolved_occurrences: tuple[PriorResolvedOccurrence, ...]
    requires_human_review: bool
    abstained: bool
    reason: str | None
    time_window_days: int


def is_possible_duplicate_retry(
    source: Mapping[str, Any],
    candidate: Mapping[str, Any],
) -> bool:
    """Detect repeated submission retries using Phase 5C ``(citizen_id, idempotency_key)``."""
    src_key = source.get("idempotency_key")
    cand_key = candidate.get("idempotency_key")
    if not src_key or not cand_key or str(src_key) != str(cand_key):
        return False
    src_citizen = source.get("citizen_id")
    cand_citizen = candidate.get("citizen_id")
    if src_citizen is not None or cand_citizen is not None:
        return src_citizen is not None and cand_citizen is not None and str(src_citizen) == str(cand_citizen)
    return True


def _is_authorized_for_scope(
    record: Mapping[str, Any],
    *,
    allowed_departments: frozenset[str] | None,
    allowed_talukas: frozenset[str] | None,
    include_sensitive: bool,
) -> bool:
    """Apply fail-closed privacy and jurisdiction authorization *before* ranking."""
    if not is_privacy_safe_record(record, include_sensitive=include_sensitive):
        return False
    dept_id = record.get("department_id")
    if allowed_departments is not None and dept_id not in allowed_departments:
        return False
    taluka = extract_taluka(record)
    if allowed_talukas is not None and taluka not in allowed_talukas:
        return False
    return True


def match_incidents(
    source: Mapping[str, Any],
    pool: Sequence[Mapping[str, Any]],
    *,
    time_window_days: int = DEFAULT_TIME_WINDOW_DAYS,
    semantic_scores: Mapping[str, float] | None = None,
    min_meaning_score: float = 0.25,
    min_candidate_score: float = DEFAULT_MIN_CANDIDATE_SCORE,
    allowed_departments: frozenset[str] | None = None,
    allowed_talukas: frozenset[str] | None = None,
    include_sensitive: bool = False,
) -> IncidentMatchResult:
    """Evaluate active candidate matches, retries, and prior resolved occurrences."""
    source_id = extract_grievance_id(source)

    # Fail closed if the caller is not authorized or source is sensitive/redacted.
    if not _is_authorized_for_scope(
        source,
        allowed_departments=allowed_departments,
        allowed_talukas=allowed_talukas,
        include_sensitive=include_sensitive,
    ):
        return IncidentMatchResult(
            source_grievance_id=source_id,
            active_candidates=(),
            duplicate_retries=(),
            prior_resolved_occurrences=(),
            requires_human_review=False,
            abstained=True,
            reason="source_restricted_or_unauthorized",
            time_window_days=time_window_days,
        )

    scores_map = semantic_scores or {}
    active_candidates: list[IncidentCandidate] = []
    duplicate_retries: list[IncidentCandidate] = []
    prior_resolved: list[PriorResolvedOccurrence] = []

    for cand in pool:
        cand_id = extract_grievance_id(cand)
        if not cand_id or cand_id == source_id:
            continue

        # Privacy + department/taluka authorization strictly BEFORE scoring/ranking.
        if not _is_authorized_for_scope(
            cand,
            allowed_departments=allowed_departments,
            allowed_talukas=allowed_talukas,
            include_sensitive=include_sensitive,
        ):
            continue

        norm_status = _normalize_status(cand.get("status"))
        sem_score = scores_map.get(cand_id)
        assessment = assess_pair_similarity(
            source,
            cand,
            time_window_days=time_window_days,
            semantic_similarity=sem_score,
        )
        meaning_ok = (
            (sem_score is not None and sem_score >= min_meaning_score)
            or assessment.text_overlap >= min_meaning_score
        )

        if norm_status in RESOLVED_STATUSES:
            if assessment.same_category and assessment.same_taluka and meaning_ok:
                raw_res_date = cand.get("resolved_at") or cand.get("resolution_date")
                prior_resolved.append(
                    PriorResolvedOccurrence(
                        grievance_id=cand_id,
                        category_id=str(cand.get("category_id", "")),
                        department_id=str(cand.get("department_id", "")),
                        taluka=extract_taluka(cand),
                        resolution_date=str(raw_res_date) if raw_res_date else None,
                        matching_factors=assessment.matching_factors,
                        similarity_score=assessment.combined_score,
                    )
                )
            continue

        if norm_status not in ACTIVE_STATUSES:
            continue

        is_retry = is_possible_duplicate_retry(source, cand)
        is_group_candidate = (
            not is_retry
            and assessment.same_category
            and assessment.same_taluka
            and assessment.same_facility
            and assessment.within_time_window
            and meaning_ok
        )
        recommendation = "REVIEW_GROUP_CANDIDATE" if is_group_candidate else "KEEP_SEPARATE"

        candidate_obj = IncidentCandidate(
            grievance_id=cand_id,
            category_id=str(cand.get("category_id", "")),
            department_id=str(cand.get("department_id", "")),
            taluka=extract_taluka(cand),
            status=norm_status,
            priority=str(cand.get("priority", "MEDIUM")),
            confidence_score=assessment.combined_score,
            matching_factors=assessment.matching_factors,
            differences=assessment.differences,
            days_apart=assessment.days_apart,
            time_window_days=time_window_days,
            review_recommendation=recommendation,
            is_possible_retry=is_retry,
        )

        if is_retry:
            duplicate_retries.append(candidate_obj)
            continue

        # Abstain on weak unrelated noise.
        if assessment.combined_score < min_candidate_score and not is_group_candidate:
            continue

        active_candidates.append(candidate_obj)

    active_candidates.sort(
        key=lambda c: (0 if c.review_recommendation == "REVIEW_GROUP_CANDIDATE" else 1, -c.confidence_score, c.grievance_id)
    )
    duplicate_retries.sort(key=lambda c: c.grievance_id)
    prior_resolved.sort(key=lambda r: (-r.similarity_score, r.grievance_id))

    needs_review = any(c.review_recommendation == "REVIEW_GROUP_CANDIDATE" for c in active_candidates)
    abstained = not active_candidates and not prior_resolved
    reason = "insufficient_evidence" if abstained else None

    return IncidentMatchResult(
        source_grievance_id=source_id,
        active_candidates=tuple(active_candidates),
        duplicate_retries=tuple(duplicate_retries),
        prior_resolved_occurrences=tuple(prior_resolved),
        requires_human_review=needs_review,
        abstained=abstained,
        reason=reason,
        time_window_days=time_window_days,
    )
