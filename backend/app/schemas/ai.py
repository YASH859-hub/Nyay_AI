"""Pydantic v2 request and response schemas for V9 LangGraph orchestration endpoints."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt

from ..intelligence.orchestration.contracts import (
    Agent01Extraction,
    Agent02PolicyAssessment,
    Agent03EvidencePackage,
    Agent04IncidentCandidates,
    Agent05QueueAssessment,
    Agent06ResolutionVerification,
    RedactedTraceEntry,
    WorkflowTrack,
)
from ..schemas.identity import PreferredLanguage


class AIIntakeAnalyzeRequest(BaseModel):
    """Citizen intake analysis payload (never accepts client policy overrides)."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    raw_text: str = Field(min_length=5, max_length=5000, repr=False)
    locale: PreferredLanguage | None = None
    title: str | None = Field(default=None, min_length=5, max_length=200, repr=False)
    category_id_hint: str | None = Field(default=None, min_length=1, max_length=100)
    taluka_hint: str | None = Field(default=None, min_length=1, max_length=200)
    location_description: str | None = Field(default=None, max_length=500, repr=False)
    survival_risk_hint: StrictBool | None = None
    top_k: StrictInt = Field(default=3, ge=1, le=15)


class AIConfirmationClarifications(BaseModel):
    """Optional structured citizen clarifications supplied when resuming confirmation."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    title: str | None = Field(default=None, min_length=5, max_length=200, repr=False)
    description: str | None = Field(default=None, min_length=10, max_length=5000, repr=False)
    category_id: str | None = Field(default=None, min_length=1, max_length=100)
    taluka_name: str | None = Field(default=None, min_length=1, max_length=200)
    location_description: str | None = Field(default=None, max_length=500, repr=False)
    survival_risk: StrictBool | None = None
    locale: PreferredLanguage | None = None


class AIIntakeConfirmRequest(BaseModel):
    """Explicit citizen confirmation or decline payload for a checkpointed intake thread."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    confirmed: StrictBool
    clarifications: AIConfirmationClarifications | None = None


class AICopilotAnalyzeRequest(BaseModel):
    """Staff copilot analysis payload (department scope is derived strictly server-side)."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    track: Literal[
        WorkflowTrack.OFFICER_COPILOT,
        WorkflowTrack.RESOLUTION_REVIEW,
        WorkflowTrack.FULL_LIFECYCLE,
    ] = WorkflowTrack.OFFICER_COPILOT
    raw_text: str = Field(default="", max_length=5000, repr=False)
    locale: PreferredLanguage | None = None
    category_id: str = Field(min_length=1, max_length=100)
    taluka_name: str | None = Field(default=None, min_length=1, max_length=200)
    survival_risk_hint: StrictBool | None = None
    existing_grievance_id: str | None = Field(default=None, min_length=1, max_length=100)
    existing_status: str | None = Field(default=None, min_length=1, max_length=50)
    submitted_at: datetime | None = None
    sla_due_at: datetime | None = None
    proposed_resolution_summary: str | None = Field(default=None, max_length=1000, repr=False)
    top_k: StrictInt = Field(default=3, ge=1, le=15)
    days_window: StrictInt = Field(default=14, ge=1, le=90)


class AIOrchestrationResponse(BaseModel):
    """Sanitized response summarizing V9 multi-agent execution state."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    thread_id: str = Field(min_length=1)
    trace_id: str = Field(min_length=1)
    track: WorkflowTrack
    status: Literal[
        "AWAITING_CONFIRMATION",
        "CLARIFICATION_REQUIRED",
        "COMPLETED",
        "DECLINED",
        "HALTED",
    ]
    submission_ready: bool
    human_review_required: bool
    halted_reason: str | None = None
    interrupt_payload: dict[str, object] | None = None
    a01: Agent01Extraction | None = None
    a02: Agent02PolicyAssessment | None = None
    a03: Agent03EvidencePackage | None = None
    a04: Agent04IncidentCandidates | None = None
    a05: Agent05QueueAssessment | None = None
    a06: Agent06ResolutionVerification | None = None
    trace: tuple[RedactedTraceEntry, ...] = ()
