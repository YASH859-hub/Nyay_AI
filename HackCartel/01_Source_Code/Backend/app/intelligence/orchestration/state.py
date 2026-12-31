"""Shared LangGraph state definition for Nyay Saathi's six agents (A01-A06)."""

from __future__ import annotations

from datetime import datetime
import operator
from typing import Annotated, Any, TypedDict

from .contracts import WorkflowTrack


class NyaySaathiGraphState(TypedDict, total=False):
    """Typed graph state passed across LangGraph nodes A01 through A06."""

    # Routing, server-verified caller scope, & stable audit correlation
    trace_id: str
    logical_trace_id: str | None
    audit_run_id: str | None
    track: WorkflowTrack
    caller_scope: dict[str, Any]
    a01_already_extracted: bool
    a01_preextracted_llm_metrics: dict[str, Any] | None

    # Citizen/staff redacted input context (never trusted for policy writes)
    raw_text: str
    locale: str
    title: str | None
    category_id_hint: str | None
    taluka_hint: str | None
    location_description: str | None
    survival_risk_hint: bool | None

    # Existing authoritative grievance context for A05 & A06 tracks (verified from PostgreSQL)
    existing_grievance_id: str | None
    existing_status: str | None
    submitted_at: datetime | None
    sla_due_at: datetime | None
    proposed_resolution_summary: str | None
    verified_case: dict[str, Any] | None
    top_k: int
    days_window: int

    # Structured outputs per V9 agent
    a01: dict[str, Any] | None
    a02: dict[str, Any] | None
    a03: dict[str, Any] | None
    a04: dict[str, Any] | None
    a05: dict[str, Any] | None
    a06: dict[str, Any] | None

    # Pre-checkpoint invalidation flags & advisory cohort (no raw invalid text persisted)
    category_hint_invalid: bool
    taluka_hint_invalid: bool
    survival_risk_detected: bool
    prediction_cohort: list[dict[str, Any]] | None

    # Human-in-the-loop & deterministic policy gate control flags
    authorization_checked: bool
    requires_clarification: bool
    requires_confirmation: bool
    citizen_confirmed: bool | None
    confirmation_payload: dict[str, Any] | None
    human_review_required: bool
    risk_conflict_detected: bool
    allow_risk_downgrade: bool
    submission_ready: bool
    halted_reason: str | None
    security_assessment: dict[str, Any] | None

    # Additive redacted audit trace across all agent steps
    trace: Annotated[list[dict[str, Any]], operator.add]
