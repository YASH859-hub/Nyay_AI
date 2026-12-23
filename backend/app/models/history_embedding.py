from __future__ import annotations

import datetime
import uuid
from typing import TYPE_CHECKING

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ..database.base import Base

if TYPE_CHECKING:
    from .history import HistoricalGrievance


class HistoricalGrievanceEmbedding(Base):
    """Vector storage row for a sanitized historical grievance passage."""

    __tablename__ = "grievance_history_embeddings"
    __table_args__ = (
        UniqueConstraint(
            "grievance_id",
            "embedding_model",
            "model_version",
            "preprocessing_version",
            name="grievance_history_embeddings_contract_key",
        ),
        CheckConstraint(
            "embedding_dimension = 768",
            name="grievance_history_embeddings_dimension_check",
        ),
        CheckConstraint(
            "btrim(embedding_model) <> '' AND embedding_model = btrim(embedding_model)",
            name="grievance_history_embeddings_model_check",
        ),
        CheckConstraint(
            "btrim(model_version) <> '' AND model_version = btrim(model_version)",
            name="grievance_history_embeddings_model_version_check",
        ),
        CheckConstraint(
            "btrim(preprocessing_version) <> '' "
            "AND preprocessing_version = btrim(preprocessing_version)",
            name="grievance_history_embeddings_preprocessing_version_check",
        ),
        CheckConstraint(
            "content_hash ~ '^[0-9a-f]{64}$'",
            name="grievance_history_embeddings_content_hash_check",
        ),
        Index(
            "grievance_history_embeddings_contract_lookup_idx",
            "embedding_model",
            "model_version",
            "preprocessing_version",
            "grievance_id",
        ),
        {"schema": "app"},
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    grievance_id: Mapped[str] = mapped_column(
        Text,
        ForeignKey(
            "app.mock_grievance_history.grievance_id",
            ondelete="RESTRICT",
            onupdate="NO ACTION",
            name="grievance_history_embeddings_grievance_id_fkey",
        ),
        nullable=False,
    )
    embedding: Mapped[list[float]] = mapped_column(
        Vector(768),
        nullable=False,
        deferred=True,
    )
    embedding_model: Mapped[str] = mapped_column(Text, nullable=False)
    model_version: Mapped[str] = mapped_column(Text, nullable=False)
    preprocessing_version: Mapped[str] = mapped_column(Text, nullable=False)
    embedding_dimension: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default=text("768"),
    )
    content_hash: Mapped[str] = mapped_column(Text, nullable=False)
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

    grievance: Mapped["HistoricalGrievance"] = relationship(lazy="raise")

    def __repr__(self) -> str:
        return (
            "HistoricalGrievanceEmbedding("
            f"grievance_id={self.grievance_id!r}, "
            f"embedding_model={self.embedding_model!r}, "
            f"model_version={self.model_version!r}, "
            f"preprocessing_version={self.preprocessing_version!r}"
            ")"
        )
