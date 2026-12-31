from __future__ import annotations

from datetime import datetime
from enum import StrEnum
import re
from typing import Any
import unicodedata
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .identity import PreferredLanguage

_TRACKING_NUMBER_PATTERN = re.compile(r"^NYAY-[0-9]{4}-[A-Z0-9]{12}$")


class Preview(BaseModel):
    """Synthetic policy inputs only. Never trust caller-supplied scores for a write."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, strict=True)
    category_id: str = Field(min_length=1, max_length=100)
    confidence: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)
    survival_risk: bool | None = None


class GrievanceStatus(StrEnum):
    SUBMITTED = "SUBMITTED"
    ASSIGNED = "ASSIGNED"
    IN_PROGRESS = "IN_PROGRESS"
    RESOLVED = "RESOLVED"
    CLOSED = "CLOSED"
    REOPENED = "REOPENED"


class GrievancePriority(StrEnum):
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    CRITICAL = "CRITICAL"


class SubmissionChannel(StrEnum):
    WEB = "WEB"


def _has_disallowed_control_chars(value: str, *, allow_multiline: bool) -> bool:
    for ch in value:
        cat = unicodedata.category(ch)
        if cat == "Cs":
            return True
        if cat == "Cc":
            if allow_multiline and ch in {"\n", "\r", "\t"}:
                continue
            return True
    return False


def normalize_grievance_title(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("title must be a string.")
    if _has_disallowed_control_chars(value, allow_multiline=False):
        raise ValueError("title must not contain control characters.")
    trimmed = value.strip()
    if len(trimmed) < 5 or len(trimmed) > 200:
        raise ValueError("title must be between 5 and 200 characters.")
    return trimmed


def normalize_grievance_description(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("description must be a string.")
    if _has_disallowed_control_chars(value, allow_multiline=True):
        raise ValueError("description contains unsupported control characters.")
    trimmed = value.strip()
    if len(trimmed) < 10 or len(trimmed) > 5000:
        raise ValueError("description must be between 10 and 5000 characters.")
    return trimmed


def normalize_location_description(value: str | None) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("location_description must be a string.")
    if _has_disallowed_control_chars(value, allow_multiline=False):
        raise ValueError("location_description must not contain control characters.")
    trimmed = value.strip()
    if not trimmed:
        return None
    if len(trimmed) > 500:
        raise ValueError("location_description must be at most 500 characters.")
    return trimmed


def normalize_idempotency_key_header(raw_value: str) -> UUID:
    if not isinstance(raw_value, str):
        raise ValueError("Idempotency-Key must be a UUID string.")
    trimmed = raw_value.strip()
    if not trimmed or trimmed != raw_value or len(trimmed) > 64:
        raise ValueError("Idempotency-Key must be a well-formed UUID.")
    return UUID(trimmed)


def normalize_tracking_number(raw_value: str) -> str:
    if not isinstance(raw_value, str):
        raise ValueError("tracking_number must be a string.")
    normalized = raw_value.strip().upper()
    if not _TRACKING_NUMBER_PATTERN.fullmatch(normalized):
        raise ValueError("tracking_number must match NYAY-YYYY-XXXXXXXXXXXX.")
    return normalized


class GrievanceCreateRequest(BaseModel):
    """Strict allowlisted submission payload for POST /api/v1/grievances."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    title: str = Field(min_length=5, max_length=200, repr=False)
    description: str = Field(min_length=10, max_length=5000, repr=False)
    category_id: str = Field(min_length=1, max_length=100)
    taluka_name: str = Field(min_length=1, max_length=200)
    original_language: PreferredLanguage
    location_description: str | None = Field(default=None, max_length=500, repr=False)
    policy_revision: str | None = Field(default=None, min_length=1, max_length=128)
    answers: dict[str, Any] | None = Field(default=None, repr=False)

    @field_validator("title", mode="before")
    @classmethod
    def _validate_title(cls, value):
        return normalize_grievance_title(value)

    @field_validator("description", mode="before")
    @classmethod
    def _validate_description(cls, value):
        return normalize_grievance_description(value)

    @field_validator("category_id", mode="before")
    @classmethod
    def _validate_category_id(cls, value):
        if not isinstance(value, str):
            raise ValueError("category_id must be a string.")
        cleaned = value.strip()
        if not cleaned or any(ch.isspace() for ch in cleaned):
            raise ValueError("category_id is invalid.")
        return cleaned

    @field_validator("taluka_name", mode="before")
    @classmethod
    def _validate_taluka_name(cls, value):
        if not isinstance(value, str):
            raise ValueError("taluka_name must be a string.")
        if _has_disallowed_control_chars(value, allow_multiline=False):
            raise ValueError("taluka_name contains control characters.")
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("taluka_name must not be blank.")
        return cleaned

    @field_validator("location_description", mode="before")
    @classmethod
    def _validate_location_description(cls, value):
        return normalize_location_description(value)

    def __repr__(self) -> str:
        return (
            f"GrievanceCreateRequest(category_id={self.category_id!r}, "
            f"original_language={self.original_language.value!r})"
        )

    __str__ = __repr__


class GrievanceReceiptResponse(BaseModel):
    """Sanitized receipt returned for newly created or replayed submissions."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    grievance_id: UUID
    tracking_number: str
    category_id: str
    category: str
    subcategory: str
    department_id: str
    department_name: str
    taluka_name: str
    original_language: PreferredLanguage
    status: GrievanceStatus
    priority: GrievancePriority
    submitted_at: datetime
    sla_days: int = Field(gt=0)
    sla_due_at: datetime
    is_overdue: bool
    remaining_seconds: int = Field(ge=0)
    is_sensitive: bool
    identity_hiding: bool
    auto_resolution_allowed: bool
    submission_channel: SubmissionChannel


class CitizenGrievanceSummary(BaseModel):
    """Citizen-owned grievance list item projection."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    grievance_id: UUID
    tracking_number: str
    title: str = Field(repr=False)
    category_id: str
    category: str
    subcategory: str
    department_id: str
    department_name: str
    taluka_name: str
    original_language: PreferredLanguage
    status: GrievanceStatus
    priority: GrievancePriority
    submitted_at: datetime
    sla_days: int = Field(gt=0)
    sla_due_at: datetime
    is_overdue: bool
    remaining_seconds: int = Field(ge=0)
    is_sensitive: bool
    identity_hiding: bool

    def __repr__(self) -> str:
        return (
            f"CitizenGrievanceSummary(grievance_id={self.grievance_id!r}, "
            f"status={self.status.value!r})"
        )

    __str__ = __repr__


class WorkflowAction(StrEnum):
    ASSIGN = "ASSIGN"
    REASSIGN = "REASSIGN"
    START_WORK = "START_WORK"
    RESOLVE = "RESOLVE"


class CitizenFeedbackDecision(StrEnum):
    CONFIRM = "CONFIRM"
    DISPUTE = "DISPUTE"


class ReopeningSource(StrEnum):
    RESOLUTION_DISPUTE = "RESOLUTION_DISPUTE"
    CLOSED_GRIEVANCE_REOPEN = "CLOSED_GRIEVANCE_REOPEN"


class CitizenFeedbackAction(StrEnum):
    CONFIRM_RESOLUTION = "CONFIRM_RESOLUTION"
    DISPUTE_RESOLUTION = "DISPUTE_RESOLUTION"
    REOPEN_CLOSED_GRIEVANCE = "REOPEN_CLOSED_GRIEVANCE"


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


class CitizenPublicResolution(BaseModel):
    """Sanitized public resolution summary visible to the owning citizen."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    resolution_id: UUID
    resolution_cycle: int = Field(ge=1)
    public_resolution_summary: str = Field(repr=False)
    resolved_at: datetime
    resolved_within_sla: bool

    def __repr__(self) -> str:
        return (
            f"CitizenPublicResolution(resolution_id={self.resolution_id!r}, "
            f"resolution_cycle={self.resolution_cycle!r}, "
            f"resolved_within_sla={self.resolved_within_sla!r})"
        )

    __str__ = __repr__


class StaffAssignmentSummary(BaseModel):
    """Operational assignment metadata visible to authorized department staff."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    assignment_id: UUID
    officer_membership_id: UUID
    officer_display_name: str | None = None
    assigned_by_membership_id: UUID | None = None
    assigned_by_display_name: str | None = None
    department_id: str
    assigned_at: datetime
    is_active: bool
    ended_at: datetime | None = None

    def __repr__(self) -> str:
        return (
            f"StaffAssignmentSummary(assignment_id={self.assignment_id!r}, "
            f"department_id={self.department_id!r}, is_active={self.is_active!r})"
        )

    __str__ = __repr__


class StaffResolutionSummary(BaseModel):
    """Department-scoped resolution summary including internal notes for staff."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    resolution_id: UUID
    assignment_id: UUID
    resolution_cycle: int = Field(ge=1)
    resolved_by_membership_id: UUID
    resolved_by_display_name: str | None = None
    public_resolution_summary: str = Field(repr=False)
    internal_resolution_notes: str | None = Field(default=None, repr=False)
    resolved_at: datetime
    resolved_within_sla: bool

    def __repr__(self) -> str:
        return (
            f"StaffResolutionSummary(resolution_id={self.resolution_id!r}, "
            f"resolution_cycle={self.resolution_cycle!r}, "
            f"resolved_within_sla={self.resolved_within_sla!r})"
        )

    __str__ = __repr__


class CitizenGrievanceDetail(CitizenGrievanceSummary):
    """Citizen-owned full grievance detail projection."""

    description: str = Field(repr=False)
    location_description: str | None = Field(default=None, repr=False)
    auto_resolution_allowed: bool
    submission_channel: SubmissionChannel
    updated_at: datetime
    version: int = Field(ge=1)
    resolution: CitizenPublicResolution | None = None
    available_actions: list[CitizenFeedbackAction] = Field(default_factory=list)
    latest_resolution_cycle: int | None = Field(default=None, ge=1)
    reopening_count: int = Field(default=0, ge=0)
    has_pending_resolution_review: bool = False
    latest_feedback_decision: CitizenFeedbackDecision | None = None

    def __repr__(self) -> str:
        return (
            f"CitizenGrievanceDetail(grievance_id={self.grievance_id!r}, "
            f"status={self.status.value!r}, version={self.version!r})"
        )

    __str__ = __repr__


class StaffGrievanceQueueItem(BaseModel):
    """Department-scoped staff queue projection with sensitive content masking."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    grievance_id: UUID
    tracking_number: str
    title: str | None = Field(default=None, repr=False)
    content_redacted: bool
    category_id: str
    category: str
    subcategory: str
    department_id: str
    department_name: str
    taluka_name: str
    original_language: PreferredLanguage
    status: GrievanceStatus
    priority: GrievancePriority
    submitted_at: datetime
    sla_days: int = Field(gt=0)
    sla_due_at: datetime
    is_overdue: bool
    remaining_seconds: int = Field(ge=0)
    is_sensitive: bool
    identity_hiding: bool
    active_assignment: StaffAssignmentSummary | None = None
    is_assigned: bool = False

    def __repr__(self) -> str:
        return (
            f"StaffGrievanceQueueItem(grievance_id={self.grievance_id!r}, "
            f"department_id={self.department_id!r}, "
            f"content_redacted={self.content_redacted!r})"
        )

    __str__ = __repr__


class StaffGrievanceDetail(StaffGrievanceQueueItem):
    """Department-scoped staff detail projection with sensitive content masking."""

    description: str | None = Field(default=None, repr=False)
    location_description: str | None = Field(default=None, repr=False)
    auto_resolution_allowed: bool
    submission_channel: SubmissionChannel
    updated_at: datetime
    version: int = Field(ge=1)
    resolution: StaffResolutionSummary | None = None
    allowed_actions: list[WorkflowAction] = Field(default_factory=list)
    workflow_restricted: bool = False
    workflow_restriction_reason: str | None = None
    reopening_count: int = Field(default=0, ge=0)
    latest_reopening: StaffReopeningSummary | None = None

    def __repr__(self) -> str:
        return (
            f"StaffGrievanceDetail(grievance_id={self.grievance_id!r}, "
            f"department_id={self.department_id!r}, "
            f"content_redacted={self.content_redacted!r})"
        )

    __str__ = __repr__
