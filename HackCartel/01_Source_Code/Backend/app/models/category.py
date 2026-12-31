from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import Boolean, CheckConstraint, ForeignKey, Integer, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ..database.base import Base

if TYPE_CHECKING:
    from .department import Department
    from .history import HistoricalGrievance


class GrievanceCategory(Base):
    """Authoritative synthetic policy and routing metadata for a grievance category."""

    __tablename__ = "grievance_category_master"
    __table_args__ = (
        CheckConstraint(
            "sla_days > 0",
            name="grievance_category_master_sla_days_check",
        ),
        {"schema": "app"},
    )

    category_id: Mapped[str] = mapped_column(Text, primary_key=True)
    category: Mapped[str] = mapped_column(Text, nullable=False)
    subcategory: Mapped[str] = mapped_column(Text, nullable=False)
    responsible_department_id: Mapped[str] = mapped_column(
        Text,
        ForeignKey(
            "app.department_directory.department_id",
            ondelete="NO ACTION",
            onupdate="NO ACTION",
        ),
        nullable=False,
    )
    responsible_department: Mapped[str] = mapped_column(Text, nullable=False)
    default_assignee: Mapped[str] = mapped_column(Text, nullable=False)
    sla_days: Mapped[int] = mapped_column(Integer, nullable=False)
    sensitive: Mapped[bool] = mapped_column(Boolean, nullable=False)
    identity_hiding: Mapped[bool] = mapped_column(Boolean, nullable=False)
    default_priority: Mapped[str] = mapped_column(Text, nullable=False)
    auto_resolution_allowed: Mapped[bool] = mapped_column(Boolean, nullable=False)
    policy_note: Mapped[str] = mapped_column(Text, nullable=False)

    department: Mapped["Department"] = relationship(
        back_populates="categories",
        lazy="raise",
    )
    historical_grievances: Mapped[list["HistoricalGrievance"]] = relationship(
        back_populates="category_master",
        lazy="raise",
    )

    def __repr__(self) -> str:
        return f"GrievanceCategory(category_id={self.category_id!r})"
