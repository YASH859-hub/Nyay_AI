"""Lightweight, zero-side-effect shared contracts for Extension 01 (Live Policy & Schema).

Importing this module MUST NEVER initialize a database connection, read environment
variables, load AI models, or perform network I/O.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Literal, Protocol, runtime_checkable
from uuid import UUID, uuid5

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

CONTRACT_VERSION = "e01-live-policy-v1"
POLICY_EVENT_NAMESPACE = UUID("7f5b4e22-91a3-4a98-b5c0-6e8239f1e013")


class EvidenceMode(StrEnum):
    """Resolution evidence requirement mode across policy versions V1-V4."""

    ORIGINAL = "ORIGINAL"
    BEFORE_AFTER = "before_after"
    OFFICER_NOTE = "officer_note"

    @property
    def fingerprint_value(self) -> str:
        """Canonical lowercase representation used in deterministic evaluation fingerprints."""
        if self is EvidenceMode.ORIGINAL:
            return "original"
        return self.value


class DynamicFieldType(StrEnum):
    """Supported dynamic intake question types from fields.csv."""

    TEXT = "text"
    INTEGER = "integer"
    BOOLEAN = "boolean"
    ENUM = "enum"


class FieldValidationCode(StrEnum):
    """Stable machine-readable codes for dynamic answer validation errors."""

    FIELD_REQUIRED = "FIELD_REQUIRED"
    INVALID_TEXT = "INVALID_TEXT"
    INVALID_INTEGER = "INVALID_INTEGER"
    INTEGER_OUT_OF_RANGE = "INTEGER_OUT_OF_RANGE"
    INVALID_BOOLEAN = "INVALID_BOOLEAN"
    INVALID_ENUM = "INVALID_ENUM"
    UNKNOWN_FIELD = "UNKNOWN_FIELD"
    INVALID_ANSWER_OBJECT = "INVALID_ANSWER_OBJECT"


def _require_tz_aware(value: datetime | None, field_name: str) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_name} must be a timezone-aware datetime.")
    return value


class DynamicFieldDefinition(BaseModel):
    """Self-describing dynamic intake field definition for frontend rendering & validation."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    field_id: str = Field(min_length=1, max_length=64, pattern=r"^[a-z][a-z0-9_]{0,63}$")
    prompt: str = Field(min_length=1, max_length=300)
    type: DynamicFieldType
    required: bool = True
    minimum: int | None = None
    maximum: int | None = None
    options: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _validate_constraints(self) -> "DynamicFieldDefinition":
        if self.type is DynamicFieldType.INTEGER:
            if self.minimum is None or self.maximum is None:
                raise ValueError("Integer dynamic field requires both minimum and maximum.")
            if self.minimum > self.maximum:
                raise ValueError("Integer dynamic field minimum must be <= maximum.")
            if self.options:
                raise ValueError("Integer dynamic field must not define enum options.")
        elif self.type is DynamicFieldType.ENUM:
            if not self.options:
                raise ValueError("Enum dynamic field must define at least one option.")
            cleaned = [opt.strip() for opt in self.options]
            if any(not opt for opt in cleaned) or len(set(cleaned)) != len(cleaned):
                raise ValueError("Enum dynamic field options must be nonblank and unique.")
            if self.minimum is not None or self.maximum is not None:
                raise ValueError("Enum dynamic field must not define numeric bounds.")
        else:
            if self.minimum is not None or self.maximum is not None:
                raise ValueError(f"{self.type.value} dynamic field must not define numeric bounds.")
            if self.options:
                raise ValueError(f"{self.type.value} dynamic field must not define enum options.")
        return self


class FieldValidationIssue(BaseModel):
    """Structured per-field validation failure safe for citizen and API display."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    field_id: str = Field(min_length=1, max_length=64)
    code: FieldValidationCode
    message: str = Field(min_length=1, max_length=300)


class DynamicAnswerValidationResult(BaseModel):
    """Outcome of validating citizen-supplied dynamic answers against active field definitions."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    valid: bool
    normalized_answers: dict[str, str | int | bool] = Field(default_factory=dict)
    missing_fields: tuple[str, ...] = ()
    invalid_fields: tuple[FieldValidationIssue, ...] = ()
    requires_follow_up: bool = False


class ActivePolicySummary(BaseModel):
    """Metadata describing the currently active replacement policy snapshot."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    policy_version: str = Field(min_length=1, max_length=32)
    policy_revision: str = Field(min_length=1, max_length=128)
    activated_at: datetime
    category_count: int = Field(ge=0)
    department_count: int = Field(ge=0)
    field_count: int = Field(ge=0)
    local_rule_count: int = Field(default=0, ge=0)
    snapshot_fingerprint: str = Field(min_length=1, max_length=128)

    @field_validator("activated_at")
    @classmethod
    def _validate_activated_at(cls, value: datetime) -> datetime:
        checked = _require_tz_aware(value, "activated_at")
        assert checked is not None
        return checked


class DepartmentRoutingContext(BaseModel):
    """Deven (E03/E06) internal projection for routing, coordination, and mock webhooks."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    policy_version: str
    policy_revision: str
    category_id: str
    taluka_name: str
    effective_department_id: str
    effective_department_name: str
    effective_assignee: str
    mock_webhook_id: str | None
    effective_sla_days: int = Field(gt=0)
    effective_deadline: datetime | None
    human_review_required: bool
    identity_protected: bool
    auto_resolution_eligible: bool


class SlaEvidencePolicyContext(BaseModel):
    """Raj (E04/E05/E07) internal projection for evidence verification, reminders, and escalations."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    policy_version: str
    policy_revision: str
    evidence_mode: EvidenceMode
    supervisor_hours: int = Field(gt=0)
    senior_officer_hours: int = Field(gt=0)
    effective_deadline: datetime | None
    original_submitted_at: datetime | None
    human_review_required: bool
    identity_protected: bool
    missing_fields: tuple[str, ...] = ()
    requires_follow_up: bool = False


class EffectivePolicy(BaseModel):
    """Authoritative internal resolved policy decision for a (category_id, taluka_name) pair.

    INTERNAL CONTRACT: Contains mock_webhook_id, effective_assignee, and internal review_reasons.
    NEVER serialize directly into citizen-facing API responses; project via public schemas.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    policy_version: str = Field(min_length=1, max_length=32)
    policy_revision: str = Field(min_length=1, max_length=128)
    category_id: str = Field(min_length=1, max_length=100)
    category: str = Field(min_length=1, max_length=200)
    subcategory: str = Field(min_length=1, max_length=200)
    taluka_name: str = Field(min_length=1, max_length=200)

    master_department_id: str = Field(min_length=1, max_length=100)
    effective_department_id: str = Field(min_length=1, max_length=100)
    effective_department_name: str = Field(min_length=1, max_length=200)
    effective_assignee: str = Field(min_length=1, max_length=300)
    mock_webhook_id: str | None = Field(default=None, max_length=120)

    master_sla_days: int = Field(gt=0)
    effective_sla_days: int = Field(gt=0)

    original_submitted_at: datetime | None = None
    original_deadline: datetime | None = None
    effective_deadline: datetime | None = None

    local_rule_applied: bool = False

    sensitive: bool
    identity_hiding: bool
    identity_protected: bool

    master_auto_resolution_allowed: bool
    human_review_required: bool
    auto_resolution_eligible: bool

    review_reasons: tuple[str, ...] = ()

    required_fields: tuple[DynamicFieldDefinition, ...] = ()
    missing_fields: tuple[str, ...] = ()
    invalid_fields: tuple[FieldValidationIssue, ...] = ()
    requires_follow_up: bool = False

    evidence_mode: EvidenceMode = EvidenceMode.ORIGINAL

    supervisor_hours: int = Field(default=24, gt=0)
    senior_officer_hours: int = Field(default=12, gt=0)

    resolved_at: datetime

    @field_validator("original_submitted_at", "original_deadline", "effective_deadline", "resolved_at")
    @classmethod
    def _validate_timestamps(cls, value: datetime | None, info) -> datetime | None:
        return _require_tz_aware(value, str(info.field_name))

    @model_validator(mode="after")
    def _validate_invariants(self) -> "EffectivePolicy":
        if self.identity_protected != (self.sensitive or self.identity_hiding):
            raise ValueError("identity_protected must equal (sensitive or identity_hiding).")
        if self.identity_protected and self.auto_resolution_eligible:
            raise ValueError("Protected grievances can never be auto_resolution_eligible.")
        if self.identity_protected and not self.human_review_required:
            raise ValueError("Protected grievances always require human review.")
        if self.human_review_required and self.auto_resolution_eligible:
            raise ValueError("auto_resolution_eligible must be False when human_review_required is True.")
        return self

    @property
    def escalation_hours_str(self) -> str:
        return f"{self.supervisor_hours}|{self.senior_officer_hours}"

    def to_department_routing_context(self) -> DepartmentRoutingContext:
        """Project into Deven's E03/E06 department routing contract."""
        return DepartmentRoutingContext(
            policy_version=self.policy_version,
            policy_revision=self.policy_revision,
            category_id=self.category_id,
            taluka_name=self.taluka_name,
            effective_department_id=self.effective_department_id,
            effective_department_name=self.effective_department_name,
            effective_assignee=self.effective_assignee,
            mock_webhook_id=self.mock_webhook_id,
            effective_sla_days=self.effective_sla_days,
            effective_deadline=self.effective_deadline,
            human_review_required=self.human_review_required,
            identity_protected=self.identity_protected,
            auto_resolution_eligible=self.auto_resolution_eligible,
        )

    def to_sla_evidence_context(self) -> SlaEvidencePolicyContext:
        """Project into Raj's E04/E05/E07 evidence, reminder, and escalation contract."""
        return SlaEvidencePolicyContext(
            policy_version=self.policy_version,
            policy_revision=self.policy_revision,
            evidence_mode=self.evidence_mode,
            supervisor_hours=self.supervisor_hours,
            senior_officer_hours=self.senior_officer_hours,
            effective_deadline=self.effective_deadline,
            original_submitted_at=self.original_submitted_at,
            human_review_required=self.human_review_required,
            identity_protected=self.identity_protected,
            missing_fields=self.missing_fields,
            requires_follow_up=self.requires_follow_up,
        )


def compute_policy_change_event_id(
    *,
    grievance_id: UUID,
    previous_policy_revision: str,
    policy_revision: str,
) -> UUID:
    """Deterministic UUIDv5 event ID preventing duplicate downstream work orders or escalations."""
    return uuid5(
        POLICY_EVENT_NAMESPACE,
        f"grievance_policy_changed:{grievance_id}:{previous_policy_revision}->{policy_revision}",
    )


class GrievancePolicyChangedEvent(BaseModel):
    """PII-free internal event emitted when live policy activation alters an open grievance."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    event_type: Literal["GRIEVANCE_POLICY_CHANGED"] = "GRIEVANCE_POLICY_CHANGED"
    event_id: UUID
    grievance_id: UUID
    previous_policy_version: str = Field(min_length=1, max_length=32)
    policy_version: str = Field(min_length=1, max_length=32)
    previous_policy_revision: str = Field(min_length=1, max_length=128)
    policy_revision: str = Field(min_length=1, max_length=128)
    previous_department_id: str = Field(min_length=1, max_length=100)
    effective_department_id: str = Field(min_length=1, max_length=100)
    effective_deadline: datetime | None = None
    routing_changed: bool
    deadline_changed: bool
    review_changed: bool
    follow_up_required: bool = False
    evidence_mode: EvidenceMode = EvidenceMode.ORIGINAL
    supervisor_hours: int = Field(default=24, gt=0)
    senior_officer_hours: int = Field(default=12, gt=0)
    occurred_at: datetime

    @field_validator("effective_deadline", "occurred_at")
    @classmethod
    def _validate_ts(cls, value: datetime | None, info) -> datetime | None:
        return _require_tz_aware(value, str(info.field_name))


@runtime_checkable
class PolicyChangeReconciliationHook(Protocol):
    """Extension hook invoked after transactional reassessment (Deven E03 / Raj E05-E07).

    Implementations MUST be idempotent on ``event.event_id`` and MUST NEVER issue
    external HTTP calls while an activation database transaction is held open.
    """

    def on_grievance_policy_changed(self, event: GrievancePolicyChangedEvent) -> None: ...


@runtime_checkable
class LivePolicyResolverPort(Protocol):
    """Authoritative synchronous Python service contract for E01 live policy resolution."""

    def get_active_policy(self) -> ActivePolicySummary: ...

    def resolve_policy(
        self,
        *,
        category_id: str,
        taluka_name: str,
        submitted_at: datetime | None = None,
        answers: Mapping[str, object] | None = None,
    ) -> EffectivePolicy: ...

    def get_effective_policy_for_grievance(
        self,
        *,
        grievance_id: UUID,
    ) -> EffectivePolicy: ...

    def validate_answers(
        self,
        *,
        category_id: str,
        taluka_name: str,
        answers: Mapping[str, object],
    ) -> DynamicAnswerValidationResult: ...


class InMemoryFixtureLivePolicyResolver:
    """TEST-FIXTURE ONLY: Deterministic in-memory ``LivePolicyResolverPort`` for isolated tests.

    Intended exclusively for contract tests by Deven (E03/E06) and Raj (E04/E05/E07).
    Never instantiate as live operational production behavior.
    """

    is_test_fixture: Literal[True] = True

    def __init__(
        self,
        *,
        summary: ActivePolicySummary | None = None,
        policies: Mapping[tuple[str, str], EffectivePolicy] | None = None,
        grievance_policies: Mapping[UUID, EffectivePolicy] | None = None,
    ) -> None:
        now = datetime(2026, 12, 29, 12, 0, tzinfo=UTC)
        self._summary = summary or ActivePolicySummary(
            policy_version="V4",
            policy_revision="fixture-v4-rev-001",
            activated_at=now,
            category_count=1,
            department_count=1,
            field_count=3,
            local_rule_count=0,
            snapshot_fingerprint="0" * 64,
        )
        default_fields = (
            DynamicFieldDefinition(
                field_id="landmark",
                prompt="Nearest public landmark",
                type=DynamicFieldType.TEXT,
                required=True,
            ),
            DynamicFieldDefinition(
                field_id="access_blocked",
                prompt="Is access blocked?",
                type=DynamicFieldType.BOOLEAN,
                required=True,
            ),
            DynamicFieldDefinition(
                field_id="days_seen",
                prompt="How many days has it persisted?",
                type=DynamicFieldType.INTEGER,
                required=True,
                minimum=1,
                maximum=365,
            ),
        )
        default_policy = EffectivePolicy(
            policy_version=self._summary.policy_version,
            policy_revision=self._summary.policy_revision,
            category_id="C001",
            category="Roads and Infrastructure",
            subcategory="Potholes / damaged roads",
            taluka_name="Nanded",
            master_department_id="D021",
            effective_department_id="D021",
            effective_department_name="Road Inspection Cell",
            effective_assignee="Road Inspection Cell - Duty Officer (Demo)",
            mock_webhook_id="MOCK-WEBHOOK-D021",
            master_sla_days=3,
            effective_sla_days=3,
            original_submitted_at=now,
            original_deadline=now + timedelta(days=3),
            effective_deadline=now + timedelta(days=3),
            local_rule_applied=False,
            sensitive=False,
            identity_hiding=False,
            identity_protected=False,
            master_auto_resolution_allowed=True,
            human_review_required=False,
            auto_resolution_eligible=True,
            review_reasons=(),
            required_fields=default_fields,
            missing_fields=(),
            invalid_fields=(),
            requires_follow_up=False,
            evidence_mode=EvidenceMode.BEFORE_AFTER,
            supervisor_hours=12,
            senior_officer_hours=6,
            resolved_at=now,
        )
        self._policies: dict[tuple[str, str], EffectivePolicy] = (
            dict(policies) if policies is not None else {("C001", "Nanded"): default_policy}
        )
        self._grievance_policies: dict[UUID, EffectivePolicy] = (
            dict(grievance_policies) if grievance_policies is not None else {}
        )

    def get_active_policy(self) -> ActivePolicySummary:
        return self._summary

    def resolve_policy(
        self,
        *,
        category_id: str,
        taluka_name: str,
        submitted_at: datetime | None = None,
        answers: Mapping[str, object] | None = None,
    ) -> EffectivePolicy:
        base = self._policies.get((category_id, taluka_name))
        if base is None:
            raise KeyError(f"Fixture policy missing for ({category_id!r}, {taluka_name!r}).")
        validation = self.validate_answers(
            category_id=category_id,
            taluka_name=taluka_name,
            answers=answers or {},
        )
        sub_at = submitted_at if submitted_at is not None else base.original_submitted_at
        eff_deadline = (
            sub_at + timedelta(days=base.effective_sla_days)
            if sub_at is not None
            else base.effective_deadline
        )
        orig_deadline = (
            sub_at + timedelta(days=base.master_sla_days)
            if sub_at is not None
            else base.original_deadline
        )
        return base.model_copy(
            update={
                "original_submitted_at": sub_at,
                "original_deadline": orig_deadline,
                "effective_deadline": eff_deadline,
                "missing_fields": validation.missing_fields,
                "invalid_fields": validation.invalid_fields,
                "requires_follow_up": validation.requires_follow_up,
            }
        )

    def get_effective_policy_for_grievance(self, *, grievance_id: UUID) -> EffectivePolicy:
        found = self._grievance_policies.get(grievance_id)
        if found is None:
            raise KeyError(f"Fixture grievance policy missing for {grievance_id}.")
        return found

    def validate_answers(
        self,
        *,
        category_id: str,
        taluka_name: str,
        answers: Mapping[str, object],
    ) -> DynamicAnswerValidationResult:
        base = self._policies.get((category_id, taluka_name))
        if base is None:
            raise KeyError(f"Fixture policy missing for ({category_id!r}, {taluka_name!r}).")
        missing: list[str] = []
        invalid: list[FieldValidationIssue] = []
        normalized: dict[str, str | int | bool] = {}
        for field in base.required_fields:
            if field.field_id not in answers or answers[field.field_id] is None:
                if field.required:
                    missing.append(field.field_id)
                continue
            raw = answers[field.field_id]
            if field.type is DynamicFieldType.TEXT:
                if not isinstance(raw, str) or not raw.strip():
                    invalid.append(
                        FieldValidationIssue(
                            field_id=field.field_id,
                            code=FieldValidationCode.INVALID_TEXT,
                            message=f"{field.field_id} must be a non-empty text string.",
                        )
                    )
                else:
                    normalized[field.field_id] = raw.strip()
            elif field.type is DynamicFieldType.BOOLEAN:
                if not isinstance(raw, bool):
                    invalid.append(
                        FieldValidationIssue(
                            field_id=field.field_id,
                            code=FieldValidationCode.INVALID_BOOLEAN,
                            message=f"{field.field_id} must be a boolean true or false.",
                        )
                    )
                else:
                    normalized[field.field_id] = raw
            elif field.type is DynamicFieldType.INTEGER:
                if isinstance(raw, bool) or not isinstance(raw, int):
                    invalid.append(
                        FieldValidationIssue(
                            field_id=field.field_id,
                            code=FieldValidationCode.INVALID_INTEGER,
                            message=f"{field.field_id} must be a whole integer.",
                        )
                    )
                elif (
                    (field.minimum is not None and raw < field.minimum)
                    or (field.maximum is not None and raw > field.maximum)
                ):
                    invalid.append(
                        FieldValidationIssue(
                            field_id=field.field_id,
                            code=FieldValidationCode.INTEGER_OUT_OF_RANGE,
                            message=f"{field.field_id} must be between {field.minimum} and {field.maximum}.",
                        )
                    )
                else:
                    normalized[field.field_id] = raw
            elif field.type is DynamicFieldType.ENUM:
                if not isinstance(raw, str) or raw not in field.options:
                    invalid.append(
                        FieldValidationIssue(
                            field_id=field.field_id,
                            code=FieldValidationCode.INVALID_ENUM,
                            message=f"{field.field_id} must be one of: {', '.join(field.options)}.",
                        )
                    )
                else:
                    normalized[field.field_id] = raw
        req_fu = bool(missing or invalid)
        return DynamicAnswerValidationResult(
            valid=not req_fu,
            normalized_answers=normalized,
            missing_fields=tuple(missing),
            invalid_fields=tuple(invalid),
            requires_follow_up=req_fu,
        )
