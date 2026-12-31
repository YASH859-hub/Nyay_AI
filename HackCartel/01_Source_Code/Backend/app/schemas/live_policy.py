"""Public and administrator Pydantic v2 REST API schemas for Extension 01 (Live Policy)."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from ..policies.live.contracts import (
    DynamicFieldDefinition,
    EffectivePolicy,
    EvidenceMode,
    FieldValidationIssue,
)


class ActivePolicyResponse(BaseModel):
    """Publicly safe active policy metadata returned by GET /api/v1/policies/active."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    policy_version: str = Field(min_length=1, max_length=32)
    policy_revision: str = Field(min_length=1, max_length=128)
    activated_at: datetime
    category_count: int = Field(ge=0)
    department_count: int = Field(ge=0)
    field_count: int = Field(ge=0)


class PolicyIntakeSchemaResponse(BaseModel):
    """Citizen-safe dynamic intake schema returned by GET /api/v1/policies/intake-schema."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    policy_version: str
    policy_revision: str
    category_id: str
    taluka_name: str
    department_id: str
    department_name: str
    sla_days: int = Field(gt=0)
    human_review_required: bool
    requires_citizen_confirmation: bool = True
    fields: list[DynamicFieldDefinition] = Field(default_factory=list)

    @classmethod
    def from_effective_policy(cls, policy: EffectivePolicy) -> "PolicyIntakeSchemaResponse":
        return cls(
            policy_version=policy.policy_version,
            policy_revision=policy.policy_revision,
            category_id=policy.category_id,
            taluka_name=policy.taluka_name,
            department_id=policy.effective_department_id,
            department_name=policy.effective_department_name,
            sla_days=policy.effective_sla_days,
            human_review_required=policy.human_review_required,
            requires_citizen_confirmation=True,
            fields=list(policy.required_fields),
        )


class PolicyEvaluateRequest(BaseModel):
    """Preview/validation request for POST /api/v1/policies/evaluate (no workflow mutation)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    category_id: str = Field(min_length=1, max_length=100)
    taluka_name: str = Field(min_length=1, max_length=200)
    answers: dict[str, Any] = Field(default_factory=dict)

    @field_validator("category_id", "taluka_name", mode="before")
    @classmethod
    def _strip_required_str(cls, value: Any) -> Any:
        if not isinstance(value, str):
            raise ValueError("Must be a nonblank string.")
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Must not be blank.")
        return cleaned


class PolicyEvaluateResponse(BaseModel):
    """Citizen-safe preview response for POST /api/v1/policies/evaluate."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    policy_version: str
    policy_revision: str
    category_id: str
    taluka_name: str
    department_id: str
    department_name: str
    sla_days: int = Field(gt=0)
    requires_follow_up: bool
    missing_fields: list[str] = Field(default_factory=list)
    invalid_fields: list[FieldValidationIssue] = Field(default_factory=list)
    human_review_required: bool
    requires_citizen_confirmation: bool = True

    @classmethod
    def from_effective_policy(cls, policy: EffectivePolicy) -> "PolicyEvaluateResponse":
        return cls(
            policy_version=policy.policy_version,
            policy_revision=policy.policy_revision,
            category_id=policy.category_id,
            taluka_name=policy.taluka_name,
            department_id=policy.effective_department_id,
            department_name=policy.effective_department_name,
            sla_days=policy.effective_sla_days,
            requires_follow_up=policy.requires_follow_up,
            missing_fields=list(policy.missing_fields),
            invalid_fields=list(policy.invalid_fields),
            human_review_required=policy.human_review_required,
            requires_citizen_confirmation=True,
        )


class GrievancePolicyCitizenResponse(BaseModel):
    """Citizen-safe view returned by GET /api/v1/grievances/{grievance_id}/policy.

    Strictly omits mock_webhook_id, internal review_reasons, and internal assignment IDs.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    grievance_id: UUID
    policy_version: str
    policy_revision: str
    category_id: str
    taluka_name: str
    department_id: str
    department_name: str
    original_submitted_at: datetime
    original_deadline: datetime
    effective_deadline: datetime
    effective_sla_days: int = Field(gt=0)
    human_review_required: bool
    identity_protected: bool
    requires_follow_up: bool
    required_fields: list[DynamicFieldDefinition] = Field(default_factory=list)
    submitted_answers: dict[str, Any] = Field(default_factory=dict)
    missing_fields: list[str] = Field(default_factory=list)
    invalid_fields: list[FieldValidationIssue] = Field(default_factory=list)
    grievance_version: int = Field(ge=1)


class GrievancePolicyStaffResponse(GrievancePolicyCitizenResponse):
    """Staff/Admin-authorized extension including evidence mode and escalation windows."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    effective_assignee: str
    local_rule_applied: bool
    evidence_mode: EvidenceMode
    supervisor_hours: int = Field(gt=0)
    senior_officer_hours: int = Field(gt=0)
    review_reasons: list[str] = Field(default_factory=list)


class GrievanceAnswersPatchRequest(BaseModel):
    """Partial dynamic answer update for PATCH /api/v1/grievances/{grievance_id}/answers."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    policy_revision: str | None = Field(default=None, min_length=1, max_length=128)
    expected_version: int = Field(ge=1)
    answers: dict[str, Any] = Field(min_length=1)


class GrievanceAnswersPatchResponse(BaseModel):
    """Result of PATCH /api/v1/grievances/{grievance_id}/answers."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    grievance_id: UUID
    policy_version: str
    policy_revision: str
    grievance_version: int = Field(ge=1)
    submitted_answers: dict[str, Any] = Field(default_factory=dict)
    missing_fields: list[str] = Field(default_factory=list)
    invalid_fields: list[FieldValidationIssue] = Field(default_factory=list)
    requires_follow_up: bool


class PolicyValidationErrorItem(BaseModel):
    """Structured snapshot validation failure with file name, physical CSV line, and ID."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    file: str = Field(min_length=1, max_length=128)
    line: int | None = Field(default=None, ge=1)
    identifier: str | None = Field(default=None, max_length=128)
    code: str = Field(min_length=1, max_length=64)
    message: str = Field(min_length=1, max_length=500)


class AdminPolicyValidateResponse(BaseModel):
    """Response for POST /api/v1/admin/policies/validate (never activates)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    valid: bool
    requested_version: str
    active_version: str
    active_revision: str
    snapshot_fingerprint: str | None = None
    department_count: int = Field(default=0, ge=0)
    category_count: int = Field(default=0, ge=0)
    local_rule_count: int = Field(default=0, ge=0)
    field_count: int = Field(default=0, ge=0)
    errors: list[PolicyValidationErrorItem] = Field(default_factory=list)


class AdminPolicyPreviewResponse(BaseModel):
    """Impact preview returned by POST /api/v1/admin/policies/preview (never activates)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    current_version: str
    current_revision: str
    requested_version: str
    valid: bool
    snapshot_fingerprint: str | None = None
    affected_open_cases: int = Field(default=0, ge=0)
    routing_changes: int = Field(default=0, ge=0)
    deadline_changes: int = Field(default=0, ge=0)
    follow_ups_required: int = Field(default=0, ge=0)
    review_changes: int = Field(default=0, ge=0)
    errors: list[PolicyValidationErrorItem] = Field(default_factory=list)


class AdminPolicyActivateResponse(BaseModel):
    """Response returned by POST /api/v1/admin/policies/activate."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    activated: bool
    idempotent_replay: bool = False
    previous_version: str
    active_version: str
    policy_revision: str
    snapshot_fingerprint: str
    activated_at: datetime
    affected_open_cases: int = Field(default=0, ge=0)
    routing_changes: int = Field(default=0, ge=0)
    deadline_changes: int = Field(default=0, ge=0)
    follow_ups_required: int = Field(default=0, ge=0)
    review_changes: int = Field(default=0, ge=0)


class AdminPolicyHistoryItem(BaseModel):
    """Single activation audit entry returned by GET /api/v1/admin/policies/history."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    event_id: UUID
    policy_version: str
    policy_revision: str
    previous_version: str | None = None
    snapshot_fingerprint: str
    status: str
    affected_open_cases: int = Field(default=0, ge=0)
    routing_changes: int = Field(default=0, ge=0)
    deadline_changes: int = Field(default=0, ge=0)
    follow_ups_required: int = Field(default=0, ge=0)
    review_changes: int = Field(default=0, ge=0)
    occurred_at: datetime


class AdminPolicyHistoryResponse(BaseModel):
    """Paginated/bounded activation audit history for GET /api/v1/admin/policies/history."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    active_version: str
    active_revision: str
    items: list[AdminPolicyHistoryItem] = Field(default_factory=list)
