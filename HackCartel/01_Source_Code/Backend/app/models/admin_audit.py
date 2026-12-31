"""SQLAlchemy 2.x ORM model for append-only administrative governance audit events."""

from __future__ import annotations

import datetime
from typing import Any
import uuid

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    JSON,
    Text,
    Uuid,
    desc,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from ..database.base import Base


class AdminAuditEvent(Base):
    """Append-only audit trail for district administrator actions (Migration 019)."""

    __tablename__ = "admin_audit_events"
    __table_args__ = (
        CheckConstraint(
            "target_entity_type IN ('PROFILE', 'DEPARTMENT_MEMBERSHIP', 'GRIEVANCE', 'POLICY_SNAPSHOT')",
            name="admin_audit_events_target_type_check",
        ),
        CheckConstraint(
            "outcome IN ('SUCCEEDED', 'DENIED', 'CONFLICT', 'FAILED')",
            name="admin_audit_events_outcome_check",
        ),
        Index(
            "admin_audit_events_occurred_idx",
            desc("occurred_at"),
            "id",
        ),
        Index(
            "admin_audit_events_target_idx",
            "target_entity_type",
            "target_entity_id",
            desc("occurred_at"),
        ),
        Index(
            "admin_audit_events_actor_idx",
            "actor_user_id",
            desc("occurred_at"),
        ),
        {"schema": "app"},
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    actor_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "app.profiles.id",
            ondelete="RESTRICT",
            onupdate="NO ACTION",
            name="admin_audit_events_actor_user_id_fkey",
        ),
        nullable=False,
    )
    action: Mapped[str] = mapped_column(Text, nullable=False)
    target_entity_type: Mapped[str] = mapped_column(Text, nullable=False)
    target_entity_id: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    previous_state: Mapped[dict[str, Any]] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql"),
        nullable=False,
        default=dict,
        server_default=text("'{}'"),
    )
    new_state: Mapped[dict[str, Any]] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql"),
        nullable=False,
        default=dict,
        server_default=text("'{}'"),
    )
    outcome: Mapped[str] = mapped_column(Text, nullable=False)
    correlation_id: Mapped[str] = mapped_column(Text, nullable=False)
    occurred_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    def __repr__(self) -> str:
        return (
            f"AdminAuditEvent(id={self.id!r}, action={self.action!r}, "
            f"target_entity_type={self.target_entity_type!r}, outcome={self.outcome!r})"
        )
