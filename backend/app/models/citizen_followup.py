"""SQLAlchemy models for Extension 05 — Silent Citizens and Poor Connectivity (Migration 016)."""

from __future__ import annotations

import datetime
import uuid

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    Uuid,
    desc,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from ..database.base import Base


class CitizenFollowup(Base):
    """Durable citizen follow-up lifecycle independent from app.grievances.status."""

    __tablename__ = "citizen_followups"
    __table_args__ = (
        UniqueConstraint(
            "grievance_id",
            "followup_type",
            "request_generation",
            name="citizen_followups_grievance_type_gen_key",
        ),
        CheckConstraint(
            "followup_type IN ('MISSING_INFORMATION', 'INVALID_INFORMATION', 'CITIZEN_CLARIFICATION', 'ADDITIONAL_EVIDENCE', 'RESOLUTION_CONFIRMATION')",
            name="citizen_followups_type_check",
        ),
        CheckConstraint("request_generation >= 1", name="citizen_followups_generation_check"),
        CheckConstraint(
            "status IN ('AWAITING_RESPONSE', 'REMINDER_SCHEDULED', 'REMINDER_SENT', 'RESPONSE_RECEIVED', 'ACTION_REQUIRED', 'HUMAN_REVIEW_REQUIRED', 'CANCELLED', 'SUPERSEDED', 'COMPLETED')",
            name="citizen_followups_status_check",
        ),
        CheckConstraint("reminder_count >= 0", name="citizen_followups_reminder_count_check"),
        CheckConstraint(
            "maximum_reminders >= 0 AND maximum_reminders <= 20",
            name="citizen_followups_max_reminders_check",
        ),
        CheckConstraint(
            "urgency_level IN ('ORDINARY', 'ELEVATED', 'CRITICAL')",
            name="citizen_followups_urgency_check",
        ),
        CheckConstraint("version >= 1", name="citizen_followups_version_check"),
        Index(
            "citizen_followups_active_unique_idx",
            "grievance_id",
            "followup_type",
            unique=True,
            postgresql_where=text(
                "status IN ('AWAITING_RESPONSE', 'REMINDER_SCHEDULED', 'REMINDER_SENT', 'ACTION_REQUIRED', 'HUMAN_REVIEW_REQUIRED')"
            ),
        ),
        Index(
            "citizen_followups_due_reminder_idx",
            "next_reminder_at",
            "id",
            postgresql_where=text(
                "status IN ('AWAITING_RESPONSE', 'REMINDER_SCHEDULED', 'REMINDER_SENT', 'ACTION_REQUIRED') AND next_reminder_at IS NOT NULL"
            ),
        ),
        Index(
            "citizen_followups_grievance_created_idx",
            "grievance_id",
            desc("created_at"),
            desc("id"),
        ),
        {"schema": "app"},
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    grievance_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "app.grievances.id",
            ondelete="RESTRICT",
            onupdate="NO ACTION",
            name="citizen_followups_grievance_id_fkey",
        ),
        nullable=False,
    )
    followup_type: Mapped[str] = mapped_column(Text, nullable=False)
    request_generation: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default=text("1")
    )
    status: Mapped[str] = mapped_column(
        Text, nullable=False, default="AWAITING_RESPONSE", server_default=text("'AWAITING_RESPONSE'")
    )
    requested_field_ids: Mapped[list[str]] = mapped_column(
        ARRAY(Text), nullable=False, default=list, server_default=text("ARRAY[]::TEXT[]")
    )
    policy_version: Mapped[str] = mapped_column(
        Text, nullable=False, default="V1", server_default=text("'V1'")
    )
    policy_revision: Mapped[str | None] = mapped_column(Text, nullable=True)
    policy_event_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    original_requested_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    response_due_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    next_reminder_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_reminder_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    reminder_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    maximum_reminders: Mapped[int] = mapped_column(
        Integer, nullable=False, default=3, server_default=text("3")
    )
    urgency_level: Mapped[str] = mapped_column(
        Text, nullable=False, default="ORDINARY", server_default=text("'ORDINARY'")
    )
    is_sensitive_masked: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    human_review_required: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    human_review_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    human_acknowledged_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    human_acknowledged_by: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "app.profiles.id",
            ondelete="SET NULL",
            onupdate="NO ACTION",
            name="citizen_followups_acknowledged_by_fkey",
        ),
        nullable=True,
    )
    responded_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    completed_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default=text("1")
    )


class CitizenFollowupEvent(Base):
    """Append-only audit history for citizen follow-up lifecycle transitions."""

    __tablename__ = "citizen_followup_events"
    __table_args__ = (
        CheckConstraint(
            "event_type IN ('FOLLOWUP_CREATED', 'REMINDER_SCHEDULED', 'REMINDER_SENT', 'RESPONSE_RECEIVED', 'PARTIAL_RESPONSE_RECEIVED', 'HUMAN_INTERVENTION_FLAGGED', 'HUMAN_ACKNOWLEDGED', 'FOLLOWUP_SUPERSEDED', 'FOLLOWUP_CANCELLED', 'FOLLOWUP_COMPLETED')",
            name="citizen_followup_events_type_check",
        ),
        CheckConstraint(
            "actor_role IN ('CITIZEN', 'OFFICER', 'SUPERVISOR', 'ADMIN', 'SYSTEM', 'AI_SYSTEM')",
            name="citizen_followup_events_actor_role_check",
        ),
        Index(
            "citizen_followup_events_followup_occurred_idx",
            "followup_id",
            "occurred_at",
            "id",
        ),
        Index(
            "citizen_followup_events_grievance_occurred_idx",
            "grievance_id",
            desc("occurred_at"),
            desc("id"),
        ),
        {"schema": "app"},
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    followup_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "app.citizen_followups.id",
            ondelete="RESTRICT",
            onupdate="NO ACTION",
            name="citizen_followup_events_followup_id_fkey",
        ),
        nullable=False,
    )
    grievance_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "app.grievances.id",
            ondelete="RESTRICT",
            onupdate="NO ACTION",
            name="citizen_followup_events_grievance_id_fkey",
        ),
        nullable=False,
    )
    event_type: Mapped[str] = mapped_column(Text, nullable=False)
    actor_role: Mapped[str] = mapped_column(Text, nullable=False)
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "app.profiles.id",
            ondelete="SET NULL",
            onupdate="NO ACTION",
            name="citizen_followup_events_actor_user_id_fkey",
        ),
        nullable=True,
    )
    reason_code: Mapped[str | None] = mapped_column(Text, nullable=True)
    summary_redacted: Mapped[str] = mapped_column(Text, nullable=False)
    policy_revision: Mapped[str | None] = mapped_column(Text, nullable=True)
    occurred_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class CitizenReminderClaim(Base):
    """Transactional worker claim guaranteeing exactly-once logical reminder & intervention emission."""

    __tablename__ = "citizen_reminder_claims"
    __table_args__ = (
        UniqueConstraint("idempotency_key", name="citizen_reminder_claims_idempotency_key_key"),
        UniqueConstraint(
            "followup_id",
            "request_generation",
            "claim_kind",
            "reminder_sequence",
            name="citizen_reminder_claims_unique_seq_key",
        ),
        CheckConstraint("request_generation >= 1", name="citizen_reminder_claims_generation_check"),
        CheckConstraint("reminder_sequence >= 0", name="citizen_reminder_claims_sequence_check"),
        CheckConstraint(
            "claim_kind IN ('INITIAL_REQUEST', 'REMINDER', 'HUMAN_INTERVENTION')",
            name="citizen_reminder_claims_kind_check",
        ),
        Index(
            "citizen_reminder_claims_followup_idx",
            "followup_id",
            desc("claimed_at"),
            desc("id"),
        ),
        {"schema": "app"},
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    idempotency_key: Mapped[str] = mapped_column(Text, nullable=False)
    followup_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "app.citizen_followups.id",
            ondelete="RESTRICT",
            onupdate="NO ACTION",
            name="citizen_reminder_claims_followup_id_fkey",
        ),
        nullable=False,
    )
    grievance_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "app.grievances.id",
            ondelete="RESTRICT",
            onupdate="NO ACTION",
            name="citizen_reminder_claims_grievance_id_fkey",
        ),
        nullable=False,
    )
    request_generation: Mapped[int] = mapped_column(Integer, nullable=False)
    reminder_sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    claim_kind: Mapped[str] = mapped_column(
        Text, nullable=False, default="REMINDER", server_default=text("'REMINDER'")
    )
    outbox_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "app.notification_outbox.id",
            ondelete="RESTRICT",
            onupdate="NO ACTION",
            name="citizen_reminder_claims_outbox_id_fkey",
        ),
        nullable=True,
    )
    claimed_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
