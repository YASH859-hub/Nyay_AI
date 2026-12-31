from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy.exc import SQLAlchemyError

from ..core.exceptions import AuthorizationError
from ..repositories.category import CategoryRepository
from ..repositories.department import DepartmentRepository
from ..repositories.grievance import (
    CitizenGrievanceFilters,
    GrievanceProjectionRow,
    GrievanceRepository,
    StaffGrievanceFilters,
)
from ..repositories.grievance_event import GrievanceEventRepository
from ..repositories.grievance_feedback import (
    FeedbackProjectionRow,
    GrievanceFeedbackRepository,
    ReopeningProjectionRow,
)
from ..repositories.grievance_escalation import GrievanceEscalationRepository
from ..repositories.grievance_workflow import (
    AssignmentProjectionRow,
    GrievanceWorkflowRepository,
    ResolutionProjectionRow,
)
from ..repositories.live_policy import LivePolicyRepository
from ..repositories.pagination import (
    PaginationRequest,
    RepositoryDatabaseError,
    RepositoryIntegrityError,
    RepositoryUnavailableError,
    RepositoryValidationError,
)
from ..repositories.profile import ProfileRepository
from ..repositories.taluka import TalukaRepository
from ..schemas.auth import AuthenticatedUserContext
from ..schemas.common import PaginatedResponse, PaginationParams
from ..schemas.grievance import (
    CitizenFeedbackAction,
    CitizenFeedbackDecision,
    CitizenGrievanceDetail,
    CitizenGrievanceSummary,
    CitizenPublicResolution,
    GrievanceCreateRequest,
    GrievancePriority,
    GrievanceReceiptResponse,
    GrievanceStatus,
    StaffAssignmentSummary,
    StaffGrievanceDetail,
    StaffGrievanceQueueItem,
    StaffResolutionSummary,
    SubmissionChannel,
    WorkflowAction,
    normalize_tracking_number,
)
from ..schemas.grievance_event import (
    CitizenTimelineEvent,
    GrievanceActorType,
    GrievanceEventType,
    sanitize_event_metadata,
)
from ..schemas.identity import DepartmentRole, PlatformRole, PreferredLanguage
from ._support import repository_pagination
from .authorization import AuthorizationService
from .category import CategoryService
from .department import DepartmentService
from .exceptions import (
    DepartmentUnavailableError,
    GrievanceNotFoundError,
    GrievanceUnavailableError,
    IdempotencyConflictError,
    InvalidCategoryError,
    InvalidTalukaError,
    PolicyConflictError,
    PolicyValidationError,
    ProfileIncompleteError,
    ResourceNotFoundError,
    ServiceDataIntegrityError,
    ServiceUnavailableError,
    ServiceValidationError,
)
from .notification_outbox import NotificationOutboxService
from .grievance_feedback_policy import compute_available_citizen_actions
from .grievance_policy import (
    Clock,
    compute_request_fingerprint,
    compute_sla_due_at,
    compute_sla_metrics,
    derive_submission_policy,
    effective_privacy_flags,
    ensure_utc,
    generate_tracking_number,
    resolved_sla_days,
    resolved_sla_due_at,
    utc_now,
)
from .grievance_workflow_policy import (
    compute_allowed_workflow_actions,
    compute_resolution_sla_metrics,
    get_workflow_restriction,
    project_assignment_summary,
    project_staff_reopening_summary,
    project_staff_resolution_summary,
    resolve_visibility_context,
)
from .profile import compute_missing_profile_fields
from .taluka import TalukaService

_MAX_TRACKING_COLLISION_RETRIES = 5


class GrievanceService:
    """Application service orchestrating grievance submission, queries, and privacy masking."""

    def __init__(
        self,
        grievance_repository: GrievanceRepository,
        event_repository: GrievanceEventRepository,
        profile_repository: ProfileRepository,
        category_repository: CategoryRepository,
        department_repository: DepartmentRepository,
        taluka_repository: TalukaRepository,
        *,
        clock: Clock = utc_now,
        workflow_repository: GrievanceWorkflowRepository | None = None,
        feedback_repository: GrievanceFeedbackRepository | None = None,
        notification_outbox: NotificationOutboxService | None = None,
        live_policy_repository: LivePolicyRepository | None = None,
        escalation_repository: GrievanceEscalationRepository | None = None,
    ) -> None:
        self._grievances = grievance_repository
        self._events = event_repository
        self._profiles = profile_repository
        self._categories = category_repository
        self._departments = department_repository
        self._talukas = taluka_repository
        self._clock = clock
        self._workflow = workflow_repository
        self._feedback = feedback_repository
        self._notifications = notification_outbox
        self._live_policy = live_policy_repository
        self._escalation = escalation_repository

    def _translate_repo_error(self, exc: Exception) -> Exception:
        if isinstance(exc, RepositoryValidationError):
            return ServiceValidationError("Grievance input is invalid.")
        if isinstance(exc, RepositoryIntegrityError):
            return ServiceDataIntegrityError("Grievance violates database constraints.")
        if isinstance(exc, (RepositoryUnavailableError, RepositoryDatabaseError, SQLAlchemyError)):
            return GrievanceUnavailableError("Grievance service is temporarily unavailable.")
        return exc

    def _ensure_complete_citizen_profile(self, citizen_id: UUID) -> None:
        try:
            profile = self._profiles.get_profile_by_id(citizen_id)
        except (RepositoryValidationError, RepositoryDatabaseError, SQLAlchemyError) as exc:
            raise self._translate_repo_error(exc) from None

        if profile is None or not profile.is_active or profile.platform_role != PlatformRole.CITIZEN.value:
            raise AuthorizationError("Authenticated account is not an active citizen.")

        taluka_valid = False
        if isinstance(profile.taluka_name, str) and profile.taluka_name.strip():
            try:
                taluka = self._talukas.get_by_name(profile.taluka_name)
                taluka_valid = taluka is not None
            except (RepositoryValidationError, RepositoryDatabaseError, SQLAlchemyError) as exc:
                raise self._translate_repo_error(exc) from None

        missing = compute_missing_profile_fields(
            display_name=profile.display_name,
            preferred_language=profile.preferred_language,
            taluka_is_valid=taluka_valid,
        )
        if missing:
            raise ProfileIncompleteError(
                "Citizen profile must be completed before submitting a grievance.",
                fields=tuple(
                    {"field": field_name, "message": "Required before submitting a grievance."}
                    for field_name in missing
                ),
            )

    def _build_receipt(
        self,
        row: GrievanceProjectionRow,
        *,
        now: datetime,
    ) -> GrievanceReceiptResponse:
        is_sensitive, identity_hiding, auto_resolution_allowed = effective_privacy_flags(row)
        eff_sla_days = resolved_sla_days(row)
        eff_sla_due_at = resolved_sla_due_at(row)
        is_overdue, remaining_seconds = compute_sla_metrics(
            status=row.status,
            sla_due_at=eff_sla_due_at,
            now=now,
        )
        return GrievanceReceiptResponse(
            grievance_id=row.id,
            tracking_number=row.tracking_number,
            category_id=row.category_id,
            category=row.category_name,
            subcategory=row.subcategory_name,
            department_id=row.department_id,
            department_name=row.department_name,
            taluka_name=row.taluka_name,
            original_language=PreferredLanguage(row.original_language),
            status=GrievanceStatus(row.status),
            priority=GrievancePriority(row.priority),
            submitted_at=ensure_utc(row.submitted_at),
            sla_days=eff_sla_days,
            sla_due_at=ensure_utc(eff_sla_due_at),
            is_overdue=is_overdue,
            remaining_seconds=remaining_seconds,
            is_sensitive=is_sensitive,
            identity_hiding=identity_hiding,
            auto_resolution_allowed=auto_resolution_allowed,
            submission_channel=SubmissionChannel(row.submission_channel),
        )

    def _build_citizen_summary(
        self,
        row: GrievanceProjectionRow,
        *,
        now: datetime,
    ) -> CitizenGrievanceSummary:
        is_sensitive, identity_hiding, _ = effective_privacy_flags(row)
        eff_sla_days = resolved_sla_days(row)
        eff_sla_due_at = resolved_sla_due_at(row)
        is_overdue, remaining_seconds = compute_sla_metrics(
            status=row.status,
            sla_due_at=eff_sla_due_at,
            now=now,
        )
        return CitizenGrievanceSummary(
            grievance_id=row.id,
            tracking_number=row.tracking_number,
            title=row.title,
            category_id=row.category_id,
            category=row.category_name,
            subcategory=row.subcategory_name,
            department_id=row.department_id,
            department_name=row.department_name,
            taluka_name=row.taluka_name,
            original_language=PreferredLanguage(row.original_language),
            status=GrievanceStatus(row.status),
            priority=GrievancePriority(row.priority),
            submitted_at=ensure_utc(row.submitted_at),
            sla_days=eff_sla_days,
            sla_due_at=ensure_utc(eff_sla_due_at),
            is_overdue=is_overdue,
            remaining_seconds=remaining_seconds,
            is_sensitive=is_sensitive,
            identity_hiding=identity_hiding,
        )

    def _build_citizen_detail(
        self,
        row: GrievanceProjectionRow,
        *,
        now: datetime,
        resolution_row: ResolutionProjectionRow | None = None,
        latest_res_feedback: FeedbackProjectionRow | None = None,
        latest_res_reopened: bool = False,
        latest_overall_feedback: FeedbackProjectionRow | None = None,
        reopening_count: int = 0,
    ) -> CitizenGrievanceDetail:
        is_sensitive, identity_hiding, auto_resolution_allowed = effective_privacy_flags(row)
        eff_sla_days = resolved_sla_days(row)
        eff_sla_due_at = resolved_sla_due_at(row)
        is_overdue, remaining_seconds = compute_sla_metrics(
            status=row.status,
            sla_due_at=eff_sla_due_at,
            now=now,
        )
        public_resolution = (
            CitizenPublicResolution(
                resolution_id=resolution_row.id,
                resolution_cycle=resolution_row.resolution_cycle,
                public_resolution_summary=resolution_row.public_resolution_summary,
                resolved_at=ensure_utc(resolution_row.resolved_at),
                resolved_within_sla=compute_resolution_sla_metrics(
                    sla_due_at=eff_sla_due_at,
                    resolved_at=resolution_row.resolved_at,
                ),
            )
            if resolution_row is not None
            else None
        )
        available_actions, has_pending = compute_available_citizen_actions(
            status=GrievanceStatus(row.status),
            latest_resolution_id=resolution_row.id if resolution_row is not None else None,
            latest_resolution_decision=(
                latest_res_feedback.decision if latest_res_feedback is not None else None
            ),
            latest_resolution_reopened=latest_res_reopened,
        )
        return CitizenGrievanceDetail(
            grievance_id=row.id,
            tracking_number=row.tracking_number,
            title=row.title,
            description=row.description,
            location_description=row.location_description,
            category_id=row.category_id,
            category=row.category_name,
            subcategory=row.subcategory_name,
            department_id=row.department_id,
            department_name=row.department_name,
            taluka_name=row.taluka_name,
            original_language=PreferredLanguage(row.original_language),
            status=GrievanceStatus(row.status),
            priority=GrievancePriority(row.priority),
            submitted_at=ensure_utc(row.submitted_at),
            updated_at=ensure_utc(row.updated_at),
            sla_days=eff_sla_days,
            sla_due_at=ensure_utc(eff_sla_due_at),
            is_overdue=is_overdue,
            remaining_seconds=remaining_seconds,
            is_sensitive=is_sensitive,
            identity_hiding=identity_hiding,
            auto_resolution_allowed=auto_resolution_allowed,
            submission_channel=SubmissionChannel(row.submission_channel),
            version=row.version,
            resolution=public_resolution,
            available_actions=available_actions,
            latest_resolution_cycle=(
                resolution_row.resolution_cycle if resolution_row is not None else None
            ),
            reopening_count=reopening_count,
            has_pending_resolution_review=has_pending,
            latest_feedback_decision=(
                CitizenFeedbackDecision(latest_overall_feedback.decision)
                if latest_overall_feedback is not None
                else None
            ),
        )

    def _to_staff_assignment_summary(
        self,
        row: AssignmentProjectionRow | None,
    ) -> StaffAssignmentSummary | None:
        if row is None:
            return None
        return StaffAssignmentSummary(
            assignment_id=row.id,
            officer_membership_id=row.officer_membership_id,
            officer_display_name=row.officer_display_name,
            assigned_by_membership_id=row.assigned_by_membership_id,
            assigned_by_display_name=row.assigned_by_display_name,
            department_id=row.department_id,
            assigned_at=ensure_utc(row.assigned_at),
            is_active=row.is_active,
            ended_at=ensure_utc(row.ended_at) if row.ended_at is not None else None,
        )

    def _build_staff_queue_item(
        self,
        row: GrievanceProjectionRow,
        *,
        now: datetime,
        active_assignment_row: AssignmentProjectionRow | None = None,
        actor_role_val: str | None = None,
        actor_mem_id: UUID | None = None,
    ) -> StaffGrievanceQueueItem:
        is_sensitive, identity_hiding, _ = effective_privacy_flags(row)
        redacted = is_sensitive or identity_hiding
        eff_sla_days = resolved_sla_days(row)
        eff_sla_due_at = resolved_sla_due_at(row)
        is_overdue, remaining_seconds = compute_sla_metrics(
            status=row.status,
            sla_due_at=eff_sla_due_at,
            now=now,
        )
        visibility = resolve_visibility_context(
            actor_role=actor_role_val,
            actor_membership_id=actor_mem_id,
            active_assignment=active_assignment_row,
            resolution=None,
            is_sensitive=is_sensitive,
            identity_hiding=identity_hiding,
        )
        assignment_summary = project_assignment_summary(active_assignment_row, visibility)
        return StaffGrievanceQueueItem(
            grievance_id=row.id,
            tracking_number=row.tracking_number,
            title=None if redacted else row.title,
            content_redacted=redacted,
            category_id=row.category_id,
            category=row.category_name,
            subcategory=row.subcategory_name,
            department_id=row.department_id,
            department_name=row.department_name,
            taluka_name=row.taluka_name,
            original_language=PreferredLanguage(row.original_language),
            status=GrievanceStatus(row.status),
            priority=GrievancePriority(row.priority),
            submitted_at=ensure_utc(row.submitted_at),
            sla_days=eff_sla_days,
            sla_due_at=ensure_utc(eff_sla_due_at),
            is_overdue=is_overdue,
            remaining_seconds=remaining_seconds,
            is_sensitive=is_sensitive,
            identity_hiding=identity_hiding,
            active_assignment=assignment_summary,
            is_assigned=active_assignment_row is not None and active_assignment_row.is_active,
        )

    def _build_staff_detail(
        self,
        row: GrievanceProjectionRow,
        *,
        now: datetime,
        active_assignment_row: AssignmentProjectionRow | None = None,
        resolution_row: ResolutionProjectionRow | None = None,
        current_user: AuthenticatedUserContext | None = None,
        reopening_count: int = 0,
        latest_reopening_row: ReopeningProjectionRow | None = None,
        latest_reopening_fb: FeedbackProjectionRow | None = None,
    ) -> StaffGrievanceDetail:
        is_sensitive, identity_hiding, auto_resolution_allowed = effective_privacy_flags(row)
        redacted = is_sensitive or identity_hiding
        eff_sla_days = resolved_sla_days(row)
        eff_sla_due_at = resolved_sla_due_at(row)
        is_overdue, remaining_seconds = compute_sla_metrics(
            status=row.status,
            sla_due_at=eff_sla_due_at,
            now=now,
        )
        actor_mem_id: UUID | None = None
        actor_role_val: str | None = None
        if current_user is not None:
            role_enum = current_user.role_for_department(row.department_id)
            actor_role_val = role_enum.value if role_enum is not None else None
            if self._workflow is not None:
                db_actor = self._workflow.get_active_membership_for_user_in_department(
                    current_user.user_id,
                    row.department_id,
                )
                if db_actor is not None:
                    actor_mem_id = db_actor.membership_id
                    actor_role_val = db_actor.department_role
        visibility = resolve_visibility_context(
            actor_role=actor_role_val,
            actor_membership_id=actor_mem_id,
            active_assignment=active_assignment_row,
            resolution=resolution_row,
            is_sensitive=is_sensitive,
            identity_hiding=identity_hiding,
        )
        assignment_summary = project_assignment_summary(active_assignment_row, visibility)
        resolution_summary = project_staff_resolution_summary(
            resolution_row,
            sla_due_at=eff_sla_due_at,
            visibility=visibility,
        )
        workflow_restricted, workflow_restriction_reason = get_workflow_restriction(
            is_sensitive=is_sensitive,
            identity_hiding=identity_hiding,
        )
        allowed_actions: list[WorkflowAction] = compute_allowed_workflow_actions(
            status=GrievanceStatus(row.status),
            actor_department_role=actor_role_val,
            actor_membership_id=actor_mem_id,
            active_officer_membership_id=(
                active_assignment_row.officer_membership_id
                if active_assignment_row is not None
                else None
            ),
            is_sensitive=is_sensitive,
            identity_hiding=identity_hiding,
        )
        return StaffGrievanceDetail(
            grievance_id=row.id,
            tracking_number=row.tracking_number,
            title=None if redacted else row.title,
            description=None if redacted else row.description,
            location_description=None if redacted else row.location_description,
            content_redacted=redacted,
            category_id=row.category_id,
            category=row.category_name,
            subcategory=row.subcategory_name,
            department_id=row.department_id,
            department_name=row.department_name,
            taluka_name=row.taluka_name,
            original_language=PreferredLanguage(row.original_language),
            status=GrievanceStatus(row.status),
            priority=GrievancePriority(row.priority),
            submitted_at=ensure_utc(row.submitted_at),
            updated_at=ensure_utc(row.updated_at),
            sla_days=eff_sla_days,
            sla_due_at=ensure_utc(eff_sla_due_at),
            is_overdue=is_overdue,
            remaining_seconds=remaining_seconds,
            is_sensitive=is_sensitive,
            identity_hiding=identity_hiding,
            auto_resolution_allowed=auto_resolution_allowed,
            submission_channel=SubmissionChannel(row.submission_channel),
            version=row.version,
            active_assignment=assignment_summary,
            is_assigned=active_assignment_row is not None and active_assignment_row.is_active,
            resolution=resolution_summary,
            allowed_actions=allowed_actions,
            workflow_restricted=workflow_restricted,
            workflow_restriction_reason=workflow_restriction_reason,
            reopening_count=reopening_count,
            latest_reopening=project_staff_reopening_summary(
                latest_reopening_row,
                latest_reopening_fb,
                visibility,
            ),
        )

    def submit_grievance(
        self,
        current_user: AuthenticatedUserContext,
        payload: GrievanceCreateRequest,
        *,
        idempotency_key: UUID,
    ) -> tuple[GrievanceReceiptResponse, bool]:
        citizen = AuthorizationService.require_citizen(current_user)
        self._ensure_complete_citizen_profile(citizen.user_id)

        fingerprint = compute_request_fingerprint(payload)
        now = ensure_utc(self._clock())

        try:
            existing = self._grievances.get_by_citizen_and_idempotency_key(
                citizen.user_id,
                idempotency_key,
            )
        except (RepositoryValidationError, RepositoryDatabaseError, SQLAlchemyError) as exc:
            raise self._translate_repo_error(exc) from None

        if existing is not None:
            if existing.request_fingerprint != fingerprint:
                raise IdempotencyConflictError(
                    "Idempotency-Key was already used for a different grievance request."
                )
            return self._build_receipt(existing, now=now), True

        # FIX-04: Acquire shared policy lock BEFORE reading master category/routing/snapshot
        # so concurrent activation and submission can NEVER produce mixed-version reads.
        live_policy_active = (
            self._live_policy is not None and self._live_policy.tables_present()
        )
        live_snap = None
        live_summary = None
        live_active_ver_id = None
        if live_policy_active:
            assert self._live_policy is not None
            self._live_policy.acquire_shared_policy_lock()
            live_snap, live_summary, live_active_ver_id = (
                self._live_policy.load_active_snapshot()
            )
            if (
                payload.policy_revision is not None
                and payload.policy_revision != live_summary.policy_revision
            ):
                raise PolicyConflictError(
                    "Active policy revision has changed; refresh intake schema before submitting.",
                    error_code="POLICY_REVISION_STALE",
                    fields=(
                        {
                            "field": "policy_revision",
                            "active_policy_revision": live_summary.policy_revision,
                            "active_policy_version": live_summary.policy_version,
                            "message": "Refresh GET /api/v1/policies/intake-schema before retrying.",
                        },
                    ),
                )

        category_service = CategoryService(self._categories, self._departments)
        try:
            category_detail = category_service.get_category(payload.category_id)
            policy_ctx = category_service.get_policy_context(payload.category_id)
            routing_ctx = category_service.get_routing_context(payload.category_id)
        except ResourceNotFoundError:
            raise InvalidCategoryError(
                "Grievance category was not found.",
                fields=({"field": "category_id", "message": "Unknown grievance category."},),
            ) from None
        except ServiceValidationError:
            raise InvalidCategoryError(
                "Grievance category identifier is invalid.",
                fields=({"field": "category_id", "message": "Invalid grievance category."},),
            ) from None
        except ServiceDataIntegrityError:
            raise DepartmentUnavailableError(
                "Assigned department routing metadata is inconsistent.",
                status_code=503,
            ) from None
        except ServiceUnavailableError:
            raise GrievanceUnavailableError("Category service is unavailable.") from None

        taluka_service = TalukaService(self._talukas)
        try:
            taluka_result = taluka_service.validate_taluka(payload.taluka_name)
        except ServiceValidationError:
            raise InvalidTalukaError(
                "Taluka name is invalid.",
                fields=({"field": "taluka_name", "message": "Invalid taluka name."},),
            ) from None
        except ServiceUnavailableError:
            raise GrievanceUnavailableError("Taluka service is unavailable.") from None

        if not taluka_result.valid or not taluka_result.canonical_name:
            raise InvalidTalukaError(
                "Taluka name was not found.",
                fields=({"field": "taluka_name", "message": "Unknown taluka name."},),
            )
        canonical_taluka = taluka_result.canonical_name

        try:
            derived = derive_submission_policy(
                category_name=category_detail.category,
                subcategory_name=category_detail.subcategory,
                policy_context=policy_ctx,
                routing_context=routing_ctx,
            )
            submitted_at = now
        except ValueError:
            raise DepartmentUnavailableError(
                "Category policy metadata could not be applied.",
                status_code=503,
            ) from None

        live_eff = None
        validated_answers_to_store: dict[str, object] = {}
        eff_dept_id = derived.department_id
        eff_dept_name = derived.department_name
        eff_sla_days = derived.sla_days
        eff_auto_resolution_allowed = derived.auto_resolution_allowed
        sla_due_at = compute_sla_due_at(submitted_at, eff_sla_days)

        if live_policy_active and live_snap is not None and live_summary is not None:
            from ..policies.live.contracts import FieldValidationCode
            from ..policies.live.resolver import resolve_effective_policy
            from ..policies.live.validator import validate_dynamic_answers

            if payload.category_id in live_snap.categories:
                prelim_eff = resolve_effective_policy(
                    live_snap,
                    category_id=payload.category_id,
                    taluka_name=canonical_taluka,
                    policy_revision=live_summary.policy_revision,
                    submitted_at=submitted_at,
                    answers=payload.answers,
                    reject_unknown_fields=True,
                )
                eff_dept_id = prelim_eff.effective_department_id
                eff_dept_name = prelim_eff.effective_department_name
                eff_sla_days = prelim_eff.effective_sla_days
                sla_due_at = compute_sla_due_at(submitted_at, eff_sla_days)
                eff_auto_resolution_allowed = bool(
                    derived.auto_resolution_allowed
                    and prelim_eff.auto_resolution_eligible
                    and not prelim_eff.human_review_required
                )
                # Ensure original_deadline reflects the actual submission policy (including local rule)
                live_eff = prelim_eff.model_copy(
                    update={"original_deadline": sla_due_at, "effective_deadline": sla_due_at}
                )

                val_res = validate_dynamic_answers(
                    live_eff.required_fields,
                    payload.answers,
                    reject_unknown_fields=True,
                )
                unknown_or_bad_obj = [
                    iss
                    for iss in val_res.invalid_fields
                    if iss.code
                    in {
                        FieldValidationCode.UNKNOWN_FIELD,
                        FieldValidationCode.INVALID_ANSWER_OBJECT,
                    }
                ]
                if unknown_or_bad_obj:
                    raise PolicyValidationError(
                        "Submitted dynamic answers contain unsupported or malformed fields.",
                        error_code="INVALID_DYNAMIC_ANSWERS",
                        fields=tuple(
                            {
                                "field": iss.field_id,
                                "code": iss.code.value,
                                "message": iss.message,
                            }
                            for iss in unknown_or_bad_obj
                        ),
                    )

                is_urgent_or_protected = bool(
                    derived.is_sensitive
                    or derived.identity_hiding
                    or derived.priority == GrievancePriority.CRITICAL
                )
                if live_eff.requires_follow_up and not is_urgent_or_protected:
                    issue_fields: list[dict[str, str]] = [
                        {
                            "field": fid,
                            "code": FieldValidationCode.FIELD_REQUIRED.value,
                            "message": f"Required answer '{fid}' is missing.",
                        }
                        for fid in live_eff.missing_fields
                    ]
                    issue_fields.extend(
                        {
                            "field": iss.field_id,
                            "code": iss.code.value,
                            "message": iss.message,
                        }
                        for iss in live_eff.invalid_fields
                    )
                    raise PolicyValidationError(
                        "Mandatory dynamic answers are missing or invalid for the active policy.",
                        error_code="DYNAMIC_ANSWERS_INCOMPLETE",
                        fields=tuple(issue_fields),
                    )
                validated_answers_to_store = dict(val_res.normalized_answers)
            elif payload.answers:
                raise PolicyValidationError(
                    "Submitted dynamic answers contain unsupported fields for this category.",
                    error_code="INVALID_DYNAMIC_ANSWERS",
                )
        elif payload.answers:
            raise PolicyValidationError(
                "Dynamic answers are not supported when no active dynamic policy schema exists.",
                error_code="INVALID_DYNAMIC_ANSWERS",
            )

        department_service = DepartmentService(self._departments, taluka_service)
        try:
            jurisdiction = department_service.validate_jurisdiction(
                eff_dept_id,
                canonical_taluka,
            )
        except ResourceNotFoundError:
            raise DepartmentUnavailableError(
                "Assigned department was not found.",
                status_code=503,
            ) from None
        except ServiceValidationError:
            raise DepartmentUnavailableError(
                "Department jurisdiction configuration is invalid.",
                status_code=422,
            ) from None
        except ServiceUnavailableError:
            raise GrievanceUnavailableError("Department service is unavailable.") from None

        if not jurisdiction.covers_taluka:
            raise DepartmentUnavailableError(
                "Assigned department does not cover the selected taluka.",
                status_code=422,
            )

        created_row = None
        for _ in range(_MAX_TRACKING_COLLISION_RETRIES):
            tracking_number = generate_tracking_number(submitted_at)
            try:
                outcome, created_row = self._grievances.create_grievance(
                    tracking_number=tracking_number,
                    citizen_id=citizen.user_id,
                    title=payload.title,
                    description=payload.description,
                    original_language=payload.original_language.value,
                    category_id=derived.category_id,
                    department_id=eff_dept_id,
                    taluka_name=canonical_taluka,
                    location_description=payload.location_description,
                    status=GrievanceStatus.SUBMITTED.value,
                    priority=derived.priority.value,
                    sla_days=eff_sla_days,
                    sla_due_at=sla_due_at,
                    is_sensitive=derived.is_sensitive,
                    identity_hiding=derived.identity_hiding,
                    auto_resolution_allowed=eff_auto_resolution_allowed,
                    submission_channel=SubmissionChannel.WEB.value,
                    idempotency_key=idempotency_key,
                    request_fingerprint=fingerprint,
                    submitted_at=submitted_at,
                )
            except (RepositoryValidationError, RepositoryDatabaseError, SQLAlchemyError) as exc:
                raise self._translate_repo_error(exc) from None

            if outcome == "tracking_collision":
                continue
            if outcome == "idempotency_collision":
                self._grievances.rollback()
                replay_row = self._grievances.get_by_citizen_and_idempotency_key(
                    citizen.user_id,
                    idempotency_key,
                )
                if replay_row is None:
                    raise GrievanceUnavailableError(
                        "Grievance submission encountered a concurrency conflict."
                    )
                if replay_row.request_fingerprint != fingerprint:
                    raise IdempotencyConflictError(
                        "Idempotency-Key was already used for a different grievance request."
                    )
                return self._build_receipt(replay_row, now=now), True
            break

        if created_row is None:
            raise GrievanceUnavailableError(
                "Unable to allocate a unique tracking number."
            )

        if live_policy_active and live_eff is not None and self._live_policy is not None:
            ver_id = (
                live_active_ver_id
                if live_active_ver_id is not None
                else self._live_policy.ensure_v1_version_persisted().id
            )
            self._live_policy.upsert_effective_policy(
                grievance_id=created_row.id,
                policy_version_id=ver_id,
                effective=live_eff,
            )
            if validated_answers_to_store:
                self._live_policy.upsert_grievance_answers(
                    grievance_id=created_row.id,
                    answers=validated_answers_to_store,
                    policy_version=live_eff.policy_version,
                    invalid_codes_by_field={},
                    updated_by_user_id=citizen.user_id,
                )

        if self._escalation is not None:
            if live_eff is None:
                self._grievances.rollback()
                raise GrievanceUnavailableError(
                    "Active E01 policy is unavailable; E07 state was not initialized."
                )
            try:
                initialized_state = self._escalation.ensure_initial_state(
                    grievance_id=created_row.id,
                    stage_entered_at=submitted_at,
                    policy_version=live_eff.policy_version,
                    policy_revision=live_eff.policy_revision,
                )
            except (
                RepositoryValidationError,
                RepositoryDatabaseError,
                SQLAlchemyError,
            ) as exc:
                self._grievances.rollback()
                raise self._translate_repo_error(exc) from None
            if initialized_state is None:
                self._grievances.rollback()
                raise GrievanceUnavailableError(
                    "New grievance was not eligible for E07 state initialization."
                )

        event_metadata = sanitize_event_metadata(
            GrievanceEventType.SUBMITTED,
            {
                "category_id": derived.category_id,
                "department_id": eff_dept_id,
                "priority": derived.priority.value,
                "sla_days": eff_sla_days,
                "submission_channel": SubmissionChannel.WEB.value,
                "is_sensitive": derived.is_sensitive,
                "identity_hiding": derived.identity_hiding,
            },
        )
        try:
            created_event = self._events.append_event(
                grievance_id=created_row.id,
                event_type=GrievanceEventType.SUBMITTED.value,
                previous_status=None,
                new_status=GrievanceStatus.SUBMITTED.value,
                actor_type=GrievanceActorType.CITIZEN.value,
                actor_user_id=citizen.user_id,
                occurred_at=submitted_at,
                event_sequence=1,
                citizen_visible=True,
                metadata=event_metadata,
            )
            if self._notifications is not None:
                self._notifications.enqueue_grievance_registered(
                    grievance_id=created_row.id,
                    source_event_id=created_event.id,
                    preferred_language=payload.original_language.value,
                    is_sensitive_masked=bool(derived.is_sensitive or derived.identity_hiding),
                    occurred_at=submitted_at,
                )
            self._grievances.commit()
        except (RepositoryValidationError, RepositoryDatabaseError, SQLAlchemyError) as exc:
            self._grievances.rollback()
            raise self._translate_repo_error(exc) from None

        is_overdue, remaining_seconds = compute_sla_metrics(
            status=GrievanceStatus.SUBMITTED.value,
            sla_due_at=sla_due_at,
            now=now,
        )
        receipt = GrievanceReceiptResponse(
            grievance_id=created_row.id,
            tracking_number=created_row.tracking_number,
            category_id=derived.category_id,
            category=derived.category_name,
            subcategory=derived.subcategory_name,
            department_id=eff_dept_id,
            department_name=eff_dept_name,
            taluka_name=canonical_taluka,
            original_language=payload.original_language,
            status=GrievanceStatus.SUBMITTED,
            priority=derived.priority,
            submitted_at=submitted_at,
            sla_days=eff_sla_days,
            sla_due_at=sla_due_at,
            is_overdue=is_overdue,
            remaining_seconds=remaining_seconds,
            is_sensitive=derived.is_sensitive,
            identity_hiding=derived.identity_hiding,
            auto_resolution_allowed=eff_auto_resolution_allowed,
            submission_channel=SubmissionChannel.WEB,
        )
        return receipt, False

    def list_my_grievances(
        self,
        current_user: AuthenticatedUserContext,
        *,
        status: GrievanceStatus | None = None,
        category_id: str | None = None,
        submitted_from: datetime | None = None,
        submitted_to: datetime | None = None,
        pagination: PaginationParams | PaginationRequest | None = None,
    ) -> PaginatedResponse[CitizenGrievanceSummary]:
        citizen = AuthorizationService.require_citizen(current_user)
        if (
            submitted_from is not None
            and submitted_to is not None
            and ensure_utc(submitted_from) > ensure_utc(submitted_to)
        ):
            raise ServiceValidationError("submitted_from must not be after submitted_to.")
        filters = CitizenGrievanceFilters(
            status=status.value if status is not None else None,
            category_id=category_id.strip() if isinstance(category_id, str) else None,
            submitted_from=ensure_utc(submitted_from) if submitted_from is not None else None,
            submitted_to=ensure_utc(submitted_to) if submitted_to is not None else None,
        )
        now = ensure_utc(self._clock())
        try:
            page = self._grievances.list_for_citizen(
                citizen.user_id,
                filters=filters,
                pagination=repository_pagination(pagination),
            )
        except (RepositoryValidationError, RepositoryDatabaseError, SQLAlchemyError) as exc:
            raise self._translate_repo_error(exc) from None
        items = tuple(self._build_citizen_summary(row, now=now) for row in page.items)
        return PaginatedResponse(
            page=page.page,
            page_size=page.page_size,
            total_items=page.total,
            total_pages=page.total_pages,
            has_next=page.has_next,
            has_previous=page.has_previous,
            items=items,
        )

    def _load_citizen_detail_feedback(
        self,
        row: GrievanceProjectionRow,
        resolution_row: ResolutionProjectionRow | None,
    ) -> tuple[FeedbackProjectionRow | None, bool, FeedbackProjectionRow | None, int]:
        if self._feedback is None or not self._feedback.feedback_tables_present():
            return None, False, None, 0
        latest_res_fb = (
            self._feedback.get_feedback_for_resolution(resolution_row.id)
            if resolution_row is not None
            else None
        )
        latest_res_reopened = (
            self._feedback.get_reopening_for_resolution(resolution_row.id) is not None
            if resolution_row is not None
            else False
        )
        latest_overall_fb = self._feedback.get_latest_feedback_for_grievance(row.id)
        reopening_count = self._feedback.count_reopenings_for_grievance(row.id)
        return latest_res_fb, latest_res_reopened, latest_overall_fb, reopening_count

    def get_my_grievance(
        self,
        current_user: AuthenticatedUserContext,
        grievance_id: UUID,
    ) -> CitizenGrievanceDetail:
        citizen = AuthorizationService.require_citizen(current_user)
        now = ensure_utc(self._clock())
        try:
            row = self._grievances.get_for_citizen_by_id(citizen.user_id, grievance_id)
            if row is None:
                raise GrievanceNotFoundError("Grievance was not found.")
            resolution_row = (
                self._workflow.get_latest_resolution_for_grievance(row.id)
                if self._workflow is not None
                else None
            )
            latest_res_fb, latest_res_reopened, latest_overall_fb, reopening_count = (
                self._load_citizen_detail_feedback(row, resolution_row)
            )
        except GrievanceNotFoundError:
            raise
        except (RepositoryValidationError, RepositoryDatabaseError, SQLAlchemyError) as exc:
            raise self._translate_repo_error(exc) from None
        return self._build_citizen_detail(
            row,
            now=now,
            resolution_row=resolution_row,
            latest_res_feedback=latest_res_fb,
            latest_res_reopened=latest_res_reopened,
            latest_overall_feedback=latest_overall_fb,
            reopening_count=reopening_count,
        )

    def track_my_grievance(
        self,
        current_user: AuthenticatedUserContext,
        raw_tracking_number: str,
    ) -> CitizenGrievanceDetail:
        citizen = AuthorizationService.require_citizen(current_user)
        try:
            tracking_number = normalize_tracking_number(raw_tracking_number)
        except ValueError:
            raise ServiceValidationError("tracking_number format is invalid.") from None
        now = ensure_utc(self._clock())
        try:
            row = self._grievances.get_for_citizen_by_tracking_number(
                citizen.user_id,
                tracking_number,
            )
            if row is None:
                raise GrievanceNotFoundError("Grievance was not found.")
            resolution_row = (
                self._workflow.get_latest_resolution_for_grievance(row.id)
                if self._workflow is not None
                else None
            )
            latest_res_fb, latest_res_reopened, latest_overall_fb, reopening_count = (
                self._load_citizen_detail_feedback(row, resolution_row)
            )
        except GrievanceNotFoundError:
            raise
        except (RepositoryValidationError, RepositoryDatabaseError, SQLAlchemyError) as exc:
            raise self._translate_repo_error(exc) from None
        return self._build_citizen_detail(
            row,
            now=now,
            resolution_row=resolution_row,
            latest_res_feedback=latest_res_fb,
            latest_res_reopened=latest_res_reopened,
            latest_overall_feedback=latest_overall_fb,
            reopening_count=reopening_count,
        )

    def get_my_grievance_timeline(
        self,
        current_user: AuthenticatedUserContext,
        grievance_id: UUID,
        *,
        pagination: PaginationParams | PaginationRequest | None = None,
    ) -> PaginatedResponse[CitizenTimelineEvent]:
        citizen = AuthorizationService.require_citizen(current_user)
        try:
            owns = self._grievances.citizen_owns_grievance(citizen.user_id, grievance_id)
            if not owns:
                raise GrievanceNotFoundError("Grievance was not found.")
            page = self._events.list_citizen_visible_events(
                citizen_id=citizen.user_id,
                grievance_id=grievance_id,
                pagination=repository_pagination(pagination),
            )
        except GrievanceNotFoundError:
            raise
        except (RepositoryValidationError, RepositoryDatabaseError, SQLAlchemyError) as exc:
            raise self._translate_repo_error(exc) from None

        items = tuple(
            CitizenTimelineEvent(
                event_id=row.id,
                grievance_id=row.grievance_id,
                event_sequence=row.event_sequence,
                event_type=GrievanceEventType(row.event_type),
                previous_status=(
                    GrievanceStatus(row.previous_status)
                    if row.previous_status is not None
                    else None
                ),
                new_status=GrievanceStatus(row.new_status),
                actor_type=GrievanceActorType(row.actor_type),
                occurred_at=ensure_utc(row.occurred_at),
                metadata=sanitize_event_metadata(
                    GrievanceEventType(row.event_type),
                    row.metadata,
                ),
            )
            for row in page.items
        )
        return PaginatedResponse(
            page=page.page,
            page_size=page.page_size,
            total_items=page.total,
            total_pages=page.total_pages,
            has_next=page.has_next,
            has_previous=page.has_previous,
            items=items,
        )

    def _require_staff_departments(
        self,
        current_user: AuthenticatedUserContext,
    ) -> frozenset[str]:
        AuthorizationService.require_staff(current_user, allow_admin=False)
        AuthorizationService.require_any_department_role(
            current_user,
            allowed_roles=(DepartmentRole.OFFICER, DepartmentRole.SUPERVISOR),
        )
        authorized = current_user.department_ids()
        if not authorized:
            raise AuthorizationError("Active department membership is required.")
        return authorized

    def list_staff_grievances(
        self,
        current_user: AuthenticatedUserContext,
        *,
        department_id: str | None = None,
        status: GrievanceStatus | None = None,
        category_id: str | None = None,
        priority: GrievancePriority | None = None,
        overdue: bool | None = None,
        pagination: PaginationParams | PaginationRequest | None = None,
    ) -> PaginatedResponse[StaffGrievanceQueueItem]:
        authorized = self._require_staff_departments(current_user)
        clean_department_id: str | None = None
        if department_id is not None:
            clean_department_id = department_id.strip()
            if not clean_department_id:
                raise ServiceValidationError("department_id must not be blank.")
            if clean_department_id not in authorized:
                raise AuthorizationError("Requested department is outside authorized scope.")

        filters = StaffGrievanceFilters(
            department_id=clean_department_id,
            status=status.value if status is not None else None,
            category_id=category_id.strip() if isinstance(category_id, str) else None,
            priority=priority.value if priority is not None else None,
            overdue=overdue,
        )
        now = ensure_utc(self._clock())
        try:
            page = self._grievances.list_for_staff_departments(
                authorized,
                filters=filters,
                now=now,
                pagination=repository_pagination(pagination),
            )
            active_assignments = (
                self._workflow.get_active_assignments_for_grievances(
                    [r.id for r in page.items]
                )
                if self._workflow is not None
                else {}
            )
        except (RepositoryValidationError, RepositoryDatabaseError, SQLAlchemyError) as exc:
            raise self._translate_repo_error(exc) from None

        actor_mem_by_dept: dict[str, tuple[UUID, str]] = {}
        if self._workflow is not None:
            for dept_id in {r.department_id for r in page.items}:
                db_actor = self._workflow.get_active_membership_for_user_in_department(
                    current_user.user_id,
                    dept_id,
                )
                if db_actor is not None:
                    actor_mem_by_dept[dept_id] = (
                        db_actor.membership_id,
                        db_actor.department_role,
                    )
        items = tuple(
            self._build_staff_queue_item(
                row,
                now=now,
                active_assignment_row=active_assignments.get(row.id),
                actor_mem_id=(
                    actor_mem_by_dept[row.department_id][0]
                    if row.department_id in actor_mem_by_dept
                    else None
                ),
                actor_role_val=(
                    actor_mem_by_dept[row.department_id][1]
                    if row.department_id in actor_mem_by_dept
                    else (
                        current_user.role_for_department(row.department_id).value
                        if current_user.role_for_department(row.department_id) is not None
                        else None
                    )
                ),
            )
            for row in page.items
        )
        return PaginatedResponse(
            page=page.page,
            page_size=page.page_size,
            total_items=page.total,
            total_pages=page.total_pages,
            has_next=page.has_next,
            has_previous=page.has_previous,
            items=items,
        )

    def get_staff_grievance(
        self,
        current_user: AuthenticatedUserContext,
        grievance_id: UUID,
    ) -> StaffGrievanceDetail:
        authorized = self._require_staff_departments(current_user)
        now = ensure_utc(self._clock())
        try:
            row = self._grievances.get_for_staff_departments(authorized, grievance_id)
            if row is None:
                raise GrievanceNotFoundError("Grievance was not found.")
            active_assignments = (
                self._workflow.get_active_assignments_for_grievances([row.id])
                if self._workflow is not None
                else {}
            )
            resolution_row = (
                self._workflow.get_latest_resolution_for_grievance(row.id)
                if self._workflow is not None
                else None
            )
            feedback_ready = (
                self._feedback is not None and self._feedback.feedback_tables_present()
            )
            reopening_count = (
                self._feedback.count_reopenings_for_grievance(row.id)
                if feedback_ready
                else 0
            )
            latest_reopening_row = (
                self._feedback.get_latest_reopening_for_grievance(row.id)
                if feedback_ready and reopening_count > 0
                else None
            )
            latest_reopening_fb = (
                self._feedback.get_feedback_by_id(latest_reopening_row.related_feedback_id)
                if feedback_ready and latest_reopening_row is not None
                else None
            )
        except GrievanceNotFoundError:
            raise
        except (RepositoryValidationError, RepositoryDatabaseError, SQLAlchemyError) as exc:
            raise self._translate_repo_error(exc) from None
        return self._build_staff_detail(
            row,
            now=now,
            active_assignment_row=active_assignments.get(row.id),
            resolution_row=resolution_row,
            current_user=current_user,
            reopening_count=reopening_count,
            latest_reopening_row=latest_reopening_row,
            latest_reopening_fb=latest_reopening_fb,
        )
