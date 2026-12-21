from __future__ import annotations

import datetime
from typing import TYPE_CHECKING

from sqlalchemy import Boolean, CheckConstraint, Date, ForeignKey, Index, Integer, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ..database.base import Base

if TYPE_CHECKING:
    from .category import GrievanceCategory
    from .department import Department
    from .taluka import Taluka


class HistoricalGrievance(Base):
    """Synthetic historical grievance record with no public serialization helpers."""

    __tablename__ = "mock_grievance_history"
    __table_args__ = (
        CheckConstraint(
            "resolution_date IS NULL OR resolution_date >= submission_date",
            name="mock_grievance_history_check",
        ),
        CheckConstraint(
            "data_origin = 'SYNTHETIC_DEMO'",
            name="mock_grievance_history_data_origin_check",
        ),
        CheckConstraint(
            "sla_days > 0",
            name="mock_grievance_history_sla_days_check",
        ),
        Index("history_category_date", "category_id", "resolution_date"),
        Index("history_department", "department_id"),
        {"schema": "app"},
    )

    grievance_id: Mapped[str] = mapped_column(Text, primary_key=True)
    complaint_text: Mapped[str] = mapped_column(Text, nullable=False)
    category_id: Mapped[str] = mapped_column(
        Text,
        ForeignKey(
            "app.grievance_category_master.category_id",
            ondelete="NO ACTION",
            onupdate="NO ACTION",
        ),
        nullable=False,
    )
    category: Mapped[str] = mapped_column(Text, nullable=False)
    subcategory: Mapped[str] = mapped_column(Text, nullable=False)
    department_id: Mapped[str] = mapped_column(
        Text,
        ForeignKey(
            "app.department_directory.department_id",
            ondelete="NO ACTION",
            onupdate="NO ACTION",
        ),
        nullable=False,
    )
    broad_location_taluka: Mapped[str] = mapped_column(
        Text,
        ForeignKey(
            "app.talukas.name",
            ondelete="NO ACTION",
            onupdate="NO ACTION",
        ),
        nullable=False,
    )
    broad_location_locality: Mapped[str | None] = mapped_column(Text, nullable=True)
    submission_date: Mapped[datetime.date] = mapped_column(Date, nullable=False)
    resolution_date: Mapped[datetime.date | None] = mapped_column(Date, nullable=True)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    resolution_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    citizen_feedback: Mapped[str | None] = mapped_column(Text, nullable=True)
    priority: Mapped[str] = mapped_column(Text, nullable=False)
    sla_days: Mapped[int] = mapped_column(Integer, nullable=False)
    sensitive: Mapped[bool] = mapped_column(Boolean, nullable=False)
    identity_hiding: Mapped[bool] = mapped_column(Boolean, nullable=False)
    resolution_actor: Mapped[str | None] = mapped_column(Text, nullable=True)
    ai_auto_closed: Mapped[bool] = mapped_column(Boolean, nullable=False)
    data_origin: Mapped[str] = mapped_column(Text, nullable=False)

    category_master: Mapped["GrievanceCategory"] = relationship(
        back_populates="historical_grievances",
        lazy="raise",
    )
    department: Mapped["Department"] = relationship(
        back_populates="historical_grievances",
        lazy="raise",
    )
    taluka: Mapped["Taluka"] = relationship(
        back_populates="historical_grievances",
        lazy="raise",
    )

    def __repr__(self) -> str:
        return f"HistoricalGrievance(grievance_id={self.grievance_id!r})"
