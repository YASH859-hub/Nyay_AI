"""PostgreSQL repository layer for Phase 6.3 grievance evidence attachments & audit logs."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from uuid import UUID

from sqlalchemy import and_, func, or_, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from ..models.grievance import Grievance
from ..models.grievance_attachment import GrievanceAttachment, GrievanceAttachmentAudit
from ..models.grievance_feedback import GrievanceFeedback, GrievanceReopening
from ..models.grievance_workflow import GrievanceAssignment, GrievanceResolution
from ._support import one_or_none
from .pagination import (
    PaginatedResult,
    PaginationRequest,
    execute_page,
    translate_sqlalchemy_error,
)

ACTIVE_QUOTA_STATUSES = ("PENDING", "READY", "LINKED")
CLEANUP_CANDIDATE_STATUSES = ("PENDING", "FAILED", "EXPIRED", "DELETE_PENDING")
QUARANTINED_FAILURE_CODES = ("STORAGE_OBJECT_INTEGRITY_MISMATCH",)


class EvidenceRepository:
    """SQLAlchemy 2.0 repository operating strictly inside caller-managed transactions."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def get_by_id(self, attachment_id: UUID) -> GrievanceAttachment | None:
        try:
            stmt = select(GrievanceAttachment).where(GrievanceAttachment.id == attachment_id)
            return one_or_none(self._session, stmt)
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None

    def get_by_id_for_update(self, attachment_id: UUID) -> GrievanceAttachment | None:
        try:
            stmt = (
                select(GrievanceAttachment)
                .where(GrievanceAttachment.id == attachment_id)
                .with_for_update()
            )
            return one_or_none(self._session, stmt)
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None

    def get_by_idempotency_key(
        self,
        *,
        uploaded_by: UUID,
        idempotency_key: UUID,
    ) -> GrievanceAttachment | None:
        try:
            stmt = (
                select(GrievanceAttachment)
                .where(
                    and_(
                        GrievanceAttachment.uploaded_by == uploaded_by,
                        GrievanceAttachment.idempotency_key == idempotency_key,
                    )
                )
                .with_for_update()
            )
            return one_or_none(self._session, stmt)
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None

    def find_active_duplicate(
        self,
        *,
        grievance_id: UUID,
        evidence_type: str,
        assignment_id: UUID | None,
        resolution_id: UUID | None,
        content_sha256: str,
        exclude_attachment_id: UUID | None = None,
    ) -> GrievanceAttachment | None:
        try:
            conditions = [
                GrievanceAttachment.grievance_id == grievance_id,
                GrievanceAttachment.evidence_type == evidence_type,
                GrievanceAttachment.content_sha256 == content_sha256,
                GrievanceAttachment.upload_status.in_(ACTIVE_QUOTA_STATUSES),
            ]
            if exclude_attachment_id is not None:
                conditions.append(GrievanceAttachment.id != exclude_attachment_id)
            if assignment_id is not None:
                conditions.append(GrievanceAttachment.assignment_id == assignment_id)
            else:
                conditions.append(GrievanceAttachment.assignment_id.is_(None))
            if resolution_id is not None:
                conditions.append(GrievanceAttachment.resolution_id == resolution_id)
            else:
                conditions.append(GrievanceAttachment.resolution_id.is_(None))

            stmt = select(GrievanceAttachment).where(and_(*conditions))
            return one_or_none(self._session, stmt)
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None

    def count_active_for_scope(
        self,
        *,
        grievance_id: UUID,
        evidence_type: str,
        assignment_id: UUID | None = None,
        resolution_id: UUID | None = None,
        exclude_attachment_id: UUID | None = None,
    ) -> int:
        try:
            conditions = [
                GrievanceAttachment.grievance_id == grievance_id,
                GrievanceAttachment.evidence_type == evidence_type,
                GrievanceAttachment.upload_status.in_(ACTIVE_QUOTA_STATUSES),
            ]
            if exclude_attachment_id is not None:
                conditions.append(GrievanceAttachment.id != exclude_attachment_id)
            if assignment_id is not None:
                conditions.append(GrievanceAttachment.assignment_id == assignment_id)
            if resolution_id is not None:
                conditions.append(GrievanceAttachment.resolution_id == resolution_id)
            stmt = select(func.count(GrievanceAttachment.id)).where(and_(*conditions))
            return int(self._session.scalar(stmt) or 0)
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None

    def list_by_ids_for_update(self, attachment_ids: Sequence[UUID]) -> list[GrievanceAttachment]:
        if not attachment_ids:
            return []
        try:
            stmt = (
                select(GrievanceAttachment)
                .where(GrievanceAttachment.id.in_(list(attachment_ids)))
                .order_by(GrievanceAttachment.id.asc())
                .with_for_update()
            )
            return list(self._session.scalars(stmt).all())
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None

    def list_for_grievance(
        self,
        grievance_id: UUID,
        *,
        pagination: PaginationRequest,
        evidence_type: str | None = None,
        resolution_id: UUID | None = None,
        uploader_id: UUID | None = None,
        include_uploader_ready: bool = False,
    ) -> PaginatedResult[GrievanceAttachment]:
        conditions = [GrievanceAttachment.grievance_id == grievance_id]
        if evidence_type is not None:
            conditions.append(GrievanceAttachment.evidence_type == evidence_type)
        if resolution_id is not None:
            conditions.append(GrievanceAttachment.resolution_id == resolution_id)

        if include_uploader_ready and uploader_id is not None:
            conditions.append(
                or_(
                    GrievanceAttachment.upload_status == "LINKED",
                    and_(
                        GrievanceAttachment.upload_status == "READY",
                        GrievanceAttachment.uploaded_by == uploader_id,
                    ),
                )
            )
        else:
            conditions.append(GrievanceAttachment.upload_status == "LINKED")

        base_stmt = (
            select(GrievanceAttachment)
            .where(and_(*conditions))
            .order_by(GrievanceAttachment.created_at.asc(), GrievanceAttachment.id.asc())
        )
        count_stmt = select(func.count(GrievanceAttachment.id)).where(and_(*conditions))
        return execute_page(
            self._session,
            base_stmt,
            count_stmt,
            pagination,
        )

    def list_linked_for_comparison(
        self,
        grievance_id: UUID,
    ) -> list[GrievanceAttachment]:
        try:
            stmt = (
                select(GrievanceAttachment)
                .where(
                    and_(
                        GrievanceAttachment.grievance_id == grievance_id,
                        GrievanceAttachment.upload_status == "LINKED",
                    )
                )
                .order_by(GrievanceAttachment.created_at.asc(), GrievanceAttachment.id.asc())
            )
            return list(self._session.scalars(stmt).all())
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None

    def list_resolutions_for_grievance(self, grievance_id: UUID) -> list[GrievanceResolution]:
        try:
            stmt = (
                select(GrievanceResolution)
                .where(GrievanceResolution.grievance_id == grievance_id)
                .order_by(GrievanceResolution.resolution_cycle.asc(), GrievanceResolution.id.asc())
            )
            return list(self._session.scalars(stmt).all())
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None

    def has_any_workflow_lock(self, grievance_id: UUID) -> bool:
        try:
            has_asgn = self._session.scalar(
                select(func.count(GrievanceAssignment.id)).where(
                    GrievanceAssignment.grievance_id == grievance_id
                )
            )
            if int(has_asgn or 0) > 0:
                return True
            has_res = self._session.scalar(
                select(func.count(GrievanceResolution.id)).where(
                    GrievanceResolution.grievance_id == grievance_id
                )
            )
            return int(has_res or 0) > 0
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None

    def get_grievance_by_id(self, grievance_id: UUID) -> Grievance | None:
        try:
            stmt = select(Grievance).where(Grievance.id == grievance_id)
            return one_or_none(self._session, stmt)
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None

    def lock_grievance_for_update(self, grievance_id: UUID) -> Grievance | None:
        try:
            stmt = (
                select(Grievance)
                .where(Grievance.id == grievance_id)
                .with_for_update()
            )
            return one_or_none(self._session, stmt)
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None

    def get_active_assignment(self, grievance_id: UUID) -> GrievanceAssignment | None:
        try:
            stmt = select(GrievanceAssignment).where(
                and_(
                    GrievanceAssignment.grievance_id == grievance_id,
                    GrievanceAssignment.is_active.is_(True),
                )
            )
            return one_or_none(self._session, stmt)
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None

    def get_latest_resolution(self, grievance_id: UUID) -> GrievanceResolution | None:
        try:
            stmt = (
                select(GrievanceResolution)
                .where(GrievanceResolution.grievance_id == grievance_id)
                .order_by(GrievanceResolution.resolution_cycle.desc(), GrievanceResolution.id.desc())
                .limit(1)
            )
            return one_or_none(self._session, stmt)
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None

    def get_feedback_for_resolution(self, resolution_id: UUID) -> GrievanceFeedback | None:
        try:
            stmt = select(GrievanceFeedback).where(
                GrievanceFeedback.resolution_id == resolution_id
            )
            return one_or_none(self._session, stmt)
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None

    def get_reopening_for_resolution(self, resolution_id: UUID) -> GrievanceReopening | None:
        try:
            stmt = select(GrievanceReopening).where(
                GrievanceReopening.resolution_id == resolution_id
            )
            return one_or_none(self._session, stmt)
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None

    def list_cleanup_candidates(
        self,
        *,
        expired_before: datetime,
        ready_expired_before: datetime | None = None,
        limit: int = 50,
    ) -> list[GrievanceAttachment]:
        try:
            lease_inactive = or_(
                GrievanceAttachment.processing_lease_expires_at.is_(None),
                GrievanceAttachment.processing_lease_expires_at <= expired_before,
            )
            not_quarantined = or_(
                GrievanceAttachment.failure_code.is_(None),
                GrievanceAttachment.failure_code.notin_(QUARANTINED_FAILURE_CODES),
            )
            clauses = [
                and_(
                    GrievanceAttachment.upload_status.in_(("PENDING", "FAILED")),
                    GrievanceAttachment.pending_expires_at <= expired_before,
                    lease_inactive,
                    not_quarantined,
                ),
                and_(
                    GrievanceAttachment.upload_status.in_(("EXPIRED", "DELETE_PENDING")),
                    lease_inactive,
                    not_quarantined,
                ),
            ]
            if ready_expired_before is not None:
                clauses.append(
                    and_(
                        GrievanceAttachment.upload_status == "READY",
                        GrievanceAttachment.finalized_at.is_not(None),
                        GrievanceAttachment.finalized_at <= ready_expired_before,
                        lease_inactive,
                        not_quarantined,
                        or_(
                            and_(
                                GrievanceAttachment.evidence_type == "OFFICER_RESOLUTION",
                                GrievanceAttachment.resolution_id.is_(None),
                            ),
                            and_(
                                GrievanceAttachment.evidence_type == "CITIZEN_DISPUTE",
                                GrievanceAttachment.feedback_id.is_(None),
                                GrievanceAttachment.reopening_id.is_(None),
                            ),
                            and_(
                                GrievanceAttachment.evidence_type == "CITIZEN_REOPEN",
                                GrievanceAttachment.reopening_id.is_(None),
                            ),
                        ),
                    )
                )
            stmt = (
                select(GrievanceAttachment)
                .where(or_(*clauses))
                .order_by(GrievanceAttachment.pending_expires_at.asc(), GrievanceAttachment.id.asc())
                .limit(limit)
                .with_for_update(skip_locked=True)
            )
            return list(self._session.scalars(stmt).all())
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None

    def count_active_processing_leases(self, *, now: datetime) -> int:
        try:
            stmt = select(func.count(GrievanceAttachment.id)).where(
                and_(
                    GrievanceAttachment.upload_status.in_(
                        ("PENDING", "READY", "FAILED", "EXPIRED", "DELETE_PENDING")
                    ),
                    GrievanceAttachment.processing_lease_expires_at.is_not(None),
                    GrievanceAttachment.processing_lease_expires_at > now,
                )
            )
            return int(self._session.scalar(stmt) or 0)
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None

    def count_quarantined(self) -> int:
        try:
            stmt = select(func.count(GrievanceAttachment.id)).where(
                GrievanceAttachment.failure_code.in_(QUARANTINED_FAILURE_CODES)
            )
            return int(self._session.scalar(stmt) or 0)
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None

    def add_attachment_and_flush(self, attachment: GrievanceAttachment) -> None:
        try:
            self._session.add(attachment)
            self._session.flush()
        except IntegrityError as exc:
            raise translate_sqlalchemy_error(exc) from None
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None

    def add_audit(self, audit: GrievanceAttachmentAudit) -> None:
        try:
            self._session.add(audit)
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None

    def flush(self) -> None:
        try:
            self._session.flush()
        except IntegrityError as exc:
            raise translate_sqlalchemy_error(exc) from None
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None

    def commit(self) -> None:
        try:
            self._session.commit()
        except IntegrityError as exc:
            raise translate_sqlalchemy_error(exc) from None
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None

    def rollback(self) -> None:
        self._session.rollback()
