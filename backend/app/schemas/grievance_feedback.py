from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .grievance import (
    CitizenFeedbackAction,
    CitizenFeedbackDecision,
    GrievanceStatus,
    ReopeningSource,
    StaffReopeningSummary,
    _has_disallowed_control_chars,
)
from .grievance_workflow import validate_expected_version


def validate_satisfaction_rating(value: object) -> int | None:
    """Validate optional 1..5 satisfaction rating strictly (reject bool/float/str/out-of-range)."""
    if value is None:
        return None
    if isinstance(value, bool) or type(value) is not int or value < 1 or value > 5:
        raise ValueError("rating must be an integer between 1 and 5.")
    return value


def normalize_optional_confirmation_comment(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("comment must be a string.")
    if _has_disallowed_control_chars(value, allow_multiline=True):
        raise ValueError("comment contains unsupported control characters.")
    trimmed = value.strip()
    if not trimmed:
        return None
    if len(trimmed) > 1000:
        raise ValueError("comment must be at most 1000 characters.")
    return trimmed


def normalize_mandatory_feedback_reason(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("reason must be a string.")
    if _has_disallowed_control_chars(value, allow_multiline=True):
        raise ValueError("reason contains unsupported control characters.")
    trimmed = value.strip()
    if len(trimmed) < 10 or len(trimmed) > 2000:
        raise ValueError("reason must be between 10 and 2000 characters.")
    return trimmed


class GrievanceConfirmResolutionRequest(BaseModel):
    """Strict payload for POST /api/v1/grievances/{id}/confirm-resolution."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    resolution_id: UUID
    expected_version: int = Field(ge=1)
    rating: int | None = Field(default=None, ge=1, le=5)
    comment: str | None = Field(default=None, max_length=1000, repr=False)

    @field_validator("expected_version", mode="before")
    @classmethod
    def _validate_version(cls, value: object) -> int:
        return validate_expected_version(value)

    @field_validator("rating", mode="before")
    @classmethod
    def _validate_rating(cls, value: object) -> int | None:
        return validate_satisfaction_rating(value)

    @field_validator("comment", mode="before")
    @classmethod
    def _validate_comment(cls, value: object) -> str | None:
        return normalize_optional_confirmation_comment(value)

    def __repr__(self) -> str:
        return (
            f"GrievanceConfirmResolutionRequest(resolution_id={self.resolution_id!r}, "
            f"expected_version={self.expected_version!r})"
        )

    __str__ = __repr__


class GrievanceDisputeResolutionRequest(BaseModel):
    """Strict payload for POST /api/v1/grievances/{id}/dispute."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    resolution_id: UUID
    expected_version: int = Field(ge=1)
    reason: str = Field(min_length=10, max_length=2000, repr=False)
    dispute_attachment_ids: list[UUID] = Field(default_factory=list, max_length=3)

    @field_validator("expected_version", mode="before")
    @classmethod
    def _validate_version(cls, value: object) -> int:
        return validate_expected_version(value)

    @field_validator("reason", mode="before")
    @classmethod
    def _validate_reason(cls, value: object) -> str:
        return normalize_mandatory_feedback_reason(value)

    def __repr__(self) -> str:
        return (
            f"GrievanceDisputeResolutionRequest(resolution_id={self.resolution_id!r}, "
            f"expected_version={self.expected_version!r})"
        )

    __str__ = __repr__


class GrievanceReopenRequest(BaseModel):
    """Strict payload for POST /api/v1/grievances/{id}/reopen."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    resolution_id: UUID
    expected_version: int = Field(ge=1)
    reason: str = Field(min_length=10, max_length=2000, repr=False)
    reopen_attachment_ids: list[UUID] = Field(default_factory=list, max_length=3)

    @field_validator("expected_version", mode="before")
    @classmethod
    def _validate_version(cls, value: object) -> int:
        return validate_expected_version(value)

    @field_validator("reason", mode="before")
    @classmethod
    def _validate_reason(cls, value: object) -> str:
        return normalize_mandatory_feedback_reason(value)

    def __repr__(self) -> str:
        return (
            f"GrievanceReopenRequest(resolution_id={self.resolution_id!r}, "
            f"expected_version={self.expected_version!r})"
        )

    __str__ = __repr__


class CitizenFeedbackActionResponse(BaseModel):
    """Citizen accountability decision/reopening response."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    grievance_id: UUID
    tracking_number: str
    resolution_id: UUID
    resolution_cycle: int = Field(ge=1)
    action: CitizenFeedbackAction
    previous_status: GrievanceStatus
    status: GrievanceStatus
    version: int = Field(ge=2)
    feedback_id: UUID
    reopening_id: UUID | None = None
    decided_at: datetime
    idempotent_replay: bool = False

    def __repr__(self) -> str:
        return (
            f"CitizenFeedbackActionResponse(grievance_id={self.grievance_id!r}, "
            f"action={self.action.value!r}, status={self.status.value!r}, version={self.version!r})"
        )

    __str__ = __repr__


class CitizenFeedbackItem(BaseModel):
    """Citizen-safe feedback decision view for a resolution cycle."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    feedback_id: UUID
    decision: CitizenFeedbackDecision
    satisfaction_rating: int | None = Field(default=None, ge=1, le=5)
    confirmation_comment: str | None = Field(default=None, repr=False)
    dispute_reason: str | None = Field(default=None, repr=False)
    previous_status: GrievanceStatus
    resulting_status: GrievanceStatus
    resulting_version: int = Field(ge=2)
    created_at: datetime


class CitizenReopeningItem(BaseModel):
    """Citizen-safe reopening view for a resolution cycle."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    reopening_id: UUID
    reopening_source: ReopeningSource
    reason: str | None = Field(default=None, repr=False)
    previous_status: GrievanceStatus
    resulting_version: int = Field(ge=2)
    reopened_at: datetime


class CitizenResolutionCycleItem(BaseModel):
    """Citizen-safe view of a single resolution cycle and its accountability decision/reopening."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    resolution_id: UUID
    resolution_cycle: int = Field(ge=1)
    public_resolution_summary: str = Field(repr=False)
    resolved_at: datetime
    resolved_within_sla: bool
    feedback: CitizenFeedbackItem | None = None
    reopening: CitizenReopeningItem | None = None


class CitizenGrievanceFeedbackHistoryResponse(BaseModel):
    """Paginated citizen accountability history across resolution cycles."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    grievance_id: UUID
    tracking_number: str
    status: GrievanceStatus
    version: int = Field(ge=1)
    available_actions: list[CitizenFeedbackAction]
    latest_resolution_cycle: int | None = Field(default=None, ge=1)
    reopening_count: int = Field(default=0, ge=0)
    has_pending_resolution_review: bool = False
    latest_feedback_decision: CitizenFeedbackDecision | None = None
    page: int = Field(ge=1)
    page_size: int = Field(ge=1)
    total_items: int = Field(ge=0)
    total_pages: int = Field(ge=0)
    has_next: bool
    has_previous: bool
    cycles: list[CitizenResolutionCycleItem]


class StaffReopeningSummary(BaseModel):
    """Staff-visible reopening summary (reason strictly redacted on sensitive/peer views)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    reopening_id: UUID
    resolution_id: UUID
    resolution_cycle: int = Field(ge=1)
    reopening_source: ReopeningSource
    reason: str | None = Field(default=None, repr=False)
    previous_status: GrievanceStatus
    resulting_version: int = Field(ge=2)
    reopened_at: datetime


__all__ = [
    "CitizenFeedbackAction",
    "CitizenFeedbackActionResponse",
    "CitizenFeedbackDecision",
    "CitizenFeedbackItem",
    "CitizenGrievanceFeedbackHistoryResponse",
    "CitizenReopeningItem",
    "CitizenResolutionCycleItem",
    "GrievanceConfirmResolutionRequest",
    "GrievanceDisputeResolutionRequest",
    "GrievanceReopenRequest",
    "ReopeningSource",
    "StaffReopeningSummary",
    "normalize_mandatory_feedback_reason",
    "normalize_optional_confirmation_comment",
    "validate_satisfaction_rating",
]
