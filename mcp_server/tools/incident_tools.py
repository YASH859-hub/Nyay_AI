"""A04 active incident matching read-only MCP tools (D13 / Phase 5C)."""
from __future__ import annotations

import datetime
from collections.abc import Mapping, Sequence
from typing import Any

from backend.app.intelligence.agents.incident import match_incident_candidates
from backend.app.intelligence.incidents.matcher import ACTIVE_STATUSES
from backend.app.intelligence.incidents.similarity import (
    DEFAULT_TIME_WINDOW_DAYS,
    extract_grievance_id,
    extract_submission_date,
    extract_taluka,
)
from backend.app.intelligence.retrieval.scope import _normalize_status
from mcp_server.auth import CallerScope, ScopeDeniedError

MAX_ACTIVE_K = 15


def _is_active_record_privacy_safe(record: Mapping[str, Any], *, include_sensitive: bool) -> bool:
    """Fail closed if ANY of the 4 live A04 sensitivity flags is true or missing."""
    if include_sensitive is True:
        return True
    if record.get("content_redacted") is True:
        return False
    # Both current-category flags MUST be present and strict boolean False.
    if record.get("current_category_sensitive") is not False:
        return False
    if record.get("current_category_identity_hiding") is not False:
        return False
    if record.get("identity_hiding") is not False:
        return False
    has_is_sens = "is_sensitive" in record
    has_sens = "sensitive" in record
    if not has_is_sens and not has_sens:
        return False
    if has_is_sens and record.get("is_sensitive") is not False:
        return False
    if has_sens and record.get("sensitive") is not False:
        return False
    return True


def _resolve_reference_date(raw: Any) -> datetime.date:
    if isinstance(raw, datetime.datetime):
        return raw.date()
    if isinstance(raw, datetime.date):
        return raw
    if isinstance(raw, str) and raw.strip():
        return datetime.date.fromisoformat(raw.strip()[:10])
    return datetime.datetime.now(datetime.timezone.utc).date()


def search_active_cases(
    scope: CallerScope,
    arguments: Mapping[str, Any],
    *,
    active_records: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    days_window = int(arguments.get("days_window", DEFAULT_TIME_WINDOW_DAYS))
    if days_window < 0:
        days_window = DEFAULT_TIME_WINDOW_DAYS
    ref_date = _resolve_reference_date(arguments.get("reference_date"))
    k = max(1, min(MAX_ACTIVE_K, int(arguments.get("k", 10))))
    cat_filter = arguments.get("category_id")
    taluka_filter = arguments.get("taluka")

    cases: list[dict[str, Any]] = []
    for rec in active_records:
        if _normalize_status(rec.get("status")) not in ACTIVE_STATUSES:
            continue
        if not _is_active_record_privacy_safe(rec, include_sensitive=scope.include_sensitive):
            continue
        submitted_date = extract_submission_date(rec)
        if submitted_date is None or abs((ref_date - submitted_date).days) > days_window:
            continue
        dept_id = rec.get("department_id")
        if scope.allowed_departments is not None and dept_id not in scope.allowed_departments:
            continue
        taluka = extract_taluka(rec)
        if scope.allowed_talukas is not None and taluka not in scope.allowed_talukas:
            continue
        if cat_filter is not None and rec.get("category_id") != cat_filter:
            continue
        if taluka_filter is not None and taluka != taluka_filter:
            continue
        cases.append(
            {
                "grievance_id": extract_grievance_id(rec),
                "tracking_number": rec.get("tracking_number"),
                "category_id": rec.get("category_id"),
                "department_id": dept_id,
                "taluka_name": taluka,
                "location_description": rec.get("location_description") or rec.get("broad_location_locality"),
                "original_language": rec.get("original_language"),
                "status": _normalize_status(rec.get("status")),
                "submitted_at": str(rec.get("submitted_at") or rec.get("submission_date") or ""),
            }
        )
        if len(cases) >= k:
            break

    return {"days_window": days_window, "cases": cases}


def get_incident_candidates(
    scope: CallerScope,
    arguments: Mapping[str, Any],
    *,
    active_records: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    grievance_id = str(arguments.get("grievance_id", "")).strip()
    days_window = int(arguments.get("days_window", DEFAULT_TIME_WINDOW_DAYS))
    source = next((r for r in active_records if extract_grievance_id(r) == grievance_id), None)
    if source is None:
        return {"status": "error", "error_code": "NOT_FOUND", "message": "Grievance not found."}
    if not _is_active_record_privacy_safe(source, include_sensitive=scope.include_sensitive):
        raise ScopeDeniedError("Caller is not authorized to access this grievance.")
    return match_incident_candidates(
        source,
        active_records,
        time_window_days=days_window,
        allowed_departments=scope.allowed_departments,
        allowed_talukas=scope.allowed_talukas,
        include_sensitive=scope.include_sensitive,
    )
