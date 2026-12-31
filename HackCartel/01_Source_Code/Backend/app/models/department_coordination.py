"""SQLAlchemy 2.x ORM models for Extension 03 (Migration 014 department coordination)."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from ..database.base import Base


class GrievanceDepartmentTask(Base):
    __tablename__ = "grievance_department_tasks"
    __table_args__ = {"schema": "app"}

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    task_key: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    grievance_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("app.grievances.id", ondelete="RESTRICT"),
        nullable=False,
    )
    title_redacted: Mapped[str] = mapped_column(Text, nullable=False)
    department_id: Mapped[str] = mapped_column(
        Text,
        ForeignKey("app.department_directory.department_id", ondelete="RESTRICT"),
        nullable=False,
    )
    owner_user_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("app.profiles.id", ondelete="RESTRICT"),
        nullable=False,
    )
    owner_role: Mapped[str] = mapped_column(Text, nullable=False)
    deadline_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    is_required: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    status: Mapped[str] = mapped_column(Text, nullable=False, default="READY")
    transfers_locked: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    responsible_owner_user_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("app.profiles.id", ondelete="RESTRICT"),
        nullable=True,
    )
    responsible_owner_role: Mapped[str | None] = mapped_column(Text, nullable=True)
    responsible_department_id: Mapped[str | None] = mapped_column(
        Text,
        ForeignKey("app.department_directory.department_id", ondelete="RESTRICT"),
        nullable=True,
    )
    human_intervention_required: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )
    progress_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    progress_count_at_last_hop: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    transfer_leg_sequence: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class TaskDependency(Base):
    __tablename__ = "task_dependencies"
    __table_args__ = (
        CheckConstraint("task_id <> prerequisite_task_id", name="td_no_self_dependency_check"),
        {"schema": "app"},
    )

    task_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("app.grievance_department_tasks.id", ondelete="RESTRICT"),
        primary_key=True,
    )
    prerequisite_task_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("app.grievance_department_tasks.id", ondelete="RESTRICT"),
        primary_key=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class TaskProgressEntry(Base):
    __tablename__ = "task_progress_entries"
    __table_args__ = {"schema": "app"}

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    task_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("app.grievance_department_tasks.id", ondelete="RESTRICT"),
        nullable=False,
    )
    grievance_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("app.grievances.id", ondelete="RESTRICT"),
        nullable=False,
    )
    department_id: Mapped[str] = mapped_column(
        Text,
        ForeignKey("app.department_directory.department_id", ondelete="RESTRICT"),
        nullable=False,
    )
    actor_user_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("app.profiles.id", ondelete="RESTRICT"),
        nullable=False,
    )
    actor_role: Mapped[str] = mapped_column(Text, nullable=False)
    summary_redacted: Mapped[str] = mapped_column(Text, nullable=False)
    evidence_attachment_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("app.grievance_attachments.id", ondelete="RESTRICT"),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class TaskTransferHistory(Base):
    __tablename__ = "task_transfer_history"
    __table_args__ = (
        UniqueConstraint("task_id", "sequence_no", name="tth_task_sequence_unique"),
        {"schema": "app"},
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    task_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("app.grievance_department_tasks.id", ondelete="RESTRICT"),
        nullable=False,
    )
    grievance_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("app.grievances.id", ondelete="RESTRICT"),
        nullable=False,
    )
    sequence_no: Mapped[int] = mapped_column(Integer, nullable=False)
    transfer_leg: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    entry_type: Mapped[str] = mapped_column(Text, nullable=False)
    from_department_id: Mapped[str] = mapped_column(
        Text,
        ForeignKey("app.department_directory.department_id", ondelete="RESTRICT"),
        nullable=False,
    )
    to_department_id: Mapped[str] = mapped_column(
        Text,
        ForeignKey("app.department_directory.department_id", ondelete="RESTRICT"),
        nullable=False,
    )
    actor_user_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("app.profiles.id", ondelete="RESTRICT"),
        nullable=True,
    )
    actor_role: Mapped[str] = mapped_column(Text, nullable=False)
    reason_redacted: Mapped[str] = mapped_column(Text, nullable=False)
    meaningful_progress_verified: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )
    progress_evidence_attachment_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("app.grievance_attachments.id", ondelete="RESTRICT"),
        nullable=True,
    )
    progress_fingerprint: Mapped[str] = mapped_column(Text, nullable=False)
    blocked: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    loop_detected: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    loop_path_json: Mapped[list[str] | None] = mapped_column(JSONB, nullable=True)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class TaskAuditEventRecord(Base):
    __tablename__ = "task_audit_events"
    __table_args__ = {"schema": "app"}

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    grievance_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("app.grievances.id", ondelete="RESTRICT"),
        nullable=False,
    )
    task_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("app.grievance_department_tasks.id", ondelete="RESTRICT"),
        nullable=False,
    )
    event_type: Mapped[str] = mapped_column(Text, nullable=False)
    actor_type: Mapped[str] = mapped_column(Text, nullable=False)
    actor_user_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("app.profiles.id", ondelete="RESTRICT"),
        nullable=True,
    )
    summary_redacted: Mapped[str] = mapped_column(Text, nullable=False)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class TaskPolicyReconciliation(Base):
    __tablename__ = "task_policy_reconciliations"
    __table_args__ = {"schema": "app"}

    event_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    grievance_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("app.grievances.id", ondelete="RESTRICT"),
        nullable=False,
    )
    previous_department_id: Mapped[str] = mapped_column(Text, nullable=False)
    effective_department_id: Mapped[str] = mapped_column(Text, nullable=False)
    policy_version: Mapped[str] = mapped_column(Text, nullable=False)
    policy_revision: Mapped[str] = mapped_column(Text, nullable=False)
    affected_task_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    reconciled_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
