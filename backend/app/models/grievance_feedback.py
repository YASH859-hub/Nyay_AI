from __future__ import annotations

import datetime
import uuid

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    SmallInteger,
    Text,
    UniqueConstraint,
    Uuid,
    desc,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from ..database.base import Base


class GrievanceFeedback(Base):
    """Immutable citizen resolution decision record (CONFIRM or DISPUTE)."""

    __tablename__ = "grievance_feedback"
    __table_args__ = (
        UniqueConstraint(
            "resolution_id",
            name="grievance_feedback_resolution_id_key",
        ),
        UniqueConstraint(
            "grievance_id",
            "resolution_cycle",
            name="grievance_feedback_grievance_cycle_key",
        ),
        UniqueConstraint(
            "id",
            "grievance_id",
            "resolution_id",
            "citizen_id",
            name="grievance_feedback_identity_key",
        ),
        CheckConstraint(
            "resolution_cycle >= 1",
            name="grievance_feedback_cycle_check",
        ),
        CheckConstraint(
            "decision IN ('CONFIRM', 'DISPUTE')",
            name="grievance_feedback_decision_check",
        ),
        CheckConstraint(
            "confirmation_comment IS NULL OR (length(trim(confirmation_comment)) BETWEEN 1 AND 1000 AND confirmation_comment = trim(confirmation_comment))",
            name="grievance_feedback_confirmation_comment_check",
        ),
        CheckConstraint(
            "dispute_reason IS NULL OR (length(trim(dispute_reason)) BETWEEN 10 AND 2000 AND dispute_reason = trim(dispute_reason))",
            name="grievance_feedback_dispute_reason_check",
        ),
        CheckConstraint(
            "satisfaction_rating IS NULL OR (satisfaction_rating >= 1 AND satisfaction_rating <= 5)",
            name="grievance_feedback_rating_check",
        ),
        CheckConstraint(
            "previous_status IN ('RESOLVED')",
            name="grievance_feedback_previous_status_check",
        ),
        CheckConstraint(
            "resulting_status IN ('CLOSED', 'REOPENED')",
            name="grievance_feedback_resulting_status_check",
        ),
        CheckConstraint(
            "resulting_version >= 2",
            name="grievance_feedback_resulting_version_check",
        ),
        CheckConstraint(
            "("
            "(decision = 'CONFIRM' AND resulting_status = 'CLOSED' AND dispute_reason IS NULL)"
            " OR "
            "(decision = 'DISPUTE' AND resulting_status = 'REOPENED' AND dispute_reason IS NOT NULL AND confirmation_comment IS NULL AND satisfaction_rating IS NULL)"
            ")",
            name="grievance_feedback_decision_consistency_check",
        ),
        Index(
            "grievance_feedback_grievance_created_idx",
            "grievance_id",
            "created_at",
            "id",
        ),
        Index(
            "grievance_feedback_citizen_created_idx",
            "citizen_id",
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
            name="grievance_feedback_grievance_id_fkey",
        ),
        nullable=False,
    )
    resolution_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "app.grievance_resolutions.id",
            ondelete="RESTRICT",
            onupdate="NO ACTION",
            name="grievance_feedback_resolution_id_fkey",
        ),
        nullable=False,
    )
    resolution_cycle: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
    )
    citizen_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "app.profiles.id",
            ondelete="RESTRICT",
            onupdate="NO ACTION",
            name="grievance_feedback_citizen_id_fkey",
        ),
        nullable=False,
    )
    decision: Mapped[str] = mapped_column(Text, nullable=False)
    confirmation_comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    dispute_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    satisfaction_rating: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    previous_status: Mapped[str] = mapped_column(Text, nullable=False)
    resulting_status: Mapped[str] = mapped_column(Text, nullable=False)
    resulting_version: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    def __repr__(self) -> str:
        return (
            f"GrievanceFeedback(id={self.id!r}, grievance_id={self.grievance_id!r}, "
            f"decision={self.decision!r}, resulting_status={self.resulting_status!r})"
        )

    __str__ = __repr__


class GrievanceReopening(Base):
    """Append-only grievance reopening record for disputes or closed reopenings."""

    __tablename__ = "grievance_reopenings"
    __table_args__ = (
        ForeignKeyConstraint(
            ["related_feedback_id", "grievance_id", "resolution_id", "citizen_id"],
            [
                "app.grievance_feedback.id",
                "app.grievance_feedback.grievance_id",
                "app.grievance_feedback.resolution_id",
                "app.grievance_feedback.citizen_id",
            ],
            ondelete="RESTRICT",
            onupdate="NO ACTION",
            name="grievance_reopenings_feedback_scope_fkey",
        ),
        UniqueConstraint(
            "resolution_id",
            name="grievance_reopenings_resolution_id_key",
        ),
        UniqueConstraint(
            "grievance_id",
            "resolution_cycle",
            name="grievance_reopenings_grievance_cycle_key",
        ),
        UniqueConstraint(
            "related_feedback_id",
            name="grievance_reopenings_feedback_id_key",
        ),
        CheckConstraint(
            "resolution_cycle >= 1",
            name="grievance_reopenings_cycle_check",
        ),
        CheckConstraint(
            "reopening_source IN ('RESOLUTION_DISPUTE', 'CLOSED_GRIEVANCE_REOPEN')",
            name="grievance_reopenings_source_check",
        ),
        CheckConstraint(
            "reopen_reason IS NULL OR (length(trim(reopen_reason)) BETWEEN 10 AND 2000 AND reopen_reason = trim(reopen_reason))",
            name="grievance_reopenings_reason_check",
        ),
        CheckConstraint(
            "previous_status IN ('RESOLVED', 'CLOSED')",
            name="grievance_reopenings_previous_status_check",
        ),
        CheckConstraint(
            "resulting_status IN ('REOPENED')",
            name="grievance_reopenings_resulting_status_check",
        ),
        CheckConstraint(
            "resulting_version >= 2",
            name="grievance_reopenings_resulting_version_check",
        ),
        CheckConstraint(
            "("
            "(reopening_source = 'RESOLUTION_DISPUTE' AND previous_status = 'RESOLVED' AND reopen_reason IS NULL)"
            " OR "
            "(reopening_source = 'CLOSED_GRIEVANCE_REOPEN' AND previous_status = 'CLOSED' AND reopen_reason IS NOT NULL)"
            ")",
            name="grievance_reopenings_source_consistency_check",
        ),
        Index(
            "grievance_reopenings_grievance_reopened_idx",
            "grievance_id",
            "reopened_at",
            "id",
        ),
        Index(
            "grievance_reopenings_citizen_reopened_idx",
            "citizen_id",
            desc("reopened_at"),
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
            name="grievance_reopenings_grievance_id_fkey",
        ),
        nullable=False,
    )
    resolution_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "app.grievance_resolutions.id",
            ondelete="RESTRICT",
            onupdate="NO ACTION",
            name="grievance_reopenings_resolution_id_fkey",
        ),
        nullable=False,
    )
    resolution_cycle: Mapped[int] = mapped_column(Integer, nullable=False)
    citizen_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "app.profiles.id",
            ondelete="RESTRICT",
            onupdate="NO ACTION",
            name="grievance_reopenings_citizen_id_fkey",
        ),
        nullable=False,
    )
    related_feedback_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "app.grievance_feedback.id",
            ondelete="RESTRICT",
            onupdate="NO ACTION",
            name="grievance_reopenings_feedback_id_fkey",
        ),
        nullable=False,
    )
    reopening_source: Mapped[str] = mapped_column(Text, nullable=False)
    reopen_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    previous_status: Mapped[str] = mapped_column(Text, nullable=False)
    resulting_status: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="REOPENED",
        server_default=text("'REOPENED'"),
    )
    resulting_version: Mapped[int] = mapped_column(Integer, nullable=False)
    reopened_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    def __repr__(self) -> str:
        return (
            f"GrievanceReopening(id={self.id!r}, grievance_id={self.grievance_id!r}, "
            f"source={self.reopening_source!r}, cycle={self.resolution_cycle!r})"
        )

    __str__ = __repr__


class GrievanceFeedbackRequest(Base):
    """Append-only actor-scoped idempotency record for citizen Phase 5C actions."""

    __tablename__ = "grievance_feedback_requests"
    __table_args__ = (
        UniqueConstraint(
            "actor_user_id",
            "grievance_id",
            "action_type",
            "idempotency_key",
            name="grievance_feedback_requests_actor_grievance_action_key",
        ),
        CheckConstraint(
            "action_type IN ('CONFIRM_RESOLUTION', 'DISPUTE_RESOLUTION', 'REOPEN_CLOSED_GRIEVANCE')",
            name="grievance_feedback_requests_action_type_check",
        ),
        CheckConstraint(
            "previous_status IN ('RESOLVED', 'CLOSED')",
            name="grievance_feedback_requests_previous_status_check",
        ),
        CheckConstraint(
            "resulting_status IN ('CLOSED', 'REOPENED')",
            name="grievance_feedback_requests_resulting_status_check",
        ),
        CheckConstraint(
            "resulting_version >= 2",
            name="grievance_feedback_requests_version_check",
        ),
        CheckConstraint(
            "("
            "(action_type = 'CONFIRM_RESOLUTION' AND previous_status = 'RESOLVED' AND resulting_status = 'CLOSED')"
            " OR "
            "(action_type = 'DISPUTE_RESOLUTION' AND previous_status = 'RESOLVED' AND resulting_status = 'REOPENED')"
            " OR "
            "(action_type = 'REOPEN_CLOSED_GRIEVANCE' AND previous_status = 'CLOSED' AND resulting_status = 'REOPENED')"
            ")",
            name="grievance_feedback_requests_transition_consistency_check",
        ),
        Index(
            "grievance_feedback_requests_grievance_created_idx",
            "grievance_id",
            "created_at",
            "id",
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
            name="grievance_feedback_requests_actor_user_id_fkey",
        ),
        nullable=False,
    )
    grievance_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "app.grievances.id",
            ondelete="RESTRICT",
            onupdate="NO ACTION",
            name="grievance_feedback_requests_grievance_id_fkey",
        ),
        nullable=False,
    )
    resolution_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "app.grievance_resolutions.id",
            ondelete="RESTRICT",
            onupdate="NO ACTION",
            name="grievance_feedback_requests_resolution_id_fkey",
        ),
        nullable=False,
    )
    action_type: Mapped[str] = mapped_column(Text, nullable=False)
    idempotency_key: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    request_fingerprint: Mapped[str] = mapped_column(Text, nullable=False)
    previous_status: Mapped[str] = mapped_column(Text, nullable=False)
    resulting_status: Mapped[str] = mapped_column(Text, nullable=False)
    resulting_version: Mapped[int] = mapped_column(Integer, nullable=False)
    result_reference: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    def __repr__(self) -> str:
        return (
            f"GrievanceFeedbackRequest(id={self.id!r}, action_type={self.action_type!r}, "
            f"resulting_status={self.resulting_status!r}, resulting_version={self.resulting_version!r})"
        )

    __str__ = __repr__


__all__ = [
    "GrievanceFeedback",
    "GrievanceFeedbackRequest",
    "GrievanceReopening",
]
