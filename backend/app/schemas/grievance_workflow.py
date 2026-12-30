from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .grievance import (
    CitizenPublicResolution,
    GrievanceStatus,
    StaffAssignmentSummary,
    StaffReopeningSummary,
    StaffResolutionSummary,
    WorkflowAction,
    _has_disallowed_control_chars,
)


def validate_expected_version(value: object) -> int:
    """Validate optimistic-concurrency version without allowing booleans."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError("expected_version must be an integer >= 1.")
    return value


def normalize_optional_workflow_reason(
    value: object,
    *,
    field_name: str,
    max_length: int = 500,
) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be a string.")
    if _has_disallowed_control_chars(value, allow_multiline=False):
        raise ValueError(f"{field_name} must not contain control characters.")
    trimmed = value.strip()
    if not trimmed:
        return None
    if len(trimmed) > max_length:
        raise ValueError(f"{field_name} must be at most {max_length} characters.")
    return trimmed


def normalize_mandatory_reassignment_reason(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("reason must be a string.")
    if _has_disallowed_control_chars(value, allow_multiline=False):
        raise ValueError("reason must not contain control characters.")
    trimmed = value.strip()
    if len(trimmed) < 10 or len(trimmed) > 500:
        raise ValueError("reason must be between 10 and 500 characters.")
    return trimmed


def normalize_public_resolution_summary(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("public_resolution_summary must be a string.")
    if _has_disallowed_control_chars(value, allow_multiline=True):
        raise ValueError(
            "public_resolution_summary contains unsupported control characters."
        )
    trimmed = value.strip()
    if len(trimmed) < 20 or len(trimmed) > 2000:
        raise ValueError(
            "public_resolution_summary must be between 20 and 2000 characters."
        )
    return trimmed


def normalize_internal_resolution_notes(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("internal_resolution_notes must be a string.")
    if _has_disallowed_control_chars(value, allow_multiline=True):
        raise ValueError(
            "internal_resolution_notes contains unsupported control characters."
        )
    trimmed = value.strip()
    if not trimmed:
        return None
    if len(trimmed) > 2000:
        raise ValueError(
            "internal_resolution_notes must be at most 2000 characters."
        )
    return trimmed


class GrievanceAssignRequest(BaseModel):
    """Strict request payload for POST /api/v1/staff/grievances/{id}/assign."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    officer_membership_id: UUID
    expected_version: int = Field(ge=1)
    assignment_reason: str | None = Field(default=None, max_length=500, repr=False)

    @field_validator("expected_version", mode="before")
    @classmethod
    def _validate_version(cls, value: object) -> int:
        return validate_expected_version(value)

    @field_validator("assignment_reason", mode="before")
    @classmethod
    def _validate_reason(cls, value: object) -> str | None:
        return normalize_optional_workflow_reason(value, field_name="assignment_reason")

    def __repr__(self) -> str:
        return (
            f"GrievanceAssignRequest(officer_membership_id={self.officer_membership_id!r}, "
            f"expected_version={self.expected_version!r})"
        )

    __str__ = __repr__


class GrievanceReassignRequest(BaseModel):
    """Strict request payload for POST /api/v1/staff/grievances/{id}/reassign."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    officer_membership_id: UUID
    expected_version: int = Field(ge=1)
    reason: str = Field(min_length=10, max_length=500, repr=False)

    @field_validator("expected_version", mode="before")
    @classmethod
    def _validate_version(cls, value: object) -> int:
        return validate_expected_version(value)

    @field_validator("reason", mode="before")
    @classmethod
    def _validate_reason(cls, value: object) -> str:
        return normalize_mandatory_reassignment_reason(value)

    def __repr__(self) -> str:
        return (
            f"GrievanceReassignRequest(officer_membership_id={self.officer_membership_id!r}, "
            f"expected_version={self.expected_version!r})"
        )

    __str__ = __repr__


class GrievanceStartWorkRequest(BaseModel):
    """Strict request payload for POST /api/v1/staff/grievances/{id}/start."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    expected_version: int = Field(ge=1)

    @field_validator("expected_version", mode="before")
    @classmethod
    def _validate_version(cls, value: object) -> int:
        return validate_expected_version(value)


class GrievanceResolveRequest(BaseModel):
    """Strict request payload for POST /api/v1/staff/grievances/{id}/resolve."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    expected_version: int = Field(ge=1)
    public_resolution_summary: str = Field(min_length=20, max_length=2000, repr=False)
    internal_resolution_notes: str | None = Field(
        default=None,
        max_length=2000,
        repr=False,
    )
    resolution_attachment_ids: list[UUID] = Field(
        default_factory=list,
        max_length=5,
    )

    @field_validator("expected_version", mode="before")
    @classmethod
    def _validate_version(cls, value: object) -> int:
        return validate_expected_version(value)

    @field_validator("public_resolution_summary", mode="before")
    @classmethod
    def _validate_summary(cls, value: object) -> str:
        return normalize_public_resolution_summary(value)

    @field_validator("internal_resolution_notes", mode="before")
    @classmethod
    def _validate_notes(cls, value: object) -> str | None:
        return normalize_internal_resolution_notes(value)

    def __repr__(self) -> str:
        return f"GrievanceResolveRequest(expected_version={self.expected_version!r})"

    __str__ = __repr__


class EligibleOfficerSummary(BaseModel):
    """Department officer summary with live workload counts for assignment selection."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    membership_id: UUID
    display_name: str | None = None
    department_id: str
    department_role: Literal["OFFICER"] = "OFFICER"
    is_active: bool = True
    active_assigned_count: int = Field(ge=0)
    active_in_progress_count: int = Field(ge=0)
    active_overdue_count: int = Field(ge=0)
    total_active_count: int = Field(ge=0)


class EligibleOfficerListResponse(BaseModel):
    """Supervisor roster of active officers in a department."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    department_id: str
    items: list[EligibleOfficerSummary]
    total: int = Field(ge=0)


class DepartmentWorkloadSummary(BaseModel):
    """Operational SLA and queue workload breakdown for a department."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    department_id: str
    department_name: str
    submitted_count: int = Field(ge=0)
    assigned_count: int = Field(ge=0)
    in_progress_count: int = Field(ge=0)
    resolved_count: int = Field(ge=0)
    overdue_open_count: int = Field(ge=0)
    due_within_24_hours_count: int = Field(ge=0)
    sensitive_open_count: int = Field(ge=0)
    active_officer_count: int = Field(ge=0)
    open_total: int = Field(ge=0)
    reopened_count: int = Field(default=0, ge=0)
    closed_count: int = Field(default=0, ge=0)


class StaffWorkflowActionResponse(BaseModel):
    """Structured workflow state transition response for assign/reassign/start/resolve."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    grievance_id: UUID
    tracking_number: str
    action: WorkflowAction
    previous_status: GrievanceStatus
    status: GrievanceStatus
    version: int = Field(ge=2)
    department_id: str
    active_assignment: StaffAssignmentSummary | None = None
    resolution: StaffResolutionSummary | None = None
    allowed_actions: list[WorkflowAction]
    workflow_restricted: bool = False
    idempotent_replay: bool = False
    updated_at: datetime

    def __repr__(self) -> str:
        return (
            f"StaffWorkflowActionResponse(grievance_id={self.grievance_id!r}, "
            f"action={self.action.value!r}, status={self.status.value!r}, "
            f"version={self.version!r})"
        )

    __str__ = __repr__


class StaffWorkflowAssignmentHistoryItem(BaseModel):
    """Internal department assignment history record."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    assignment_id: UUID
    officer_membership_id: UUID
    officer_display_name: str | None = None
    assigned_by_membership_id: UUID | None = None
    assigned_by_display_name: str | None = None
    department_id: str
    assigned_at: datetime
    assignment_reason: str | None = Field(default=None, repr=False)
    is_active: bool
    ended_at: datetime | None = None
    ended_by_membership_id: UUID | None = None
    ended_by_display_name: str | None = None
    end_reason: str | None = Field(default=None, repr=False)


class StaffWorkflowAuditItem(BaseModel):
    """Internal department workflow transition audit record."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    audit_id: UUID
    action_type: WorkflowAction
    previous_status: GrievanceStatus
    new_status: GrievanceStatus
    actor_membership_id: UUID | None = None
    actor_display_name: str | None = None
    actor_role_snapshot: Literal["OFFICER", "SUPERVISOR", "ADMIN"]
    department_id: str
    target_officer_membership_id: UUID | None = None
    target_officer_display_name: str | None = None
    internal_reason: str | None = Field(default=None, repr=False)
    grievance_version: int = Field(ge=2)
    occurred_at: datetime


class StaffGrievanceWorkflowHistoryResponse(BaseModel):
    """Complete internal assignment, resolution, and audit history for staff."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    grievance_id: UUID
    tracking_number: str
    department_id: str
    status: GrievanceStatus
    version: int = Field(ge=1)
    workflow_restricted: bool = False
    workflow_restriction_reason: str | None = None
    active_assignment: StaffAssignmentSummary | None = None
    assignment_history: list[StaffWorkflowAssignmentHistoryItem]
    resolution: StaffResolutionSummary | None = None
    audit_trail: list[StaffWorkflowAuditItem]
    allowed_actions: list[WorkflowAction]
    reopening_count: int = Field(default=0, ge=0)
    latest_reopening: StaffReopeningSummary | None = None


__all__ = [
    "CitizenPublicResolution",
    "DepartmentWorkloadSummary",
    "EligibleOfficerListResponse",
    "EligibleOfficerSummary",
    "GrievanceAssignRequest",
    "GrievanceReassignRequest",
    "GrievanceResolveRequest",
    "GrievanceStartWorkRequest",
    "StaffAssignmentSummary",
    "StaffGrievanceWorkflowHistoryResponse",
    "StaffResolutionSummary",
    "StaffWorkflowActionResponse",
    "StaffWorkflowAssignmentHistoryItem",
    "StaffWorkflowAuditItem",
    "WorkflowAction",
    "normalize_internal_resolution_notes",
    "normalize_optional_workflow_reason",
    "normalize_public_resolution_summary",
    "validate_expected_version",
]
