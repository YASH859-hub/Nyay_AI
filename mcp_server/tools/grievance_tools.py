"""A01/A05/A06 grievance status, timeline, and resolution proposal tools (FIX-03 / FIX-04 / FIX-07)."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from backend.app.intelligence.incidents.similarity import extract_grievance_id, extract_taluka
from backend.app.intelligence.retrieval.scope import _normalize_status
from mcp_server.auth import CallerScope, ScopeDeniedError
from mcp_server.privacy import (
    is_record_sensitive_or_hidden,
    redact_sensitive_text,
    sanitize_timeline_metadata,
)

OPEN_STATUSES = frozenset({"SUBMITTED", "ASSIGNED", "IN_PROGRESS", "REOPENED"})


def _check_case_access(scope: CallerScope, record: Mapping[str, Any]) -> None:
    gid = extract_grievance_id(record)
    if scope.role == "CITIZEN":
        if not scope.case_id or gid != scope.case_id:
            raise ScopeDeniedError("Citizen may access only their own assigned case.")
        return

    # Staff roles require explicit department jurisdiction (missing fails closed).
    if scope.role in {"OFFICER", "SUPERVISOR"} and scope.allowed_departments is None:
        raise ScopeDeniedError("Staff caller requires explicit department jurisdiction.")

    dept_id = record.get("department_id")
    if scope.allowed_departments is not None and dept_id not in scope.allowed_departments:
        raise ScopeDeniedError("Caller is not authorized for this department.")
    taluka = extract_taluka(record)
    if scope.allowed_talukas is not None and taluka not in scope.allowed_talukas:
        raise ScopeDeniedError("Caller is not authorized for this taluka.")


def get_open_grievances(
    scope: CallerScope,
    arguments: Mapping[str, Any],
    *,
    grievances: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    # Department-wide open queue is strictly staff/agent only; citizens denied.
    if scope.role == "CITIZEN":
        raise ScopeDeniedError("Citizens cannot access department-wide open grievance queues.")
    if scope.role in {"OFFICER", "SUPERVISOR"} and scope.allowed_departments is None:
        raise ScopeDeniedError("Staff caller requires explicit department jurisdiction.")

    raw_limit = arguments.get("limit", 50)
    if isinstance(raw_limit, bool) or not isinstance(raw_limit, int):
        raise ValueError("limit must be an integer.")
    limit = max(1, min(100, raw_limit))

    dept_filter = arguments.get("department_id")
    taluka_filter = arguments.get("taluka")
    if dept_filter is not None and scope.allowed_departments is not None and dept_filter not in scope.allowed_departments:
        return {"grievances": []}
    if taluka_filter is not None and scope.allowed_talukas is not None and taluka_filter not in scope.allowed_talukas:
        return {"grievances": []}

    out: list[dict[str, Any]] = []
    for rec in grievances:
        if _normalize_status(rec.get("status")) not in OPEN_STATUSES:
            continue
        dept_id = rec.get("department_id")
        taluka = extract_taluka(rec)
        if scope.allowed_departments is not None and dept_id not in scope.allowed_departments:
            continue
        if scope.allowed_talukas is not None and taluka not in scope.allowed_talukas:
            continue
        if dept_filter is not None and dept_id != dept_filter:
            continue
        if taluka_filter is not None and taluka != taluka_filter:
            continue
        # Fail-closed across ALL privacy flags including current_category_sensitive/identity_hiding.
        hidden = is_record_sensitive_or_hidden(rec)
        out.append(
            {
                "grievance_id": extract_grievance_id(rec),
                "tracking_number": rec.get("tracking_number"),
                "category_id": rec.get("category_id"),
                "department_id": dept_id,
                "taluka_name": taluka,
                "priority": rec.get("priority"),
                "sla_days": rec.get("sla_days"),
                "grievance_status": _normalize_status(rec.get("status")),
                "identity_hidden": hidden,
            }
        )
        if len(out) >= limit:
            break
    return {"grievances": out}


def get_case_timeline(
    scope: CallerScope,
    arguments: Mapping[str, Any],
    *,
    grievances_by_id: Mapping[str, Mapping[str, Any]],
    timelines_by_id: Mapping[str, Sequence[Mapping[str, Any]]],
) -> dict[str, Any]:
    """Aligned with Phase 5C ``CitizenTimelineEvent`` with strict metadata allowlist."""
    grievance_id = str(arguments.get("grievance_id", "")).strip()
    if not grievance_id:
        raise ValueError("grievance_id is required.")
    record = grievances_by_id.get(grievance_id)
    if record is None:
        raise LookupError("Grievance not found.")
    _check_case_access(scope, record)

    if is_record_sensitive_or_hidden(record) and not scope.include_sensitive:
        raise ScopeDeniedError("Caller is not authorized to view sensitive timeline details.")

    events = [
        {
            "occurred_at": ev.get("occurred_at") or ev.get("timestamp_utc"),
            "event_type": str(ev.get("event_type", "")).upper(),
            "grievance_status": _normalize_status(ev.get("status", record.get("status"))),
            "actor_type": ev.get("actor_type"),
            "metadata": sanitize_timeline_metadata(ev.get("metadata")),
            "summary_redacted": redact_sensitive_text(ev.get("summary_redacted", "")),
            "trace_id": ev.get("trace_id"),
        }
        for ev in timelines_by_id.get(grievance_id, ())
    ]
    return {"grievance_id": grievance_id, "events": events}


def get_resolution_proposal(
    scope: CallerScope,
    arguments: Mapping[str, Any],
    *,
    grievances_by_id: Mapping[str, Mapping[str, Any]],
    proposals_by_id: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    """Aligned with Phase 5C ``CitizenResolutionCycleItem`` with privacy redaction."""
    grievance_id = str(arguments.get("grievance_id", "")).strip()
    if not grievance_id:
        raise ValueError("grievance_id is required.")
    record = grievances_by_id.get(grievance_id)
    if record is None:
        raise LookupError("Grievance not found.")
    _check_case_access(scope, record)

    if is_record_sensitive_or_hidden(record) and not scope.include_sensitive:
        raise ScopeDeniedError("Caller is not authorized to view sensitive resolution details.")

    prop = proposals_by_id.get(grievance_id)
    if prop is None:
        raise LookupError("No resolution proposal available.")

    safe_refs = [
        redact_sensitive_text(str(ref))
        for ref in (prop.get("evidence_refs") or [])
        if isinstance(ref, str) and ref.strip()
    ]
    return {
        "grievance_id": grievance_id,
        "resolution_id": prop.get("resolution_id"),
        "resolution_cycle": prop.get("resolution_cycle", 1),
        "resolved_at": prop.get("resolved_at"),
        "resolved_within_sla": prop.get("resolved_within_sla"),
        "proposal_status": prop.get("proposal_status", "PENDING_REVIEW"),
        "proposed_action_redacted": redact_sensitive_text(prop.get("proposed_action_redacted", "")),
        "evidence_refs": safe_refs,
        "requires_human_review": bool(prop.get("requires_human_review", True)) or is_record_sensitive_or_hidden(record),
        "requires_citizen_confirmation": True,
        "can_close": False,
        "dispute_rights_preserved": True,
        "veto_reasons": [redact_sensitive_text(str(v)) for v in (prop.get("veto_reasons") or [])],
    }


def get_grievance_status(
    scope: CallerScope,
    arguments: Mapping[str, Any],
    *,
    grievances_by_id: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    grievance_id = str(arguments.get("grievance_id", "")).strip()
    if not grievance_id:
        raise ValueError("grievance_id is required.")
    record = grievances_by_id.get(grievance_id)
    if record is None:
        raise LookupError("Grievance not found.")
    _check_case_access(scope, record)

    g_status = _normalize_status(record.get("status"))
    return {
        "grievance_id": grievance_id,
        "tracking_number": record.get("tracking_number"),
        "grievance_status": g_status,
        "priority": record.get("priority"),
        "department_id": record.get("department_id"),
        "sla_days": record.get("sla_days"),
        "identity_hidden": is_record_sensitive_or_hidden(record),
        "reopened": g_status == "REOPENED" or bool(record.get("reopened", False)),
        "updated_at": record.get("updated_at"),
    }
