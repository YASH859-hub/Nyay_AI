"""Pydantic v2 request and response schemas for V9 LangGraph orchestration endpoints."""

from __future__ import annotations

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, model_validator

from ..intelligence.orchestration.contracts import (
    Agent01Extraction,
    Agent02PolicyAssessment,
    Agent03EvidencePackage,
    Agent04IncidentCandidates,
    Agent05QueueAssessment,
    Agent06ResolutionVerification,
    RedactedTraceEntry,
    ResolutionStepItem,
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
    suggested_device_taluka: str | None = Field(
        default=None,
        min_length=1,
        max_length=200,
        description=(
            "Optional canonical taluka suggestion previously returned by POST /api/v1/location/resolve. "
            "Never accepts raw GPS coordinates, never overrides an explicit taluka_hint, and always "
            "requires explicit citizen confirmation."
        ),
    )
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
    """Staff copilot analysis payload; existing cases load authoritative DB state."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    track: Literal[
        WorkflowTrack.OFFICER_COPILOT,
        WorkflowTrack.RESOLUTION_REVIEW,
        WorkflowTrack.FULL_LIFECYCLE,
    ] = WorkflowTrack.OFFICER_COPILOT
    raw_text: str = Field(default="", max_length=5000, repr=False)
    locale: PreferredLanguage | None = None
    category_id: str | None = Field(default=None, min_length=1, max_length=100)
    taluka_name: str | None = Field(default=None, min_length=1, max_length=200)
    survival_risk_hint: StrictBool | None = None
    existing_grievance_id: UUID | None = None
    proposed_resolution_summary: str | None = Field(default=None, max_length=1000, repr=False)
    top_k: StrictInt = Field(default=3, ge=1, le=15)
    days_window: StrictInt = Field(default=14, ge=1, le=90)

    @model_validator(mode="after")
    def validate_reference_target(self) -> "AICopilotAnalyzeRequest":
        if self.existing_grievance_id is None and not self.category_id:
            raise ValueError("Either existing_grievance_id or category_id is required.")
        return self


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
    security_notices: tuple[str, ...] = ()
    trace: tuple[RedactedTraceEntry, ...] = ()


class CitizenAIConfirmationPreview(BaseModel):
    """Explicitly allowlisted citizen draft fields shown in confirmation prompts."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    title: str | None = None
    description_redacted: str | None = None
    category_id: str | None = None
    category_name: str | None = None
    taluka_name: str | None = None
    location_description_redacted: str | None = None
    preferred_language: PreferredLanguage = PreferredLanguage.MARATHI
    department_id: str | None = None
    department_name: str | None = None
    priority: str | None = None
    sla_days: int | None = None


class CitizenAIClarification(BaseModel):
    """Privacy-safe citizen clarification and explicit confirmation envelope."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["EXPLICIT_CITIZEN_CONFIRMATION"] = "EXPLICIT_CITIZEN_CONFIRMATION"
    requires_clarification: StrictBool = False
    missing_fields: tuple[str, ...] = ()
    clarification_questions: tuple[str, ...] = ()
    draft_preview: CitizenAIConfirmationPreview


class CitizenAIIntakeDraft(BaseModel):
    """Approved citizen-visible intake summary (excludes internal policy/retrieval/incident data)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    title: str | None = None
    description_redacted: str | None = None
    category_id: str | None = None
    category_name: str | None = None
    taluka_name: str | None = None
    location_description_redacted: str | None = None
    preferred_language: PreferredLanguage = PreferredLanguage.MARATHI
    department_id: str | None = None
    department_name: str | None = None
    priority: str | None = None
    sla_days: int | None = None
    missing_fields: tuple[str, ...] = ()
    clarification_questions: tuple[str, ...] = ()
    fallback_used: StrictBool = False


class CitizenAIIntakeResponse(BaseModel):
    """Dedicated allowlisted citizen API response excluding historical IDs, rules, scores, incidents & traces."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    thread_id: str = Field(min_length=1)
    trace_id: str = Field(min_length=1)
    status: Literal[
        "AWAITING_CONFIRMATION",
        "CLARIFICATION_REQUIRED",
        "COMPLETED",
        "DECLINED",
        "HALTED",
    ]
    submission_ready: StrictBool = False
    requires_clarification: StrictBool = False
    requires_confirmation: StrictBool = True
    human_review_required: StrictBool = True
    draft: CitizenAIIntakeDraft | None = None
    clarification: CitizenAIClarification | None = None
    security_notices: tuple[str, ...] = ()


class AISpeechTranscribeResponse(BaseModel):
    """Editable citizen voice-to-draft transcription envelope (never auto-submits)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source: Literal["voice"] = "voice"
    complaint_text: str | None = Field(default=None, repr=False)
    suggested_title: str | None = Field(default=None, max_length=120, repr=False)
    language: str | None = None
    language_probability: float | None = Field(default=None, ge=0.0, le=1.0)
    language_detection_method: Literal["explicit", "automatic", "unavailable"] = "explicit"
    needs_review: StrictBool = True
    fallback: str | None = None
    language_fallback_used: StrictBool = False
    uncertainty: str | None = None
    editable: StrictBool = True


class CitizenAgentStepSummary(BaseModel):
    """Privacy-safe citizen-visible execution summary for one V9 agent (A01-A06)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    agent_id: Literal["A01", "A02", "A03", "A04", "A05", "A06"]
    label: str = Field(min_length=1, max_length=80)
    status: str = Field(min_length=1, max_length=40)
    summary: str = Field(min_length=1, max_length=240)


class CitizenAIPredictionSummary(BaseModel):
    """Allowlisted citizen-safe SLA and deadline prediction derived from Agent A05."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    official_sla_days: StrictInt
    predicted_resolution_days: float | None = None
    deadline_risk: Literal["none", "warning", "overdue"] | None = None
    risk_level: Literal["LOW", "MEDIUM", "HIGH", "CRITICAL"] | None = None
    on_time_probability_pct: int | None = Field(default=None, ge=0, le=100)
    historical_sample_size: StrictInt = Field(default=0, ge=0)
    recommended_queue_lane: str = "STANDARD"
    escalation_recommended: StrictBool = False
    prediction_available: StrictBool = False
    prediction_reason: str | None = None


class CitizenAIResolutionGuidanceResponse(BaseModel):
    """Citizen-safe, advisory-only 6-agent AI resolution analysis for an owned grievance."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    grievance_id: UUID
    tracking_number: str = Field(min_length=1)
    status: str = Field(min_length=1)
    guidance_available: StrictBool
    is_sensitive: StrictBool
    is_advisory_only: Literal[True] = True
    requires_officer_verification: Literal[True] = True
    suggested_resolution: str | None = None
    problem_assessment: str | None = None
    resolution_steps: tuple[ResolutionStepItem, ...] = ()
    citizen_next_steps: tuple[str, ...] = ()
    preventive_measures: tuple[str, ...] = ()
    estimated_timeline_note: str | None = None
    synthesis_mode: Literal["LLM_GROUNDED", "DETERMINISTIC_PLAYBOOK"] = (
        "DETERMINISTIC_PLAYBOOK"
    )
    prediction: CitizenAIPredictionSummary | None = None
    historical_precedents_used: StrictInt = Field(default=0, ge=0)
    is_recurring_area_issue: StrictBool = False
    related_active_cases_count: StrictInt = Field(default=0, ge=0)
    agent_pipeline: tuple[CitizenAgentStepSummary, ...] = ()
    department_name: str = Field(min_length=1)
    expected_sla_days: StrictInt
    advisory_note: str = Field(min_length=1)


class CitizenResolutionSpeechTextResponse(BaseModel):
    """Playback-only resolution summary matching the citizen's language without mutating stored text."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    grievance_id: UUID
    resolution_id: UUID
    original_language: PreferredLanguage
    playback_language: PreferredLanguage
    playback_text: str = Field(min_length=1, max_length=2400, repr=False)
    translated: StrictBool = False
    translation_available: StrictBool = False
    translation_provider: str = "none"
    original_text_preserved: Literal[True] = True
    fallback_reason: str | None = None


class AISpeechSynthesizeRequest(BaseModel):
    """Strict allowlisted TTS source request (never accepts arbitrary free-form text or evidence)."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    kind: Literal[
        "ui_message",
        "grievance_title",
        "resolution_summary",
        "submission_confirmation",
        "draft_summary",
    ]
    language: PreferredLanguage | None = None
    message_key: (
        Literal[
            "saathi_welcome",
            "voice_intake_hint",
            "resolution_decision_prompt",
            "voice_captured",
            "voice_captured_segment",
            "chat_analyzing",
            "chat_more_detail",
            "chat_prepared_fallback",
            "chat_policy_passed",
            "chat_policy_invalid",
            "chat_tracking_loading",
            "chat_tracking_not_found",
        ]
        | None
    ) = None
    grievance_id: UUID | None = None
    category_id: str | None = Field(default=None, min_length=1, max_length=64)
    taluka_name: str | None = Field(default=None, min_length=1, max_length=100)

    @model_validator(mode="after")
    def validate_source_fields(self) -> "AISpeechSynthesizeRequest":
        if self.kind == "ui_message":
            if (
                self.message_key is None
                or self.grievance_id is not None
                or self.category_id is not None
                or self.taluka_name is not None
            ):
                raise ValueError("ui_message requires message_key only.")
            if self.language is None:
                raise ValueError("ui_message requires language.")
        elif self.kind == "draft_summary":
            if (
                self.category_id is None
                or self.language is None
                or self.grievance_id is not None
                or self.message_key is not None
            ):
                raise ValueError("draft_summary requires category_id and language.")
        else:
            if (
                self.grievance_id is None
                or self.message_key is not None
                or self.category_id is not None
                or self.taluka_name is not None
            ):
                raise ValueError(f"{self.kind} requires grievance_id and forbids message_key.")
        return self


class AISpeechSynthesizeResponse(BaseModel):
    """Ephemeral in-memory audio payload for citizen playback (never persisted)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    available: StrictBool
    provider: Literal["sarvam", "none"] = "none"
    language: PreferredLanguage
    locale: Literal["mr-IN", "hi-IN", "en-IN"]
    audio_base64: str | None = Field(default=None, repr=False)
    content_type: str | None = None
    model: str | None = None
    speaker: str | None = None
    translated: StrictBool = False
    original_text_preserved: Literal[True] = True
    fallback_reason: str | None = None
