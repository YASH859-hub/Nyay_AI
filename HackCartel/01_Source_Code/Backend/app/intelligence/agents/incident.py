"""Agent 04: Duplicate & recurring incident intelligence interface (P4 / D14 / D15 / D23 / Phase 5C).

Pure Python at import time (CI-safe). Enforces department/taluka authorization and
fail-closed privacy *before* scoring, abstains cleanly on weak matches, excludes
duplicate retries from incident counts, and falls back safely on errors.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from backend.app.intelligence.incidents.grouping import build_incident_group_proposal
from backend.app.intelligence.incidents.matcher import (
    DEFAULT_MIN_CANDIDATE_SCORE,
    match_incidents,
)
from backend.app.intelligence.incidents.similarity import (
    DEFAULT_TIME_WINDOW_DAYS,
    extract_grievance_id,
)


def match_incident_candidates(
    grievance: Mapping[str, Any],
    candidate_records: Sequence[Mapping[str, Any]] | None = None,
    *,
    time_window_days: int = DEFAULT_TIME_WINDOW_DAYS,
    semantic_scores: Mapping[str, float] | None = None,
    min_meaning_score: float = 0.25,
    min_candidate_score: float = DEFAULT_MIN_CANDIDATE_SCORE,
    allowed_departments: frozenset[str] | None = None,
    allowed_talukas: frozenset[str] | None = None,
    include_sensitive: bool = False,
) -> dict[str, Any]:
    """Propose reviewable incident groups while keeping individual IDs and disputes intact."""
    if candidate_records is None:
        return {
            "incident_matching_available": False,
            "candidate_incident_id": None,
            "group_proposal": None,
            "active_candidates": [],
            "duplicate_retries": [],
            "prior_resolved_occurrences": [],
            "requires_human_review": False,
            "abstained": True,
            "reason": "incident_backend_unconfigured",
        }

    try:
        result = match_incidents(
            grievance,
            candidate_records,
            time_window_days=time_window_days,
            semantic_scores=semantic_scores,
            min_meaning_score=min_meaning_score,
            min_candidate_score=min_candidate_score,
            allowed_departments=allowed_departments,
            allowed_talukas=allowed_talukas,
            include_sensitive=include_sensitive,
        )
        recommended_ids = {
            c.grievance_id
            for c in result.active_candidates
            if c.review_recommendation == "REVIEW_GROUP_CANDIDATE" and not c.is_possible_retry
        }
        group_proposal = None
        if recommended_ids:
            # Exclude duplicate retries from members and submission_count.
            members = [grievance] + [
                rec
                for rec in candidate_records
                if extract_grievance_id(rec) in recommended_ids
            ]
            group = build_incident_group_proposal(members)
            group_proposal = {
                "candidate_incident_id": group.candidate_incident_id,
                "submission_count": group.submission_count,
                "duplicate_retry_count": len(result.duplicate_retries) + group.duplicate_retry_count,
                "excluded_retry_ids": sorted(
                    {r.grievance_id for r in result.duplicate_retries} | set(group.excluded_retry_ids)
                ),
                "estimated_population": group.estimated_population,
                "auto_merged": group.auto_merged,
                "requires_human_review": group.requires_human_review,
                "preserves_individual_disputes": group.preserves_individual_disputes,
                "member_grievance_ids": [m.grievance_id for m in group.members],
            }

        def _serialize_candidate(c):
            return {
                "grievance_id": c.grievance_id,
                "category_id": c.category_id,
                "department_id": c.department_id,
                "taluka": c.taluka,
                "status": c.status,
                "priority": c.priority,
                "confidence_score": c.confidence_score,
                "matching_factors": list(c.matching_factors),
                "differences": list(c.differences),
                "days_apart": c.days_apart,
                "time_window_days": c.time_window_days,
                "review_recommendation": c.review_recommendation,
                "is_possible_retry": c.is_possible_retry,
            }

        return {
            "incident_matching_available": True,
            "candidate_incident_id": (
                group_proposal["candidate_incident_id"] if group_proposal else None
            ),
            "group_proposal": group_proposal,
            "active_candidates": [_serialize_candidate(c) for c in result.active_candidates],
            "duplicate_retries": [_serialize_candidate(r) for r in result.duplicate_retries],
            "prior_resolved_occurrences": [
                {
                    "grievance_id": r.grievance_id,
                    "category_id": r.category_id,
                    "department_id": r.department_id,
                    "taluka": r.taluka,
                    "resolution_date": r.resolution_date,
                    "matching_factors": list(r.matching_factors),
                    "similarity_score": r.similarity_score,
                }
                for r in result.prior_resolved_occurrences
            ],
            "requires_human_review": result.requires_human_review,
            "abstained": result.abstained,
            "reason": result.reason,
        }
    except Exception:
        return {
            "incident_matching_available": False,
            "candidate_incident_id": None,
            "group_proposal": None,
            "active_candidates": [],
            "duplicate_retries": [],
            "prior_resolved_occurrences": [],
            "requires_human_review": False,
            "abstained": True,
            "reason": "incident_matching_unavailable",
        }
