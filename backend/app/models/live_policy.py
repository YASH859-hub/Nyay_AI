"""SQLAlchemy 2.x ORM models for Extension 01 (Migration 013 live policy & dynamic schema)."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import Boolean, DateTime, ForeignKey, ForeignKeyConstraint, Integer, Text, func
from sqlalchemy.dialects.postgresql import JSONB, UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from ..database.base import Base


class PolicyVersion(Base):
    __tablename__ = "policy_versions"
    __table_args__ = {"schema": "app"}

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    policy_version: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    policy_revision: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    snapshot_fingerprint: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, default="VALIDATED")
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    department_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    category_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    local_rule_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    field_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    activated_by_user_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("app.profiles.id", ondelete="RESTRICT"),
        nullable=True,
    )
    activated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class PolicyDepartment(Base):
    __tablename__ = "policy_departments"
    __table_args__ = {"schema": "app"}

    policy_version_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("app.policy_versions.id", ondelete="RESTRICT"),
        primary_key=True,
    )
    department_id: Mapped[str] = mapped_column(Text, primary_key=True)
    department_name: Mapped[str] = mapped_column(Text, nullable=False)
    service_scope: Mapped[str] = mapped_column(Text, nullable=False)
    jurisdiction_type: Mapped[str] = mapped_column(Text, nullable=False)
    jurisdiction_mapping: Mapped[str] = mapped_column(Text, nullable=False)
    contact_email_demo: Mapped[str | None] = mapped_column(Text, nullable=True)
    contact_channel: Mapped[str | None] = mapped_column(Text, nullable=True)
    mock_webhook_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_real_contact: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)


class PolicyField(Base):
    __tablename__ = "policy_fields"
    __table_args__ = {"schema": "app"}

    policy_version_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("app.policy_versions.id", ondelete="RESTRICT"),
        primary_key=True,
    )
    field_id: Mapped[str] = mapped_column(Text, primary_key=True)
    prompt: Mapped[str] = mapped_column(Text, nullable=False)
    field_type: Mapped[str] = mapped_column(Text, nullable=False)
    minimum_value: Mapped[int | None] = mapped_column(Integer, nullable=True)
    maximum_value: Mapped[int | None] = mapped_column(Integer, nullable=True)
    enum_options: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    display_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class PolicyCategory(Base):
    __tablename__ = "policy_categories"
    __table_args__ = (
        ForeignKeyConstraint(
            ["policy_version_id", "responsible_department_id"],
            ["app.policy_departments.policy_version_id", "app.policy_departments.department_id"],
            ondelete="RESTRICT",
        ),
        {"schema": "app"},
    )

    policy_version_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("app.policy_versions.id", ondelete="RESTRICT"),
        primary_key=True,
    )
    category_id: Mapped[str] = mapped_column(Text, primary_key=True)
    category: Mapped[str] = mapped_column(Text, nullable=False)
    subcategory: Mapped[str] = mapped_column(Text, nullable=False)
    responsible_department_id: Mapped[str] = mapped_column(Text, nullable=False)
    responsible_department: Mapped[str] = mapped_column(Text, nullable=False)
    default_assignee: Mapped[str] = mapped_column(Text, nullable=False)
    sla_days: Mapped[int] = mapped_column(Integer, nullable=False)
    sensitive: Mapped[bool] = mapped_column(Boolean, nullable=False)
    identity_hiding: Mapped[bool] = mapped_column(Boolean, nullable=False)
    default_priority: Mapped[str] = mapped_column(Text, nullable=False)
    auto_resolution_allowed: Mapped[bool] = mapped_column(Boolean, nullable=False)
    policy_note: Mapped[str] = mapped_column(Text, nullable=False)
    required_field_ids: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    evidence_mode: Mapped[str] = mapped_column(Text, nullable=False, default="ORIGINAL")
    supervisor_hours: Mapped[int] = mapped_column(Integer, nullable=False, default=24)
    senior_officer_hours: Mapped[int] = mapped_column(Integer, nullable=False, default=12)


class PolicyLocalRule(Base):
    __tablename__ = "policy_local_rules"
    __table_args__ = (
        ForeignKeyConstraint(
            ["policy_version_id", "category_id"],
            ["app.policy_categories.policy_version_id", "app.policy_categories.category_id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["policy_version_id", "department_id"],
            ["app.policy_departments.policy_version_id", "app.policy_departments.department_id"],
            ondelete="RESTRICT",
        ),
        {"schema": "app"},
    )

    policy_version_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True
    )
    category_id: Mapped[str] = mapped_column(Text, primary_key=True)
    taluka_name: Mapped[str] = mapped_column(
        Text, ForeignKey("app.talukas.name", ondelete="RESTRICT"), primary_key=True
    )
    department_id: Mapped[str] = mapped_column(Text, nullable=False)
    sla_days: Mapped[int] = mapped_column(Integer, nullable=False)
    require_review: Mapped[bool] = mapped_column(Boolean, nullable=False)


class PolicyActivationEvent(Base):
    __tablename__ = "policy_activation_events"
    __table_args__ = {"schema": "app"}

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    policy_version_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("app.policy_versions.id", ondelete="RESTRICT"),
        nullable=True,
    )
    policy_version: Mapped[str] = mapped_column(Text, nullable=False)
    policy_revision: Mapped[str] = mapped_column(Text, nullable=False)
    previous_version: Mapped[str | None] = mapped_column(Text, nullable=True)
    previous_revision: Mapped[str | None] = mapped_column(Text, nullable=True)
    snapshot_fingerprint: Mapped[str] = mapped_column(Text, nullable=False)
    event_status: Mapped[str] = mapped_column(Text, nullable=False)
    actor_user_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("app.profiles.id", ondelete="RESTRICT"),
        nullable=True,
    )
    affected_open_cases: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    routing_changes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    deadline_changes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    follow_ups_required: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    review_changes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class GrievanceEffectivePolicy(Base):
    __tablename__ = "grievance_effective_policies"
    __table_args__ = {"schema": "app"}

    grievance_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("app.grievances.id", ondelete="RESTRICT"),
        primary_key=True,
    )
    policy_version_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("app.policy_versions.id", ondelete="RESTRICT"),
        nullable=False,
    )
    policy_version: Mapped[str] = mapped_column(Text, nullable=False)
    policy_revision: Mapped[str] = mapped_column(Text, nullable=False)
    effective_department_id: Mapped[str] = mapped_column(
        Text, ForeignKey("app.department_directory.department_id", ondelete="RESTRICT"), nullable=False
    )
    effective_department_name: Mapped[str] = mapped_column(Text, nullable=False)
    effective_assignee: Mapped[str] = mapped_column(Text, nullable=False)
    mock_webhook_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    effective_sla_days: Mapped[int] = mapped_column(Integer, nullable=False)
    original_submitted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    original_deadline: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    effective_deadline: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    local_rule_applied: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    sensitive: Mapped[bool] = mapped_column(Boolean, nullable=False)
    identity_hiding: Mapped[bool] = mapped_column(Boolean, nullable=False)
    identity_protected: Mapped[bool] = mapped_column(Boolean, nullable=False)
    master_auto_resolution_allowed: Mapped[bool] = mapped_column(Boolean, nullable=False)
    human_review_required: Mapped[bool] = mapped_column(Boolean, nullable=False)
    auto_resolution_eligible: Mapped[bool] = mapped_column(Boolean, nullable=False)
    review_reasons: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    missing_fields: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    invalid_fields: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False, default=list)
    requires_follow_up: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    evidence_mode: Mapped[str] = mapped_column(Text, nullable=False, default="ORIGINAL")
    supervisor_hours: Mapped[int] = mapped_column(Integer, nullable=False, default=24)
    senior_officer_hours: Mapped[int] = mapped_column(Integer, nullable=False, default=12)
    resolved_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)


class GrievanceFieldAnswer(Base):
    __tablename__ = "grievance_field_answers"
    __table_args__ = {"schema": "app"}

    grievance_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("app.grievances.id", ondelete="RESTRICT"),
        primary_key=True,
    )
    field_id: Mapped[str] = mapped_column(Text, primary_key=True)
    answer_value: Mapped[Any] = mapped_column(JSONB, nullable=False)
    submitted_policy_version: Mapped[str] = mapped_column(Text, nullable=False)
    is_valid: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    validation_code: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_by_user_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("app.profiles.id", ondelete="RESTRICT"),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class GrievancePolicyHistory(Base):
    __tablename__ = "grievance_policy_history"
    __table_args__ = {"schema": "app"}

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    event_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False, unique=True)
    grievance_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("app.grievances.id", ondelete="RESTRICT"),
        nullable=False,
    )
    previous_policy_version: Mapped[str] = mapped_column(Text, nullable=False)
    policy_version: Mapped[str] = mapped_column(Text, nullable=False)
    previous_policy_revision: Mapped[str] = mapped_column(Text, nullable=False)
    policy_revision: Mapped[str] = mapped_column(Text, nullable=False)
    previous_department_id: Mapped[str] = mapped_column(Text, nullable=False)
    effective_department_id: Mapped[str] = mapped_column(Text, nullable=False)
    previous_deadline: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    effective_deadline: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    routing_changed: Mapped[bool] = mapped_column(Boolean, nullable=False)
    deadline_changed: Mapped[bool] = mapped_column(Boolean, nullable=False)
    review_changed: Mapped[bool] = mapped_column(Boolean, nullable=False)
    follow_up_required: Mapped[bool] = mapped_column(Boolean, nullable=False)
    evidence_mode: Mapped[str] = mapped_column(Text, nullable=False, default="ORIGINAL")
    supervisor_hours: Mapped[int] = mapped_column(Integer, nullable=False, default=24)
    senior_officer_hours: Mapped[int] = mapped_column(Integer, nullable=False, default=12)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class PolicyReconciliationDelivery(Base):
    __tablename__ = "policy_reconciliation_deliveries"
    __table_args__ = {"schema": "app"}

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    history_event_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("app.grievance_policy_history.event_id", ondelete="RESTRICT"),
        nullable=False,
    )
    grievance_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("app.grievances.id", ondelete="RESTRICT"),
        nullable=False,
    )
    consumer_name: Mapped[str] = mapped_column(Text, nullable=False)
    idempotency_key: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    delivery_status: Mapped[str] = mapped_column(Text, nullable=False, default="PENDING")
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=5)
    last_error_code: Mapped[str | None] = mapped_column(Text, nullable=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
