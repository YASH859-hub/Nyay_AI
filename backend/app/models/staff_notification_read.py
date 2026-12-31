"""SQLAlchemy model for per-staff notification read receipts (app.staff_notification_reads)."""

from __future__ import annotations

import datetime
import uuid

from sqlalchemy import DateTime, ForeignKey, Index, Uuid, desc, func
from sqlalchemy.orm import Mapped, mapped_column

from ..database.base import Base


class StaffNotificationRead(Base):
    """Per-officer read receipt for an authorized notification outbox item."""

    __tablename__ = "staff_notification_reads"
    __table_args__ = (
        Index(
            "staff_notification_reads_user_read_idx",
            "user_id",
            desc("read_at"),
            "notification_id",
        ),
        {"schema": "app"},
    )

    notification_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "app.notification_outbox.id",
            ondelete="CASCADE",
            onupdate="NO ACTION",
            name="staff_notification_reads_notification_id_fkey",
        ),
        primary_key=True,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "app.profiles.id",
            ondelete="CASCADE",
            onupdate="NO ACTION",
            name="staff_notification_reads_user_id_fkey",
        ),
        primary_key=True,
    )
    read_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
