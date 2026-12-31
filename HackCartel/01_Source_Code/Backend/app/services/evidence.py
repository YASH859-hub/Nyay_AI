"""Phase 6.3 application service for staged evidence uploads, RBAC, privacy, and cleanup."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
import hashlib
import hmac
import json
from typing import Any, Literal
from uuid import UUID
import uuid

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from ..core.config import Settings, get_settings
from ..core.exceptions import AuthorizationError
from ..intelligence.evidence.assessment import (
    AssessmentStatus,
    Consistency,
    EvidenceAssessment,
    EvidenceImage,
    LinkedEvidenceAssessment,
    assess_linked_evidence_pair,
)
from ..models.grievance import Grievance
from ..models.grievance_attachment import GrievanceAttachment, GrievanceAttachmentAudit
from ..repositories.category import CategoryRepository
from ..repositories.evidence import EvidenceRepository, QUARANTINED_FAILURE_CODES
from ..repositories.grievance import GrievanceRepository
from ..repositories.grievance_workflow import GrievanceWorkflowRepository
from ..repositories.pagination import (
    PaginationRequest,
    RepositoryDatabaseError,
    RepositoryIntegrityError,
    RepositoryUnavailableError,
    RepositoryValidationError,
)
from ..repositories.profile import ProfileRepository
from ..schemas.auth import AuthenticatedUserContext
from ..schemas.common import PaginationParams
from ..schemas.evidence import (
    AiEvidenceItem,
    AttachmentDeleteResponse,
    AttachmentListResponse,
    AttachmentResponse,
    AttachmentUploadStatus,
    EvidenceAccessResponse,
    EvidenceAuditEventType,
    EvidenceComparisonCycleResponse,
    EvidenceComparisonResponse,
    EvidenceType,
    EvidenceVariant,
)
from ..schemas.grievance import GrievanceStatus
from ..schemas.grievance_feedback import CitizenFeedbackDecision
from ..schemas.identity import DepartmentRole, PlatformRole
from ..storage.base import EvidenceStoragePort, generate_opaque_object_keys
from ..storage.exceptions import (
    EvidenceStorageError,
    StorageConfigurationError,
    StorageConflictError,
    StorageObjectNotFoundError,
    StorageUnavailableError,
)
from ._support import repository_pagination
from .authorization import AuthorizationService
from .evidence_image_processing import ProcessedEvidenceImage, normalize_evidence_caption
from .exceptions import (
    DuplicateEvidenceError,
    EvidenceFeatureDisabledError,
    EvidenceForbiddenError,
    EvidenceNotFoundError,
    EvidenceQuotaExceededError,
    EvidenceStorageUnavailableError,
    GrievanceNotFoundError,
    GrievanceUnavailableError,
    GrievanceVersionConflictError,
    IdempotencyConflictError,
    InvalidEvidenceAssociationError,
    InvalidStatusTransitionError,
    SensitiveEvidenceRestrictedError,
    SensitiveWorkflowRestrictedError,
    ServiceDataIntegrityError,
    ServiceValidationError,
)
from .grievance_policy import Clock, effective_privacy_flags, ensure_utc, utc_now
from .grievance_workflow_policy import get_workflow_restriction


@dataclass(frozen=True, slots=True)
class EvidenceUploadResult:
    attachment: AttachmentResponse
    idempotent_replay: bool = False


def compute_attachment_request_fingerprint(
    *,
    grievance_id: UUID,
    evidence_type: EvidenceType,
    source_sha256: str,
    caption: str | None,
    assignment_id: UUID | None,
    resolution_id: UUID | None,
) -> str:
    payload = {
        "assignment_id": str(assignment_id) if assignment_id is not None else None,
        "caption": caption,
        "evidence_type": evidence_type.value,
        "grievance_id": str(grievance_id),
        "resolution_id": str(resolution_id) if resolution_id is not None else None,
        "source_sha256": source_sha256,
    }
    encoded = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def link_prepared_attachments_in_tx(
    session: Session,
    *,
    grievance_id: UUID,
    actor_user_id: UUID,
    actor_role: str,
    evidence_type: EvidenceType,
    attachment_ids: list[UUID],
    assignment_id: UUID | None = None,
    resolution_id: UUID | None = None,
    feedback_id: UUID | None = None,
    reopening_id: UUID | None = None,
    occurred_at: datetime,
    settings: Settings | None = None,
) -> list[UUID]:
    """Atomically validate and link prepared READY attachments inside an active caller transaction."""
    if not attachment_ids:
        return []
    if len(set(attachment_ids)) != len(attachment_ids):
        raise InvalidEvidenceAssociationError("Duplicate attachment IDs are not permitted.")
    cfg = settings or get_settings()
    quota_map = {
        EvidenceType.CITIZEN_INITIAL: cfg.evidence_max_citizen_images,
        EvidenceType.CITIZEN_ADDITIONAL: cfg.evidence_max_additional_images,
        EvidenceType.OFFICER_RESOLUTION: cfg.evidence_max_resolution_images,
        EvidenceType.CITIZEN_DISPUTE: cfg.evidence_max_dispute_images,
        EvidenceType.CITIZEN_REOPEN: cfg.evidence_max_reopen_images,
    }
    max_quota = quota_map[evidence_type]
    if len(attachment_ids) > max_quota:
        raise EvidenceQuotaExceededError(
            f"At most {max_quota} attachments may be linked for {evidence_type.value}."
        )

    ev_repo = EvidenceRepository(session)
    rows = ev_repo.list_by_ids_for_update(attachment_ids)
    by_id = {r.id: r for r in rows}

    linked_ids: list[UUID] = []
    for att_id in attachment_ids:
        att = by_id.get(att_id)
        if att is None:
            raise InvalidEvidenceAssociationError("Referenced evidence attachment was not found.")
        if att.grievance_id != grievance_id:
            raise InvalidEvidenceAssociationError(
                "Referenced evidence attachment belongs to a different grievance."
            )
        if att.evidence_type != evidence_type.value:
            raise InvalidEvidenceAssociationError(
                f"Attachment classification must be {evidence_type.value}."
            )
        if att.uploaded_by != actor_user_id:
            raise InvalidEvidenceAssociationError(
                "Referenced evidence attachment was not uploaded by the acting user."
            )
        if att.upload_status != AttachmentUploadStatus.READY.value:
            raise InvalidEvidenceAssociationError(
                "Referenced evidence attachment is not in READY finalized state."
            )
        if not att.storage_object_written or not att.thumbnail_object_written:
            raise InvalidEvidenceAssociationError(
                "Referenced evidence objects have not been completely stored."
            )
        if evidence_type == EvidenceType.OFFICER_RESOLUTION:
            if assignment_id is None or att.assignment_id != assignment_id or att.resolution_id is not None:
                raise InvalidEvidenceAssociationError(
                    "Officer resolution attachment does not match the active assignment."
                )
            att.resolution_id = resolution_id
        elif evidence_type == EvidenceType.CITIZEN_DISPUTE:
            if resolution_id is None or att.resolution_id != resolution_id or att.feedback_id is not None:
                raise InvalidEvidenceAssociationError(
                    "Dispute attachment does not match the target resolution cycle."
                )
            att.feedback_id = feedback_id
            att.reopening_id = reopening_id
        elif evidence_type == EvidenceType.CITIZEN_REOPEN:
            if resolution_id is None or att.resolution_id != resolution_id or att.reopening_id is not None:
                raise InvalidEvidenceAssociationError(
                    "Reopening attachment does not match the target resolution cycle."
                )
            att.reopening_id = reopening_id

        att.upload_status = AttachmentUploadStatus.LINKED.value
        att.updated_at = occurred_at
        att.version += 1
        ev_repo.add_audit(
            GrievanceAttachmentAudit(
                attachment_id=att.id,
                grievance_id=grievance_id,
                event_type=EvidenceAuditEventType.EVIDENCE_LINKED.value,
                actor_user_id=actor_user_id,
                actor_role=actor_role,
                detail_code=evidence_type.value,
                occurred_at=occurred_at,
            )
        )
        linked_ids.append(att.id)

    ev_repo.flush()
    return linked_ids


def _attachment_to_response(
    row: GrievanceAttachment,
    *,
    restricted_by_privacy: bool = False,
) -> AttachmentResponse:
    if restricted_by_privacy:
        return AttachmentResponse(
            attachment_id=row.id,
            grievance_id=row.grievance_id,
            evidence_type=EvidenceType(row.evidence_type),
            upload_status=AttachmentUploadStatus(row.upload_status),
            mime_type=row.mime_type,
            file_size_bytes=row.file_size_bytes,
            width=row.width,
            height=row.height,
            thumbnail_available=False,
            caption=None,
            assignment_id=row.assignment_id,
            resolution_id=row.resolution_id,
            feedback_id=row.feedback_id,
            reopening_id=row.reopening_id,
            content_sha256=row.content_sha256,
            created_at=ensure_utc(row.created_at),
            finalized_at=ensure_utc(row.finalized_at) if row.finalized_at is not None else None,
            version=row.version,
            restricted_by_privacy=True,
            access_allowed=False,
        )

    thumb_ready = bool(
        row.thumbnail_object_written
        and row.upload_status in {AttachmentUploadStatus.READY.value, AttachmentUploadStatus.LINKED.value}
    )
    return AttachmentResponse(
        attachment_id=row.id,
        grievance_id=row.grievance_id,
        evidence_type=EvidenceType(row.evidence_type),
        upload_status=AttachmentUploadStatus(row.upload_status),
        mime_type=row.mime_type,
        file_size_bytes=row.file_size_bytes,
        width=row.width,
        height=row.height,
        thumbnail_available=thumb_ready,
        caption=row.caption,
        assignment_id=row.assignment_id,
        resolution_id=row.resolution_id,
        feedback_id=row.feedback_id,
        reopening_id=row.reopening_id,
        content_sha256=row.content_sha256,
        created_at=ensure_utc(row.created_at),
        finalized_at=ensure_utc(row.finalized_at) if row.finalized_at is not None else None,
        version=row.version,
        restricted_by_privacy=False,
        access_allowed=row.upload_status
        in {AttachmentUploadStatus.READY.value, AttachmentUploadStatus.LINKED.value},
    )


class EvidenceService:
    """Orchestrates staged uploads, RBAC, sensitive restrictions, linking, and cleanup.

    Database transactions are strictly short-lived: no DB locks or sessions are held
    open while calling external Supabase Storage HTTP endpoints.
    """

    def __init__(
        self,
        session_opener: Callable[[], Any],
        *,
        storage: EvidenceStoragePort | None = None,
        settings: Settings | None = None,
        clock: Clock = utc_now,
    ) -> None:
        self._open_session = session_opener
        self._storage = storage
        self._settings = settings or get_settings()
        self._clock = clock

    def _require_enabled_and_storage(self) -> EvidenceStoragePort:
        if not self._settings.evidence_enabled:
            raise EvidenceFeatureDisabledError(
                "Grievance evidence storage feature is disabled."
            )
        if self._storage is None:
            raise EvidenceStorageUnavailableError(
                "Grievance evidence storage adapter is not configured."
            )
        return self._storage

    @staticmethod
    def _translate_repo_error(exc: Exception) -> Exception:
        if isinstance(exc, RepositoryValidationError):
            return ServiceValidationError("Evidence request violates validation rules.")
        if isinstance(exc, RepositoryIntegrityError):
            return ServiceDataIntegrityError("Evidence metadata violates integrity constraints.")
        if isinstance(exc, (RepositoryUnavailableError, RepositoryDatabaseError, SQLAlchemyError)):
            return GrievanceUnavailableError("Evidence service is temporarily unavailable.")
        return exc

    @staticmethod
    def _effective_sensitivity(session: Session, grievance: Grievance) -> tuple[bool, bool]:
        cat_repo = CategoryRepository(session)
        cat = cat_repo.get_by_id(grievance.category_id)
        is_sensitive = bool(
            grievance.is_sensitive or (cat.sensitive if cat is not None else False)
        )
        identity_hiding = bool(
            grievance.identity_hiding or (cat.identity_hiding if cat is not None else False)
        )
        return is_sensitive, identity_hiding

    @staticmethod
    def _resolve_read_actor(
        session: Session,
        current_user: AuthenticatedUserContext,
        grievance: Grievance,
        ev_repo: EvidenceRepository,
    ) -> tuple[str, UUID | None, bool]:
        """Authorize caller for reading a grievance's evidence.

        Returns (actor_role, uploader_ready_filter_user_id, is_staff_actor).
        """
        AuthorizationService.require_active(current_user)
        if current_user.platform_role == PlatformRole.CITIZEN:
            profile = ProfileRepository(session).get_profile_by_id(current_user.user_id)
            if (
                profile is None
                or not profile.is_active
                or profile.platform_role != PlatformRole.CITIZEN.value
                or grievance.citizen_id != profile.id
            ):
                raise GrievanceNotFoundError("Grievance not found.")
            return "CITIZEN", profile.id, False

        if current_user.platform_role != PlatformRole.STAFF:
            raise GrievanceNotFoundError("Grievance not found.")

        wf_repo = GrievanceWorkflowRepository(session)
        mem = wf_repo.get_active_membership_for_user_in_department(current_user.user_id, grievance.department_id)
        if (
            mem is None
            or not mem.membership_active
            or not mem.profile_active
            or mem.platform_role != PlatformRole.STAFF.value
            or mem.department_role not in {DepartmentRole.SUPERVISOR.value, DepartmentRole.OFFICER.value}
        ):
            raise GrievanceNotFoundError("Grievance not found.")

        if mem.department_role == DepartmentRole.OFFICER.value:
            active_asgn = ev_repo.get_active_assignment(grievance.id)
            if active_asgn is None or active_asgn.officer_membership_id != mem.membership_id:
                raise GrievanceNotFoundError("Grievance not found.")
            return "OFFICER", mem.user_id, True

        return "SUPERVISOR", mem.user_id, True

    def _quota_for_type(self, evidence_type: EvidenceType) -> int:
        if evidence_type == EvidenceType.CITIZEN_INITIAL:
            return self._settings.evidence_max_citizen_images
        if evidence_type == EvidenceType.CITIZEN_ADDITIONAL:
            return self._settings.evidence_max_additional_images
        if evidence_type == EvidenceType.OFFICER_RESOLUTION:
            return self._settings.evidence_max_resolution_images
        if evidence_type == EvidenceType.CITIZEN_DISPUTE:
            return self._settings.evidence_max_dispute_images
        return self._settings.evidence_max_reopen_images

    def upload_citizen_attachment(
        self,
        current_user: AuthenticatedUserContext,
        grievance_id: UUID,
        processed: ProcessedEvidenceImage,
        *,
        caption: str | None = None,
        requested_evidence_type: EvidenceType | None = None,
        idempotency_key: UUID,
    ) -> EvidenceUploadResult:
        """Staged upload for citizen evidence without holding DB locks during Storage HTTP."""
        storage = self._require_enabled_and_storage()
        AuthorizationService.require_active(current_user)
        if current_user.platform_role != PlatformRole.CITIZEN:
            raise AuthorizationError("Only active citizens may upload citizen evidence.")
        clean_caption = normalize_evidence_caption(caption)
        if requested_evidence_type == EvidenceType.OFFICER_RESOLUTION:
            raise EvidenceForbiddenError(
                "Citizens cannot upload officer resolution evidence classifications."
            )

        now = ensure_utc(self._clock())
        attachment_id: UUID | None = None
        attempt_id: UUID = uuid.uuid4()
        reserved_version = 1
        bucket = self._settings.evidence_storage_bucket
        image_key = ""
        thumb_key = ""
        skip_storage_upload = False
        lease_expires_at = now + timedelta(seconds=self._settings.evidence_processing_lease_seconds)

        # Phase 1: Short transactional reservation & quota enforcement
        with self._open_session() as session:
            ev_repo = EvidenceRepository(session)
            try:
                grievance = ev_repo.lock_grievance_for_update(grievance_id)
                profile = ProfileRepository(session).get_profile_by_id(current_user.user_id)
                if (
                    grievance is None
                    or profile is None
                    or not profile.is_active
                    or profile.platform_role != PlatformRole.CITIZEN.value
                    or grievance.citizen_id != profile.id
                ):
                    raise GrievanceNotFoundError("Grievance not found.")

                status_enum = GrievanceStatus(grievance.status)
                target_resolution_id: UUID | None = None
                if status_enum == GrievanceStatus.SUBMITTED:
                    allowed_type = EvidenceType.CITIZEN_INITIAL
                elif status_enum in {
                    GrievanceStatus.ASSIGNED,
                    GrievanceStatus.IN_PROGRESS,
                    GrievanceStatus.REOPENED,
                }:
                    allowed_type = EvidenceType.CITIZEN_ADDITIONAL
                elif status_enum == GrievanceStatus.RESOLVED:
                    allowed_type = EvidenceType.CITIZEN_DISPUTE
                    latest_res = ev_repo.get_latest_resolution(grievance.id)
                    if latest_res is None:
                        raise InvalidStatusTransitionError(
                            "No resolution cycle is available for dispute evidence."
                        )
                    if ev_repo.get_feedback_for_resolution(latest_res.id) is not None:
                        raise InvalidStatusTransitionError(
                            "Feedback has already been recorded for this resolution cycle."
                        )
                    target_resolution_id = latest_res.id
                elif status_enum == GrievanceStatus.CLOSED:
                    allowed_type = EvidenceType.CITIZEN_REOPEN
                    latest_res = ev_repo.get_latest_resolution(grievance.id)
                    if latest_res is None:
                        raise InvalidStatusTransitionError(
                            "No closed resolution cycle is available for reopening evidence."
                        )
                    fb = ev_repo.get_feedback_for_resolution(latest_res.id)
                    if fb is None or fb.decision != CitizenFeedbackDecision.CONFIRM.value:
                        raise InvalidStatusTransitionError(
                            "Reopening evidence requires a confirmed resolution cycle."
                        )
                    if ev_repo.get_reopening_for_resolution(latest_res.id) is not None:
                        raise InvalidStatusTransitionError(
                            "This resolution cycle has already been reopened."
                        )
                    target_resolution_id = latest_res.id
                else:
                    raise InvalidStatusTransitionError(
                        f"Cannot upload citizen evidence in grievance status {grievance.status}."
                    )

                if requested_evidence_type is not None and requested_evidence_type != allowed_type:
                    raise EvidenceForbiddenError(
                        f"Evidence type {requested_evidence_type.value} is not permitted in status {grievance.status}."
                    )

                fingerprint = compute_attachment_request_fingerprint(
                    grievance_id=grievance.id,
                    evidence_type=allowed_type,
                    source_sha256=processed.source_sha256,
                    caption=clean_caption,
                    assignment_id=None,
                    resolution_id=target_resolution_id,
                )

                existing_idem = ev_repo.get_by_idempotency_key(
                    uploaded_by=profile.id,
                    idempotency_key=idempotency_key,
                )
                if existing_idem is not None:
                    if (
                        existing_idem.grievance_id != grievance.id
                        or existing_idem.evidence_type != allowed_type.value
                        or existing_idem.request_fingerprint != fingerprint
                    ):
                        raise IdempotencyConflictError(
                            "Idempotency-Key was already used with a different grievance or image."
                        )
                    if existing_idem.upload_status in {
                        AttachmentUploadStatus.READY.value,
                        AttachmentUploadStatus.LINKED.value,
                    }:
                        resp = _attachment_to_response(existing_idem)
                        ev_repo.rollback()
                        return EvidenceUploadResult(attachment=resp, idempotent_replay=True)
                    if existing_idem.failure_code in QUARANTINED_FAILURE_CODES:
                        raise EvidenceStorageUnavailableError(
                            "Evidence upload is quarantined due to storage integrity mismatch; manual investigation required."
                        )
                    if existing_idem.upload_status in {
                        AttachmentUploadStatus.DELETE_PENDING.value,
                        AttachmentUploadStatus.DELETED.value,
                    }:
                        raise IdempotencyConflictError(
                            "Idempotency-Key references deleted evidence and cannot be reused."
                        )

                    if (
                        existing_idem.processing_lease_expires_at is not None
                        and ensure_utc(existing_idem.processing_lease_expires_at) > now
                    ):
                        raise IdempotencyConflictError(
                            "An upload or compensation attempt is already in progress for this Idempotency-Key."
                        )

                    # Revalidate duplicate content and quota (excluding this reservation) before reactivating
                    dup = ev_repo.find_active_duplicate(
                        grievance_id=grievance.id,
                        evidence_type=allowed_type.value,
                        assignment_id=None,
                        resolution_id=target_resolution_id,
                        content_sha256=processed.content_sha256,
                        exclude_attachment_id=existing_idem.id,
                    )
                    if dup is not None:
                        raise DuplicateEvidenceError(
                            "Duplicate photograph already exists for this grievance stage."
                        )

                    current_count = ev_repo.count_active_for_scope(
                        grievance_id=grievance.id,
                        evidence_type=allowed_type.value,
                        resolution_id=target_resolution_id,
                        exclude_attachment_id=existing_idem.id,
                    )
                    max_quota = self._quota_for_type(allowed_type)
                    if current_count >= max_quota:
                        raise EvidenceQuotaExceededError(
                            f"Maximum limit of {max_quota} images reached for {allowed_type.value}."
                        )

                    # Recover FAILED/EXPIRED/stale-PENDING retry in place with fresh ownership lease
                    attachment_id = existing_idem.id
                    bucket = existing_idem.storage_bucket
                    image_key = existing_idem.storage_object_key
                    thumb_key = existing_idem.thumbnail_object_key
                    skip_storage_upload = bool(
                        existing_idem.storage_object_written and existing_idem.thumbnail_object_written
                    )
                    existing_idem.upload_status = AttachmentUploadStatus.PENDING.value
                    existing_idem.failure_code = None
                    existing_idem.upload_attempt_id = attempt_id
                    existing_idem.processing_lease_expires_at = lease_expires_at
                    existing_idem.pending_expires_at = now + timedelta(
                        seconds=self._settings.evidence_pending_ttl_seconds
                    )
                    existing_idem.updated_at = now
                    existing_idem.version += 1
                    reserved_version = existing_idem.version
                    ev_repo.add_audit(
                        GrievanceAttachmentAudit(
                            attachment_id=existing_idem.id,
                            grievance_id=grievance.id,
                            event_type=EvidenceAuditEventType.UPLOAD_RESERVED.value,
                            actor_user_id=profile.id,
                            actor_role="CITIZEN",
                            detail_code="RETRY_RESERVED",
                            occurred_at=now,
                        )
                    )
                    ev_repo.commit()
                else:
                    dup = ev_repo.find_active_duplicate(
                        grievance_id=grievance.id,
                        evidence_type=allowed_type.value,
                        assignment_id=None,
                        resolution_id=target_resolution_id,
                        content_sha256=processed.content_sha256,
                    )
                    if dup is not None:
                        raise DuplicateEvidenceError(
                            "Duplicate photograph already exists for this grievance stage."
                        )

                    current_count = ev_repo.count_active_for_scope(
                        grievance_id=grievance.id,
                        evidence_type=allowed_type.value,
                        resolution_id=target_resolution_id,
                    )
                    max_quota = self._quota_for_type(allowed_type)
                    if current_count >= max_quota:
                        raise EvidenceQuotaExceededError(
                            f"Maximum limit of {max_quota} images reached for {allowed_type.value}."
                        )

                    attachment_id = uuid.uuid4()
                    image_key, thumb_key = generate_opaque_object_keys(attachment_id)
                    reserved = GrievanceAttachment(
                        id=attachment_id,
                        grievance_id=grievance.id,
                        uploaded_by=profile.id,
                        evidence_type=allowed_type.value,
                        assignment_id=None,
                        resolution_id=target_resolution_id,
                        feedback_id=None,
                        reopening_id=None,
                        storage_bucket=bucket,
                        storage_object_key=image_key,
                        thumbnail_object_key=thumb_key,
                        source_mime_type=processed.source_mime_type,
                        source_size_bytes=processed.source_size_bytes,
                        source_sha256=processed.source_sha256,
                        mime_type=processed.mime_type,
                        file_size_bytes=processed.file_size_bytes,
                        thumbnail_size_bytes=processed.thumbnail_size_bytes,
                        width=processed.width,
                        height=processed.height,
                        thumbnail_width=processed.thumbnail_width,
                        thumbnail_height=processed.thumbnail_height,
                        content_sha256=processed.content_sha256,
                        thumbnail_sha256=processed.thumbnail_sha256,
                        caption=clean_caption,
                        upload_status=AttachmentUploadStatus.PENDING.value,
                        idempotency_key=idempotency_key,
                        request_fingerprint=fingerprint,
                        upload_attempt_id=attempt_id,
                        processing_lease_expires_at=lease_expires_at,
                        pending_expires_at=now
                        + timedelta(seconds=self._settings.evidence_pending_ttl_seconds),
                        created_at=now,
                        updated_at=now,
                        version=1,
                    )
                    reserved_version = 1
                    ev_repo.add_attachment_and_flush(reserved)
                    ev_repo.add_audit(
                        GrievanceAttachmentAudit(
                            attachment_id=reserved.id,
                            grievance_id=grievance.id,
                            event_type=EvidenceAuditEventType.UPLOAD_RESERVED.value,
                            actor_user_id=profile.id,
                            actor_role="CITIZEN",
                            detail_code=allowed_type.value,
                            occurred_at=now,
                        )
                    )
                    ev_repo.commit()
            except (
                AuthorizationError,
                GrievanceNotFoundError,
                EvidenceForbiddenError,
                EvidenceStorageUnavailableError,
                IdempotencyConflictError,
                DuplicateEvidenceError,
                EvidenceQuotaExceededError,
                InvalidStatusTransitionError,
            ):
                ev_repo.rollback()
                raise
            except (
                RepositoryValidationError,
                RepositoryIntegrityError,
                RepositoryDatabaseError,
                SQLAlchemyError,
            ) as exc:
                ev_repo.rollback()
                raise self._translate_repo_error(exc) from None

        assert attachment_id is not None
        return self._execute_storage_and_finalize(
            storage=storage,
            attachment_id=attachment_id,
            attempt_id=attempt_id,
            expected_reservation_version=reserved_version,
            grievance_id=grievance_id,
            actor_user_id=current_user.user_id,
            actor_role="CITIZEN",
            bucket=bucket,
            image_key=image_key,
            thumb_key=thumb_key,
            processed=processed,
            skip_storage_upload=skip_storage_upload,
            is_officer=False,
        )

    def upload_officer_resolution_evidence(
        self,
        current_user: AuthenticatedUserContext,
        grievance_id: UUID,
        processed: ProcessedEvidenceImage,
        *,
        expected_version: int,
        caption: str | None = None,
        idempotency_key: UUID,
    ) -> EvidenceUploadResult:
        """Staged officer upload prepared in READY state bound to active assignment."""
        storage = self._require_enabled_and_storage()
        AuthorizationService.require_active(current_user)
        AuthorizationService.require_staff(current_user, allow_admin=False)
        clean_caption = normalize_evidence_caption(caption)

        now = ensure_utc(self._clock())
        attachment_id: UUID | None = None
        attempt_id: UUID = uuid.uuid4()
        reserved_version = 1
        bucket = self._settings.evidence_storage_bucket
        image_key = ""
        thumb_key = ""
        skip_storage_upload = False
        lease_expires_at = now + timedelta(seconds=self._settings.evidence_processing_lease_seconds)

        with self._open_session() as session:
            ev_repo = EvidenceRepository(session)
            wf_repo = GrievanceWorkflowRepository(session)
            try:
                grievance = ev_repo.lock_grievance_for_update(grievance_id)
                if grievance is None:
                    raise GrievanceNotFoundError("Grievance not found.")

                actor_db = wf_repo.get_active_membership_for_user_in_department(
                    current_user.user_id,
                    grievance.department_id,
                )
                if (
                    actor_db is None
                    or not actor_db.membership_active
                    or not actor_db.profile_active
                    or actor_db.platform_role != PlatformRole.STAFF.value
                ):
                    raise GrievanceNotFoundError("Grievance not found.")

                if actor_db.department_role != DepartmentRole.OFFICER.value:
                    raise EvidenceForbiddenError(
                        "Only the currently assigned department OFFICER may upload resolution evidence."
                    )

                is_sensitive, identity_hiding = self._effective_sensitivity(session, grievance)
                restricted, reason = get_workflow_restriction(
                    is_sensitive=is_sensitive,
                    identity_hiding=identity_hiding,
                )
                if restricted:
                    raise SensitiveWorkflowRestrictedError(
                        reason or "Resolution evidence upload is restricted for sensitive grievances."
                    )

                active_assignment = ev_repo.get_active_assignment(grievance.id)
                if (
                    active_assignment is None
                    or active_assignment.officer_membership_id != actor_db.membership_id
                ):
                    raise EvidenceForbiddenError(
                        "Only the currently assigned officer may upload resolution evidence."
                    )

                if GrievanceStatus(grievance.status) != GrievanceStatus.IN_PROGRESS:
                    raise InvalidStatusTransitionError(
                        "Resolution evidence can only be uploaded while work is IN_PROGRESS."
                    )

                if grievance.version != expected_version:
                    raise GrievanceVersionConflictError(
                        "Grievance version has changed; refresh before uploading resolution evidence."
                    )

                fingerprint = compute_attachment_request_fingerprint(
                    grievance_id=grievance.id,
                    evidence_type=EvidenceType.OFFICER_RESOLUTION,
                    source_sha256=processed.source_sha256,
                    caption=clean_caption,
                    assignment_id=active_assignment.id,
                    resolution_id=None,
                )

                existing_idem = ev_repo.get_by_idempotency_key(
                    uploaded_by=actor_db.user_id,
                    idempotency_key=idempotency_key,
                )
                if existing_idem is not None:
                    if (
                        existing_idem.grievance_id != grievance.id
                        or existing_idem.evidence_type != EvidenceType.OFFICER_RESOLUTION.value
                        or existing_idem.request_fingerprint != fingerprint
                    ):
                        raise IdempotencyConflictError(
                            "Idempotency-Key was already used with a different grievance or image."
                        )
                    if existing_idem.upload_status in {
                        AttachmentUploadStatus.READY.value,
                        AttachmentUploadStatus.LINKED.value,
                    }:
                        resp = _attachment_to_response(existing_idem)
                        ev_repo.rollback()
                        return EvidenceUploadResult(attachment=resp, idempotent_replay=True)
                    if existing_idem.failure_code in QUARANTINED_FAILURE_CODES:
                        raise EvidenceStorageUnavailableError(
                            "Evidence upload is quarantined due to storage integrity mismatch; manual investigation required."
                        )
                    if existing_idem.upload_status in {
                        AttachmentUploadStatus.DELETE_PENDING.value,
                        AttachmentUploadStatus.DELETED.value,
                    }:
                        raise IdempotencyConflictError(
                            "Idempotency-Key references deleted evidence and cannot be reused."
                        )

                    if (
                        existing_idem.processing_lease_expires_at is not None
                        and ensure_utc(existing_idem.processing_lease_expires_at) > now
                    ):
                        raise IdempotencyConflictError(
                            "An upload or compensation attempt is already in progress for this Idempotency-Key."
                        )

                    # Revalidate duplicate content and assignment quota (excluding this reservation)
                    dup = ev_repo.find_active_duplicate(
                        grievance_id=grievance.id,
                        evidence_type=EvidenceType.OFFICER_RESOLUTION.value,
                        assignment_id=active_assignment.id,
                        resolution_id=None,
                        content_sha256=processed.content_sha256,
                        exclude_attachment_id=existing_idem.id,
                    )
                    if dup is not None:
                        raise DuplicateEvidenceError(
                            "Duplicate resolution photograph already exists for this assignment."
                        )

                    current_count = ev_repo.count_active_for_scope(
                        grievance_id=grievance.id,
                        evidence_type=EvidenceType.OFFICER_RESOLUTION.value,
                        assignment_id=active_assignment.id,
                        exclude_attachment_id=existing_idem.id,
                    )
                    max_quota = self._settings.evidence_max_resolution_images
                    if current_count >= max_quota:
                        raise EvidenceQuotaExceededError(
                            f"Maximum limit of {max_quota} resolution images reached for this assignment."
                        )

                    attachment_id = existing_idem.id
                    bucket = existing_idem.storage_bucket
                    image_key = existing_idem.storage_object_key
                    thumb_key = existing_idem.thumbnail_object_key
                    skip_storage_upload = bool(
                        existing_idem.storage_object_written and existing_idem.thumbnail_object_written
                    )
                    existing_idem.upload_status = AttachmentUploadStatus.PENDING.value
                    existing_idem.failure_code = None
                    existing_idem.upload_attempt_id = attempt_id
                    existing_idem.processing_lease_expires_at = lease_expires_at
                    existing_idem.pending_expires_at = now + timedelta(
                        seconds=self._settings.evidence_pending_ttl_seconds
                    )
                    existing_idem.updated_at = now
                    existing_idem.version += 1
                    reserved_version = existing_idem.version
                    ev_repo.add_audit(
                        GrievanceAttachmentAudit(
                            attachment_id=existing_idem.id,
                            grievance_id=grievance.id,
                            event_type=EvidenceAuditEventType.UPLOAD_RESERVED.value,
                            actor_user_id=actor_db.user_id,
                            actor_role="OFFICER",
                            detail_code="RETRY_RESERVED",
                            occurred_at=now,
                        )
                    )
                    ev_repo.commit()
                else:
                    dup = ev_repo.find_active_duplicate(
                        grievance_id=grievance.id,
                        evidence_type=EvidenceType.OFFICER_RESOLUTION.value,
                        assignment_id=active_assignment.id,
                        resolution_id=None,
                        content_sha256=processed.content_sha256,
                    )
                    if dup is not None:
                        raise DuplicateEvidenceError(
                            "Duplicate resolution photograph already exists for this assignment."
                        )

                    current_count = ev_repo.count_active_for_scope(
                        grievance_id=grievance.id,
                        evidence_type=EvidenceType.OFFICER_RESOLUTION.value,
                        assignment_id=active_assignment.id,
                    )
                    max_quota = self._settings.evidence_max_resolution_images
                    if current_count >= max_quota:
                        raise EvidenceQuotaExceededError(
                            f"Maximum limit of {max_quota} resolution images reached for this assignment."
                        )

                    attachment_id = uuid.uuid4()
                    image_key, thumb_key = generate_opaque_object_keys(attachment_id)
                    reserved = GrievanceAttachment(
                        id=attachment_id,
                        grievance_id=grievance.id,
                        uploaded_by=actor_db.user_id,
                        evidence_type=EvidenceType.OFFICER_RESOLUTION.value,
                        assignment_id=active_assignment.id,
                        resolution_id=None,
                        feedback_id=None,
                        reopening_id=None,
                        storage_bucket=bucket,
                        storage_object_key=image_key,
                        thumbnail_object_key=thumb_key,
                        source_mime_type=processed.source_mime_type,
                        source_size_bytes=processed.source_size_bytes,
                        source_sha256=processed.source_sha256,
                        mime_type=processed.mime_type,
                        file_size_bytes=processed.file_size_bytes,
                        thumbnail_size_bytes=processed.thumbnail_size_bytes,
                        width=processed.width,
                        height=processed.height,
                        thumbnail_width=processed.thumbnail_width,
                        thumbnail_height=processed.thumbnail_height,
                        content_sha256=processed.content_sha256,
                        thumbnail_sha256=processed.thumbnail_sha256,
                        caption=clean_caption,
                        upload_status=AttachmentUploadStatus.PENDING.value,
                        idempotency_key=idempotency_key,
                        request_fingerprint=fingerprint,
                        upload_attempt_id=attempt_id,
                        processing_lease_expires_at=lease_expires_at,
                        pending_expires_at=now
                        + timedelta(seconds=self._settings.evidence_pending_ttl_seconds),
                        created_at=now,
                        updated_at=now,
                        version=1,
                    )
                    reserved_version = 1
                    ev_repo.add_attachment_and_flush(reserved)
                    ev_repo.add_audit(
                        GrievanceAttachmentAudit(
                            attachment_id=reserved.id,
                            grievance_id=grievance.id,
                            event_type=EvidenceAuditEventType.UPLOAD_RESERVED.value,
                            actor_user_id=actor_db.user_id,
                            actor_role="OFFICER",
                            detail_code=EvidenceType.OFFICER_RESOLUTION.value,
                            occurred_at=now,
                        )
                    )
                    ev_repo.commit()
            except (
                AuthorizationError,
                GrievanceNotFoundError,
                EvidenceForbiddenError,
                EvidenceStorageUnavailableError,
                SensitiveWorkflowRestrictedError,
                IdempotencyConflictError,
                GrievanceVersionConflictError,
                DuplicateEvidenceError,
                EvidenceQuotaExceededError,
                InvalidStatusTransitionError,
            ):
                ev_repo.rollback()
                raise
            except (
                RepositoryValidationError,
                RepositoryIntegrityError,
                RepositoryDatabaseError,
                SQLAlchemyError,
            ) as exc:
                ev_repo.rollback()
                raise self._translate_repo_error(exc) from None

        assert attachment_id is not None
        return self._execute_storage_and_finalize(
            storage=storage,
            attachment_id=attachment_id,
            attempt_id=attempt_id,
            expected_reservation_version=reserved_version,
            grievance_id=grievance_id,
            actor_user_id=current_user.user_id,
            actor_role="OFFICER",
            bucket=bucket,
            image_key=image_key,
            thumb_key=thumb_key,
            processed=processed,
            skip_storage_upload=skip_storage_upload,
            is_officer=True,
        )

    @staticmethod
    def _verify_existing_object_integrity(
        storage: EvidenceStoragePort,
        *,
        bucket: str,
        object_key: str,
        expected_sha256: str,
        expected_size_bytes: int,
    ) -> Literal["OK", "MISSING", "MISMATCH", "UNAVAILABLE"]:
        """Download bounded object bytes and verify exact byte length + SHA-256 (never ETag)."""
        try:
            data = storage.download_object(
                bucket=bucket,
                object_key=object_key,
                max_bytes=expected_size_bytes,
            )
        except StorageObjectNotFoundError:
            return "MISSING"
        except StorageUnavailableError as exc:
            if "exceeds maximum" in str(exc).casefold():
                return "MISMATCH"
            return "UNAVAILABLE"
        except EvidenceStorageError:
            return "UNAVAILABLE"
        except Exception:
            return "UNAVAILABLE"

        if len(data) != expected_size_bytes:
            return "MISMATCH"
        actual_sha256 = hashlib.sha256(data).hexdigest()
        if not hmac.compare_digest(actual_sha256, expected_sha256):
            return "MISMATCH"
        return "OK"

    @staticmethod
    def _delete_and_confirm_absent(
        storage: EvidenceStoragePort,
        *,
        bucket: str,
        object_key: str,
    ) -> bool:
        """Attempt Storage deletion and independently confirm object absence.

        Returns True ONLY when object_exists() confirms the object is absent.
        Returns False on delete failure, permission error, verification timeout,
        or if the object still exists after a True or False delete response.
        """
        try:
            storage.delete_object(bucket=bucket, object_key=object_key)
        except EvidenceStorageError:
            return False
        try:
            return not storage.object_exists(bucket=bucket, object_key=object_key)
        except EvidenceStorageError:
            return False

    def _execute_storage_and_finalize(
        self,
        *,
        storage: EvidenceStoragePort,
        attachment_id: UUID,
        attempt_id: UUID,
        expected_reservation_version: int,
        grievance_id: UUID,
        actor_user_id: UUID,
        actor_role: str,
        bucket: str,
        image_key: str,
        thumb_key: str,
        processed: ProcessedEvidenceImage,
        skip_storage_upload: bool,
        is_officer: bool,
    ) -> EvidenceUploadResult:
        """Execute Storage HTTP uploads outside DB locks, then revalidate and finalize in PG."""
        full_written = False
        thumb_written = False
        uploaded_full_this_attempt = False
        uploaded_thumb_this_attempt = False

        if skip_storage_upload:
            img_state = self._verify_existing_object_integrity(
                storage,
                bucket=bucket,
                object_key=image_key,
                expected_sha256=processed.content_sha256,
                expected_size_bytes=processed.file_size_bytes,
            )
            if img_state == "OK":
                full_written = True
            elif img_state == "MISMATCH":
                self._mark_upload_failed(
                    attachment_id=attachment_id,
                    attempt_id=attempt_id,
                    expected_reservation_version=expected_reservation_version,
                    grievance_id=grievance_id,
                    actor_user_id=actor_user_id,
                    actor_role=actor_role,
                    full_written=True,
                    thumb_written=True,
                    failure_code="STORAGE_OBJECT_INTEGRITY_MISMATCH",
                )
                raise EvidenceStorageUnavailableError(
                    "Stored evidence object failed integrity verification; manual investigation required."
                )
            elif img_state == "UNAVAILABLE":
                self._mark_upload_failed(
                    attachment_id=attachment_id,
                    attempt_id=attempt_id,
                    expected_reservation_version=expected_reservation_version,
                    grievance_id=grievance_id,
                    actor_user_id=actor_user_id,
                    actor_role=actor_role,
                    full_written=True,
                    thumb_written=True,
                    failure_code="STORAGE_INTEGRITY_CHECK_FAILED",
                )
                raise EvidenceStorageUnavailableError(
                    "Unable to verify stored evidence object integrity; retry later with the same Idempotency-Key."
                )

            thm_state = self._verify_existing_object_integrity(
                storage,
                bucket=bucket,
                object_key=thumb_key,
                expected_sha256=processed.thumbnail_sha256,
                expected_size_bytes=processed.thumbnail_size_bytes,
            )
            if thm_state == "OK":
                thumb_written = True
            elif thm_state == "MISMATCH":
                self._mark_upload_failed(
                    attachment_id=attachment_id,
                    attempt_id=attempt_id,
                    expected_reservation_version=expected_reservation_version,
                    grievance_id=grievance_id,
                    actor_user_id=actor_user_id,
                    actor_role=actor_role,
                    full_written=full_written,
                    thumb_written=True,
                    failure_code="STORAGE_OBJECT_INTEGRITY_MISMATCH",
                )
                raise EvidenceStorageUnavailableError(
                    "Stored thumbnail object failed integrity verification; manual investigation required."
                )
            elif thm_state == "UNAVAILABLE":
                self._mark_upload_failed(
                    attachment_id=attachment_id,
                    attempt_id=attempt_id,
                    expected_reservation_version=expected_reservation_version,
                    grievance_id=grievance_id,
                    actor_user_id=actor_user_id,
                    actor_role=actor_role,
                    full_written=full_written,
                    thumb_written=True,
                    failure_code="STORAGE_INTEGRITY_CHECK_FAILED",
                )
                raise EvidenceStorageUnavailableError(
                    "Unable to verify stored thumbnail object integrity; retry later with the same Idempotency-Key."
                )

        if not full_written or not thumb_written:
            try:
                if not full_written:
                    try:
                        storage.upload_object(
                            bucket=bucket,
                            object_key=image_key,
                            content=processed.image_bytes,
                            content_type=processed.mime_type,
                            upsert=False,
                        )
                        full_written = True
                        uploaded_full_this_attempt = True
                    except StorageConflictError:
                        verify_state = self._verify_existing_object_integrity(
                            storage,
                            bucket=bucket,
                            object_key=image_key,
                            expected_sha256=processed.content_sha256,
                            expected_size_bytes=processed.file_size_bytes,
                        )
                        if verify_state == "OK":
                            full_written = True
                        elif verify_state == "MISSING":
                            storage.upload_object(
                                bucket=bucket,
                                object_key=image_key,
                                content=processed.image_bytes,
                                content_type=processed.mime_type,
                                upsert=False,
                            )
                            full_written = True
                            uploaded_full_this_attempt = True
                        elif verify_state == "MISMATCH":
                            self._mark_upload_failed(
                                attachment_id=attachment_id,
                                attempt_id=attempt_id,
                                expected_reservation_version=expected_reservation_version,
                                grievance_id=grievance_id,
                                actor_user_id=actor_user_id,
                                actor_role=actor_role,
                                full_written=True,
                                thumb_written=thumb_written,
                                failure_code="STORAGE_OBJECT_INTEGRITY_MISMATCH",
                            )
                            raise EvidenceStorageUnavailableError(
                                "Existing evidence object failed integrity verification; refusing overwrite or deletion."
                            ) from None
                        else:
                            self._mark_upload_failed(
                                attachment_id=attachment_id,
                                attempt_id=attempt_id,
                                expected_reservation_version=expected_reservation_version,
                                grievance_id=grievance_id,
                                actor_user_id=actor_user_id,
                                actor_role=actor_role,
                                full_written=True,
                                thumb_written=thumb_written,
                                failure_code="STORAGE_INTEGRITY_CHECK_FAILED",
                            )
                            raise EvidenceStorageUnavailableError(
                                "Unable to verify existing evidence object integrity; retry later with the same Idempotency-Key."
                            ) from None
                if not thumb_written:
                    try:
                        storage.upload_object(
                            bucket=bucket,
                            object_key=thumb_key,
                            content=processed.thumbnail_bytes,
                            content_type=processed.mime_type,
                            upsert=False,
                        )
                        thumb_written = True
                        uploaded_thumb_this_attempt = True
                    except StorageConflictError:
                        verify_state = self._verify_existing_object_integrity(
                            storage,
                            bucket=bucket,
                            object_key=thumb_key,
                            expected_sha256=processed.thumbnail_sha256,
                            expected_size_bytes=processed.thumbnail_size_bytes,
                        )
                        if verify_state == "OK":
                            thumb_written = True
                        elif verify_state == "MISSING":
                            storage.upload_object(
                                bucket=bucket,
                                object_key=thumb_key,
                                content=processed.thumbnail_bytes,
                                content_type=processed.mime_type,
                                upsert=False,
                            )
                            thumb_written = True
                            uploaded_thumb_this_attempt = True
                        elif verify_state == "MISMATCH":
                            self._mark_upload_failed(
                                attachment_id=attachment_id,
                                attempt_id=attempt_id,
                                expected_reservation_version=expected_reservation_version,
                                grievance_id=grievance_id,
                                actor_user_id=actor_user_id,
                                actor_role=actor_role,
                                full_written=full_written,
                                thumb_written=True,
                                failure_code="STORAGE_OBJECT_INTEGRITY_MISMATCH",
                            )
                            raise EvidenceStorageUnavailableError(
                                "Existing thumbnail object failed integrity verification; refusing overwrite or deletion."
                            ) from None
                        else:
                            self._mark_upload_failed(
                                attachment_id=attachment_id,
                                attempt_id=attempt_id,
                                expected_reservation_version=expected_reservation_version,
                                grievance_id=grievance_id,
                                actor_user_id=actor_user_id,
                                actor_role=actor_role,
                                full_written=full_written,
                                thumb_written=True,
                                failure_code="STORAGE_INTEGRITY_CHECK_FAILED",
                            )
                            raise EvidenceStorageUnavailableError(
                                "Unable to verify existing thumbnail object integrity; retry later with the same Idempotency-Key."
                            ) from None
            except EvidenceStorageUnavailableError:
                raise
            except (EvidenceStorageError, Exception) as exc:
                # FIX-03: Never delete shared Storage objects directly on upload failure without
                # exclusive ownership; leave any written objects for verified retry reuse or
                # controlled lease-protected cleanup reconciliation.
                failure_code = getattr(exc, "code", "STORAGE_UPLOAD_FAILED")[:64]
                self._mark_upload_failed(
                    attachment_id=attachment_id,
                    attempt_id=attempt_id,
                    expected_reservation_version=expected_reservation_version,
                    grievance_id=grievance_id,
                    actor_user_id=actor_user_id,
                    actor_role=actor_role,
                    full_written=full_written,
                    thumb_written=thumb_written,
                    failure_code=failure_code,
                )
                raise EvidenceStorageUnavailableError(
                    "Evidence upload to private storage failed; retry safely with the same Idempotency-Key."
                ) from None

        # Phase 3: Revalidate ownership, auth & workflow state BEFORE finalization (locks grievance -> attachment)
        now_fin = ensure_utc(self._clock())
        compensated_delete_needed = False
        cleanup_lease_expires_at: datetime | None = None
        cleanup_version: int = expected_reservation_version
        try:
            with self._open_session() as session:
                ev_repo = EvidenceRepository(session)
                grievance = ev_repo.lock_grievance_for_update(grievance_id)
                att = ev_repo.get_by_id_for_update(attachment_id)
                if grievance is None or att is None:
                    raise GrievanceNotFoundError("Attachment reservation was not found.")

                if att.upload_status in {
                    AttachmentUploadStatus.READY.value,
                    AttachmentUploadStatus.LINKED.value,
                }:
                    resp = _attachment_to_response(att)
                    ev_repo.rollback()
                    return EvidenceUploadResult(attachment=resp, idempotent_replay=True)

                if (
                    att.upload_status != AttachmentUploadStatus.PENDING.value
                    or att.upload_attempt_id != attempt_id
                    or att.version != expected_reservation_version
                ):
                    ev_repo.rollback()
                    raise IdempotencyConflictError(
                        "Upload reservation ownership changed; stale attempt aborted without modifying evidence."
                    )

                auth_ok = True
                fail_detail = "AUTH_STATE_CHANGED_DURING_UPLOAD"
                if is_officer:
                    wf_repo = GrievanceWorkflowRepository(session)
                    actor_db = wf_repo.get_active_membership_for_user_in_department(
                        actor_user_id, grievance.department_id
                    )
                    active_asgn = ev_repo.get_active_assignment(grievance.id)
                    is_sensitive, identity_hiding = self._effective_sensitivity(session, grievance)
                    restricted, _ = get_workflow_restriction(
                        is_sensitive=is_sensitive,
                        identity_hiding=identity_hiding,
                    )
                    if restricted:
                        auth_ok = False
                        fail_detail = "SENSITIVE_WORKFLOW_RESTRICTED"
                    elif (
                        actor_db is None
                        or not actor_db.membership_active
                        or not actor_db.profile_active
                        or actor_db.platform_role != PlatformRole.STAFF.value
                        or actor_db.department_role != DepartmentRole.OFFICER.value
                        or active_asgn is None
                        or active_asgn.id != att.assignment_id
                        or active_asgn.officer_membership_id != actor_db.membership_id
                        or GrievanceStatus(grievance.status) != GrievanceStatus.IN_PROGRESS
                    ):
                        auth_ok = False
                else:
                    profile = ProfileRepository(session).get_profile_by_id(actor_user_id)
                    if (
                        profile is None
                        or not profile.is_active
                        or profile.platform_role != PlatformRole.CITIZEN.value
                        or grievance.citizen_id != profile.id
                    ):
                        auth_ok = False
                    elif att.evidence_type == EvidenceType.CITIZEN_DISPUTE.value and GrievanceStatus(grievance.status) != GrievanceStatus.RESOLVED:
                        auth_ok = False
                    elif att.evidence_type == EvidenceType.CITIZEN_REOPEN.value and GrievanceStatus(grievance.status) != GrievanceStatus.CLOSED:
                        auth_ok = False
                    elif att.evidence_type in {
                        EvidenceType.CITIZEN_INITIAL.value,
                        EvidenceType.CITIZEN_ADDITIONAL.value,
                    } and GrievanceStatus(grievance.status) in {
                        GrievanceStatus.RESOLVED,
                        GrievanceStatus.CLOSED,
                    }:
                        auth_ok = False

                if not auth_ok:
                    compensated_delete_needed = bool(
                        uploaded_full_this_attempt or uploaded_thumb_this_attempt
                    )
                    att.storage_object_written = bool(att.storage_object_written or full_written)
                    att.thumbnail_object_written = bool(att.thumbnail_object_written or thumb_written)
                    if compensated_delete_needed:
                        # FIX-04: Move atomically to DELETE_PENDING before any Storage DELETE so
                        # neither a retry nor a stale delayed HTTP DELETE can ever race over reused keys.
                        att.upload_status = AttachmentUploadStatus.DELETE_PENDING.value
                        cleanup_lease_expires_at = now_fin + timedelta(
                            seconds=self._settings.evidence_processing_lease_seconds
                        )
                        att.processing_lease_expires_at = cleanup_lease_expires_at
                    else:
                        att.upload_status = AttachmentUploadStatus.FAILED.value
                        att.processing_lease_expires_at = None
                    att.failure_code = fail_detail
                    att.updated_at = now_fin
                    att.version += 1
                    cleanup_version = att.version
                    ev_repo.add_audit(
                        GrievanceAttachmentAudit(
                            attachment_id=att.id,
                            grievance_id=att.grievance_id,
                            event_type=EvidenceAuditEventType.UPLOAD_FAILED.value,
                            actor_user_id=actor_user_id,
                            actor_role=actor_role,
                            detail_code=fail_detail,
                            occurred_at=now_fin,
                        )
                    )
                    ev_repo.commit()
                    raise EvidenceForbiddenError(
                        "Authorization or grievance workflow state changed during upload."
                    )

                att.storage_object_written = True
                att.thumbnail_object_written = True
                att.processing_lease_expires_at = None
                att.failure_code = None
                att.finalized_at = now_fin
                att.updated_at = now_fin
                att.version += 1

                if att.evidence_type in {
                    EvidenceType.CITIZEN_INITIAL.value,
                    EvidenceType.CITIZEN_ADDITIONAL.value,
                }:
                    att.upload_status = AttachmentUploadStatus.LINKED.value
                    ev_repo.add_audit(
                        GrievanceAttachmentAudit(
                            attachment_id=att.id,
                            grievance_id=att.grievance_id,
                            event_type=EvidenceAuditEventType.UPLOAD_COMPLETED.value,
                            actor_user_id=actor_user_id,
                            actor_role=actor_role,
                            detail_code=att.evidence_type,
                            occurred_at=now_fin,
                        )
                    )
                    ev_repo.add_audit(
                        GrievanceAttachmentAudit(
                            attachment_id=att.id,
                            grievance_id=att.grievance_id,
                            event_type=EvidenceAuditEventType.EVIDENCE_LINKED.value,
                            actor_user_id=actor_user_id,
                            actor_role=actor_role,
                            detail_code=att.evidence_type,
                            occurred_at=now_fin,
                        )
                    )
                else:
                    att.upload_status = AttachmentUploadStatus.READY.value
                    ev_repo.add_audit(
                        GrievanceAttachmentAudit(
                            attachment_id=att.id,
                            grievance_id=att.grievance_id,
                            event_type=EvidenceAuditEventType.UPLOAD_COMPLETED.value,
                            actor_user_id=actor_user_id,
                            actor_role=actor_role,
                            detail_code=att.evidence_type,
                            occurred_at=now_fin,
                        )
                    )

                ev_repo.commit()
                return EvidenceUploadResult(attachment=_attachment_to_response(att), idempotent_replay=False)
        except EvidenceForbiddenError:
            if compensated_delete_needed and cleanup_lease_expires_at is not None:
                self._best_effort_cleanup_objects(
                    storage=storage,
                    attachment_id=attachment_id,
                    attempt_id=attempt_id,
                    expected_version=cleanup_version,
                    lease_expires_at=cleanup_lease_expires_at,
                    grievance_id=grievance_id,
                    bucket=bucket,
                    image_key=image_key,
                    thumb_key=thumb_key,
                    delete_full=uploaded_full_this_attempt,
                    delete_thumb=uploaded_thumb_this_attempt,
                )
            raise
        except (GrievanceNotFoundError, IdempotencyConflictError):
            raise
        except (RepositoryValidationError, RepositoryIntegrityError, RepositoryDatabaseError, SQLAlchemyError):
            self._mark_upload_failed(
                attachment_id=attachment_id,
                attempt_id=attempt_id,
                expected_reservation_version=expected_reservation_version,
                grievance_id=grievance_id,
                actor_user_id=actor_user_id,
                actor_role=actor_role,
                full_written=full_written,
                thumb_written=thumb_written,
                failure_code="DB_FINALIZATION_FAILED",
            )
            raise EvidenceStorageUnavailableError(
                "Evidence finalization failed after upload; retry cleanly with the same Idempotency-Key."
            ) from None

    def _best_effort_cleanup_objects(
        self,
        *,
        storage: EvidenceStoragePort,
        attachment_id: UUID,
        attempt_id: UUID,
        expected_version: int,
        lease_expires_at: datetime,
        grievance_id: UUID,
        bucket: str,
        image_key: str,
        thumb_key: str,
        delete_full: bool,
        delete_thumb: bool,
    ) -> None:
        """Delete objects strictly for a committed DELETE_PENDING row, confirming absence before DELETED.

        Because the row is already committed as DELETE_PENDING (non-retriable and non-reusable),
        even a delayed Storage DELETE completing after lease expiry can never touch any replacement
        attachment's keys.
        """
        img_cleared = not delete_full
        thumb_cleared = not delete_thumb

        if delete_full and ensure_utc(self._clock()) < lease_expires_at:
            img_cleared = self._delete_and_confirm_absent(
                storage, bucket=bucket, object_key=image_key
            )
        elif not delete_full:
            try:
                img_cleared = not storage.object_exists(bucket=bucket, object_key=image_key)
            except EvidenceStorageError:
                img_cleared = False

        if delete_thumb and ensure_utc(self._clock()) < lease_expires_at:
            thumb_cleared = self._delete_and_confirm_absent(
                storage, bucket=bucket, object_key=thumb_key
            )
        elif not delete_thumb:
            try:
                thumb_cleared = not storage.object_exists(bucket=bucket, object_key=thumb_key)
            except EvidenceStorageError:
                thumb_cleared = False

        now_done = ensure_utc(self._clock())
        try:
            with self._open_session() as session:
                ev_repo = EvidenceRepository(session)
                ev_repo.lock_grievance_for_update(grievance_id)
                att = ev_repo.get_by_id_for_update(attachment_id)
                if (
                    att is not None
                    and att.upload_attempt_id == attempt_id
                    and att.version == expected_version
                    and att.upload_status == AttachmentUploadStatus.DELETE_PENDING.value
                ):
                    if img_cleared:
                        att.storage_object_written = False
                    if thumb_cleared:
                        att.thumbnail_object_written = False
                    att.processing_lease_expires_at = None
                    att.updated_at = now_done
                    if img_cleared and thumb_cleared:
                        att.upload_status = AttachmentUploadStatus.DELETED.value
                        att.deleted_at = now_done
                        att.version += 1
                        ev_repo.add_audit(
                            GrievanceAttachmentAudit(
                                attachment_id=att.id,
                                grievance_id=grievance_id,
                                event_type=EvidenceAuditEventType.CLEANUP_COMPLETED.value,
                                actor_user_id=None,
                                actor_role="SYSTEM",
                                detail_code="COMPENSATION_CLEANUP",
                                occurred_at=now_done,
                            )
                        )
                    ev_repo.commit()
                else:
                    ev_repo.rollback()
        except Exception:
            pass

    def _mark_upload_failed(
        self,
        *,
        attachment_id: UUID,
        attempt_id: UUID,
        expected_reservation_version: int,
        grievance_id: UUID,
        actor_user_id: UUID,
        actor_role: str,
        full_written: bool,
        thumb_written: bool,
        failure_code: str,
    ) -> None:
        now = ensure_utc(self._clock())
        try:
            with self._open_session() as session:
                ev_repo = EvidenceRepository(session)
                ev_repo.lock_grievance_for_update(grievance_id)
                att = ev_repo.get_by_id_for_update(attachment_id)
                if (
                    att is None
                    or att.upload_status != AttachmentUploadStatus.PENDING.value
                    or att.upload_attempt_id != attempt_id
                    or att.version != expected_reservation_version
                ):
                    ev_repo.rollback()
                    return
                att.storage_object_written = bool(att.storage_object_written or full_written)
                att.thumbnail_object_written = bool(att.thumbnail_object_written or thumb_written)
                att.processing_lease_expires_at = None
                att.failure_code = failure_code[:64]
                att.upload_status = AttachmentUploadStatus.FAILED.value
                att.version += 1
                att.updated_at = now
                ev_repo.add_audit(
                    GrievanceAttachmentAudit(
                        attachment_id=attachment_id,
                        grievance_id=grievance_id,
                        event_type=EvidenceAuditEventType.UPLOAD_FAILED.value,
                        actor_user_id=actor_user_id,
                        actor_role=actor_role,
                        detail_code=failure_code[:64],
                        occurred_at=now,
                    )
                )
                ev_repo.commit()
        except Exception:
            pass

    def list_grievance_attachments(
        self,
        current_user: AuthenticatedUserContext,
        grievance_id: UUID,
        *,
        pagination: PaginationParams,
        evidence_type: EvidenceType | None = None,
        resolution_id: UUID | None = None,
    ) -> AttachmentListResponse:
        with self._open_session() as session:
            ev_repo = EvidenceRepository(session)
            grievance = ev_repo.get_grievance_by_id(grievance_id)
            if grievance is None:
                raise GrievanceNotFoundError("Grievance not found.")

            _, uploader_id, is_staff = self._resolve_read_actor(
                session, current_user, grievance, ev_repo
            )
            is_sensitive, identity_hiding = self._effective_sensitivity(session, grievance)
            restrict_staff = bool(is_staff and (is_sensitive or identity_hiding))

            page_result = ev_repo.list_for_grievance(
                grievance.id,
                pagination=PaginationRequest(page=pagination.page, page_size=pagination.page_size),
                evidence_type=evidence_type.value if evidence_type is not None else None,
                resolution_id=resolution_id,
                uploader_id=uploader_id,
                include_uploader_ready=True,
            )
            items = [
                _attachment_to_response(row, restricted_by_privacy=restrict_staff)
                for row in page_result.items
            ]
            return AttachmentListResponse(
                items=items,
                page=page_result.page,
                page_size=page_result.page_size,
                total=page_result.total,
                has_more=page_result.has_next,
            )

    def get_evidence_comparison(
        self,
        current_user: AuthenticatedUserContext,
        grievance_id: UUID,
    ) -> EvidenceComparisonResponse:
        with self._open_session() as session:
            ev_repo = EvidenceRepository(session)
            grievance = ev_repo.get_grievance_by_id(grievance_id)
            if grievance is None:
                raise GrievanceNotFoundError("Grievance not found.")

            _, _, is_staff = self._resolve_read_actor(session, current_user, grievance, ev_repo)
            is_sensitive, identity_hiding = self._effective_sensitivity(session, grievance)
            restrict_staff = bool(is_staff and (is_sensitive or identity_hiding))

            attachments = ev_repo.list_linked_for_comparison(grievance.id)
            resolutions = ev_repo.list_resolutions_for_grievance(grievance.id)

            original_evidence: list[AttachmentResponse] = []
            additional_evidence: list[AttachmentResponse] = []
            by_res: dict[UUID, dict[str, list[AttachmentResponse]]] = {
                res.id: {"res": [], "disp": [], "reop": []} for res in resolutions
            }

            for att in attachments:
                proj = _attachment_to_response(att, restricted_by_privacy=restrict_staff)
                etype = EvidenceType(att.evidence_type)
                if etype == EvidenceType.CITIZEN_INITIAL:
                    original_evidence.append(proj)
                elif etype == EvidenceType.CITIZEN_ADDITIONAL:
                    additional_evidence.append(proj)
                elif att.resolution_id is not None and att.resolution_id in by_res:
                    if etype == EvidenceType.OFFICER_RESOLUTION:
                        by_res[att.resolution_id]["res"].append(proj)
                    elif etype == EvidenceType.CITIZEN_DISPUTE:
                        by_res[att.resolution_id]["disp"].append(proj)
                    elif etype == EvidenceType.CITIZEN_REOPEN:
                        by_res[att.resolution_id]["reop"].append(proj)

            cycles = [
                EvidenceComparisonCycleResponse(
                    resolution_id=res.id,
                    resolution_cycle=res.resolution_cycle,
                    resolved_at=ensure_utc(res.resolved_at),
                    resolution_evidence=by_res[res.id]["res"],
                    dispute_evidence=by_res[res.id]["disp"],
                    reopening_evidence=by_res[res.id]["reop"],
                )
                for res in resolutions
            ]
            return EvidenceComparisonResponse(
                grievance_id=grievance.id,
                original_evidence=original_evidence,
                additional_evidence=additional_evidence,
                resolution_cycles=cycles,
            )

    def assess_grievance_evidence(
        self,
        current_user: AuthenticatedUserContext,
        grievance_id: UUID,
    ) -> list[LinkedEvidenceAssessment]:
        """Assess linked original/resolution photos for an authorized staff member."""
        storage = self._require_enabled_and_storage()

        with self._open_session() as session:
            ev_repo = EvidenceRepository(session)
            grievance = ev_repo.get_grievance_by_id(grievance_id)
            if grievance is None:
                raise GrievanceNotFoundError("Grievance not found.")

            _, _, is_staff = self._resolve_read_actor(
                session,
                current_user,
                grievance,
                ev_repo,
            )
            if not is_staff:
                raise EvidenceForbiddenError(
                    "Evidence assessment is available to authorized staff only."
                )

            is_sensitive, identity_hiding = self._effective_sensitivity(
                session,
                grievance,
            )
            if is_sensitive or identity_hiding:
                return []

            attachments = ev_repo.list_linked_for_comparison(grievance.id)
            resolutions = ev_repo.list_resolutions_for_grievance(grievance.id)

            originals = [
                row for row in attachments
                if row.evidence_type == EvidenceType.CITIZEN_INITIAL.value
            ]
            resolution_photos = [
                row for row in attachments
                if row.evidence_type == EvidenceType.OFFICER_RESOLUTION.value
                and row.resolution_id is not None
            ]
            resolution_notes = {
                resolution.id: resolution.internal_resolution_notes
                for resolution in resolutions
            }

            # Copy only the fields needed after closing the database session.
            pair_rows = [
                (
                    before.id,
                    before.storage_bucket,
                    before.storage_object_key,
                    before.file_size_bytes,
                    before.content_sha256,
                    after.id,
                    after.storage_bucket,
                    after.storage_object_key,
                    after.file_size_bytes,
                    after.content_sha256,
                    resolution_notes.get(after.resolution_id),
                )
                for before in originals
                for after in resolution_photos
                if before.grievance_id == after.grievance_id
            ][:25]

        # Download each unique attachment at most once (avoids 2*N*M duplicate storage calls).
        downloaded_by_id: dict[UUID, bytes] = {}
        assessments: list[LinkedEvidenceAssessment] = []
        for (
            before_id,
            before_bucket,
            before_key,
            before_size,
            before_sha256,
            after_id,
            after_bucket,
            after_key,
            after_size,
            after_sha256,
            officer_note,
        ) in pair_rows:
            if before_id not in downloaded_by_id:
                downloaded_by_id[before_id] = self._download_assessment_image(
                    storage,
                    bucket=before_bucket,
                    object_key=before_key,
                    expected_size_bytes=before_size,
                    expected_sha256=before_sha256,
                )
            if after_id not in downloaded_by_id:
                downloaded_by_id[after_id] = self._download_assessment_image(
                    storage,
                    bucket=after_bucket,
                    object_key=after_key,
                    expected_size_bytes=after_size,
                    expected_sha256=after_sha256,
                )

            if officer_note:
                from ..intelligence.orchestration.redaction import redact_text

                safe_note: str | None = redact_text(officer_note)
            else:
                safe_note = None
            try:
                assessments.append(
                    assess_linked_evidence_pair(
                        before_attachment_id=before_id,
                        after_attachment_id=after_id,
                        before=EvidenceImage(image_bytes=downloaded_by_id[before_id]),
                        after=EvidenceImage(image_bytes=downloaded_by_id[after_id]),
                        officer_note=safe_note,
                    )
                )
            except ValueError:
                assessments.append(
                    LinkedEvidenceAssessment(
                        before_attachment_id=before_id,
                        after_attachment_id=after_id,
                        result=EvidenceAssessment(
                            assessment=AssessmentStatus.INCONCLUSIVE,
                            possible_reuse=False,
                            location_consistency=Consistency.UNKNOWN,
                            timestamp_consistency=Consistency.UNKNOWN,
                            quality_observations=(),
                            observations=(
                                "Evidence image could not be decoded for automated comparison; "
                                "manual human review is required.",
                            ),
                            repair_proven=False,
                        ),
                        officer_note=safe_note.strip() if safe_note and safe_note.strip() else None,
                    )
                )

        return assessments

    @staticmethod
    def _download_assessment_image(
        storage: EvidenceStoragePort,
        *,
        bucket: str,
        object_key: str,
        expected_size_bytes: int,
        expected_sha256: str,
    ) -> bytes:
        """Download one bounded image and verify its stored size and SHA-256."""
        try:
            data = storage.download_object(
                bucket=bucket,
                object_key=object_key,
                max_bytes=expected_size_bytes,
            )
        except EvidenceStorageError:
            raise EvidenceStorageUnavailableError(
                "Evidence image is unavailable for assessment."
            ) from None
        except Exception:
            raise EvidenceStorageUnavailableError(
                "Evidence image is unavailable for assessment."
            ) from None

        actual_sha256 = hashlib.sha256(data).hexdigest()
        if (
            len(data) != expected_size_bytes
            or not hmac.compare_digest(actual_sha256, expected_sha256)
        ):
            raise EvidenceStorageUnavailableError(
                "Evidence image integrity check failed before assessment."
            )
        return data

    def get_attachment_access(
        self,
        current_user: AuthenticatedUserContext,
        attachment_id: UUID,
        *,
        variant: EvidenceVariant,
    ) -> EvidenceAccessResponse:
        """Issue short-lived signed URL after fresh authz, privacy check & audit logging."""
        storage = self._require_enabled_and_storage()
        now = ensure_utc(self._clock())

        bucket: str
        object_key: str
        actor_role: str

        with self._open_session() as session:
            ev_repo = EvidenceRepository(session)
            att = ev_repo.get_by_id(attachment_id)
            if att is None or att.upload_status not in {
                AttachmentUploadStatus.READY.value,
                AttachmentUploadStatus.LINKED.value,
            }:
                raise EvidenceNotFoundError("Attachment was not found.")

            grievance = ev_repo.get_grievance_by_id(att.grievance_id)
            if grievance is None:
                raise EvidenceNotFoundError("Attachment was not found.")

            actor_role, _, is_staff = self._resolve_read_actor(
                session, current_user, grievance, ev_repo
            )

            # Unlinked READY officer evidence is visible only to uploading officer
            if att.upload_status == AttachmentUploadStatus.READY.value and att.uploaded_by != current_user.user_id:
                ev_repo.add_audit(
                    GrievanceAttachmentAudit(
                        attachment_id=att.id,
                        grievance_id=att.grievance_id,
                        event_type=EvidenceAuditEventType.ACCESS_DENIED.value,
                        actor_user_id=current_user.user_id,
                        actor_role=actor_role,
                        variant=variant.value,
                        detail_code="UNLINKED_EVIDENCE_FORBIDDEN",
                        occurred_at=now,
                    )
                )
                ev_repo.commit()
                raise EvidenceForbiddenError("Unfinalized evidence cannot be accessed by another actor.")

            is_sensitive, identity_hiding = self._effective_sensitivity(session, grievance)
            if is_staff and (is_sensitive or identity_hiding):
                ev_repo.add_audit(
                    GrievanceAttachmentAudit(
                        attachment_id=att.id,
                        grievance_id=att.grievance_id,
                        event_type=EvidenceAuditEventType.ACCESS_DENIED.value,
                        actor_user_id=current_user.user_id,
                        actor_role=actor_role,
                        variant=variant.value,
                        detail_code="SENSITIVE_EVIDENCE_RESTRICTED",
                        occurred_at=now,
                    )
                )
                ev_repo.commit()
                raise SensitiveEvidenceRestrictedError(
                    "Unredacted photographic evidence access is restricted for sensitive grievances."
                )

            bucket = att.storage_bucket
            object_key = (
                att.thumbnail_object_key
                if variant == EvidenceVariant.THUMBNAIL
                else att.storage_object_key
            )
            grievance_id = att.grievance_id
            ev_repo.rollback()

        # Perform HTTP signing outside open DB transaction
        ttl = self._settings.evidence_signed_url_ttl_seconds
        try:
            signed_url = storage.create_signed_url(
                bucket=bucket,
                object_key=object_key,
                expires_in_seconds=ttl,
            )
        except StorageObjectNotFoundError:
            raise EvidenceNotFoundError("Requested evidence object is unavailable.") from None
        except EvidenceStorageError:
            raise EvidenceStorageUnavailableError(
                "Evidence storage failed to issue temporary access URL."
            ) from None

        # Revalidate attachment status, caller auth, and sensitivity before releasing signed URL (E2)
        with self._open_session() as session:
            ev_repo = EvidenceRepository(session)
            att_now = ev_repo.get_by_id(attachment_id)
            if att_now is None or att_now.upload_status not in {
                AttachmentUploadStatus.READY.value,
                AttachmentUploadStatus.LINKED.value,
            }:
                ev_repo.rollback()
                raise EvidenceNotFoundError("Attachment was not found.")
            grv_now = ev_repo.get_grievance_by_id(att_now.grievance_id)
            if grv_now is None:
                ev_repo.rollback()
                raise EvidenceNotFoundError("Attachment was not found.")
            try:
                actor_role_now, _, is_staff_now = self._resolve_read_actor(
                    session, current_user, grv_now, ev_repo
                )
            except (AuthorizationError, GrievanceNotFoundError):
                ev_repo.add_audit(
                    GrievanceAttachmentAudit(
                        attachment_id=attachment_id,
                        grievance_id=grievance_id,
                        event_type=EvidenceAuditEventType.ACCESS_DENIED.value,
                        actor_user_id=current_user.user_id,
                        actor_role=actor_role,
                        variant=variant.value,
                        detail_code="ACCESS_REVOKED_BEFORE_RELEASE",
                        occurred_at=now,
                    )
                )
                ev_repo.commit()
                raise EvidenceNotFoundError("Attachment was not found.") from None
            if att_now.upload_status == AttachmentUploadStatus.READY.value and att_now.uploaded_by != current_user.user_id:
                ev_repo.add_audit(
                    GrievanceAttachmentAudit(
                        attachment_id=attachment_id,
                        grievance_id=grievance_id,
                        event_type=EvidenceAuditEventType.ACCESS_DENIED.value,
                        actor_user_id=current_user.user_id,
                        actor_role=actor_role_now,
                        variant=variant.value,
                        detail_code="UNLINKED_EVIDENCE_FORBIDDEN",
                        occurred_at=now,
                    )
                )
                ev_repo.commit()
                raise EvidenceForbiddenError("Unfinalized evidence cannot be accessed by another actor.")
            is_sensitive_now, identity_hiding_now = self._effective_sensitivity(session, grv_now)
            if is_staff_now and (is_sensitive_now or identity_hiding_now):
                ev_repo.add_audit(
                    GrievanceAttachmentAudit(
                        attachment_id=attachment_id,
                        grievance_id=grievance_id,
                        event_type=EvidenceAuditEventType.ACCESS_DENIED.value,
                        actor_user_id=current_user.user_id,
                        actor_role=actor_role_now,
                        variant=variant.value,
                        detail_code="SENSITIVE_EVIDENCE_RESTRICTED",
                        occurred_at=now,
                    )
                )
                ev_repo.commit()
                raise SensitiveEvidenceRestrictedError(
                    "Unredacted photographic evidence access is restricted for sensitive grievances."
                )

            ev_repo.add_audit(
                GrievanceAttachmentAudit(
                    attachment_id=attachment_id,
                    grievance_id=grievance_id,
                    event_type=EvidenceAuditEventType.ACCESS_AUTHORIZED.value,
                    actor_user_id=current_user.user_id,
                    actor_role=actor_role_now,
                    variant=variant.value,
                    detail_code="ACCESS_GRANTED",
                    occurred_at=now,
                )
            )
            ev_repo.add_audit(
                GrievanceAttachmentAudit(
                    attachment_id=attachment_id,
                    grievance_id=grievance_id,
                    event_type=EvidenceAuditEventType.SIGNED_ACCESS_ISSUED.value,
                    actor_user_id=current_user.user_id,
                    actor_role=actor_role_now,
                    variant=variant.value,
                    detail_code=f"TTL_{ttl}",
                    occurred_at=now,
                )
            )
            ev_repo.commit()

        return EvidenceAccessResponse(
            attachment_id=attachment_id,
            variant=variant,
            access_url=signed_url,
            expires_in_seconds=ttl,
        )

    def delete_attachment(
        self,
        current_user: AuthenticatedUserContext,
        attachment_id: UUID,
    ) -> AttachmentDeleteResponse:
        """Authorize deletion of pending or unlocked citizen evidence and clean Storage safely."""
        storage = self._require_enabled_and_storage()
        AuthorizationService.require_active(current_user)
        now = ensure_utc(self._clock())

        bucket: str
        image_key: str
        thumb_key: str
        grievance_id: UUID
        actor_role: str

        # Phase 1: Global lock order (grievance -> attachment), authorize, and mark DELETE_PENDING
        with self._open_session() as session:
            ev_repo = EvidenceRepository(session)
            try:
                att_lookup = ev_repo.get_by_id(attachment_id)
                if att_lookup is None:
                    raise EvidenceNotFoundError("Attachment not found.")

                grievance = ev_repo.lock_grievance_for_update(att_lookup.grievance_id)
                if grievance is None:
                    raise EvidenceNotFoundError("Attachment not found.")

                att = ev_repo.get_by_id_for_update(attachment_id)
                if att is None:
                    raise EvidenceNotFoundError("Attachment not found.")

                if current_user.platform_role == PlatformRole.CITIZEN:
                    if grievance.citizen_id != current_user.user_id or att.uploaded_by != current_user.user_id:
                        raise EvidenceNotFoundError("Attachment not found.")
                    actor_role = "CITIZEN"
                elif current_user.platform_role == PlatformRole.STAFF:
                    wf_repo = GrievanceWorkflowRepository(session)
                    actor_db = wf_repo.get_active_membership_for_user_in_department(
                        current_user.user_id, grievance.department_id
                    )
                    if actor_db is None or not actor_db.membership_active or not actor_db.profile_active:
                        raise EvidenceNotFoundError("Attachment not found.")
                    if att.uploaded_by != actor_db.user_id:
                        raise EvidenceForbiddenError(
                            "Only the uploading officer may remove pending resolution evidence."
                        )
                    actor_role = actor_db.department_role
                    if actor_db.department_role == DepartmentRole.OFFICER.value:
                        active_asgn = ev_repo.get_active_assignment(grievance.id)
                        if active_asgn is None or active_asgn.id != att.assignment_id or active_asgn.officer_membership_id != actor_db.membership_id:
                            raise EvidenceForbiddenError(
                                "Cannot delete evidence after reassignment."
                            )
                else:
                    raise EvidenceNotFoundError("Attachment not found.")

                if att.upload_status == AttachmentUploadStatus.DELETED.value:
                    raise EvidenceNotFoundError("Attachment not found.")

                if att.failure_code in QUARANTINED_FAILURE_CODES:
                    raise EvidenceForbiddenError(
                        "Quarantined evidence is locked for integrity investigation and cannot be deleted."
                    )

                if (
                    att.processing_lease_expires_at is not None
                    and ensure_utc(att.processing_lease_expires_at) > now
                ):
                    raise IdempotencyConflictError(
                        "Cannot delete attachment while an active upload or cleanup operation is in progress."
                    )

                if att.upload_status == AttachmentUploadStatus.LINKED.value:
                    if att.evidence_type in {
                        EvidenceType.OFFICER_RESOLUTION.value,
                        EvidenceType.CITIZEN_DISPUTE.value,
                        EvidenceType.CITIZEN_REOPEN.value,
                    }:
                        raise EvidenceForbiddenError(
                            "Linked resolution, dispute, and reopening evidence cannot be deleted."
                        )
                    if (
                        att.evidence_type != EvidenceType.CITIZEN_INITIAL.value
                        or GrievanceStatus(grievance.status) != GrievanceStatus.SUBMITTED
                        or ev_repo.has_any_workflow_lock(grievance.id)
                    ):
                        raise EvidenceForbiddenError(
                            "Citizen evidence is locked by workflow progression and cannot be deleted."
                        )

                bucket = att.storage_bucket
                image_key = att.storage_object_key
                thumb_key = att.thumbnail_object_key
                grievance_id = att.grievance_id
                delete_attempt_id = uuid.uuid4()
                delete_lease_expires_at = now + timedelta(
                    seconds=self._settings.evidence_processing_lease_seconds
                )

                att.upload_attempt_id = delete_attempt_id
                att.processing_lease_expires_at = delete_lease_expires_at
                if att.upload_status != AttachmentUploadStatus.DELETE_PENDING.value:
                    att.upload_status = AttachmentUploadStatus.DELETE_PENDING.value
                    att.deleted_by = current_user.user_id
                    att.version += 1
                att.updated_at = now
                ev_repo.commit()
            except (EvidenceNotFoundError, EvidenceForbiddenError, IdempotencyConflictError):
                ev_repo.rollback()
                raise
            except (RepositoryValidationError, RepositoryIntegrityError, RepositoryDatabaseError, SQLAlchemyError) as exc:
                ev_repo.rollback()
                raise self._translate_repo_error(exc) from None

        # Phase 2: Delete Storage objects individually and independently confirm absence (FIX-03)
        img_cleared = False
        thumb_cleared = False
        if ensure_utc(self._clock()) < delete_lease_expires_at:
            img_cleared = self._delete_and_confirm_absent(
                storage, bucket=bucket, object_key=image_key
            )
            thumb_cleared = self._delete_and_confirm_absent(
                storage, bucket=bucket, object_key=thumb_key
            )

        if not (img_cleared and thumb_cleared):
            try:
                with self._open_session() as session:
                    ev_repo = EvidenceRepository(session)
                    ev_repo.lock_grievance_for_update(grievance_id)
                    att = ev_repo.get_by_id_for_update(attachment_id)
                    if (
                        att is not None
                        and att.upload_attempt_id == delete_attempt_id
                        and att.upload_status == AttachmentUploadStatus.DELETE_PENDING.value
                    ):
                        if img_cleared:
                            att.storage_object_written = False
                        if thumb_cleared:
                            att.thumbnail_object_written = False
                        att.processing_lease_expires_at = None
                        att.updated_at = now
                        ev_repo.commit()
                    else:
                        ev_repo.rollback()
            except Exception:
                pass
            raise EvidenceStorageUnavailableError(
                "Private storage cleanup failed or could not confirm object removal; deletion remains queued for recovery."
            ) from None

        # Phase 3: Finalize DELETED state + single audit row (global lock order: grievance -> attachment)
        with self._open_session() as session:
            ev_repo = EvidenceRepository(session)
            ev_repo.lock_grievance_for_update(grievance_id)
            att = ev_repo.get_by_id_for_update(attachment_id)
            if att is None:
                raise EvidenceNotFoundError("Attachment not found.")
            if att.upload_status == AttachmentUploadStatus.DELETED.value:
                deleted_at = ensure_utc(att.deleted_at) if att.deleted_at is not None else now
                ev_repo.rollback()
                return AttachmentDeleteResponse(
                    attachment_id=att.id,
                    grievance_id=att.grievance_id,
                    upload_status=AttachmentUploadStatus.DELETED,
                    deleted_at=deleted_at,
                )
            att.storage_object_written = False
            att.thumbnail_object_written = False
            att.processing_lease_expires_at = None
            att.upload_status = AttachmentUploadStatus.DELETED.value
            att.deleted_at = now
            att.updated_at = now
            att.version += 1
            ev_repo.add_audit(
                GrievanceAttachmentAudit(
                    attachment_id=att.id,
                    grievance_id=grievance_id,
                    event_type=EvidenceAuditEventType.EVIDENCE_DELETED.value,
                    actor_user_id=current_user.user_id,
                    actor_role=actor_role,
                    detail_code="AUTHORIZED_DELETE",
                    occurred_at=now,
                )
            )
            ev_repo.commit()
            return AttachmentDeleteResponse(
                attachment_id=att.id,
                grievance_id=att.grievance_id,
                upload_status=AttachmentUploadStatus.DELETED,
                deleted_at=now,
            )

    def link_prepared_attachments_in_tx(
        self,
        session: Session,
        *,
        grievance_id: UUID,
        actor_user_id: UUID,
        actor_role: str,
        evidence_type: EvidenceType,
        attachment_ids: list[UUID],
        assignment_id: UUID | None = None,
        resolution_id: UUID | None = None,
        feedback_id: UUID | None = None,
        reopening_id: UUID | None = None,
        occurred_at: datetime,
    ) -> list[UUID]:
        """Atomically validate and transition prepared READY attachments -> LINKED inside caller tx."""
        if not attachment_ids:
            return []
        if len(set(attachment_ids)) != len(attachment_ids):
            raise InvalidEvidenceAssociationError("Duplicate attachment IDs are not permitted.")
        max_quota = self._quota_for_type(evidence_type)
        if len(attachment_ids) > max_quota:
            raise EvidenceQuotaExceededError(
                f"At most {max_quota} attachments may be linked for {evidence_type.value}."
            )

        ev_repo = EvidenceRepository(session)
        rows = ev_repo.list_by_ids_for_update(attachment_ids)
        by_id = {r.id: r for r in rows}

        linked_ids: list[UUID] = []
        for att_id in attachment_ids:
            att = by_id.get(att_id)
            if att is None:
                raise InvalidEvidenceAssociationError("Referenced evidence attachment was not found.")
            if att.grievance_id != grievance_id:
                raise InvalidEvidenceAssociationError(
                    "Referenced evidence attachment belongs to a different grievance."
                )
            if att.evidence_type != evidence_type.value:
                raise InvalidEvidenceAssociationError(
                    f"Attachment classification must be {evidence_type.value}."
                )
            if att.uploaded_by != actor_user_id:
                raise InvalidEvidenceAssociationError(
                    "Referenced evidence attachment was not uploaded by the acting user."
                )
            if att.upload_status != AttachmentUploadStatus.READY.value:
                raise InvalidEvidenceAssociationError(
                    "Referenced evidence attachment is not in READY finalized state."
                )
            if not att.storage_object_written or not att.thumbnail_object_written:
                raise InvalidEvidenceAssociationError(
                    "Referenced evidence objects have not been completely stored."
                )
            if evidence_type == EvidenceType.OFFICER_RESOLUTION:
                if assignment_id is None or att.assignment_id != assignment_id or att.resolution_id is not None:
                    raise InvalidEvidenceAssociationError(
                        "Officer resolution attachment does not match the active assignment."
                    )
                att.resolution_id = resolution_id
            elif evidence_type == EvidenceType.CITIZEN_DISPUTE:
                if resolution_id is None or att.resolution_id != resolution_id or att.feedback_id is not None:
                    raise InvalidEvidenceAssociationError(
                        "Dispute attachment does not match the target resolution cycle."
                    )
                att.feedback_id = feedback_id
                att.reopening_id = reopening_id
            elif evidence_type == EvidenceType.CITIZEN_REOPEN:
                if resolution_id is None or att.resolution_id != resolution_id or att.reopening_id is not None:
                    raise InvalidEvidenceAssociationError(
                        "Reopening attachment does not match the target resolution cycle."
                    )
                att.reopening_id = reopening_id

            att.upload_status = AttachmentUploadStatus.LINKED.value
            att.updated_at = occurred_at
            att.version += 1
            ev_repo.add_audit(
                GrievanceAttachmentAudit(
                    attachment_id=att.id,
                    grievance_id=grievance_id,
                    event_type=EvidenceAuditEventType.EVIDENCE_LINKED.value,
                    actor_user_id=actor_user_id,
                    actor_role=actor_role,
                    detail_code=evidence_type.value,
                    occurred_at=occurred_at,
                )
            )
            linked_ids.append(att.id)

        ev_repo.flush()
        return linked_ids

    def list_authorized_ai_evidence(
        self,
        grievance_id: UUID,
    ) -> list[AiEvidenceItem]:
        """Internal read-only projection for future vision models (non-sensitive LINKED items only)."""
        with self._open_session() as session:
            ev_repo = EvidenceRepository(session)
            grievance = ev_repo.get_grievance_by_id(grievance_id)
            if grievance is None:
                return []
            is_sensitive, identity_hiding = self._effective_sensitivity(session, grievance)
            if is_sensitive or identity_hiding:
                return []
            rows = EvidenceRepository(session).list_linked_for_comparison(grievance.id)
            return [
                AiEvidenceItem(
                    attachment_id=r.id,
                    grievance_id=r.grievance_id,
                    evidence_type=EvidenceType(r.evidence_type),
                    storage_bucket=r.storage_bucket,
                    storage_object_key=r.storage_object_key,
                    thumbnail_object_key=r.thumbnail_object_key,
                    mime_type=r.mime_type,
                    content_sha256=r.content_sha256,
                    width=r.width,
                    height=r.height,
                    resolution_id=r.resolution_id,
                    created_at=ensure_utc(r.created_at),
                )
                for r in rows
            ]

    def cleanup_expired_and_failed(
        self,
        *,
        confirm_delete: bool = False,
        batch_size: int | None = None,
        ready_retention_seconds: int | None = None,
    ) -> dict[str, int]:
        """Dry-run by default; reconciles expired, failed, delete-pending, and abandoned READY objects.

        Always validates parameter bounds, excludes quarantined integrity-mismatched rows,
        claims exclusive DELETE_PENDING ownership leases, and reconciles BOTH canonical
        object keys regardless of database written flags (handling ambiguous upload timeouts).
        """
        if batch_size is not None:
            if type(batch_size) is not int or batch_size <= 0 or batch_size > 500:
                raise ValueError("batch_size must be an integer between 1 and 500.")
        if ready_retention_seconds is not None:
            if (
                type(ready_retention_seconds) is not int
                or ready_retention_seconds < 60
                or ready_retention_seconds > 2592000
            ):
                raise ValueError("ready_retention_seconds must be an integer between 60 and 2592000.")

        now = ensure_utc(self._clock())
        limit = batch_size if batch_size is not None else self._settings.evidence_cleanup_batch_size
        retention = (
            ready_retention_seconds
            if ready_retention_seconds is not None
            else self._settings.evidence_ready_retention_seconds
        )
        ready_expired_before = now - timedelta(seconds=retention)
        cleanup_lease_expires_at = now + timedelta(
            seconds=self._settings.evidence_processing_lease_seconds
        )
        candidates_info: list[
            tuple[UUID, UUID, str, str, str, str, int, str, int, UUID]
        ] = []
        skipped_active = 0
        quarantined_skipped = 0
        expired_marked = 0

        with self._open_session() as session:
            ev_repo = EvidenceRepository(session)
            candidates = ev_repo.list_cleanup_candidates(
                expired_before=now,
                ready_expired_before=ready_expired_before,
                limit=limit,
            )
            skipped_active = ev_repo.count_active_processing_leases(now=now)
            quarantined_skipped = ev_repo.count_quarantined()
            if not confirm_delete:
                count = len(candidates)
                ev_repo.rollback()
                return {
                    "candidates_found": count,
                    "expired_marked": 0,
                    "deleted_count": 0,
                    "storage_errors": 0,
                    "skipped_active": skipped_active,
                    "quarantined_skipped": quarantined_skipped,
                }

            for att in candidates:
                claim_id = uuid.uuid4()
                if att.upload_status != AttachmentUploadStatus.DELETE_PENDING.value:
                    if att.upload_status in {
                        AttachmentUploadStatus.PENDING.value,
                        AttachmentUploadStatus.READY.value,
                    }:
                        expired_marked += 1
                    att.upload_status = AttachmentUploadStatus.DELETE_PENDING.value
                    att.version += 1
                att.upload_attempt_id = claim_id
                att.processing_lease_expires_at = cleanup_lease_expires_at
                att.updated_at = now
                candidates_info.append(
                    (
                        att.id,
                        att.grievance_id,
                        att.storage_bucket,
                        att.storage_object_key,
                        att.thumbnail_object_key,
                        att.content_sha256,
                        int(att.file_size_bytes),
                        att.thumbnail_sha256,
                        int(att.thumbnail_size_bytes),
                        claim_id,
                    )
                )
            ev_repo.commit()

        storage = self._require_enabled_and_storage()
        deleted_count = 0
        storage_errors = 0

        for (
            att_id,
            grv_id,
            bucket,
            img_key,
            thm_key,
            img_sha,
            img_size,
            thm_sha,
            thm_size,
            claim_id,
        ) in candidates_info:
            img_cleared = False
            thumb_cleared = False
            img_mismatched = False
            thumb_mismatched = False
            row_error = False

            if ensure_utc(self._clock()) >= cleanup_lease_expires_at:
                row_error = True
            else:
                # Reconcile BOTH canonical keys via bounded integrity checks (FIX-04B)
                img_state = self._verify_existing_object_integrity(
                    storage,
                    bucket=bucket,
                    object_key=img_key,
                    expected_sha256=img_sha,
                    expected_size_bytes=img_size,
                )
                if img_state == "MISSING":
                    img_cleared = True
                elif img_state == "OK":
                    if ensure_utc(self._clock()) < cleanup_lease_expires_at:
                        if self._delete_and_confirm_absent(
                            storage, bucket=bucket, object_key=img_key
                        ):
                            img_cleared = True
                        else:
                            row_error = True
                    else:
                        row_error = True
                elif img_state == "MISMATCH":
                    img_mismatched = True
                else:
                    row_error = True

                thm_state = self._verify_existing_object_integrity(
                    storage,
                    bucket=bucket,
                    object_key=thm_key,
                    expected_sha256=thm_sha,
                    expected_size_bytes=thm_size,
                )
                if thm_state == "MISSING":
                    thumb_cleared = True
                elif thm_state == "OK":
                    if ensure_utc(self._clock()) < cleanup_lease_expires_at:
                        if self._delete_and_confirm_absent(
                            storage, bucket=bucket, object_key=thm_key
                        ):
                            thumb_cleared = True
                        else:
                            row_error = True
                    else:
                        row_error = True
                elif thm_state == "MISMATCH":
                    thumb_mismatched = True
                else:
                    row_error = True

            if img_mismatched or thumb_mismatched:
                quarantined_skipped += 1
                with self._open_session() as session:
                    ev_repo = EvidenceRepository(session)
                    ev_repo.lock_grievance_for_update(grv_id)
                    att = ev_repo.get_by_id_for_update(att_id)
                    if (
                        att is not None
                        and att.upload_status == AttachmentUploadStatus.DELETE_PENDING.value
                        and att.upload_attempt_id == claim_id
                    ):
                        if img_cleared:
                            att.storage_object_written = False
                        elif img_mismatched:
                            att.storage_object_written = True
                        if thumb_cleared:
                            att.thumbnail_object_written = False
                        elif thumb_mismatched:
                            att.thumbnail_object_written = True
                        att.failure_code = "STORAGE_OBJECT_INTEGRITY_MISMATCH"
                        att.processing_lease_expires_at = None
                        att.updated_at = now
                        ev_repo.add_audit(
                            GrievanceAttachmentAudit(
                                attachment_id=att.id,
                                grievance_id=grv_id,
                                event_type=EvidenceAuditEventType.UPLOAD_FAILED.value,
                                actor_user_id=None,
                                actor_role="SYSTEM",
                                detail_code="CLEANUP_INTEGRITY_QUARANTINE",
                                occurred_at=now,
                            )
                        )
                        ev_repo.commit()
                    else:
                        ev_repo.rollback()
                continue

            if row_error:
                storage_errors += 1
                with self._open_session() as session:
                    ev_repo = EvidenceRepository(session)
                    ev_repo.lock_grievance_for_update(grv_id)
                    att = ev_repo.get_by_id_for_update(att_id)
                    if (
                        att is not None
                        and att.upload_status == AttachmentUploadStatus.DELETE_PENDING.value
                        and att.upload_attempt_id == claim_id
                    ):
                        if img_cleared:
                            att.storage_object_written = False
                        if thumb_cleared:
                            att.thumbnail_object_written = False
                        att.processing_lease_expires_at = None
                        att.updated_at = now
                        ev_repo.commit()
                    else:
                        ev_repo.rollback()
                continue

            with self._open_session() as session:
                ev_repo = EvidenceRepository(session)
                ev_repo.lock_grievance_for_update(grv_id)
                att = ev_repo.get_by_id_for_update(att_id)
                if (
                    att is None
                    or att.upload_status != AttachmentUploadStatus.DELETE_PENDING.value
                    or att.upload_attempt_id != claim_id
                ):
                    ev_repo.rollback()
                    continue
                att.storage_object_written = False
                att.thumbnail_object_written = False
                att.processing_lease_expires_at = None
                att.upload_status = AttachmentUploadStatus.DELETED.value
                att.deleted_at = now
                att.updated_at = now
                att.version += 1
                ev_repo.add_audit(
                    GrievanceAttachmentAudit(
                        attachment_id=att.id,
                        grievance_id=grv_id,
                        event_type=EvidenceAuditEventType.CLEANUP_COMPLETED.value,
                        actor_user_id=None,
                        actor_role="SYSTEM",
                        detail_code="EXPIRED_OR_FAILED_CLEANUP",
                        occurred_at=now,
                    )
                )
                ev_repo.commit()
                deleted_count += 1

        return {
            "candidates_found": len(candidates_info),
            "expired_marked": expired_marked,
            "deleted_count": deleted_count,
            "storage_errors": storage_errors,
            "skipped_active": skipped_active,
            "quarantined_skipped": quarantined_skipped,
        }
