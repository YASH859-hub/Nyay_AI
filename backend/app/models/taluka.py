from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import CheckConstraint, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ..database.base import Base

if TYPE_CHECKING:
    from .history import HistoricalGrievance


class Taluka(Base):
    """Reference table containing district taluka names."""

    __tablename__ = "talukas"
    __table_args__ = (
        CheckConstraint("length(trim(name)) > 0", name="talukas_name_check"),
        {"schema": "app"},
    )

    name: Mapped[str] = mapped_column(Text, primary_key=True)

    historical_grievances: Mapped[list["HistoricalGrievance"]] = relationship(
        back_populates="taluka",
        lazy="raise",
    )

    def __repr__(self) -> str:
        return f"Taluka(name={self.name!r})"
