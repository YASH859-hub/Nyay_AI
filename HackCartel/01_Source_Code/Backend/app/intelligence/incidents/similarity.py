"""Multi-factor similarity signals for active incident matching (D14 / D23 / Phase 5C).

Supports both Phase 5C operational ``app.grievances`` fields (``id``, ``title``,
``description``, ``taluka_name``, ``location_description``, ``submitted_at``,
``is_sensitive``, ``identity_hiding``) and legacy historical CSV fields.
Never equates submission volume with affected population or policy priority.
"""
from __future__ import annotations

import datetime
import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from backend.app.intelligence.retrieval.sparse_search import tokenize_multilingual

DEFAULT_TIME_WINDOW_DAYS = 14
_NON_ALNUM_RE = re.compile(r"[^\w\u0900-\u097F]+", flags=re.UNICODE)


def extract_grievance_id(record: Mapping[str, Any]) -> str:
    """Extract stable grievance identifier from Phase 5C (``id``) or legacy (``grievance_id``)."""
    raw = record.get("grievance_id") or record.get("id") or ""
    return str(raw).strip()


def extract_taluka(record: Mapping[str, Any]) -> str:
    """Extract taluka name from Phase 5C (``taluka_name``) or legacy fields."""
    raw = record.get("taluka_name") or record.get("taluka") or record.get("broad_location_taluka") or ""
    return str(raw).strip()


def extract_facility(record: Mapping[str, Any]) -> str | None:
    """Extract facility/location text from Phase 5C (``location_description``) or legacy fields."""
    raw = (
        record.get("facility_id")
        or record.get("facility_name")
        or record.get("location_description")
        or record.get("broad_location_locality")
    )
    return normalize_identifier(raw)


def extract_complaint_text(record: Mapping[str, Any]) -> str:
    """Compose comparable complaint text from Phase 5C (``title`` + ``description``) or legacy fields."""
    explicit = record.get("complaint_text_redacted") or record.get("complaint_text")
    if isinstance(explicit, str) and explicit.strip():
        return explicit.strip()
    parts: list[str] = []
    for key in ("title", "description"):
        val = record.get(key)
        if isinstance(val, str) and val.strip():
            parts.append(val.strip())
    return " ".join(parts)


def extract_submission_date(record: Mapping[str, Any]) -> datetime.date | None:
    """Extract submission date from Phase 5C (``submitted_at``) or legacy (``submission_date``)."""
    raw = record.get("submitted_at") if record.get("submitted_at") is not None else record.get("submission_date")
    return parse_submission_date(raw)


def normalize_identifier(value: Any) -> str | None:
    """Normalize optional facility/location labels for deterministic comparison."""
    if not isinstance(value, str):
        return None
    cleaned = unicodedata.normalize("NFC", value).casefold()
    cleaned = _NON_ALNUM_RE.sub(" ", cleaned).strip()
    return cleaned or None


def parse_submission_date(value: Any) -> datetime.date | None:
    """Parse ISO date/datetime strings or date objects safely."""
    if isinstance(value, datetime.datetime):
        return value.date()
    if isinstance(value, datetime.date):
        return value
    if not isinstance(value, str) or not value.strip():
        return None
    raw = value.strip()
    try:
        return datetime.date.fromisoformat(raw[:10])
    except ValueError:
        return None


def token_jaccard(text_a: str, text_b: str) -> float:
    """Compute multilingual token Jaccard overlap in [0.0, 1.0]."""
    set_a = set(tokenize_multilingual(text_a))
    set_b = set(tokenize_multilingual(text_b))
    if not set_a or not set_b:
        return 0.0
    return len(set_a & set_b) / len(set_a | set_b)


@dataclass(frozen=True)
class SimilarityAssessment:
    """Explainable factor-by-factor comparison between two grievance records."""

    same_category: bool
    same_taluka: bool
    same_facility: bool
    within_time_window: bool
    days_apart: int | None
    text_overlap: float
    semantic_similarity: float | None
    combined_score: float
    matching_factors: tuple[str, ...]
    differences: tuple[str, ...]


def assess_pair_similarity(
    source: Mapping[str, Any],
    candidate: Mapping[str, Any],
    *,
    time_window_days: int = DEFAULT_TIME_WINDOW_DAYS,
    semantic_similarity: float | None = None,
) -> SimilarityAssessment:
    """Compare two grievance records across category, geography, facility, time, and text."""
    if isinstance(time_window_days, bool) or time_window_days < 0:
        raise ValueError(f"time_window_days must be a non-negative integer, got {time_window_days!r}.")

    same_category = bool(
        source.get("category_id") and source.get("category_id") == candidate.get("category_id")
    )

    src_taluka = normalize_identifier(extract_taluka(source))
    cand_taluka = normalize_identifier(extract_taluka(candidate))
    same_taluka = bool(src_taluka and cand_taluka and src_taluka == cand_taluka)

    src_facility = extract_facility(source)
    cand_facility = extract_facility(candidate)
    same_facility = bool(src_facility and cand_facility and src_facility == cand_facility)

    src_date = extract_submission_date(source)
    cand_date = extract_submission_date(candidate)
    if src_date is not None and cand_date is not None:
        days_apart: int | None = abs((src_date - cand_date).days)
        within_window = days_apart <= time_window_days
    else:
        days_apart = None
        within_window = False

    overlap = token_jaccard(extract_complaint_text(source), extract_complaint_text(candidate))
    meaning_score = max(0.0, min(1.0, float(semantic_similarity))) if semantic_similarity is not None else overlap

    matching: list[str] = []
    differences: list[str] = []

    if same_category:
        matching.append("same_category")
    else:
        differences.append("different_category")

    if same_taluka:
        matching.append("same_taluka")
    else:
        differences.append("different_taluka")

    if same_facility:
        matching.append("same_facility")
    else:
        differences.append("different_or_unknown_facility")

    if within_window:
        matching.append(f"within_{time_window_days}d_window")
    elif days_apart is not None:
        differences.append(f"outside_time_window_{days_apart}d")
    else:
        differences.append("missing_submission_date")

    if meaning_score >= 0.3:
        matching.append("similar_issue_text")
    else:
        differences.append("low_text_similarity")

    combined = (
        (0.25 if same_category else 0.0)
        + (0.20 if same_taluka else 0.0)
        + (0.25 if same_facility else 0.0)
        + (0.10 if within_window else 0.0)
        + (0.20 * meaning_score)
    )

    return SimilarityAssessment(
        same_category=same_category,
        same_taluka=same_taluka,
        same_facility=same_facility,
        within_time_window=within_window,
        days_apart=days_apart,
        text_overlap=round(overlap, 4),
        semantic_similarity=round(float(semantic_similarity), 4) if semantic_similarity is not None else None,
        combined_score=round(combined, 4),
        matching_factors=tuple(matching),
        differences=tuple(differences),
    )
