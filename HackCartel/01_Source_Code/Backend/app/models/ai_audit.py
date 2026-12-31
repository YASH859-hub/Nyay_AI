"""SQLAlchemy 2.x ORM models for Phase 6.5 AI_SYSTEM append-only audit tables."""

from __future__ import annotations

import datetime
import uuid

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Double,
    ForeignKey,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    Uuid,
    asc,
    desc,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from ..database.base import Base


class AIExecutionRun(Base):
    """Append-only header record representing one logical AI_SYSTEM workflow run."""

    __tablename__ = "ai_execution_runs"
    __table_args__ = (
        UniqueConstraint("trace_id", name="ai_execution_runs_trace_id_key"),
        CheckConstraint(
            "trace_id ~ '^[A-Za-z0-9][A-Za-z0-9._:-]{7,95}$'",
            name="ai_execution_runs_trace_id_check",
        ),
        CheckConstraint(
            "logical_run_key IS NULL OR logical_run_key ~ '^[A-Za-z0-9][A-Za-z0-9._:-]{7,127}$'",
            name="ai_execution_runs_logical_key_check",
        ),
        CheckConstraint("actor_type = 'AI_SYSTEM'", name="ai_execution_runs_actor_type_check"),
        CheckConstraint(
            "initiating_role IN ('CITIZEN', 'OFFICER', 'SUPERVISOR', 'ADMIN', 'AI_SYSTEM')",
            name="ai_execution_runs_initiating_role_check",
        ),
        CheckConstraint(
            "workflow_track IN ("
            "'INTAKE_DRAFT', 'OFFICER_COPILOT', 'RESOLUTION_REVIEW', "
            "'FULL_LIFECYCLE', 'INTAKE_CONFIRMATION', 'AUTHORIZATION_DENIAL'"
            ")",
            name="ai_execution_runs_workflow_track_check",
        ),
        CheckConstraint(
            "pg_catalog.char_length(pg_catalog.btrim(orchestration_version)) BETWEEN 1 AND 64",
            name="ai_execution_runs_orch_ver_check",
        ),
        CheckConstraint(
            "pg_catalog.char_length(pg_catalog.btrim(policy_version)) BETWEEN 1 AND 64",
            name="ai_execution_runs_policy_ver_check",
        ),
        Index(
            "idx_ai_execution_runs_logical_run_key",
            "logical_run_key",
            unique=True,
            postgresql_where=text("logical_run_key IS NOT NULL"),
        ),
        Index(
            "idx_ai_execution_runs_grievance_started",
            "grievance_id",
            desc("started_at"),
            postgresql_where=text("grievance_id IS NOT NULL"),
        ),
        Index("idx_ai_execution_runs_started_at", desc("started_at")),
        {"schema": "app"},
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("pg_catalog.gen_random_uuid()"),
    )
    trace_id: Mapped[str] = mapped_column(Text, nullable=False)
    logical_run_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    actor_type: Mapped[str] = mapped_column(
        Text, nullable=False, default="AI_SYSTEM", server_default=text("'AI_SYSTEM'")
    )
    initiating_role: Mapped[str] = mapped_column(Text, nullable=False)
    workflow_track: Mapped[str] = mapped_column(Text, nullable=False)
    grievance_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "app.grievances.id",
            name="ai_execution_runs_grievance_id_fkey",
            ondelete="RESTRICT",
        ),
        nullable=True,
    )
    orchestration_version: Mapped[str] = mapped_column(Text, nullable=False)
    policy_version: Mapped[str] = mapped_column(Text, nullable=False)
    started_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("pg_catalog.clock_timestamp()"),
    )


class AIExecutionEvent(Base):
    """Append-only chronological audit event within an AI_SYSTEM execution run."""

    __tablename__ = "ai_execution_events"
    __table_args__ = (
        UniqueConstraint("run_id", "event_key", name="ai_execution_events_run_event_key_key"),
        UniqueConstraint("run_id", "sequence_number", name="ai_execution_events_run_sequence_key"),
        CheckConstraint(
            "event_key ~ '^[A-Za-z0-9][A-Za-z0-9._:/-]{2,127}$'",
            name="ai_execution_events_event_key_check",
        ),
        CheckConstraint("sequence_number >= 1", name="ai_execution_events_sequence_check"),
        CheckConstraint("actor_type = 'AI_SYSTEM'", name="ai_execution_events_actor_type_check"),
        CheckConstraint(
            "agent_id IS NULL OR agent_id IN ('A01', 'A02', 'A03', 'A04', 'A05', 'A06')",
            name="ai_execution_events_agent_id_check",
        ),
        CheckConstraint(
            "event_type IN ("
            "'RUN_STARTED', 'AGENT_COMPLETED', 'AGENT_FAILED', 'POLICY_EVALUATED', "
            "'AUTHORIZATION_DENIED', 'CLARIFICATION_REQUIRED', 'CONFIRMATION_REQUIRED', "
            "'CITIZEN_CONFIRMED', 'CITIZEN_DECLINED', 'HUMAN_REVIEW_REQUIRED', "
            "'MODEL_FALLBACK', 'RUN_PAUSED', 'RUN_RESUMED', 'RUN_COMPLETED', 'RUN_FAILED'"
            ")",
            name="ai_execution_events_event_type_check",
        ),
        CheckConstraint(
            "action ~ '^[a-z0-9][a-z0-9_.-]{1,63}$'",
            name="ai_execution_events_action_check",
        ),
        CheckConstraint(
            "outcome IN ("
            "'OK', 'STARTED', 'PAUSED', 'RESUMED', 'COMPLETED', 'FAILED', 'FALLBACK', "
            "'ABSTAINED', 'VETOED', 'DENIED', 'CLARIFICATION_REQUIRED', "
            "'CONFIRMATION_REQUIRED', 'CONFIRMED', 'DECLINED', 'HUMAN_REVIEW'"
            ")",
            name="ai_execution_events_outcome_check",
        ),
        CheckConstraint(
            "reason_code IS NULL OR reason_code ~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{1,95}$'",
            name="ai_execution_events_reason_code_check",
        ),
        CheckConstraint(
            "pg_catalog.cardinality(policy_rule_codes) <= 32",
            name="ai_execution_events_policy_rules_len_check",
        ),
        CheckConstraint(
            "evidence_count >= 0 AND evidence_count <= 1000",
            name="ai_execution_events_evidence_count_check",
        ),
        CheckConstraint(
            "pg_catalog.cardinality(evidence_summary_codes) <= 32",
            name="ai_execution_events_evidence_codes_len_check",
        ),
        CheckConstraint(
            "confidence IS NULL OR (confidence >= 0.0 AND confidence <= 1.0)",
            name="ai_execution_events_confidence_check",
        ),
        CheckConstraint(
            "duration_ms IS NULL OR duration_ms >= 0",
            name="ai_execution_events_duration_ms_check",
        ),
        CheckConstraint(
            "model_name IS NULL OR model_name ~ '^[A-Za-z0-9][A-Za-z0-9._:/-]{0,95}$'",
            name="ai_execution_events_model_name_check",
        ),
        CheckConstraint(
            "model_version IS NULL OR model_version ~ '^[A-Za-z0-9][A-Za-z0-9._:/-]{0,95}$'",
            name="ai_execution_events_model_version_check",
        ),
        CheckConstraint(
            "input_token_count IS NULL OR input_token_count >= 0",
            name="ai_execution_events_input_tokens_check",
        ),
        CheckConstraint(
            "output_token_count IS NULL OR output_token_count >= 0",
            name="ai_execution_events_output_tokens_check",
        ),
        Index(
            "idx_ai_execution_events_run_created",
            "run_id",
            asc("created_at"),
            asc("sequence_number"),
        ),
        Index(
            "idx_ai_execution_events_agent_created",
            "agent_id",
            desc("created_at"),
            postgresql_where=text("agent_id IS NOT NULL"),
        ),
        Index(
            "idx_ai_execution_events_event_type_created",
            "event_type",
            desc("created_at"),
        ),
        {"schema": "app"},
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("pg_catalog.gen_random_uuid()"),
    )
    run_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "app.ai_execution_runs.id",
            name="ai_execution_events_run_id_fkey",
            ondelete="RESTRICT",
        ),
        nullable=False,
    )
    event_key: Mapped[str] = mapped_column(Text, nullable=False)
    sequence_number: Mapped[int] = mapped_column(Integer, nullable=False)
    actor_type: Mapped[str] = mapped_column(
        Text, nullable=False, default="AI_SYSTEM", server_default=text("'AI_SYSTEM'")
    )
    agent_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    event_type: Mapped[str] = mapped_column(Text, nullable=False)
    action: Mapped[str] = mapped_column(Text, nullable=False)
    outcome: Mapped[str] = mapped_column(Text, nullable=False)
    reason_code: Mapped[str | None] = mapped_column(Text, nullable=True)
    policy_rule_codes: Mapped[list[str]] = mapped_column(
        ARRAY(Text),
        nullable=False,
        default=list,
        server_default=text("ARRAY[]::text[]"),
    )
    evidence_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    evidence_summary_codes: Mapped[list[str]] = mapped_column(
        ARRAY(Text),
        nullable=False,
        default=list,
        server_default=text("ARRAY[]::text[]"),
    )
    confidence: Mapped[float | None] = mapped_column(Double, nullable=True)
    fallback_used: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    human_review_required: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    abstained: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    model_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    model_version: Mapped[str | None] = mapped_column(Text, nullable=True)
    input_token_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    output_token_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("pg_catalog.clock_timestamp()"),
    )
