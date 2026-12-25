"""Active incident matcher separating active groups from resolved recurrence (D14 / D24).

Enforces fail-closed privacy, distinguishes active candidates from prior resolved
occurrences (for Raj's recurrence analysis), and never auto-merges or confuses
request retries with distinct citizen reports.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from backend.app.intelligence.incidents.similarity import (
    DEFAULT_TIME_WINDOW_DAYS,
    assess_pair_similarity,
)

ACTIVE_STATUSES = frozenset({"Submitted", "In Progress"})
RESOLVED_STATUSES = frozenset({"Resolved", "Closed"})


def _is_privacy_safe(record: Mapping[str, Any], *, include_sensitive: bool) -> bool:
    if include_sensitive is True:
        return True
    return record.get("sensitive") is False and record.get("identity_hiding") is False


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
    """Separated active incident candidates and prior resolved recurrence occurrences."""

    source_grievance_id: str
    active_candidates: tuple[IncidentCandidate, ...]
    prior_resolved_occurrences: tuple[PriorResolvedOccurrence, ...]
    requires_human_review: bool
    time_window_days: int


def _is_possible_duplicate_retry(
    source: Mapping[str, Any],
    candidate: Mapping[str, Any],
) -> bool:
    src_key = source.get("idempotency_key")
    cand_key = candidate.get("idempotency_key")
    return bool(src_key and cand_key and src_key == cand_key)


def match_incidents(
    source: Mapping[str, Any],
    pool: Sequence[Mapping[str, Any]],
    *,
    time_window_days: int = DEFAULT_TIME_WINDOW_DAYS,
    semantic_scores: Mapping[str, float] | None = None,
    min_meaning_score: float = 0.25,
    include_sensitive: bool = False,
) -> IncidentMatchResult:
    """Evaluate active candidate matches and separate prior resolved occurrences.

    Grouping rules (T12 / T13):
    - Recommend ``REVIEW_GROUP_CANDIDATE`` only when:
      1. Same category,
      2. Within ``time_window_days``,
      3. Same taluka AND same facility (prevents merging similar wording across talukas!),
      4. Text/semantic meaning meets ``min_meaning_score``.
    - Otherwise recommend ``KEEP_SEPARATE``.
    - Resolved/Closed matches never enter ``active_candidates``; they are returned
      separately in ``prior_resolved_occurrences`` for Raj's recurrence check.
    """
    source_id = str(source.get("grievance_id", ""))
    scores_map = semantic_scores or {}

    active_candidates: list[IncidentCandidate] = []
    prior_resolved: list[PriorResolvedOccurrence] = []

    for cand in pool:
        cand_id = str(cand.get("grievance_id", ""))
        if not cand_id or cand_id == source_id:
            continue
        if not _is_privacy_safe(cand, include_sensitive=include_sensitive):
            continue

        status = str(cand.get("status", ""))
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

        if status in RESOLVED_STATUSES:
            if assessment.same_category and assessment.same_taluka and meaning_ok:
                prior_resolved.append(
                    PriorResolvedOccurrence(
                        grievance_id=cand_id,
                        category_id=str(cand.get("category_id", "")),
                        department_id=str(cand.get("department_id", "")),
                        taluka=str(cand.get("taluka", cand.get("broad_location_taluka", ""))),
                        resolution_date=(
                            str(cand["resolution_date"]) if cand.get("resolution_date") else None
                        ),
                        matching_factors=assessment.matching_factors,
                        similarity_score=assessment.combined_score,
                    )
                )
            continue

        if status not in ACTIVE_STATUSES:
            continue

        # T12 vs T13: require same category + taluka + facility + time window + text similarity.
        is_group_candidate = (
            assessment.same_category
            and assessment.same_taluka
            and assessment.same_facility
            and assessment.within_time_window
            and meaning_ok
        )
        recommendation = "REVIEW_GROUP_CANDIDATE" if is_group_candidate else "KEEP_SEPARATE"

        active_candidates.append(
            IncidentCandidate(
                grievance_id=cand_id,
                category_id=str(cand.get("category_id", "")),
                department_id=str(cand.get("department_id", "")),
                taluka=str(cand.get("taluka", cand.get("broad_location_taluka", ""))),
                status=status,
                priority=str(cand.get("priority", "MEDIUM")),
                confidence_score=assessment.combined_score,
                matching_factors=assessment.matching_factors,
                differences=assessment.differences,
                days_apart=assessment.days_apart,
                time_window_days=time_window_days,
                review_recommendation=recommendation,
                is_possible_retry=_is_possible_duplicate_retry(source, cand),
            )
        )

    active_candidates.sort(
        key=lambda c: (0 if c.review_recommendation == "REVIEW_GROUP_CANDIDATE" else 1, -c.confidence_score, c.grievance_id)
    )
    prior_resolved.sort(key=lambda r: (-r.similarity_score, r.grievance_id))

    needs_review = any(c.review_recommendation == "REVIEW_GROUP_CANDIDATE" for c in active_candidates)
    return IncidentMatchResult(
        source_grievance_id=source_id,
        active_candidates=tuple(active_candidates),
        prior_resolved_occurrences=tuple(prior_resolved),
        requires_human_review=needs_review,
        time_window_days=time_window_days,
    )
