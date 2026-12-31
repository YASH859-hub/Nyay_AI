from __future__ import annotations

import datetime
from typing import TYPE_CHECKING
import uuid

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    desc,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ..database.base import Base

if TYPE_CHECKING:
    from .category import GrievanceCategory
    from .department import Department
    from .grievance_event import GrievanceEvent
    from .profile import Profile
    from .taluka import Taluka


class Grievance(Base):
    """Operational citizen grievance stored in app.grievances (separate from history)."""

    __tablename__ = "grievances"
    __table_args__ = (
        UniqueConstraint(
            "tracking_number",
            name="grievances_tracking_number_key",
        ),
        UniqueConstraint(
            "citizen_id",
            "idempotency_key",
            name="grievances_citizen_idempotency_key",
        ),
        CheckConstraint(
            "original_language IN ('mr', 'hi', 'en')",
            name="grievances_original_language_check",
        ),
        CheckConstraint(
            "status IN ('SUBMITTED', 'ASSIGNED', 'IN_PROGRESS', 'RESOLVED', 'CLOSED', 'REOPENED')",
            name="grievances_status_check",
        ),
        CheckConstraint(
            "priority IN ('LOW', 'MEDIUM', 'HIGH', 'CRITICAL')",
            name="grievances_priority_check",
        ),
        CheckConstraint(
            "sla_days > 0",
            name="grievances_sla_days_check",
        ),
        CheckConstraint(
            "sla_due_at > submitted_at",
            name="grievances_sla_due_after_submitted_check",
        ),
        CheckConstraint(
            "NOT ((is_sensitive OR identity_hiding) AND auto_resolution_allowed)",
            name="grievances_sensitive_auto_resolution_check",
        ),
        CheckConstraint(
            "submission_channel IN ('WEB')",
            name="grievances_submission_channel_check",
        ),
        CheckConstraint(
            "version >= 1",
            name="grievances_version_check",
        ),
        Index(
            "grievances_citizen_submitted_idx",
            "citizen_id",
            desc("submitted_at"),
            desc("id"),
        ),
        Index(
            "grievances_department_status_submitted_idx",
            "department_id",
            "status",
            desc("submitted_at"),
            desc("id"),
        ),
        Index(
            "grievances_department_sla_due_idx",
            "department_id",
            "sla_due_at",
            "id",
            postgresql_where=text("status NOT IN ('RESOLVED', 'CLOSED')"),
        ),
        {"schema": "app"},
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    tracking_number: Mapped[str] = mapped_column(
        Text,
        nullable=False,
    )
    citizen_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "app.profiles.id",
            ondelete="RESTRICT",
            onupdate="NO ACTION",
            name="grievances_citizen_id_fkey",
        ),
        nullable=False,
    )
    title: Mapped[str] = mapped_column(
        String(200),
        nullable=False,
    )
    description: Mapped[str] = mapped_column(
        Text,
        nullable=False,
    )
    original_language: Mapped[str] = mapped_column(
        Text,
        nullable=False,
    )
    category_id: Mapped[str] = mapped_column(
        Text,
        ForeignKey(
            "app.grievance_category_master.category_id",
            ondelete="RESTRICT",
            onupdate="NO ACTION",
            name="grievances_category_id_fkey",
        ),
        nullable=False,
    )
    department_id: Mapped[str] = mapped_column(
        Text,
        ForeignKey(
            "app.department_directory.department_id",
            ondelete="RESTRICT",
            onupdate="NO ACTION",
            name="grievances_department_id_fkey",
        ),
        nullable=False,
    )
    taluka_name: Mapped[str] = mapped_column(
        Text,
        ForeignKey(
            "app.talukas.name",
            ondelete="RESTRICT",
            onupdate="NO ACTION",
            name="grievances_taluka_name_fkey",
        ),
        nullable=False,
    )
    location_description: Mapped[str | None] = mapped_column(
        String(500),
        nullable=True,
    )
    status: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        server_default=text("'SUBMITTED'"),
    )
    priority: Mapped[str] = mapped_column(
        Text,
        nullable=False,
    )
    sla_days: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
    )
    sla_due_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    is_sensitive: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
    )
    identity_hiding: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
    )
    auto_resolution_allowed: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
    )
    submission_channel: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        server_default=text("'WEB'"),
    )
    idempotency_key: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        nullable=True,
    )
    request_fingerprint: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )
    submitted_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    version: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=1,
        server_default=text("1"),
    )

    citizen: Mapped["Profile"] = relationship(lazy="raise")
    category: Mapped["GrievanceCategory"] = relationship(lazy="raise")
    department: Mapped["Department"] = relationship(lazy="raise")
    taluka: Mapped["Taluka"] = relationship(lazy="raise")
    events: Mapped[list["GrievanceEvent"]] = relationship(
        back_populates="grievance",
        lazy="raise",
    )

    def __repr__(self) -> str:
        return (
            f"Grievance(id={self.id!r}, "
            f"department_id={self.department_id!r}, "
            f"status={self.status!r}, "
            f"is_sensitive={self.is_sensitive!r})"
        )

    __str__ = __repr__
