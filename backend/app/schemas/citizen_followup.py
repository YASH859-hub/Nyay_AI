"""Pydantic v2 contracts for Extension 05 — Citizen Follow-Ups & Staff Intervention APIs."""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator

from .identity import PreferredLanguage

FollowupType = Literal[
    "MISSING_INFORMATION",
    "INVALID_INFORMATION",
    "CITIZEN_CLARIFICATION",
    "ADDITIONAL_EVIDENCE",
    "RESOLUTION_CONFIRMATION",
]

FollowupStatus = Literal[
    "AWAITING_RESPONSE",
    "REMINDER_SCHEDULED",
    "REMINDER_SENT",
    "RESPONSE_RECEIVED",
    "ACTION_REQUIRED",
    "HUMAN_REVIEW_REQUIRED",
    "CANCELLED",
    "SUPERSEDED",
    "COMPLETED",
]

FollowupUrgency = Literal["ORDINARY", "ELEVATED", "CRITICAL"]

CitizenActionCode = Literal[
    "PROVIDE_INFORMATION",
    "UPLOAD_EVIDENCE",
    "CONFIRM_RESOLUTION",
    "DISPUTE_RESOLUTION",
    "VIEW_STATUS",
]

ACTIVE_FOLLOWUP_STATUSES: frozenset[str] = frozenset(
    {
        "AWAITING_RESPONSE",
        "REMINDER_SCHEDULED",
        "REMINDER_SENT",
        "ACTION_REQUIRED",
        "HUMAN_REVIEW_REQUIRED",
    }
)


class CitizenFollowupResponse(BaseModel):
    """Citizen-facing privacy-safe follow-up contract for Haroon's frontend."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    followup_id: UUID
    grievance_id: UUID
    tracking_number: str = Field(min_length=1, max_length=100)
    followup_type: FollowupType
    status: FollowupStatus
    requires_action: StrictBool
    requested_fields: tuple[str, ...] = ()
    reminder_count: int = Field(ge=0)
    next_reminder_at: datetime | None = None
    human_review_required: StrictBool = False
    preferred_language: PreferredLanguage = PreferredLanguage.MARATHI
    message: str = Field(min_length=1, max_length=500)
    action: CitizenActionCode
    original_requested_at: datetime
    responded_at: datetime | None = None
    completed_at: datetime | None = None


class CitizenFollowupListResponse(BaseModel):
    """Paginated citizen follow-up inbox response."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    items: tuple[CitizenFollowupResponse, ...]
    page: int = Field(ge=1)
    page_size: int = Field(ge=1, le=100)
    total_items: int = Field(ge=0)
    total_pages: int = Field(ge=0)
    has_next: StrictBool
    has_previous: StrictBool
    action_required_count: int = Field(ge=0)


class StaffFollowupEventItem(BaseModel):
    """Redacted audit event entry for staff inspection of a citizen follow-up."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: UUID
    event_type: str
    actor_role: str
    reason_code: str | None = None
    summary_redacted: str
    policy_revision: str | None = None
    occurred_at: datetime


class StaffFollowupItem(BaseModel):
    """Department-scoped staff view of a citizen follow-up."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    followup_id: UUID
    grievance_id: UUID
    tracking_number: str = Field(min_length=1, max_length=100)
    department_id: str = Field(min_length=1, max_length=100)
    grievance_status: str = Field(min_length=1, max_length=40)
    grievance_priority: str = Field(min_length=1, max_length=40)
    followup_type: FollowupType
    request_generation: int = Field(ge=1)
    status: FollowupStatus
    requested_fields: tuple[str, ...] = ()
    policy_version: str
    policy_revision: str | None = None
    original_requested_at: datetime
    response_due_at: datetime | None = None
    next_reminder_at: datetime | None = None
    last_reminder_at: datetime | None = None
    reminder_count: int = Field(ge=0)
    maximum_reminders: int = Field(ge=0)
    urgency_level: FollowupUrgency
    is_sensitive_masked: StrictBool = False
    human_review_required: StrictBool = False
    human_review_reason: str | None = None
    human_acknowledged_at: datetime | None = None
    responded_at: datetime | None = None
    completed_at: datetime | None = None
    version: int = Field(ge=1)


class StaffFollowupDetailResponse(StaffFollowupItem):
    """Detailed staff follow-up view including append-only audit timeline."""

    events: tuple[StaffFollowupEventItem, ...] = ()


class StaffFollowupListResponse(BaseModel):
    """Paginated department-scoped staff follow-up queue."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    items: tuple[StaffFollowupItem, ...]
    page: int = Field(ge=1)
    page_size: int = Field(ge=1, le=100)
    total_items: int = Field(ge=0)
    total_pages: int = Field(ge=0)
    has_next: StrictBool
    has_previous: StrictBool


class StaffFollowupSummaryResponse(BaseModel):
    """Operational counters for authorized staff departments."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    awaiting_response_count: int = Field(ge=0)
    reminder_overdue_count: int = Field(ge=0)
    human_review_required_count: int = Field(ge=0)
    critical_active_count: int = Field(ge=0)
    unacknowledged_intervention_count: int = Field(ge=0)


class StaffFollowupCreateRequest(BaseModel):
    """Authorized staff request to create a citizen follow-up on an open grievance."""

    model_config = ConfigDict(extra="forbid")

    followup_type: FollowupType
    requested_fields: list[str] = Field(default_factory=list, max_length=20)
    reason_code: str | None = Field(default=None, max_length=80)

    @field_validator("requested_fields")
    @classmethod
    def _clean_fields(cls, value: list[str]) -> list[str]:
        cleaned: list[str] = []
        for item in value:
            norm = item.strip()
            if norm and norm not in cleaned:
                cleaned.append(norm[:64])
        return cleaned


class StaffFollowupAcknowledgeRequest(BaseModel):
    """Authorized staff acknowledgement accepting human-intervention attention responsibility."""

    model_config = ConfigDict(extra="forbid")

    note: str | None = Field(default=None, max_length=300)


class StaffFollowupAcknowledgeResponse(BaseModel):
    """Acknowledgement confirmation (never automatically resolves or closes the grievance)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    followup_id: UUID
    grievance_id: UUID
    status: FollowupStatus
    human_review_required: StrictBool
    human_acknowledged_at: datetime
    grievance_auto_closed: StrictBool = False
