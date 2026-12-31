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
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ..database.base import Base

if TYPE_CHECKING:
    from .department import Department
    from .profile import Profile


class DepartmentMembership(Base):
    """Official department role assignment stored in app.department_memberships."""

    __tablename__ = "department_memberships"
    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "department_id",
            name="department_memberships_user_department_key",
        ),
        CheckConstraint(
            "department_role IN ('OFFICER', 'SUPERVISOR')",
            name="department_memberships_department_role_check",
        ),
        Index(
            "department_memberships_department_active_idx",
            "department_id",
            "is_active",
        ),
        Index(
            "department_memberships_user_active_idx",
            "user_id",
            "is_active",
        ),
        {"schema": "app"},
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "app.profiles.id",
            ondelete="RESTRICT",
            onupdate="NO ACTION",
            name="department_memberships_user_id_fkey",
        ),
        nullable=False,
    )
    department_id: Mapped[str] = mapped_column(
        Text,
        ForeignKey(
            "app.department_directory.department_id",
            ondelete="RESTRICT",
            onupdate="NO ACTION",
            name="department_memberships_department_id_fkey",
        ),
        nullable=False,
    )
    department_role: Mapped[str] = mapped_column(
        Text,
        nullable=False,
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

    profile: Mapped["Profile"] = relationship(
        back_populates="department_memberships",
        lazy="raise",
    )
    department: Mapped["Department"] = relationship(
        lazy="raise",
    )

    def __repr__(self) -> str:
        return (
            f"DepartmentMembership(id={self.id!r}, "
            f"department_id={self.department_id!r}, "
            f"department_role={self.department_role!r}, "
            f"is_active={self.is_active!r})"
        )
