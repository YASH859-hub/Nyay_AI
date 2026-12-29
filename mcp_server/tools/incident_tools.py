"""A04 active incident matching read-only MCP tools (FIX-03 / FIX-04 / FIX-05).

Uses a trusted server-derived UTC clock (injectable strictly via Python constructor/kwarg
for deterministic tests — never via caller-supplied tool arguments).
Enforces directional lookback ``0 <= age <= days_window`` and rejects future/missing/bad dates.
"""
from __future__ import annotations

import datetime
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from backend.app.intelligence.incidents.matcher import ACTIVE_STATUSES
from backend.app.intelligence.incidents.similarity import extract_grievance_id, extract_taluka
from backend.app.intelligence.retrieval.scope import _normalize_status
from mcp_server.auth import CallerScope, ScopeDeniedError
from mcp_server.privacy import is_live_record_privacy_safe

DEFAULT_TIME_WINDOW_DAYS = 14
MAX_TIME_WINDOW_DAYS = 90
MAX_ACTIVE_K = 15

ClockFn = Callable[[], datetime.datetime]


def _default_utc_clock() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def _validate_days_window(raw: Any) -> int:
    if raw is None:
        return DEFAULT_TIME_WINDOW_DAYS
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise ValueError("days_window must be an integer.")
    if raw < 0 or raw > MAX_TIME_WINDOW_DAYS:
        raise ValueError(f"days_window must be between 0 and {MAX_TIME_WINDOW_DAYS}.")
    return raw


def _parse_utc_timestamp(raw: Any) -> datetime.datetime | None:
    """Parse ISO date/timestamp to timezone-aware UTC datetime, returning None on failure."""
    if isinstance(raw, datetime.datetime):
        return raw.astimezone(datetime.timezone.utc) if raw.tzinfo else raw.replace(tzinfo=datetime.timezone.utc)
    if isinstance(raw, datetime.date):
        return datetime.datetime(raw.year, raw.month, raw.day, tzinfo=datetime.timezone.utc)
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.datetime.fromisoformat(text)
    except ValueError:
        try:
            d = datetime.date.fromisoformat(text)
            return datetime.datetime(d.year, d.month, d.day, tzinfo=datetime.timezone.utc)
        except ValueError:
            return None
    return parsed.astimezone(datetime.timezone.utc) if parsed.tzinfo else parsed.replace(tzinfo=datetime.timezone.utc)


def _is_within_directional_window(
    record: Mapping[str, Any],
    *,
    now_utc: datetime.datetime,
    days_window: int,
) -> tuple[bool, datetime.datetime | None]:
    """Return (True, parsed_ts) iff ``0 <= (now_utc - ts) <= timedelta(days=days_window)``."""
    raw = record.get("submitted_at") if record.get("submitted_at") is not None else record.get("submission_date")
    ts = _parse_utc_timestamp(raw)
    if ts is None:
        return False, None
    age = now_utc - ts
    # Exclude future submissions (age < 0) and entries older than days_window.
    if age < datetime.timedelta(0):
        return False, ts
    if age > datetime.timedelta(days=days_window):
        return False, ts
    return True, ts


def search_active_cases(
    scope: CallerScope,
    arguments: Mapping[str, Any],
    *,
    active_records: Sequence[Mapping[str, Any]],
    clock_fn: ClockFn = _default_utc_clock,
) -> dict[str, Any]:
    # Citizens must never list active grievances or other citizens' incidents.
    if scope.role == "CITIZEN":
        raise ScopeDeniedError("Citizens are not authorized to search active incident cases.")
    if scope.role in {"OFFICER", "SUPERVISOR"} and scope.allowed_departments is None:
        raise ScopeDeniedError("Staff caller requires explicit department jurisdiction.")

    # Never allow caller-supplied reference_date to override the trusted server clock.
    if "reference_date" in arguments:
        raise ValueError("Caller-supplied reference_date is not permitted.")

    days_window = _validate_days_window(arguments.get("days_window"))
    raw_k = arguments.get("k", 10)
    if isinstance(raw_k, bool) or not isinstance(raw_k, int):
        raise ValueError("k must be an integer.")
    k = max(1, min(MAX_ACTIVE_K, raw_k))

    cat_filter = arguments.get("category_id")
    taluka_filter = arguments.get("taluka")
    if taluka_filter is not None and scope.allowed_talukas is not None and taluka_filter not in scope.allowed_talukas:
        return {"days_window": days_window, "cases": []}

    now_utc = clock_fn()
    if now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=datetime.timezone.utc)
    else:
        now_utc = now_utc.astimezone(datetime.timezone.utc)

    matched: list[tuple[datetime.datetime, str, dict[str, Any]]] = []
    for rec in active_records:
        if _normalize_status(rec.get("status")) not in ACTIVE_STATUSES:
            continue
        if not is_live_record_privacy_safe(rec, include_sensitive=scope.include_sensitive):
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
        in_window, ts = _is_within_directional_window(rec, now_utc=now_utc, days_window=days_window)
        if not in_window or ts is None:
            continue
        gid = extract_grievance_id(rec)
        matched.append(
            (
                ts,
                gid,
                {
                    "grievance_id": gid,
                    "tracking_number": rec.get("tracking_number"),
                    "category_id": rec.get("category_id"),
                    "department_id": dept_id,
                    "taluka_name": taluka,
                    "location_description": rec.get("location_description") or rec.get("broad_location_locality"),
                    "original_language": rec.get("original_language"),
                    "grievance_status": _normalize_status(rec.get("status")),
                    "submitted_at": ts.isoformat(),
                },
            )
        )

    # Deterministic ordering: newest first, tie-break by grievance_id ascending.
    matched.sort(key=lambda item: (-item[0].timestamp(), item[1]))
    return {"days_window": days_window, "cases": [item[2] for item in matched[:k]]}


def get_incident_candidates(
    scope: CallerScope,
    arguments: Mapping[str, Any],
    *,
    active_records: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    if scope.role == "CITIZEN":
        raise ScopeDeniedError("Citizens are not authorized to access incident candidates.")
    if scope.role in {"OFFICER", "SUPERVISOR"} and scope.allowed_departments is None:
        raise ScopeDeniedError("Staff caller requires explicit department jurisdiction.")

    grievance_id = str(arguments.get("grievance_id", "")).strip()
    if not grievance_id:
        raise ValueError("grievance_id is required.")
    days_window = _validate_days_window(arguments.get("days_window"))

    source = next((r for r in active_records if extract_grievance_id(r) == grievance_id), None)
    if source is None:
        raise LookupError("Grievance not found.")
    if not is_live_record_privacy_safe(source, include_sensitive=scope.include_sensitive):
        raise ScopeDeniedError("Caller is not authorized to access this grievance.")
    src_dept = source.get("department_id")
    if scope.allowed_departments is not None and src_dept not in scope.allowed_departments:
        raise ScopeDeniedError("Caller is not authorized for this department.")
    src_taluka = extract_taluka(source)
    if scope.allowed_talukas is not None and src_taluka not in scope.allowed_talukas:
        raise ScopeDeniedError("Caller is not authorized for this taluka.")

    # Pre-filter candidates strictly before invoking Agent 04 matcher.
    safe_pool = [
        r
        for r in active_records
        if is_live_record_privacy_safe(r, include_sensitive=scope.include_sensitive)
        and (scope.allowed_departments is None or r.get("department_id") in scope.allowed_departments)
        and (scope.allowed_talukas is None or extract_taluka(r) in scope.allowed_talukas)
    ]

    # Lazy import avoids eager backend agent package initialization (PIL/etc.).
    from backend.app.intelligence.agents.incident import match_incident_candidates

    return match_incident_candidates(
        source,
        safe_pool,
        time_window_days=days_window,
        allowed_departments=scope.allowed_departments,
        allowed_talukas=scope.allowed_talukas,
        include_sensitive=scope.include_sensitive,
    )
