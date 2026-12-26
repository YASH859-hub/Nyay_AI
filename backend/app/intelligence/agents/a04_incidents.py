"""Agent A04 — Active Incident & Recurrence Detection (Review-Only)."""

from __future__ import annotations

from typing import Any

from ..orchestration.contracts import (
    Agent04IncidentCandidates,
    AgentId,
    CallerScope,
    IncidentSearchPort,
)
from ..orchestration.redaction import redact_text
from ..orchestration.state import NyaySaathiGraphState
from .common import make_trace_entry, resolve_caller_scope


class EmptyIncidentSearchAdapter:
    """Default unconfigured incident adapter explicitly reporting backend_available=False."""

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
    ) -> Agent04IncidentCandidates:
        return Agent04IncidentCandidates(
            backend_available=False,
            abstained=True,
            reason="incident_backend_unconfigured",
            candidate_incident_id=None,
            matching_factors=(),
            differences=(),
            days_window=days_window,
            member_grievance_refs=(),
            duplicate_retry_count=0,
            review_recommendation="NONE",
            preserves_individual_rights=True,
            auto_merged=False,
        )


def run_a04_incidents(
    state: NyaySaathiGraphState,
    *,
    incident_port: IncidentSearchPort | None = None,
) -> dict[str, Any]:
    """Identify active recurring cluster candidates for supervisor review only (never auto-merges)."""
    scope = resolve_caller_scope(state, AgentId.A04)
    a01 = state.get("a01") or {}
    a02 = state.get("a02") or {}
    days_window = max(1, min(int(state.get("days_window") or 14), 90))

    dept_id = a02.get("department_id")
    if scope.role in {"OFFICER", "SUPERVISOR"} and (
        not dept_id or dept_id not in scope.allowed_departments
    ):
        denied = Agent04IncidentCandidates(
            backend_available=True,
            abstained=True,
            reason="department_scope_denied",
            days_window=days_window,
            review_recommendation="NONE",
            preserves_individual_rights=True,
            auto_merged=False,
        )
        trace_entry = make_trace_entry(
            state,
            agent_id=AgentId.A04,
            action="active_incident_match",
            outcome="DENIED",
            abstained=True,
            summary="department jurisdiction denied prior to active-case scan",
        )
        return {
            "a04": denied.model_dump(mode="json"),
            "trace": [trace_entry],
        }

    port = incident_port or EmptyIncidentSearchAdapter()
    query_redacted = redact_text(
        a01.get("description_redacted") or state.get("raw_text") or ""
    )
    category_id = a02.get("category_id") or a01.get("category_id") or state.get("category_id_hint")
    taluka_name = a01.get("taluka_name") or state.get("taluka_hint")
    raw_loc = a01.get("location_description_redacted") or state.get("location_description")
    location_description = redact_text(raw_loc).strip() if isinstance(raw_loc, str) and raw_loc.strip() else None

    try:
        candidates = port.find_active_candidates(
            query_redacted=query_redacted,
            category_id=category_id,
            taluka_name=taluka_name,
            days_window=days_window,
            scope=scope,
            department_id=dept_id,
            location_description=location_description,
        )
    except Exception:
        candidates = Agent04IncidentCandidates(
            backend_available=False,
            abstained=True,
            reason="incident_backend_unavailable",
            days_window=days_window,
            review_recommendation="NONE",
            preserves_individual_rights=True,
            auto_merged=False,
        )

    enforced = candidates.model_copy(
        update={
            "preserves_individual_rights": True,
            "auto_merged": False,
        }
    )

    if not enforced.backend_available:
        outcome = "FALLBACK"
    elif enforced.review_recommendation == "SUPERVISOR_CLUSTER_REVIEW":
        outcome = "HUMAN_REVIEW"
    elif enforced.abstained:
        outcome = "ABSTAINED"
    else:
        outcome = "OK"

    trace_entry = make_trace_entry(
        state,
        agent_id=AgentId.A04,
        action="active_incident_match",
        outcome=outcome,
        abstained=enforced.abstained,
        evidence_refs=enforced.member_grievance_refs,
        summary=(
            f"backend_available={enforced.backend_available}; "
            f"recommendation={enforced.review_recommendation}; "
            f"members={len(enforced.member_grievance_refs)}; auto_merged=False"
        ),
    )
    return {
        "a04": enforced.model_dump(mode="json"),
        "trace": [trace_entry],
    }
