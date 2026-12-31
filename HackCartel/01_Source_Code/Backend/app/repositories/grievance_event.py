from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import and_, func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from ..models.grievance import Grievance
from ..models.grievance_event import GrievanceEvent
from .pagination import (
    PaginatedResult,
    PaginationRequest,
    RepositoryValidationError,
    execute_projected_page,
    translate_sqlalchemy_error,
)


@dataclass(frozen=True, slots=True)
class GrievanceEventProjectionRow:
    id: UUID
    grievance_id: UUID
    event_sequence: int
    event_type: str
    previous_status: str | None
    new_status: str
    actor_type: str
    occurred_at: datetime
    metadata: dict[str, Any]


def _row_to_event_projection(*values) -> GrievanceEventProjectionRow:
    return GrievanceEventProjectionRow(
        id=values[0],
        grievance_id=values[1],
        event_sequence=values[2],
        event_type=values[3],
        previous_status=values[4],
        new_status=values[5],
        actor_type=values[6],
        occurred_at=values[7],
        metadata=dict(values[8] or {}),
    )


class GrievanceEventRepository:
    """Append-only event repository without implicit commits."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def append_event(
        self,
        *,
        grievance_id: UUID,
        event_type: str,
        previous_status: str | None,
        new_status: str,
        actor_type: str,
        actor_user_id: UUID | None,
        occurred_at: datetime,
        event_sequence: int,
        citizen_visible: bool,
        metadata: dict[str, Any],
    ) -> GrievanceEvent:
        if not isinstance(grievance_id, UUID):
            raise RepositoryValidationError("grievance_id must be a UUID.")
        if event_sequence < 1:
            raise RepositoryValidationError("event_sequence must be >= 1.")
        event = GrievanceEvent(
            grievance_id=grievance_id,
            event_type=event_type,
            previous_status=previous_status,
            new_status=new_status,
            actor_type=actor_type,
            actor_user_id=actor_user_id,
            occurred_at=occurred_at,
            event_sequence=event_sequence,
            citizen_visible=citizen_visible,
            metadata_json=dict(metadata),
        )
        try:
            self._session.add(event)
            self._session.flush()
            return event
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None

    def list_citizen_visible_events(
        self,
        *,
        citizen_id: UUID,
        grievance_id: UUID,
        pagination: PaginationRequest | None = None,
    ) -> PaginatedResult[GrievanceEventProjectionRow]:
        if not isinstance(citizen_id, UUID) or not isinstance(grievance_id, UUID):
            raise RepositoryValidationError("citizen_id and grievance_id must be UUIDs.")
        where_clause = and_(
            GrievanceEvent.grievance_id == grievance_id,
            Grievance.citizen_id == citizen_id,
            GrievanceEvent.citizen_visible.is_(True),
        )
        stmt = (
            select(
                GrievanceEvent.id,
                GrievanceEvent.grievance_id,
                GrievanceEvent.event_sequence,
                GrievanceEvent.event_type,
                GrievanceEvent.previous_status,
                GrievanceEvent.new_status,
                GrievanceEvent.actor_type,
                GrievanceEvent.occurred_at,
                GrievanceEvent.metadata_json,
            )
            .join(Grievance, Grievance.id == GrievanceEvent.grievance_id)
            .where(where_clause)
            .order_by(GrievanceEvent.event_sequence.asc(), GrievanceEvent.id.asc())
        )
        count_stmt = (
            select(func.count())
            .select_from(GrievanceEvent)
            .join(Grievance, Grievance.id == GrievanceEvent.grievance_id)
            .where(where_clause)
        )
        return execute_projected_page(
            self._session,
            stmt,
            count_stmt,
            pagination or PaginationRequest(),
            _row_to_event_projection,
        )
