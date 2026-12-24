from __future__ import annotations

import datetime
import uuid
from typing import TYPE_CHECKING

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    Uuid,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ..database.base import Base

if TYPE_CHECKING:
    from .department_membership import DepartmentMembership
    from .taluka import Taluka


class Profile(Base):
    """Application identity and role projection stored in app.profiles.

    In PostgreSQL (migration 004_identity_schema.sql), app.profiles.id also carries
    a foreign key referencing auth.users(id) ON DELETE RESTRICT. No auth.users ORM
    table is mapped here so Supabase internal auth credentials remain isolated.
    """

    __tablename__ = "profiles"
    __table_args__ = (
        CheckConstraint(
            "platform_role IN ('CITIZEN', 'STAFF', 'ADMIN')",
            name="profiles_platform_role_check",
        ),
        CheckConstraint(
            "preferred_language IN ('mr', 'hi', 'en')",
            name="profiles_preferred_language_check",
        ),
        CheckConstraint(
            "display_name IS NULL OR btrim(display_name) <> ''",
            name="profiles_display_name_not_blank_check",
        ),
        Index(
            "profiles_active_role_idx",
            "platform_role",
            "is_active",
        ),
        {"schema": "app"},
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
    )
    display_name: Mapped[str | None] = mapped_column(
        String(120),
        nullable=True,
    )
    platform_role: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        server_default=text("'CITIZEN'"),
    )
    preferred_language: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        server_default=text("'mr'"),
    )
    taluka_name: Mapped[str | None] = mapped_column(
        Text,
        ForeignKey(
            "app.talukas.name",
            ondelete="RESTRICT",
            onupdate="NO ACTION",
            name="profiles_taluka_name_fkey",
        ),
        nullable=True,
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default=text("true"),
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

    taluka: Mapped["Taluka | None"] = relationship(
        lazy="raise",
    )
    department_memberships: Mapped[list["DepartmentMembership"]] = relationship(
        back_populates="profile",
        lazy="raise",
    )

    def __repr__(self) -> str:
        return (
            f"Profile(id={self.id!r}, "
            f"platform_role={self.platform_role!r}, "
            f"is_active={self.is_active!r})"
        )
