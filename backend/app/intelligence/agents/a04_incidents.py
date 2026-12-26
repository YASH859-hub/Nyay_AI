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
    """Default no-candidate incident adapter preserving individual references."""

    def find_active_candidates(
        self,
        *,
        query_redacted: str,
        category_id: str | None,
        taluka_name: str | None,
        days_window: int,
        scope: CallerScope,
    ) -> Agent04IncidentCandidates:
        return Agent04IncidentCandidates(
            candidate_incident_id=None,
            matching_factors=(),
            differences=(),
            days_window=days_window,
            member_grievance_refs=(),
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
    port = incident_port or EmptyIncidentSearchAdapter()
    a01 = state.get("a01") or {}
    a02 = state.get("a02") or {}

    query_redacted = redact_text(
        a01.get("description_redacted") or state.get("raw_text") or ""
    )
    category_id = a02.get("category_id") or a01.get("category_id") or state.get("category_id_hint")
    taluka_name = a01.get("taluka_name") or state.get("taluka_hint")
    days_window = max(1, min(int(state.get("days_window") or 14), 90))

    try:
        candidates = port.find_active_candidates(
            query_redacted=query_redacted,
            category_id=category_id,
            taluka_name=taluka_name,
            days_window=days_window,
            scope=scope,
        )
    except Exception:
        candidates = EmptyIncidentSearchAdapter().find_active_candidates(
            query_redacted=query_redacted,
            category_id=category_id,
            taluka_name=taluka_name,
            days_window=days_window,
            scope=scope,
        )

    # Enforce V9 non-negotiable invariant: individual references and dispute rights remain intact.
    enforced = candidates.model_copy(
        update={
            "preserves_individual_rights": True,
            "auto_merged": False,
        }
    )

    trace_entry = make_trace_entry(
        state,
        agent_id=AgentId.A04,
        action="active_incident_match",
        outcome=(
            "HUMAN_REVIEW"
            if enforced.review_recommendation == "SUPERVISOR_CLUSTER_REVIEW"
            else "OK"
        ),
        evidence_refs=enforced.member_grievance_refs,
        summary=(
            f"recommendation={enforced.review_recommendation}; "
            f"members={len(enforced.member_grievance_refs)}; auto_merged=False"
        ),
    )
    return {
        "a04": enforced.model_dump(mode="json"),
        "trace": [trace_entry],
    }
