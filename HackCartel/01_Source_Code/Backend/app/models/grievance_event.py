from __future__ import annotations

import datetime
from typing import TYPE_CHECKING, Any
import uuid

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    JSON,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ..database.base import Base

if TYPE_CHECKING:
    from .grievance import Grievance
    from .profile import Profile


class GrievanceEvent(Base):
    """Append-only lifecycle audit event stored in app.grievance_events."""

    __tablename__ = "grievance_events"
    __table_args__ = (
        UniqueConstraint(
            "grievance_id",
            "event_sequence",
            name="grievance_events_grievance_sequence_key",
        ),
        CheckConstraint(
            "event_type IN ('SUBMITTED', 'ROUTED', 'ASSIGNED', 'IN_PROGRESS', 'RESOLVED', 'CLOSED', 'REOPENED')",
            name="grievance_events_event_type_check",
        ),
        CheckConstraint(
            "previous_status IS NULL OR previous_status IN ('SUBMITTED', 'ASSIGNED', 'IN_PROGRESS', 'RESOLVED', 'CLOSED', 'REOPENED')",
            name="grievance_events_previous_status_check",
        ),
        CheckConstraint(
            "new_status IN ('SUBMITTED', 'ASSIGNED', 'IN_PROGRESS', 'RESOLVED', 'CLOSED', 'REOPENED')",
            name="grievance_events_new_status_check",
        ),
        CheckConstraint(
            "actor_type IN ('CITIZEN', 'STAFF', 'ADMIN', 'SYSTEM')",
            name="grievance_events_actor_type_check",
        ),
        CheckConstraint(
            "event_sequence >= 1",
            name="grievance_events_sequence_check",
        ),
        Index(
            "grievance_events_citizen_timeline_idx",
            "grievance_id",
            "event_sequence",
            postgresql_where=text("citizen_visible IS TRUE"),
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
            name="grievance_events_grievance_id_fkey",
        ),
        nullable=False,
    )
    event_type: Mapped[str] = mapped_column(
        Text,
        nullable=False,
    )
    previous_status: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )
    new_status: Mapped[str] = mapped_column(
        Text,
        nullable=False,
    )
    actor_type: Mapped[str] = mapped_column(
        Text,
        nullable=False,
    )
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "app.profiles.id",
            ondelete="RESTRICT",
            onupdate="NO ACTION",
            name="grievance_events_actor_user_id_fkey",
        ),
        nullable=True,
    )
    occurred_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    event_sequence: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
    )
    citizen_visible: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=text("false"),
    )
    metadata_json: Mapped[dict[str, Any]] = mapped_column(
        "metadata",
        JSON().with_variant(JSONB(), "postgresql"),
        nullable=False,
        default=dict,
        server_default=text("'{}'"),
    )

    grievance: Mapped["Grievance"] = relationship(
        back_populates="events",
        lazy="raise",
    )
    actor_profile: Mapped["Profile | None"] = relationship(lazy="raise")

    def __repr__(self) -> str:
        return (
            f"GrievanceEvent(id={self.id!r}, "
            f"event_type={self.event_type!r}, "
            f"event_sequence={self.event_sequence!r})"
        )

    __str__ = __repr__
