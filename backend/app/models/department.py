from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import Boolean, CheckConstraint, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ..database.base import Base

if TYPE_CHECKING:
    from .category import GrievanceCategory
    from .history import HistoricalGrievance


class Department(Base):
    """Synthetic department reference data; contact fields are placeholders."""

    __tablename__ = "department_directory"
    __table_args__ = (
        CheckConstraint(
            "is_real_contact = false",
            name="department_directory_is_real_contact_check",
        ),
        {"schema": "app"},
    )

    department_id: Mapped[str] = mapped_column(Text, primary_key=True)
    department_name: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    service_scope: Mapped[str] = mapped_column(Text, nullable=False)
    jurisdiction_type: Mapped[str] = mapped_column(Text, nullable=False)
    jurisdiction_mapping: Mapped[str] = mapped_column(Text, nullable=False)
    contact_email_demo: Mapped[str | None] = mapped_column(Text, nullable=True)
    contact_channel: Mapped[str | None] = mapped_column(Text, nullable=True)
    mock_webhook_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_real_contact: Mapped[bool] = mapped_column(Boolean, nullable=False)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    categories: Mapped[list["GrievanceCategory"]] = relationship(
        back_populates="department",
        lazy="raise",
    )
    historical_grievances: Mapped[list["HistoricalGrievance"]] = relationship(
        back_populates="department",
        lazy="raise",
    )

    def __repr__(self) -> str:
        return f"Department(department_id={self.department_id!r})"
