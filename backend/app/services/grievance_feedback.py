from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy.exc import SQLAlchemyError

from ..models.grievance_event import GrievanceEvent
from ..models.grievance_feedback import (
    GrievanceFeedback,
    GrievanceFeedbackRequest,
    GrievanceReopening,
)
from ..repositories.department_coordination import DepartmentTaskRepository
from ..repositories.grievance import GrievanceRepository
from ..repositories.grievance_escalation import GrievanceEscalationRepository
from ..repositories.grievance_feedback import GrievanceFeedbackRepository
from ..repositories.pagination import (
    PaginationRequest,
    RepositoryDatabaseError,
    RepositoryIntegrityError,
    RepositoryUnavailableError,
    RepositoryValidationError,
)
from ..schemas.auth import AuthenticatedUserContext
from ..schemas.common import PaginationParams
from ..schemas.evidence import EvidenceType
from ..schemas.grievance import GrievanceStatus
from ..schemas.grievance_event import GrievanceActorType
from ..schemas.grievance_feedback import (
    CitizenFeedbackAction,
    CitizenFeedbackActionResponse,
    CitizenFeedbackDecision,
    CitizenFeedbackItem,
    CitizenGrievanceFeedbackHistoryResponse,
    CitizenReopeningItem,
    CitizenResolutionCycleItem,
    GrievanceConfirmResolutionRequest,
    GrievanceDisputeResolutionRequest,
    GrievanceReopenRequest,
    ReopeningSource,
)
from ..schemas.identity import PlatformRole
from ._support import repository_pagination
from .authorization import AuthorizationError, AuthorizationService
from .evidence import link_prepared_attachments_in_tx
from .exceptions import (
    AssignmentConflictError,
    DuplicateDecisionError,
    EvidenceQuotaExceededError,
    GrievanceAlreadyReopenedError,
    GrievanceNotFoundError,
    GrievanceUnavailableError,
    GrievanceVersionConflictError,
    IdempotencyConflictError,
    InvalidEvidenceAssociationError,
    InvalidStatusTransitionError,
    ResolutionMismatchError,
    ResolutionNotAvailableError,
    ServiceDataIntegrityError,
    ServiceValidationError,
)
from .grievance_feedback_policy import (
    CITIZEN_ACTION_SPECS,
    compute_available_citizen_actions,
    compute_citizen_feedback_fingerprint,
)
from .grievance_policy import Clock, ensure_utc, utc_now
from .grievance_workflow_policy import compute_resolution_sla_metrics
from .notification_outbox import NotificationOutboxService


class GrievanceFeedbackService:
    """Application service orchestrating citizen resolution confirmation, disputes, and reopening.

    PostgreSQL write lock ordering (deadlock-free hierarchy aligned with Phase 5B):
      1. app.grievances (FOR UPDATE)
      2. app.profiles (FOR UPDATE)
      3. app.grievance_assignments (FOR UPDATE)
      4. app.grievance_resolutions (FOR UPDATE)
      5. app.grievance_feedback (FOR UPDATE)
      6. app.grievance_reopenings (FOR UPDATE)
    """

    def __init__(
        self,
        feedback_repository: GrievanceFeedbackRepository,
        grievance_repository: GrievanceRepository,
        *,
        clock: Clock = utc_now,
        notification_outbox: NotificationOutboxService | None = None,
        escalation_repository: GrievanceEscalationRepository | None = None,
        department_task_repository: DepartmentTaskRepository | None = None,
    ) -> None:
        self._feedback = feedback_repository
        self._grievances = grievance_repository
        self._clock = clock
        self._notifications = notification_outbox
        self._escalations = escalation_repository
        self._department_tasks = department_task_repository

    def _resolve_e07_state(
        self,
        grievance_id: UUID,
        resolved_at: datetime,
    ) -> None:
        if self._escalations is not None and not (
            self._escalations.resolve_state_for_terminal_grievance(
                grievance_id=grievance_id,
                resolved_at=resolved_at,
            )
        ):
            raise ServiceDataIntegrityError(
                "E07 state changed while resolving the grievance."
            )

    def _reactivate_e07_state(self, grievance_id: UUID) -> None:
        if self._escalations is not None and not (
            self._escalations.reactivate_state_for_reopened_grievance(
                grievance_id=grievance_id,
            )
        ):
            raise ServiceDataIntegrityError(
                "E07 state changed while reopening the grievance."
            )

    def _translate_repo_error(self, exc: Exception) -> Exception:
        if isinstance(exc, RepositoryValidationError):
            return ServiceValidationError("Citizen feedback input is invalid.")
        if isinstance(exc, RepositoryIntegrityError):
            return ServiceDataIntegrityError("Citizen feedback mutation violates database constraints.")
        if isinstance(exc, (RepositoryUnavailableError, RepositoryDatabaseError, SQLAlchemyError)):
            return GrievanceUnavailableError("Citizen feedback service is temporarily unavailable.")
        return exc

    def _lock_citizen_grievance_context(
        self,
        current_user: AuthenticatedUserContext,
        grievance_id: UUID,
    ):
        citizen = AuthorizationService.require_citizen(current_user)
        grievance = self._feedback.lock_grievance_for_citizen_update(
            citizen.user_id,
            grievance_id,
        )
        if grievance is None:
            self._feedback.rollback()
            raise GrievanceNotFoundError("Grievance was not found.")

        profile = self._feedback.lock_citizen_profile_for_update(citizen.user_id)
        if (
            profile is None
            or not profile.is_active
            or profile.platform_role != PlatformRole.CITIZEN.value
        ):
            self._feedback.rollback()
            raise AuthorizationError("Authenticated citizen account is inactive or unauthorized.")
        return grievance, profile

    def _build_safe_citizen_replay_response(
        self,
        *,
        grievance,
        actor_user_id: UUID,
        existing_req: GrievanceFeedbackRequest,
    ) -> CitizenFeedbackActionResponse:
        if (
            existing_req.actor_user_id != actor_user_id
            or existing_req.grievance_id != grievance.id
            or grievance.citizen_id != actor_user_id
        ):
            raise ServiceDataIntegrityError("Recorded feedback request ownership is inconsistent.")
        try:
            action = CitizenFeedbackAction(existing_req.action_type)
        except ValueError:
            raise ServiceDataIntegrityError("Recorded feedback request action is unsupported.") from None

        spec = CITIZEN_ACTION_SPECS[action]
        if (
            existing_req.previous_status != spec.allowed_previous_status.value
            or existing_req.resulting_status != spec.next_status.value
            or existing_req.resulting_version < 2
        ):
            raise ServiceDataIntegrityError("Recorded feedback request transition is inconsistent.")

        res = self._feedback.get_resolution_by_id(existing_req.resolution_id)
        if res is None or res.grievance_id != grievance.id:
            raise ServiceDataIntegrityError("Recorded resolution outcome is missing or mismatched.")

        feedback_id: UUID
        reopening_id: UUID | None = None
        resolution_cycle: int = res.resolution_cycle

        if action == CitizenFeedbackAction.REOPEN_CLOSED_GRIEVANCE:
            ro = self._feedback.get_reopening_by_id(existing_req.result_reference)
            if (
                ro is None
                or ro.id != existing_req.result_reference
                or ro.grievance_id != grievance.id
                or ro.resolution_id != existing_req.resolution_id
                or ro.resolution_cycle != res.resolution_cycle
                or ro.citizen_id != actor_user_id
                or ro.reopening_source != ReopeningSource.CLOSED_GRIEVANCE_REOPEN.value
                or ro.previous_status != GrievanceStatus.CLOSED.value
                or ro.resulting_status != GrievanceStatus.REOPENED.value
                or ro.resulting_version != existing_req.resulting_version
            ):
                raise ServiceDataIntegrityError("Recorded reopening outcome is missing or inconsistent.")

            fb = self._feedback.get_feedback_by_id(ro.related_feedback_id)
            if (
                fb is None
                or fb.id != ro.related_feedback_id
                or fb.grievance_id != grievance.id
                or fb.resolution_id != existing_req.resolution_id
                or fb.resolution_cycle != res.resolution_cycle
                or fb.citizen_id != actor_user_id
                or fb.decision != CitizenFeedbackDecision.CONFIRM.value
                or fb.previous_status != GrievanceStatus.RESOLVED.value
                or fb.resulting_status != GrievanceStatus.CLOSED.value
                or fb.resulting_version >= ro.resulting_version
            ):
                raise ServiceDataIntegrityError("Recorded reopening feedback reference is inconsistent.")
            feedback_id = fb.id
            reopening_id = ro.id
        else:
            expected_decision = (
                CitizenFeedbackDecision.CONFIRM.value
                if action == CitizenFeedbackAction.CONFIRM_RESOLUTION
                else CitizenFeedbackDecision.DISPUTE.value
            )
            fb = self._feedback.get_feedback_by_id(existing_req.result_reference)
            if (
                fb is None
                or fb.id != existing_req.result_reference
                or fb.grievance_id != grievance.id
                or fb.resolution_id != existing_req.resolution_id
                or fb.resolution_cycle != res.resolution_cycle
                or fb.citizen_id != actor_user_id
                or fb.decision != expected_decision
                or fb.previous_status != existing_req.previous_status
                or fb.resulting_status != existing_req.resulting_status
                or fb.resulting_version != existing_req.resulting_version
            ):
                raise ServiceDataIntegrityError("Recorded feedback outcome is missing or inconsistent.")
            feedback_id = fb.id
            if action == CitizenFeedbackAction.DISPUTE_RESOLUTION:
                ro = self._feedback.get_reopening_for_resolution(existing_req.resolution_id)
                if (
                    ro is None
                    or ro.related_feedback_id != fb.id
                    or ro.grievance_id != grievance.id
                    or ro.resolution_id != existing_req.resolution_id
                    or ro.resolution_cycle != res.resolution_cycle
                    or ro.citizen_id != actor_user_id
                    or ro.reopening_source != ReopeningSource.RESOLUTION_DISPUTE.value
                    or ro.previous_status != GrievanceStatus.RESOLVED.value
                    or ro.resulting_status != GrievanceStatus.REOPENED.value
                    or ro.resulting_version != existing_req.resulting_version
                ):
                    raise ServiceDataIntegrityError(
                        "Recorded dispute outcome is missing its associated reopening record."
                    )
                reopening_id = ro.id

        return CitizenFeedbackActionResponse(
            grievance_id=grievance.id,
            tracking_number=grievance.tracking_number,
            resolution_id=existing_req.resolution_id,
            resolution_cycle=resolution_cycle,
            action=action,
            previous_status=GrievanceStatus(existing_req.previous_status),
            status=GrievanceStatus(existing_req.resulting_status),
            version=existing_req.resulting_version,
            feedback_id=feedback_id,
            reopening_id=reopening_id,
            decided_at=ensure_utc(existing_req.created_at),
            idempotent_replay=True,
        )

    def confirm_resolution(
        self,
        current_user: AuthenticatedUserContext,
        grievance_id: UUID,
        payload: GrievanceConfirmResolutionRequest,
        *,
        idempotency_key: UUID,
    ) -> CitizenFeedbackActionResponse:
        spec = CITIZEN_ACTION_SPECS[CitizenFeedbackAction.CONFIRM_RESOLUTION]
        now = ensure_utc(self._clock())
        try:
            grievance, profile = self._lock_citizen_grievance_context(
                current_user,
                grievance_id,
            )
            fingerprint = compute_citizen_feedback_fingerprint(
                action=spec.action,
                grievance_id=grievance_id,
                resolution_id=payload.resolution_id,
                expected_version=payload.expected_version,
                payload={
                    "rating": payload.rating,
                    "comment": payload.comment,
                },
            )
            existing_req = self._feedback.get_feedback_request_by_idempotency_key(
                actor_user_id=profile.id,
                grievance_id=grievance_id,
                action_type=spec.action.value,
                idempotency_key=idempotency_key,
            )
            if existing_req is not None:
                if existing_req.request_fingerprint != fingerprint:
                    raise IdempotencyConflictError(
                        "Idempotency-Key was already used with different confirmation parameters."
                    )
                replay = self._build_safe_citizen_replay_response(
                    grievance=grievance,
                    actor_user_id=profile.id,
                    existing_req=existing_req,
                )
                self._feedback.rollback()
                return replay

            has_active = self._feedback.has_active_assignment_for_update(grievance_id)
            latest_res = self._feedback.lock_latest_resolution_for_update(grievance_id)
            existing_fb = (
                self._feedback.lock_feedback_for_resolution(latest_res.id)
                if latest_res is not None
                else None
            )

            if grievance.version != payload.expected_version:
                raise GrievanceVersionConflictError(
                    "Grievance version has changed; refresh before confirming resolution."
                )
            previous_status = GrievanceStatus(grievance.status)
            if previous_status != spec.allowed_previous_status:
                raise InvalidStatusTransitionError(
                    f"Cannot confirm resolution when grievance status is {previous_status.value}."
                )
            if has_active:
                raise AssignmentConflictError(
                    "Cannot confirm resolution while an active assignment exists."
                )
            if latest_res is None:
                raise ResolutionNotAvailableError(
                    "No resolution record is available to confirm."
                )
            if latest_res.id != payload.resolution_id:
                raise ResolutionMismatchError(
                    "Confirmation must target the latest resolution cycle."
                )
            if existing_fb is not None:
                raise DuplicateDecisionError(
                    "A citizen feedback decision has already been recorded for this resolution."
                )

            if (
                self._department_tasks is not None
                and self._department_tasks.tables_present()
            ):
                gate = self._department_tasks.evaluate_closure_gate(grievance.id)
                if not gate.can_close:
                    raise InvalidStatusTransitionError(gate.reason)

            new_version = grievance.version + 1
            feedback = GrievanceFeedback(
                grievance_id=grievance.id,
                resolution_id=latest_res.id,
                resolution_cycle=latest_res.resolution_cycle,
                citizen_id=profile.id,
                decision=CitizenFeedbackDecision.CONFIRM.value,
                confirmation_comment=payload.comment,
                dispute_reason=None,
                satisfaction_rating=payload.rating,
                previous_status=previous_status.value,
                resulting_status=spec.next_status.value,
                resulting_version=new_version,
                created_at=now,
            )
            self._feedback.add_and_flush(feedback)

            grievance.status = spec.next_status.value
            grievance.version = new_version
            grievance.updated_at = now
            self._feedback.flush()
            self._resolve_e07_state(grievance.id, now)

            event_seq = self._feedback.get_next_event_sequence(grievance.id)
            confirm_event = GrievanceEvent(
                grievance_id=grievance.id,
                event_type=spec.event_type.value,
                previous_status=previous_status.value,
                new_status=spec.next_status.value,
                actor_type=GrievanceActorType.CITIZEN.value,
                actor_user_id=profile.id,
                occurred_at=now,
                event_sequence=event_seq,
                citizen_visible=True,
                metadata_json={"department_id": grievance.department_id},
            )
            self._feedback.add_and_flush(confirm_event)
            self._feedback.add_and_flush(
                GrievanceFeedbackRequest(
                    actor_user_id=profile.id,
                    grievance_id=grievance.id,
                    resolution_id=latest_res.id,
                    action_type=spec.action.value,
                    idempotency_key=idempotency_key,
                    request_fingerprint=fingerprint,
                    previous_status=previous_status.value,
                    resulting_status=spec.next_status.value,
                    resulting_version=new_version,
                    result_reference=feedback.id,
                    created_at=now,
                )
            )
            self._feedback.commit()
            return CitizenFeedbackActionResponse(
                grievance_id=grievance.id,
                tracking_number=grievance.tracking_number,
                resolution_id=latest_res.id,
                resolution_cycle=latest_res.resolution_cycle,
                action=spec.action,
                previous_status=previous_status,
                status=spec.next_status,
                version=new_version,
                feedback_id=feedback.id,
                reopening_id=None,
                decided_at=now,
                idempotent_replay=False,
            )
        except (
            AuthorizationError,
            GrievanceNotFoundError,
            IdempotencyConflictError,
            GrievanceVersionConflictError,
            InvalidStatusTransitionError,
            AssignmentConflictError,
            ResolutionNotAvailableError,
            ResolutionMismatchError,
            DuplicateDecisionError,
            ServiceDataIntegrityError,
        ):
            self._feedback.rollback()
            raise
        except (RepositoryValidationError, RepositoryIntegrityError, RepositoryDatabaseError, SQLAlchemyError) as exc:
            self._feedback.rollback()
            raise self._translate_repo_error(exc) from None

    def dispute_resolution(
        self,
        current_user: AuthenticatedUserContext,
        grievance_id: UUID,
        payload: GrievanceDisputeResolutionRequest,
        *,
        idempotency_key: UUID,
    ) -> CitizenFeedbackActionResponse:
        spec = CITIZEN_ACTION_SPECS[CitizenFeedbackAction.DISPUTE_RESOLUTION]
        now = ensure_utc(self._clock())
        try:
            grievance, profile = self._lock_citizen_grievance_context(
                current_user,
                grievance_id,
            )
            dispute_fp_payload: dict[str, object] = {"reason": payload.reason}
            if payload.dispute_attachment_ids:
                if len(set(payload.dispute_attachment_ids)) != len(
                    payload.dispute_attachment_ids
                ):
                    raise InvalidEvidenceAssociationError(
                        "Duplicate dispute_attachment_ids are not permitted."
                    )
                dispute_fp_payload["dispute_attachment_ids"] = sorted(
                    str(item) for item in payload.dispute_attachment_ids
                )

            fingerprint = compute_citizen_feedback_fingerprint(
                action=spec.action,
                grievance_id=grievance_id,
                resolution_id=payload.resolution_id,
                expected_version=payload.expected_version,
                payload=dispute_fp_payload,
            )
            existing_req = self._feedback.get_feedback_request_by_idempotency_key(
                actor_user_id=profile.id,
                grievance_id=grievance_id,
                action_type=spec.action.value,
                idempotency_key=idempotency_key,
            )
            if existing_req is not None:
                if existing_req.request_fingerprint != fingerprint:
                    raise IdempotencyConflictError(
                        "Idempotency-Key was already used with different dispute parameters."
                    )
                replay = self._build_safe_citizen_replay_response(
                    grievance=grievance,
                    actor_user_id=profile.id,
                    existing_req=existing_req,
                )
                self._feedback.rollback()
                return replay

            has_active = self._feedback.has_active_assignment_for_update(grievance_id)
            latest_res = self._feedback.lock_latest_resolution_for_update(grievance_id)
            existing_fb = (
                self._feedback.lock_feedback_for_resolution(latest_res.id)
                if latest_res is not None
                else None
            )
            existing_reopen = (
                self._feedback.lock_reopening_for_resolution(latest_res.id)
                if latest_res is not None
                else None
            )

            if grievance.version != payload.expected_version:
                raise GrievanceVersionConflictError(
                    "Grievance version has changed; refresh before disputing resolution."
                )
            previous_status = GrievanceStatus(grievance.status)
            if previous_status != spec.allowed_previous_status:
                raise InvalidStatusTransitionError(
                    f"Cannot dispute resolution when grievance status is {previous_status.value}."
                )
            if has_active:
                raise AssignmentConflictError(
                    "Cannot dispute resolution while an active assignment exists."
                )
            if latest_res is None:
                raise ResolutionNotAvailableError(
                    "No resolution record is available to dispute."
                )
            if latest_res.id != payload.resolution_id:
                raise ResolutionMismatchError(
                    "Dispute must target the latest resolution cycle."
                )
            if existing_fb is not None:
                raise DuplicateDecisionError(
                    "A citizen feedback decision has already been recorded for this resolution."
                )
            if existing_reopen is not None:
                raise GrievanceAlreadyReopenedError(
                    "This resolution cycle has already triggered a reopening."
                )

            new_version = grievance.version + 1
            feedback = GrievanceFeedback(
                grievance_id=grievance.id,
                resolution_id=latest_res.id,
                resolution_cycle=latest_res.resolution_cycle,
                citizen_id=profile.id,
                decision=CitizenFeedbackDecision.DISPUTE.value,
                confirmation_comment=None,
                dispute_reason=payload.reason,
                satisfaction_rating=None,
                previous_status=previous_status.value,
                resulting_status=spec.next_status.value,
                resulting_version=new_version,
                created_at=now,
            )
            self._feedback.add_and_flush(feedback)

            reopening = GrievanceReopening(
                grievance_id=grievance.id,
                resolution_id=latest_res.id,
                resolution_cycle=latest_res.resolution_cycle,
                citizen_id=profile.id,
                related_feedback_id=feedback.id,
                reopening_source=ReopeningSource.RESOLUTION_DISPUTE.value,
                reopen_reason=None,
                previous_status=previous_status.value,
                resulting_status=spec.next_status.value,
                resulting_version=new_version,
                reopened_at=now,
            )
            self._feedback.add_and_flush(reopening)

            if payload.dispute_attachment_ids:
                link_prepared_attachments_in_tx(
                    self._feedback.session,
                    grievance_id=grievance.id,
                    actor_user_id=profile.id,
                    actor_role="CITIZEN",
                    evidence_type=EvidenceType.CITIZEN_DISPUTE,
                    attachment_ids=payload.dispute_attachment_ids,
                    resolution_id=latest_res.id,
                    feedback_id=feedback.id,
                    reopening_id=reopening.id,
                    occurred_at=now,
                )

            grievance.status = spec.next_status.value
            grievance.version = new_version
            grievance.updated_at = now
            self._feedback.flush()
            self._reactivate_e07_state(grievance.id)

            event_seq = self._feedback.get_next_event_sequence(grievance.id)
            confirm_event = GrievanceEvent(
                grievance_id=grievance.id,
                event_type=spec.event_type.value,
                previous_status=previous_status.value,
                new_status=spec.next_status.value,
                actor_type=GrievanceActorType.CITIZEN.value,
                actor_user_id=profile.id,
                occurred_at=now,
                event_sequence=event_seq,
                citizen_visible=True,
                metadata_json={"department_id": grievance.department_id},
            )
            self._feedback.add_and_flush(confirm_event)
            self._feedback.add_and_flush(
                GrievanceFeedbackRequest(
                    actor_user_id=profile.id,
                    grievance_id=grievance.id,
                    resolution_id=latest_res.id,
                    action_type=spec.action.value,
                    idempotency_key=idempotency_key,
                    request_fingerprint=fingerprint,
                    previous_status=previous_status.value,
                    resulting_status=spec.next_status.value,
                    resulting_version=new_version,
                    result_reference=feedback.id,
                    created_at=now,
                )
            )
            if self._notifications is not None:
                self._notifications.enqueue_grievance_reopened(
                    grievance_id=grievance.id,
                    reopening_id=reopening.id,
                    source_event_id=confirm_event.id,
                    preferred_language=grievance.original_language,
                    is_sensitive_masked=bool(grievance.is_sensitive or grievance.identity_hiding),
                    occurred_at=now,
                )
            self._feedback.commit()
            return CitizenFeedbackActionResponse(
                grievance_id=grievance.id,
                tracking_number=grievance.tracking_number,
                resolution_id=latest_res.id,
                resolution_cycle=latest_res.resolution_cycle,
                action=spec.action,
                previous_status=previous_status,
                status=spec.next_status,
                version=new_version,
                feedback_id=feedback.id,
                reopening_id=reopening.id,
                decided_at=now,
                idempotent_replay=False,
            )
        except (
            AuthorizationError,
            GrievanceNotFoundError,
            IdempotencyConflictError,
            GrievanceVersionConflictError,
            InvalidStatusTransitionError,
            AssignmentConflictError,
            ResolutionNotAvailableError,
            ResolutionMismatchError,
            DuplicateDecisionError,
            GrievanceAlreadyReopenedError,
            ServiceDataIntegrityError,
            InvalidEvidenceAssociationError,
            EvidenceQuotaExceededError,
        ):
            self._feedback.rollback()
            raise
        except (RepositoryValidationError, RepositoryIntegrityError, RepositoryDatabaseError, SQLAlchemyError) as exc:
            self._feedback.rollback()
            raise self._translate_repo_error(exc) from None

    def reopen_closed_grievance(
        self,
        current_user: AuthenticatedUserContext,
        grievance_id: UUID,
        payload: GrievanceReopenRequest,
        *,
        idempotency_key: UUID,
    ) -> CitizenFeedbackActionResponse:
        spec = CITIZEN_ACTION_SPECS[CitizenFeedbackAction.REOPEN_CLOSED_GRIEVANCE]
        now = ensure_utc(self._clock())
        try:
            grievance, profile = self._lock_citizen_grievance_context(
                current_user,
                grievance_id,
            )
            reopen_fp_payload: dict[str, object] = {"reason": payload.reason}
            if payload.reopen_attachment_ids:
                if len(set(payload.reopen_attachment_ids)) != len(
                    payload.reopen_attachment_ids
                ):
                    raise InvalidEvidenceAssociationError(
                        "Duplicate reopen_attachment_ids are not permitted."
                    )
                reopen_fp_payload["reopen_attachment_ids"] = sorted(
                    str(item) for item in payload.reopen_attachment_ids
                )

            fingerprint = compute_citizen_feedback_fingerprint(
                action=spec.action,
                grievance_id=grievance_id,
                resolution_id=payload.resolution_id,
                expected_version=payload.expected_version,
                payload=reopen_fp_payload,
            )
            existing_req = self._feedback.get_feedback_request_by_idempotency_key(
                actor_user_id=profile.id,
                grievance_id=grievance_id,
                action_type=spec.action.value,
                idempotency_key=idempotency_key,
            )
            if existing_req is not None:
                if existing_req.request_fingerprint != fingerprint:
                    raise IdempotencyConflictError(
                        "Idempotency-Key was already used with different reopening parameters."
                    )
                replay = self._build_safe_citizen_replay_response(
                    grievance=grievance,
                    actor_user_id=profile.id,
                    existing_req=existing_req,
                )
                self._feedback.rollback()
                return replay

            has_active = self._feedback.has_active_assignment_for_update(grievance_id)
            latest_res = self._feedback.lock_latest_resolution_for_update(grievance_id)
            existing_fb = (
                self._feedback.lock_feedback_for_resolution(latest_res.id)
                if latest_res is not None
                else None
            )
            existing_reopen = (
                self._feedback.lock_reopening_for_resolution(latest_res.id)
                if latest_res is not None
                else None
            )

            if grievance.version != payload.expected_version:
                raise GrievanceVersionConflictError(
                    "Grievance version has changed; refresh before reopening grievance."
                )
            previous_status = GrievanceStatus(grievance.status)
            if previous_status != spec.allowed_previous_status:
                raise InvalidStatusTransitionError(
                    f"Cannot reopen closed grievance when status is {previous_status.value}."
                )
            if has_active:
                raise AssignmentConflictError(
                    "Cannot reopen grievance while an active assignment exists."
                )
            if latest_res is None:
                raise ResolutionNotAvailableError(
                    "No confirmed resolution record exists for reopening."
                )
            if latest_res.id != payload.resolution_id:
                raise ResolutionMismatchError(
                    "Reopening must reference the latest resolution cycle."
                )
            if (
                existing_fb is None
                or existing_fb.decision != CitizenFeedbackDecision.CONFIRM.value
            ):
                raise ResolutionNotAvailableError(
                    "Closed grievance reopening requires a preserved CONFIRM decision."
                )
            if existing_reopen is not None:
                raise GrievanceAlreadyReopenedError(
                    "This resolution cycle has already been reopened."
                )

            new_version = grievance.version + 1
            reopening = GrievanceReopening(
                grievance_id=grievance.id,
                resolution_id=latest_res.id,
                resolution_cycle=latest_res.resolution_cycle,
                citizen_id=profile.id,
                related_feedback_id=existing_fb.id,
                reopening_source=ReopeningSource.CLOSED_GRIEVANCE_REOPEN.value,
                reopen_reason=payload.reason,
                previous_status=previous_status.value,
                resulting_status=spec.next_status.value,
                resulting_version=new_version,
                reopened_at=now,
            )
            self._feedback.add_and_flush(reopening)

            if payload.reopen_attachment_ids:
                link_prepared_attachments_in_tx(
                    self._feedback.session,
                    grievance_id=grievance.id,
                    actor_user_id=profile.id,
                    actor_role="CITIZEN",
                    evidence_type=EvidenceType.CITIZEN_REOPEN,
                    attachment_ids=payload.reopen_attachment_ids,
                    resolution_id=latest_res.id,
                    reopening_id=reopening.id,
                    occurred_at=now,
                )

            grievance.status = spec.next_status.value
            grievance.version = new_version
            grievance.updated_at = now
            self._feedback.flush()
            self._reactivate_e07_state(grievance.id)

            event_seq = self._feedback.get_next_event_sequence(grievance.id)
            reopen_event = GrievanceEvent(
                grievance_id=grievance.id,
                event_type=spec.event_type.value,
                previous_status=previous_status.value,
                new_status=spec.next_status.value,
                actor_type=GrievanceActorType.CITIZEN.value,
                actor_user_id=profile.id,
                occurred_at=now,
                event_sequence=event_seq,
                citizen_visible=True,
                metadata_json={"department_id": grievance.department_id},
            )
            self._feedback.add_and_flush(reopen_event)
            self._feedback.add_and_flush(
                GrievanceFeedbackRequest(
                    actor_user_id=profile.id,
                    grievance_id=grievance.id,
                    resolution_id=latest_res.id,
                    action_type=spec.action.value,
                    idempotency_key=idempotency_key,
                    request_fingerprint=fingerprint,
                    previous_status=previous_status.value,
                    resulting_status=spec.next_status.value,
                    resulting_version=new_version,
                    result_reference=reopening.id,
                    created_at=now,
                )
            )
            if self._notifications is not None:
                self._notifications.enqueue_grievance_reopened(
                    grievance_id=grievance.id,
                    reopening_id=reopening.id,
                    source_event_id=reopen_event.id,
                    preferred_language=grievance.original_language,
                    is_sensitive_masked=bool(grievance.is_sensitive or grievance.identity_hiding),
                    occurred_at=now,
                )
            self._feedback.commit()
            return CitizenFeedbackActionResponse(
                grievance_id=grievance.id,
                tracking_number=grievance.tracking_number,
                resolution_id=latest_res.id,
                resolution_cycle=latest_res.resolution_cycle,
                action=spec.action,
                previous_status=previous_status,
                status=spec.next_status,
                version=new_version,
                feedback_id=existing_fb.id,
                reopening_id=reopening.id,
                decided_at=now,
                idempotent_replay=False,
            )
        except (
            AuthorizationError,
            GrievanceNotFoundError,
            IdempotencyConflictError,
            GrievanceVersionConflictError,
            InvalidStatusTransitionError,
            AssignmentConflictError,
            ResolutionNotAvailableError,
            ResolutionMismatchError,
            GrievanceAlreadyReopenedError,
            ServiceDataIntegrityError,
            InvalidEvidenceAssociationError,
            EvidenceQuotaExceededError,
        ):
            self._feedback.rollback()
            raise
        except (RepositoryValidationError, RepositoryIntegrityError, RepositoryDatabaseError, SQLAlchemyError) as exc:
            self._feedback.rollback()
            raise self._translate_repo_error(exc) from None

    def get_feedback_history(
        self,
        current_user: AuthenticatedUserContext,
        grievance_id: UUID,
        *,
        pagination: PaginationParams | PaginationRequest | None = None,
    ) -> CitizenGrievanceFeedbackHistoryResponse:
        citizen = AuthorizationService.require_citizen(current_user)
        try:
            grievance_row = self._grievances.get_for_citizen_by_id(citizen.user_id, grievance_id)
            if grievance_row is None:
                raise GrievanceNotFoundError("Grievance was not found.")
            page = self._feedback.list_resolutions_for_grievance(
                grievance_id,
                pagination=repository_pagination(pagination) or PaginationRequest(),
            )
            page_res_ids = [r.id for r in page.items]
            fb_by_res = self._feedback.list_feedback_for_resolutions(page_res_ids)
            reopen_by_res = self._feedback.list_reopenings_for_resolutions(page_res_ids)
            latest_res = self._feedback.get_latest_resolution_projection(grievance_id)
            latest_overall_fb = self._feedback.get_latest_feedback_for_grievance(grievance_id)
            reopening_count = self._feedback.count_reopenings_for_grievance(grievance_id)

            latest_res_cycle: int | None = None
            latest_res_id: UUID | None = None
            latest_res_decision: str | None = None
            latest_res_reopened = False
            if latest_res is not None:
                latest_res_cycle = latest_res.resolution_cycle
                latest_res_id = latest_res.id
                latest_res_fb = (
                    fb_by_res[latest_res.id]
                    if latest_res.id in fb_by_res
                    else self._feedback.get_feedback_for_resolution(latest_res.id)
                )
                latest_res_decision = latest_res_fb.decision if latest_res_fb is not None else None
                latest_res_reopened = (
                    latest_res.id in reopen_by_res
                    or self._feedback.get_reopening_for_resolution(latest_res.id) is not None
                )
        except GrievanceNotFoundError:
            raise
        except (RepositoryValidationError, RepositoryDatabaseError, SQLAlchemyError) as exc:
            raise self._translate_repo_error(exc) from None

        available_actions, has_pending = compute_available_citizen_actions(
            status=GrievanceStatus(grievance_row.status),
            latest_resolution_id=latest_res_id,
            latest_resolution_decision=latest_res_decision,
            latest_resolution_reopened=latest_res_reopened,
        )

        cycles: list[CitizenResolutionCycleItem] = []
        for r in page.items:
            fb = fb_by_res.get(r.id)
            ro = reopen_by_res.get(r.id)
            fb_item = (
                CitizenFeedbackItem(
                    feedback_id=fb.id,
                    decision=CitizenFeedbackDecision(fb.decision),
                    satisfaction_rating=fb.satisfaction_rating,
                    confirmation_comment=fb.confirmation_comment,
                    dispute_reason=fb.dispute_reason,
                    previous_status=GrievanceStatus(fb.previous_status),
                    resulting_status=GrievanceStatus(fb.resulting_status),
                    resulting_version=fb.resulting_version,
                    created_at=ensure_utc(fb.created_at),
                )
                if fb is not None
                else None
            )
            ro_item = (
                CitizenReopeningItem(
                    reopening_id=ro.id,
                    reopening_source=ReopeningSource(ro.reopening_source),
                    reason=(
                        fb.dispute_reason
                        if ro.reopening_source == ReopeningSource.RESOLUTION_DISPUTE.value
                        and fb is not None
                        else ro.reopen_reason
                    ),
                    previous_status=GrievanceStatus(ro.previous_status),
                    resulting_version=ro.resulting_version,
                    reopened_at=ensure_utc(ro.reopened_at),
                )
                if ro is not None
                else None
            )
            cycles.append(
                CitizenResolutionCycleItem(
                    resolution_id=r.id,
                    resolution_cycle=r.resolution_cycle,
                    public_resolution_summary=r.public_resolution_summary,
                    resolved_at=ensure_utc(r.resolved_at),
                    resolved_within_sla=compute_resolution_sla_metrics(
                        sla_due_at=grievance_row.resolved_sla_due_at,
                        resolved_at=r.resolved_at,
                    ),
                    feedback=fb_item,
                    reopening=ro_item,
                )
            )

        return CitizenGrievanceFeedbackHistoryResponse(
            grievance_id=grievance_row.id,
            tracking_number=grievance_row.tracking_number,
            status=GrievanceStatus(grievance_row.status),
            version=grievance_row.version,
            available_actions=available_actions,
            latest_resolution_cycle=latest_res_cycle,
            reopening_count=reopening_count,
            has_pending_resolution_review=has_pending,
            latest_feedback_decision=(
                CitizenFeedbackDecision(latest_overall_fb.decision)
                if latest_overall_fb is not None
                else None
            ),
            page=page.page,
            page_size=page.page_size,
            total_items=page.total,
            total_pages=page.total_pages,
            has_next=page.has_next,
            has_previous=page.has_previous,
            cycles=cycles,
        )


__all__ = ["GrievanceFeedbackService"]
