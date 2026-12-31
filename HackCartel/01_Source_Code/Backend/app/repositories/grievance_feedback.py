from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session, aliased

from ..models.department_membership import DepartmentMembership
from ..models.grievance import Grievance
from ..models.grievance_event import GrievanceEvent
from ..models.grievance_feedback import (
    GrievanceFeedback,
    GrievanceFeedbackRequest,
    GrievanceReopening,
)
from ..models.grievance_workflow import GrievanceAssignment, GrievanceResolution
from ..models.profile import Profile
from ._support import one_or_none
from .grievance_workflow import ResolutionProjectionRow
from .pagination import (
    PaginatedResult,
    PaginationRequest,
    RepositoryIntegrityError,
    RepositoryValidationError,
    execute_projected_page,
    translate_sqlalchemy_error,
)


@dataclass(frozen=True, slots=True)
class FeedbackProjectionRow:
    id: UUID
    grievance_id: UUID
    resolution_id: UUID
    resolution_cycle: int
    citizen_id: UUID
    decision: str
    confirmation_comment: str | None
    dispute_reason: str | None
    satisfaction_rating: int | None
    previous_status: str
    resulting_status: str
    resulting_version: int
    created_at: datetime

    def __repr__(self) -> str:
        return (
            f"FeedbackProjectionRow(id={self.id!r}, grievance_id={self.grievance_id!r}, "
            f"resolution_cycle={self.resolution_cycle!r}, decision={self.decision!r})"
        )

    __str__ = __repr__


@dataclass(frozen=True, slots=True)
class ReopeningProjectionRow:
    id: UUID
    grievance_id: UUID
    resolution_id: UUID
    resolution_cycle: int
    citizen_id: UUID
    related_feedback_id: UUID
    reopening_source: str
    reopen_reason: str | None
    previous_status: str
    resulting_status: str
    resulting_version: int
    reopened_at: datetime

    def __repr__(self) -> str:
        return (
            f"ReopeningProjectionRow(id={self.id!r}, grievance_id={self.grievance_id!r}, "
            f"resolution_cycle={self.resolution_cycle!r}, source={self.reopening_source!r})"
        )

    __str__ = __repr__


def _to_feedback_projection(row) -> FeedbackProjectionRow:
    return FeedbackProjectionRow(
        id=row[0],
        grievance_id=row[1],
        resolution_id=row[2],
        resolution_cycle=int(row[3]),
        citizen_id=row[4],
        decision=row[5],
        confirmation_comment=row[6],
        dispute_reason=row[7],
        satisfaction_rating=int(row[8]) if row[8] is not None else None,
        previous_status=row[9],
        resulting_status=row[10],
        resulting_version=int(row[11]),
        created_at=row[12],
    )


def _to_reopening_projection(row) -> ReopeningProjectionRow:
    return ReopeningProjectionRow(
        id=row[0],
        grievance_id=row[1],
        resolution_id=row[2],
        resolution_cycle=int(row[3]),
        citizen_id=row[4],
        related_feedback_id=row[5],
        reopening_source=row[6],
        reopen_reason=row[7],
        previous_status=row[8],
        resulting_status=row[9],
        resulting_version=int(row[10]),
        reopened_at=row[11],
    )


class GrievanceFeedbackRepository:
    """Repository managing citizen confirmation, dispute, reopening, and cycle history."""

    def __init__(self, session: Session) -> None:
        self._session = session

    @property
    def session(self) -> Session:
        return self._session

    def feedback_tables_present(self) -> bool:
        """Return True iff all three Migration 008 feedback tables exist in the bound DB."""
        bind = self._session.get_bind()
        dialect_name = bind.dialect.name if bind is not None else ""
        try:
            with self._session.no_autoflush:
                if dialect_name == "postgresql":
                    row = self._session.execute(
                        text(
                            "SELECT "
                            "pg_catalog.to_regclass('app.grievance_feedback') IS NOT NULL "
                            "AND pg_catalog.to_regclass('app.grievance_reopenings') IS NOT NULL "
                            "AND pg_catalog.to_regclass('app.grievance_feedback_requests') IS NOT NULL"
                        )
                    ).scalar_one()
                    return bool(row)
                count = self._session.execute(
                    text(
                        "SELECT COUNT(*) FROM sqlite_master "
                        "WHERE type = 'table' "
                        "AND name IN ("
                        "'grievance_feedback', "
                        "'grievance_reopenings', "
                        "'grievance_feedback_requests'"
                        ")"
                    )
                ).scalar_one()
                return int(count or 0) == 3
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None

    # ------------------------------------------------------------------
    # Row-level locks in deterministic Phase 5B/5C parent-to-child order:
    #   1. app.grievances (FOR UPDATE)
    #   2. app.profiles (FOR UPDATE)
    #   3. app.grievance_assignments (FOR UPDATE)
    #   4. app.grievance_resolutions (FOR UPDATE)
    #   5. app.grievance_feedback (FOR UPDATE)
    #   6. app.grievance_reopenings (FOR UPDATE)
    # ------------------------------------------------------------------

    def lock_grievance_for_citizen_update(
        self,
        citizen_id: UUID,
        grievance_id: UUID,
    ) -> Grievance | None:
        if not isinstance(citizen_id, UUID) or not isinstance(grievance_id, UUID):
            raise RepositoryValidationError("citizen_id and grievance_id must be UUIDs.")
        stmt = (
            select(Grievance)
            .where(Grievance.id == grievance_id, Grievance.citizen_id == citizen_id)
            .with_for_update()
            .limit(1)
        )
        return one_or_none(self._session, stmt)

    def lock_citizen_profile_for_update(self, citizen_id: UUID) -> Profile | None:
        if not isinstance(citizen_id, UUID):
            raise RepositoryValidationError("citizen_id must be a UUID.")
        stmt = select(Profile).where(Profile.id == citizen_id).with_for_update().limit(1)
        return one_or_none(self._session, stmt)

    def has_active_assignment_for_update(self, grievance_id: UUID) -> bool:
        if not isinstance(grievance_id, UUID):
            raise RepositoryValidationError("grievance_id must be a UUID.")
        stmt = (
            select(GrievanceAssignment)
            .where(
                GrievanceAssignment.grievance_id == grievance_id,
                GrievanceAssignment.is_active.is_(True),
            )
            .with_for_update()
            .limit(1)
        )
        return one_or_none(self._session, stmt) is not None

    def lock_latest_resolution_for_update(
        self,
        grievance_id: UUID,
    ) -> GrievanceResolution | None:
        if not isinstance(grievance_id, UUID):
            raise RepositoryValidationError("grievance_id must be a UUID.")
        stmt = (
            select(GrievanceResolution)
            .where(GrievanceResolution.grievance_id == grievance_id)
            .order_by(GrievanceResolution.resolution_cycle.desc(), GrievanceResolution.id.desc())
            .with_for_update()
            .limit(1)
        )
        return one_or_none(self._session, stmt)

    def lock_feedback_for_resolution(
        self,
        resolution_id: UUID,
    ) -> GrievanceFeedback | None:
        if not isinstance(resolution_id, UUID):
            raise RepositoryValidationError("resolution_id must be a UUID.")
        stmt = (
            select(GrievanceFeedback)
            .where(GrievanceFeedback.resolution_id == resolution_id)
            .with_for_update()
            .limit(1)
        )
        return one_or_none(self._session, stmt)

    def lock_reopening_for_resolution(
        self,
        resolution_id: UUID,
    ) -> GrievanceReopening | None:
        if not isinstance(resolution_id, UUID):
            raise RepositoryValidationError("resolution_id must be a UUID.")
        stmt = (
            select(GrievanceReopening)
            .where(GrievanceReopening.resolution_id == resolution_id)
            .with_for_update()
            .limit(1)
        )
        return one_or_none(self._session, stmt)

    def get_feedback_request_by_idempotency_key(
        self,
        *,
        actor_user_id: UUID,
        grievance_id: UUID,
        action_type: str,
        idempotency_key: UUID,
    ) -> GrievanceFeedbackRequest | None:
        stmt = (
            select(GrievanceFeedbackRequest)
            .where(
                GrievanceFeedbackRequest.actor_user_id == actor_user_id,
                GrievanceFeedbackRequest.grievance_id == grievance_id,
                GrievanceFeedbackRequest.action_type == action_type,
                GrievanceFeedbackRequest.idempotency_key == idempotency_key,
            )
            .limit(1)
        )
        return one_or_none(self._session, stmt)

    # ------------------------------------------------------------------
    # Read Projections
    # ------------------------------------------------------------------

    def _feedback_select(self):
        return select(
            GrievanceFeedback.id,
            GrievanceFeedback.grievance_id,
            GrievanceFeedback.resolution_id,
            GrievanceFeedback.resolution_cycle,
            GrievanceFeedback.citizen_id,
            GrievanceFeedback.decision,
            GrievanceFeedback.confirmation_comment,
            GrievanceFeedback.dispute_reason,
            GrievanceFeedback.satisfaction_rating,
            GrievanceFeedback.previous_status,
            GrievanceFeedback.resulting_status,
            GrievanceFeedback.resulting_version,
            GrievanceFeedback.created_at,
        )

    def _reopening_select(self):
        return select(
            GrievanceReopening.id,
            GrievanceReopening.grievance_id,
            GrievanceReopening.resolution_id,
            GrievanceReopening.resolution_cycle,
            GrievanceReopening.citizen_id,
            GrievanceReopening.related_feedback_id,
            GrievanceReopening.reopening_source,
            GrievanceReopening.reopen_reason,
            GrievanceReopening.previous_status,
            GrievanceReopening.resulting_status,
            GrievanceReopening.resulting_version,
            GrievanceReopening.reopened_at,
        )

    def get_feedback_by_id(self, feedback_id: UUID) -> FeedbackProjectionRow | None:
        if not isinstance(feedback_id, UUID):
            raise RepositoryValidationError("feedback_id must be a UUID.")
        try:
            with self._session.no_autoflush:
                row = self._session.execute(
                    self._feedback_select().where(GrievanceFeedback.id == feedback_id).limit(1)
                ).first()
                return _to_feedback_projection(row) if row is not None else None
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None

    def get_reopening_by_id(self, reopening_id: UUID) -> ReopeningProjectionRow | None:
        if not isinstance(reopening_id, UUID):
            raise RepositoryValidationError("reopening_id must be a UUID.")
        try:
            with self._session.no_autoflush:
                row = self._session.execute(
                    self._reopening_select().where(GrievanceReopening.id == reopening_id).limit(1)
                ).first()
                return _to_reopening_projection(row) if row is not None else None
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None

    def get_feedback_for_resolution(
        self,
        resolution_id: UUID,
    ) -> FeedbackProjectionRow | None:
        if not isinstance(resolution_id, UUID):
            raise RepositoryValidationError("resolution_id must be a UUID.")
        try:
            with self._session.no_autoflush:
                row = self._session.execute(
                    self._feedback_select()
                    .where(GrievanceFeedback.resolution_id == resolution_id)
                    .limit(1)
                ).first()
                return _to_feedback_projection(row) if row is not None else None
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None

    def get_reopening_for_resolution(
        self,
        resolution_id: UUID,
    ) -> ReopeningProjectionRow | None:
        if not isinstance(resolution_id, UUID):
            raise RepositoryValidationError("resolution_id must be a UUID.")
        try:
            with self._session.no_autoflush:
                row = self._session.execute(
                    self._reopening_select()
                    .where(GrievanceReopening.resolution_id == resolution_id)
                    .limit(1)
                ).first()
                return _to_reopening_projection(row) if row is not None else None
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None

    def get_latest_feedback_for_grievance(
        self,
        grievance_id: UUID,
    ) -> FeedbackProjectionRow | None:
        if not isinstance(grievance_id, UUID):
            raise RepositoryValidationError("grievance_id must be a UUID.")
        try:
            with self._session.no_autoflush:
                row = self._session.execute(
                    self._feedback_select()
                    .where(GrievanceFeedback.grievance_id == grievance_id)
                    .order_by(
                        GrievanceFeedback.resolution_cycle.desc(),
                        GrievanceFeedback.created_at.desc(),
                        GrievanceFeedback.id.desc(),
                    )
                    .limit(1)
                ).first()
                return _to_feedback_projection(row) if row is not None else None
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None

    def get_latest_reopening_for_grievance(
        self,
        grievance_id: UUID,
    ) -> ReopeningProjectionRow | None:
        if not isinstance(grievance_id, UUID):
            raise RepositoryValidationError("grievance_id must be a UUID.")
        try:
            with self._session.no_autoflush:
                row = self._session.execute(
                    self._reopening_select()
                    .where(GrievanceReopening.grievance_id == grievance_id)
                    .order_by(
                        GrievanceReopening.resolution_cycle.desc(),
                        GrievanceReopening.reopened_at.desc(),
                        GrievanceReopening.id.desc(),
                    )
                    .limit(1)
                ).first()
                return _to_reopening_projection(row) if row is not None else None
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None

    def count_reopenings_for_grievance(self, grievance_id: UUID) -> int:
        if not isinstance(grievance_id, UUID):
            raise RepositoryValidationError("grievance_id must be a UUID.")
        try:
            with self._session.no_autoflush:
                cnt = self._session.execute(
                    select(func.count(GrievanceReopening.id)).where(
                        GrievanceReopening.grievance_id == grievance_id
                    )
                ).scalar_one()
                return int(cnt or 0)
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None

    def _resolution_select(self):
        mem_alias = aliased(DepartmentMembership)
        prof_alias = aliased(Profile)
        return (
            select(
                GrievanceResolution.id,
                GrievanceResolution.grievance_id,
                GrievanceResolution.assignment_id,
                GrievanceResolution.resolved_by_membership_id,
                prof_alias.display_name,
                GrievanceResolution.department_id,
                GrievanceResolution.resolution_cycle,
                GrievanceResolution.public_resolution_summary,
                GrievanceResolution.internal_resolution_notes,
                GrievanceResolution.resolved_at,
            )
            .join(mem_alias, mem_alias.id == GrievanceResolution.resolved_by_membership_id)
            .join(prof_alias, prof_alias.id == mem_alias.user_id)
        )

    @staticmethod
    def _to_resolution_projection(row) -> ResolutionProjectionRow:
        return ResolutionProjectionRow(
            id=row[0],
            grievance_id=row[1],
            assignment_id=row[2],
            resolved_by_membership_id=row[3],
            resolved_by_display_name=row[4],
            department_id=row[5],
            resolution_cycle=int(row[6]),
            public_resolution_summary=row[7],
            internal_resolution_notes=row[8],
            resolved_at=row[9],
        )

    def get_resolution_by_id(
        self,
        resolution_id: UUID,
    ) -> ResolutionProjectionRow | None:
        if not isinstance(resolution_id, UUID):
            raise RepositoryValidationError("resolution_id must be a UUID.")
        try:
            with self._session.no_autoflush:
                row = self._session.execute(
                    self._resolution_select()
                    .where(GrievanceResolution.id == resolution_id)
                    .limit(1)
                ).first()
                return self._to_resolution_projection(row) if row is not None else None
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None

    def get_latest_resolution_projection(
        self,
        grievance_id: UUID,
    ) -> ResolutionProjectionRow | None:
        if not isinstance(grievance_id, UUID):
            raise RepositoryValidationError("grievance_id must be a UUID.")
        try:
            with self._session.no_autoflush:
                row = self._session.execute(
                    self._resolution_select()
                    .where(GrievanceResolution.grievance_id == grievance_id)
                    .order_by(
                        GrievanceResolution.resolution_cycle.desc(),
                        GrievanceResolution.id.desc(),
                    )
                    .limit(1)
                ).first()
                return self._to_resolution_projection(row) if row is not None else None
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None

    def list_feedback_for_resolutions(
        self,
        resolution_ids: Sequence[UUID],
    ) -> dict[UUID, FeedbackProjectionRow]:
        if not resolution_ids:
            return {}
        for rid in resolution_ids:
            if not isinstance(rid, UUID):
                raise RepositoryValidationError("resolution_ids must contain UUIDs.")
        try:
            with self._session.no_autoflush:
                rows = self._session.execute(
                    self._feedback_select().where(
                        GrievanceFeedback.resolution_id.in_(tuple(resolution_ids))
                    )
                ).all()
                return {row[2]: _to_feedback_projection(row) for row in rows}
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None

    def list_reopenings_for_resolutions(
        self,
        resolution_ids: Sequence[UUID],
    ) -> dict[UUID, ReopeningProjectionRow]:
        if not resolution_ids:
            return {}
        for rid in resolution_ids:
            if not isinstance(rid, UUID):
                raise RepositoryValidationError("resolution_ids must contain UUIDs.")
        try:
            with self._session.no_autoflush:
                rows = self._session.execute(
                    self._reopening_select().where(
                        GrievanceReopening.resolution_id.in_(tuple(resolution_ids))
                    )
                ).all()
                return {row[2]: _to_reopening_projection(row) for row in rows}
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None

    def list_resolutions_for_grievance(
        self,
        grievance_id: UUID,
        *,
        pagination: PaginationRequest | None = None,
    ) -> PaginatedResult[ResolutionProjectionRow]:
        if not isinstance(grievance_id, UUID):
            raise RepositoryValidationError("grievance_id must be a UUID.")
        req = pagination or PaginationRequest()
        stmt = (
            self._resolution_select()
            .where(GrievanceResolution.grievance_id == grievance_id)
            .order_by(GrievanceResolution.resolution_cycle.asc(), GrievanceResolution.id.asc())
        )
        count_stmt = (
            select(func.count())
            .select_from(GrievanceResolution)
            .where(GrievanceResolution.grievance_id == grievance_id)
        )
        return execute_projected_page(
            self._session,
            stmt,
            count_stmt,
            req,
            lambda id_, gid, assignment_id, resolved_by_membership_id, resolved_by_display_name, department_id, resolution_cycle, public_resolution_summary, internal_resolution_notes, resolved_at: ResolutionProjectionRow(
                id=id_,
                grievance_id=gid,
                assignment_id=assignment_id,
                resolved_by_membership_id=resolved_by_membership_id,
                resolved_by_display_name=resolved_by_display_name,
                department_id=department_id,
                resolution_cycle=int(resolution_cycle),
                public_resolution_summary=public_resolution_summary,
                internal_resolution_notes=internal_resolution_notes,
                resolved_at=resolved_at,
            ),
        )

    def list_feedback_for_grievance(
        self,
        grievance_id: UUID,
    ) -> list[FeedbackProjectionRow]:
        if not isinstance(grievance_id, UUID):
            raise RepositoryValidationError("grievance_id must be a UUID.")
        try:
            with self._session.no_autoflush:
                rows = self._session.execute(
                    self._feedback_select()
                    .where(GrievanceFeedback.grievance_id == grievance_id)
                    .order_by(
                        GrievanceFeedback.resolution_cycle.asc(),
                        GrievanceFeedback.created_at.asc(),
                        GrievanceFeedback.id.asc(),
                    )
                ).all()
                return [_to_feedback_projection(r) for r in rows]
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None

    def list_reopenings_for_grievance(
        self,
        grievance_id: UUID,
    ) -> list[ReopeningProjectionRow]:
        if not isinstance(grievance_id, UUID):
            raise RepositoryValidationError("grievance_id must be a UUID.")
        try:
            with self._session.no_autoflush:
                rows = self._session.execute(
                    self._reopening_select()
                    .where(GrievanceReopening.grievance_id == grievance_id)
                    .order_by(
                        GrievanceReopening.resolution_cycle.asc(),
                        GrievanceReopening.reopened_at.asc(),
                        GrievanceReopening.id.asc(),
                    )
                ).all()
                return [_to_reopening_projection(r) for r in rows]
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None

    def get_next_event_sequence(self, grievance_id: UUID) -> int:
        try:
            with self._session.no_autoflush:
                max_seq = self._session.execute(
                    select(func.coalesce(func.max(GrievanceEvent.event_sequence), 0))
                    .where(GrievanceEvent.grievance_id == grievance_id)
                ).scalar_one()
                return int(max_seq or 0) + 1
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None

    def add_and_flush(self, model: object) -> None:
        try:
            self._session.add(model)
            self._session.flush()
        except IntegrityError as exc:
            raise RepositoryIntegrityError(
                "Feedback persistence violates database integrity constraints."
            ) from exc
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None

    def flush(self) -> None:
        try:
            self._session.flush()
        except IntegrityError as exc:
            raise RepositoryIntegrityError(
                "Feedback persistence violates database integrity constraints."
            ) from exc
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None

    def commit(self) -> None:
        try:
            self._session.commit()
        except IntegrityError as exc:
            raise RepositoryIntegrityError(
                "Feedback commit violates database integrity constraints."
            ) from exc
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None

    def rollback(self) -> None:
        try:
            self._session.rollback()
        except SQLAlchemyError:
            pass


__all__ = [
    "FeedbackProjectionRow",
    "GrievanceFeedbackRepository",
    "ReopeningProjectionRow",
]
