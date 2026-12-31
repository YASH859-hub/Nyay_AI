from __future__ import annotations

import datetime
import uuid

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    PrimaryKeyConstraint,
    SmallInteger,
    Text,
    UniqueConstraint,
    Uuid,
    desc,
    event,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from ..database.base import Base


class GrievanceEscalationState(Base):
    """Mutable current E07 assignment and policy-window snapshot."""

    __tablename__ = "grievance_escalation_state"
    __table_args__ = (
        PrimaryKeyConstraint(
            "grievance_id",
            name="grievance_escalation_state_pkey",
        ),
        CheckConstraint(
            "current_stage IN ('DUTY_OFFICER', 'SUPERVISOR', 'SENIOR_OFFICER', 'HUMAN_INTERVENTION')",
            name="grievance_escalation_state_current_stage_check",
        ),
        CheckConstraint(
            "state_version >= 1",
            name="grievance_escalation_state_state_version_check",
        ),
        CheckConstraint(
            "(policy_version IS NULL AND policy_revision IS NULL) "
            "OR (policy_version IS NOT NULL AND policy_revision IS NOT NULL)",
            name="grievance_escalation_state_policy_pair_check",
        ),
        CheckConstraint(
            "policy_version IS NULL OR "
            "(length(trim(policy_version)) > 0 AND policy_version = trim(policy_version))",
            name="grievance_escalation_state_policy_version_check",
        ),
        CheckConstraint(
            "policy_revision IS NULL OR "
            "(length(trim(policy_revision)) > 0 AND policy_revision = trim(policy_revision))",
            name="grievance_escalation_state_policy_revision_check",
        ),
        CheckConstraint(
            "(target_user_id IS NULL AND target_membership_id IS NULL) "
            "OR (target_user_id IS NOT NULL AND target_membership_id IS NOT NULL)",
            name="grievance_escalation_state_target_pair_check",
        ),
        CheckConstraint(
            "(target_user_id IS NULL OR "
            "(manual_assignment_required IS FALSE AND target_department_id IS NULL)) "
            "AND (target_department_id IS NULL OR manual_assignment_required IS TRUE)",
            name="grievance_escalation_state_target_assignment_check",
        ),
        CheckConstraint(
            "escalation_level BETWEEN 1 AND 4",
            name="grievance_escalation_state_escalation_level_check",
        ),
        CheckConstraint(
            "(current_stage = 'DUTY_OFFICER' AND escalation_level = 1) "
            "OR (current_stage = 'SUPERVISOR' AND escalation_level = 2) "
            "OR (current_stage = 'SENIOR_OFFICER' AND escalation_level = 3) "
            "OR (current_stage = 'HUMAN_INTERVENTION' AND escalation_level = 4)",
            name="grievance_escalation_state_stage_level_check",
        ),
        CheckConstraint(
            "escalation_status IN ('ACTIVE', 'RESOLVED')",
            name="grievance_escalation_state_escalation_status_check",
        ),
        CheckConstraint(
            "(escalation_status = 'ACTIVE' AND resolved_at IS NULL) "
            "OR (escalation_status = 'RESOLVED' AND resolved_at IS NOT NULL)",
            name="grievance_escalation_state_resolved_at_check",
        ),
        CheckConstraint(
            "(escalation_rule IS NULL AND window_start_at IS NULL "
            "AND window_hours IS NULL AND window_due_at IS NULL) "
            "OR (escalation_rule IN ("
            "'CITIZEN_DISPUTE', 'SUPERVISOR_WINDOW', "
            "'SENIOR_OFFICER_WINDOW', 'HUMAN_INTERVENTION_WINDOW') "
            "AND window_start_at IS NOT NULL AND window_hours >= 0 "
            "AND window_due_at IS NOT NULL "
            "AND ((escalation_rule = 'CITIZEN_DISPUTE' AND window_hours = 0) "
            "OR (escalation_rule <> 'CITIZEN_DISPUTE' AND window_hours > 0)))",
            name="grievance_escalation_state_rule_window_check",
        ),
        CheckConstraint(
            "target_department_id IS NULL OR "
            "(manual_assignment_required IS TRUE AND target_user_id IS NULL)",
            name="grievance_escalation_state_target_department_check",
        ),
        CheckConstraint(
            "(current_stage = 'DUTY_OFFICER' AND target_user_id IS NULL "
            "AND target_membership_id IS NULL AND target_department_id IS NULL "
            "AND manual_assignment_required IS FALSE) "
            "OR (current_stage IN ('SUPERVISOR', 'SENIOR_OFFICER') "
            "AND target_user_id IS NOT NULL AND target_membership_id IS NOT NULL "
            "AND target_department_id IS NULL AND manual_assignment_required IS FALSE) "
            "OR (current_stage = 'HUMAN_INTERVENTION' "
            "AND target_user_id IS NULL AND target_membership_id IS NULL "
            "AND manual_assignment_required IS TRUE)",
            name="grievance_escalation_state_stage_assignment_check",
        ),
        Index(
            "grievance_escalation_state_status_stage_idx",
            "escalation_status",
            "current_stage",
            "grievance_id",
        ),
        {"schema": "app"},
    )

    grievance_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "app.grievances.id",
            ondelete="RESTRICT",
            onupdate="NO ACTION",
            name="grievance_escalation_state_grievance_id_fkey",
        ),
        primary_key=True,
    )
    current_stage: Mapped[str] = mapped_column(Text, nullable=False)
    stage_entered_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    state_version: Mapped[int] = mapped_column(BigInteger, nullable=False)
    policy_version: Mapped[str | None] = mapped_column(Text, nullable=True)
    policy_revision: Mapped[str | None] = mapped_column(Text, nullable=True)
    target_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "app.profiles.id",
            ondelete="RESTRICT",
            onupdate="NO ACTION",
            name="grievance_escalation_state_target_user_id_fkey",
        ),
        nullable=True,
    )
    target_membership_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "app.department_memberships.id",
            ondelete="RESTRICT",
            onupdate="NO ACTION",
            name="grievance_escalation_state_target_membership_id_fkey",
        ),
        nullable=True,
    )
    target_department_id: Mapped[str | None] = mapped_column(
        Text,
        ForeignKey(
            "app.department_directory.department_id",
            ondelete="RESTRICT",
            onupdate="NO ACTION",
            name="grievance_escalation_state_target_department_id_fkey",
        ),
        nullable=True,
    )
    escalation_level: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    escalation_status: Mapped[str] = mapped_column(Text, nullable=False)
    escalation_rule: Mapped[str | None] = mapped_column(Text, nullable=True)
    window_start_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    window_hours: Mapped[int | None] = mapped_column(Integer, nullable=True)
    window_due_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    manual_assignment_required: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
    )
    resolved_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )


class GrievanceEscalationHistory(Base):
    """Append-only E07 transition and target snapshot."""

    __tablename__ = "grievance_escalation_history"
    __table_args__ = (
        PrimaryKeyConstraint(
            "id",
            name="grievance_escalation_history_pkey",
        ),
        UniqueConstraint(
            "grievance_id",
            "transition_key",
            name="grievance_escalation_history_grievance_transition_key_key",
        ),
        CheckConstraint(
            "trigger_type IN ('CITIZEN_DISPUTE', 'MISSED_DEADLINE')",
            name="grievance_escalation_history_trigger_type_check",
        ),
        CheckConstraint(
            "reason_code IN ("
            "'CITIZEN_DISPUTE', 'SLA_DEADLINE_MISSED', "
            "'SUPERVISOR_WINDOW_ELAPSED', 'SENIOR_OFFICER_WINDOW_ELAPSED'"
            ")",
            name="grievance_escalation_history_reason_code_check",
        ),
        CheckConstraint(
            "((from_stage = 'DUTY_OFFICER' AND to_stage = 'SUPERVISOR') "
            "OR (from_stage = 'SUPERVISOR' AND to_stage = 'SENIOR_OFFICER') "
            "OR (from_stage = 'SENIOR_OFFICER' AND to_stage = 'HUMAN_INTERVENTION')) "
            "OR (to_stage = 'HUMAN_INTERVENTION' "
            "AND manual_assignment_required IS TRUE)",
            name="grievance_escalation_history_adjacent_stage_check",
        ),
        CheckConstraint(
            "owner_role = to_stage",
            name="grievance_escalation_history_owner_role_check",
        ),
        CheckConstraint(
            "length(trim(policy_version)) > 0 "
            "AND policy_version = trim(policy_version)",
            name="grievance_escalation_history_policy_version_check",
        ),
        CheckConstraint(
            "length(trim(policy_revision)) > 0 "
            "AND policy_revision = trim(policy_revision)",
            name="grievance_escalation_history_policy_revision_check",
        ),
        CheckConstraint(
            "length(trim(transition_key)) BETWEEN 1 AND 255 "
            "AND transition_key = trim(transition_key)",
            name="grievance_escalation_history_transition_key_check",
        ),
        CheckConstraint(
            "(trigger_type = 'CITIZEN_DISPUTE' "
            "AND reason_code = 'CITIZEN_DISPUTE' "
            "AND source_event_id IS NOT NULL) "
            "OR (trigger_type = 'MISSED_DEADLINE' "
            "AND reason_code IN ("
            "'SLA_DEADLINE_MISSED', 'SUPERVISOR_WINDOW_ELAPSED', "
            "'SENIOR_OFFICER_WINDOW_ELAPSED'"
            ") AND source_event_id IS NULL)",
            name="grievance_escalation_history_trigger_source_check",
        ),
        CheckConstraint(
            "(target_user_id IS NULL AND target_membership_id IS NULL) "
            "OR (target_user_id IS NOT NULL AND target_membership_id IS NOT NULL)",
            name="grievance_escalation_history_target_pair_check",
        ),
        CheckConstraint(
            "(target_user_id IS NULL OR "
            "(manual_assignment_required IS FALSE AND target_department_id IS NULL)) "
            "AND (target_department_id IS NULL OR manual_assignment_required IS TRUE)",
            name="grievance_escalation_history_target_assignment_check",
        ),
        CheckConstraint(
            "escalation_level BETWEEN 1 AND 4",
            name="grievance_escalation_history_escalation_level_check",
        ),
        CheckConstraint(
            "(to_stage = 'DUTY_OFFICER' AND escalation_level = 1) "
            "OR (to_stage = 'SUPERVISOR' AND escalation_level = 2) "
            "OR (to_stage = 'SENIOR_OFFICER' AND escalation_level = 3) "
            "OR (to_stage = 'HUMAN_INTERVENTION' AND escalation_level = 4)",
            name="grievance_escalation_history_stage_level_check",
        ),
        CheckConstraint(
            "escalation_status = 'ACTIVE'",
            name="grievance_escalation_history_escalation_status_check",
        ),
        CheckConstraint(
            "escalation_rule IN ("
            "'CITIZEN_DISPUTE', 'SUPERVISOR_WINDOW', "
            "'SENIOR_OFFICER_WINDOW', 'HUMAN_INTERVENTION_WINDOW')",
            name="grievance_escalation_history_escalation_rule_check",
        ),
        CheckConstraint(
            "window_hours >= 0 AND "
            "((escalation_rule = 'CITIZEN_DISPUTE' AND window_hours = 0) "
            "OR (escalation_rule <> 'CITIZEN_DISPUTE' AND window_hours > 0))",
            name="grievance_escalation_history_window_hours_check",
        ),
        CheckConstraint(
            "target_department_id IS NULL OR "
            "(manual_assignment_required IS TRUE AND target_user_id IS NULL)",
            name="grievance_escalation_history_target_department_check",
        ),
        CheckConstraint(
            "((to_stage IN ('SUPERVISOR', 'SENIOR_OFFICER') "
            "AND target_user_id IS NOT NULL AND target_membership_id IS NOT NULL "
            "AND target_department_id IS NULL AND manual_assignment_required IS FALSE) "
            "OR (to_stage = 'HUMAN_INTERVENTION' "
            "AND target_user_id IS NULL AND target_membership_id IS NULL "
            "AND manual_assignment_required IS TRUE))",
            name="grievance_escalation_history_stage_assignment_check",
        ),
        Index(
            "grievance_escalation_history_grievance_time_idx",
            "grievance_id",
            desc("transitioned_at"),
            desc("id"),
        ),
        Index(
            "grievance_escalation_history_source_event_idx",
            "source_event_id",
            postgresql_where=text("source_event_id IS NOT NULL"),
            sqlite_where=text("source_event_id IS NOT NULL"),
        ),
        {"schema": "app"},
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("pg_catalog.gen_random_uuid()"),
    )
    grievance_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "app.grievances.id",
            ondelete="RESTRICT",
            onupdate="NO ACTION",
            name="grievance_escalation_history_grievance_id_fkey",
        ),
        nullable=False,
    )
    trigger_type: Mapped[str] = mapped_column(Text, nullable=False)
    reason_code: Mapped[str] = mapped_column(Text, nullable=False)
    source_event_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "app.grievance_events.id",
            ondelete="RESTRICT",
            onupdate="NO ACTION",
            name="grievance_escalation_history_source_event_id_fkey",
        ),
        nullable=True,
    )
    from_stage: Mapped[str] = mapped_column(Text, nullable=False)
    to_stage: Mapped[str] = mapped_column(Text, nullable=False)
    owner_role: Mapped[str] = mapped_column(Text, nullable=False)
    policy_version: Mapped[str] = mapped_column(Text, nullable=False)
    policy_revision: Mapped[str] = mapped_column(Text, nullable=False)
    transition_key: Mapped[str] = mapped_column(Text, nullable=False)
    transitioned_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("pg_catalog.clock_timestamp()"),
    )
    outbox_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "app.notification_outbox.id",
            ondelete="RESTRICT",
            onupdate="NO ACTION",
            name="grievance_escalation_history_outbox_id_fkey",
        ),
        nullable=True,
    )
    target_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "app.profiles.id",
            ondelete="RESTRICT",
            onupdate="NO ACTION",
            name="grievance_escalation_history_target_user_id_fkey",
        ),
        nullable=True,
    )
    target_membership_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "app.department_memberships.id",
            ondelete="RESTRICT",
            onupdate="NO ACTION",
            name="grievance_escalation_history_target_membership_id_fkey",
        ),
        nullable=True,
    )
    target_department_id: Mapped[str | None] = mapped_column(
        Text,
        ForeignKey(
            "app.department_directory.department_id",
            ondelete="RESTRICT",
            onupdate="NO ACTION",
            name="grievance_escalation_history_target_department_id_fkey",
        ),
        nullable=True,
    )
    escalation_level: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    escalation_status: Mapped[str] = mapped_column(Text, nullable=False)
    escalation_rule: Mapped[str] = mapped_column(Text, nullable=False)
    window_start_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    window_hours: Mapped[int] = mapped_column(Integer, nullable=False)
    window_due_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    manual_assignment_required: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
    )


@event.listens_for(GrievanceEscalationHistory, "before_update")
def _prevent_escalation_history_update(_mapper, _connection, _target) -> None:
    raise ValueError("E07 escalation history is append-only.")


@event.listens_for(GrievanceEscalationHistory, "before_delete")
def _prevent_escalation_history_delete(_mapper, _connection, _target) -> None:
    raise ValueError("E07 escalation history is append-only.")
