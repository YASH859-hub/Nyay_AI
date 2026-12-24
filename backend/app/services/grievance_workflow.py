from __future__ import annotations

from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy.exc import SQLAlchemyError

from ..models.grievance_event import GrievanceEvent
from ..models.grievance_workflow import (
    GrievanceAssignment,
    GrievanceResolution,
    GrievanceWorkflowAudit,
    GrievanceWorkflowRequest,
)
from ..repositories.category import CategoryRepository
from ..repositories.department import DepartmentRepository
from ..repositories.grievance import GrievanceProjectionRow, GrievanceRepository, StaffGrievanceFilters
from ..repositories.grievance_workflow import (
    AssignmentProjectionRow,
    GrievanceWorkflowRepository,
    ResolutionProjectionRow,
    StaffMembershipSnapshot,
)
from ..repositories.pagination import (
    PaginationRequest,
    RepositoryDatabaseError,
    RepositoryIntegrityError,
    RepositoryUnavailableError,
    RepositoryValidationError,
)
from ..schemas.common import PaginatedResponse, PaginationParams
from ..schemas.grievance import (
    GrievancePriority,
    GrievanceStatus,
    StaffAssignmentSummary,
    StaffGrievanceQueueItem,
    StaffResolutionSummary,
    WorkflowAction,
)
from ..schemas.grievance_event import GrievanceActorType
from ..schemas.grievance_workflow import (
    DepartmentWorkloadSummary,
    EligibleOfficerListResponse,
    EligibleOfficerSummary,
    GrievanceAssignRequest,
    GrievanceReassignRequest,
    GrievanceResolveRequest,
    GrievanceStartWorkRequest,
    StaffGrievanceWorkflowHistoryResponse,
    StaffWorkflowActionResponse,
    StaffWorkflowAssignmentHistoryItem,
    StaffWorkflowAuditItem,
)
from ..schemas.auth import AuthenticatedUserContext
from ..schemas.identity import DepartmentRole, PreferredLanguage
from .authorization import AuthorizationError, AuthorizationService
from ._support import repository_pagination
from .exceptions import (
    AssignmentConflictError,
    AssignmentRequiredError,
    GrievanceNotFoundError,
    GrievanceUnavailableError,
    GrievanceVersionConflictError,
    IdempotencyConflictError,
    InvalidStatusTransitionError,
    OfficerNotEligibleError,
    ResolutionAlreadyExistsError,
    ResourceNotFoundError,
    SensitiveWorkflowRestrictedError,
    ServiceDataIntegrityError,
    ServiceValidationError,
    WorkflowActionForbiddenError,
)
from .grievance_policy import (
    Clock,
    compute_sla_metrics,
    effective_privacy_flags,
    ensure_utc,
    utc_now,
)
from .grievance_workflow_policy import (
    WORKFLOW_ACTION_SPECS,
    compute_allowed_workflow_actions,
    compute_resolution_sla_metrics,
    compute_workflow_request_fingerprint,
    get_workflow_restriction,
)


def _to_assignment_summary(row: AssignmentProjectionRow | None) -> StaffAssignmentSummary | None:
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


def _to_resolution_summary(
    row: ResolutionProjectionRow | None,
    *,
    sla_due_at: datetime,
) -> StaffResolutionSummary | None:
    if row is None:
        return None
    return StaffResolutionSummary(
        resolution_id=row.id,
        assignment_id=row.assignment_id,
        resolution_cycle=row.resolution_cycle,
        resolved_by_membership_id=row.resolved_by_membership_id,
        resolved_by_display_name=row.resolved_by_display_name,
        public_resolution_summary=row.public_resolution_summary,
        internal_resolution_notes=row.internal_resolution_notes,
        resolved_at=ensure_utc(row.resolved_at),
        resolved_within_sla=compute_resolution_sla_metrics(
            sla_due_at=sla_due_at,
            resolved_at=row.resolved_at,
        ),
    )


class GrievanceWorkflowService:
    """Application service orchestrating staff grievance assignment and resolution workflows."""

    def __init__(
        self,
        workflow_repository: GrievanceWorkflowRepository,
        grievance_repository: GrievanceRepository,
        category_repository: CategoryRepository,
        department_repository: DepartmentRepository,
        *,
        clock: Clock = utc_now,
    ) -> None:
        self._workflow = workflow_repository
        self._grievances = grievance_repository
        self._categories = category_repository
        self._departments = department_repository
        self._clock = clock

    def _translate_repo_error(self, exc: Exception) -> Exception:
        if isinstance(exc, RepositoryValidationError):
            return ServiceValidationError("Workflow input is invalid.")
        if isinstance(exc, RepositoryIntegrityError):
            return ServiceDataIntegrityError("Workflow mutation violates database constraints.")
        if isinstance(exc, (RepositoryUnavailableError, RepositoryDatabaseError, SQLAlchemyError)):
            return GrievanceUnavailableError("Grievance workflow service is temporarily unavailable.")
        return exc

    def _require_clean_department_id(self, department_id: str) -> str:
        clean = department_id.strip() if isinstance(department_id, str) else ""
        if not clean or any(ch.isspace() for ch in clean):
            raise ServiceValidationError("department_id is invalid.")
        return clean

    def _require_supervisor_in_db(
        self,
        current_user: AuthenticatedUserContext,
        department_id: str,
    ) -> StaffMembershipSnapshot:
        AuthorizationService.require_staff(current_user, allow_admin=False)
        clean_dept = self._require_clean_department_id(department_id)
        AuthorizationService.require_department_supervisor(current_user, clean_dept)
        try:
            db_actor = self._workflow.get_active_membership_for_user_in_department(
                current_user.user_id,
                clean_dept,
            )
        except (RepositoryValidationError, RepositoryDatabaseError, SQLAlchemyError) as exc:
            raise self._translate_repo_error(exc) from None
        if (
            db_actor is None
            or not db_actor.membership_active
            or not db_actor.profile_active
            or db_actor.platform_role != "STAFF"
            or db_actor.department_role != DepartmentRole.SUPERVISOR.value
        ):
            raise AuthorizationError(
                f"Active SUPERVISOR membership in department {clean_dept!r} is required."
            )
        return db_actor

    def list_eligible_officers(
        self,
        current_user: AuthenticatedUserContext,
        department_id: str,
    ) -> EligibleOfficerListResponse:
        clean_dept = self._require_clean_department_id(department_id)
        self._require_supervisor_in_db(current_user, clean_dept)
        now = ensure_utc(self._clock())
        try:
            dept = self._departments.get_by_id(clean_dept)
            if dept is None:
                raise ResourceNotFoundError(f"Department {clean_dept!r} was not found.")
            rows = self._workflow.list_eligible_officers_with_workload(clean_dept, now=now)
        except (ResourceNotFoundError, AuthorizationError):
            raise
        except (RepositoryValidationError, RepositoryDatabaseError, SQLAlchemyError) as exc:
            raise self._translate_repo_error(exc) from None

        items = [
            EligibleOfficerSummary(
                membership_id=r.membership_id,
                display_name=r.display_name,
                department_id=r.department_id,
                department_role="OFFICER",
                is_active=r.is_active,
                active_assigned_count=r.active_assigned_count,
                active_in_progress_count=r.active_in_progress_count,
                active_overdue_count=r.active_overdue_count,
                total_active_count=r.total_active_count,
            )
            for r in rows
        ]
        return EligibleOfficerListResponse(
            department_id=clean_dept,
            items=items,
            total=len(items),
        )

    def get_department_workload(
        self,
        current_user: AuthenticatedUserContext,
        department_id: str,
    ) -> DepartmentWorkloadSummary:
        clean_dept = self._require_clean_department_id(department_id)
        self._require_supervisor_in_db(current_user, clean_dept)
        now = ensure_utc(self._clock())
        due_soon_cutoff = now + timedelta(hours=24)
        try:
            row = self._workflow.get_department_workload(
                clean_dept,
                now=now,
                due_soon_cutoff=due_soon_cutoff,
            )
        except (RepositoryValidationError, RepositoryDatabaseError, SQLAlchemyError) as exc:
            raise self._translate_repo_error(exc) from None
        if row is None:
            raise ResourceNotFoundError(f"Department {clean_dept!r} was not found.")
        return DepartmentWorkloadSummary(
            department_id=row.department_id,
            department_name=row.department_name,
            submitted_count=row.submitted_count,
            assigned_count=row.assigned_count,
            in_progress_count=row.in_progress_count,
            resolved_count=row.resolved_count,
            overdue_open_count=row.overdue_open_count,
            due_within_24_hours_count=row.due_within_24_hours_count,
            sensitive_open_count=row.sensitive_open_count,
            active_officer_count=row.active_officer_count,
            open_total=row.open_total,
        )

    def list_assigned_to_me(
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
        AuthorizationService.require_staff(current_user, allow_admin=False)
        AuthorizationService.require_any_department_role(
            current_user,
            allowed_roles=(DepartmentRole.OFFICER,),
        )
        officer_memberships = [
            m
            for m in current_user.department_memberships
            if m.department_role == DepartmentRole.OFFICER
        ]
        if not officer_memberships:
            raise AuthorizationError("Active department OFFICER membership is required.")

        clean_department_id: str | None = None
        if department_id is not None:
            clean_department_id = self._require_clean_department_id(department_id)
            officer_memberships = [
                m for m in officer_memberships if m.department_id == clean_department_id
            ]
            if not officer_memberships:
                raise AuthorizationError(
                    f"Active OFFICER membership in department {clean_department_id!r} is required."
                )

        verified_membership_ids: list[UUID] = []
        try:
            for mem in officer_memberships:
                db_mem = self._workflow.get_active_membership_for_user_in_department(
                    current_user.user_id,
                    mem.department_id,
                )
                if (
                    db_mem is not None
                    and db_mem.membership_active
                    and db_mem.profile_active
                    and db_mem.platform_role == "STAFF"
                    and db_mem.department_role == DepartmentRole.OFFICER.value
                ):
                    verified_membership_ids.append(db_mem.membership_id)
        except (RepositoryValidationError, RepositoryDatabaseError, SQLAlchemyError) as exc:
            raise self._translate_repo_error(exc) from None

        if not verified_membership_ids:
            raise AuthorizationError("Active department OFFICER membership is required.")

        filters = StaffGrievanceFilters(
            department_id=clean_department_id,
            status=status.value if status is not None else None,
            category_id=category_id.strip() if isinstance(category_id, str) else None,
            priority=priority.value if priority is not None else None,
            overdue=overdue,
        )
        now = ensure_utc(self._clock())
        try:
            page = self._workflow.list_assigned_to_officer(
                verified_membership_ids,
                filters=filters,
                now=now,
                pagination=repository_pagination(pagination),
            )
            active_assignments = self._workflow.get_active_assignments_for_grievances(
                [r.id for r in page.items]
            )
        except (RepositoryValidationError, RepositoryDatabaseError, SQLAlchemyError) as exc:
            raise self._translate_repo_error(exc) from None

        items = tuple(
            self._build_queue_item(
                row,
                active_assignment=active_assignments.get(row.id),
                now=now,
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

    def _build_queue_item(
        self,
        row: GrievanceProjectionRow,
        *,
        active_assignment: AssignmentProjectionRow | None,
        now: datetime,
    ) -> StaffGrievanceQueueItem:
        is_sensitive, identity_hiding, _ = effective_privacy_flags(row)
        redacted = is_sensitive or identity_hiding
        is_overdue, remaining_seconds = compute_sla_metrics(
            status=row.status,
            sla_due_at=row.sla_due_at,
            now=now,
        )
        summary = _to_assignment_summary(active_assignment)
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
            sla_days=row.sla_days,
            sla_due_at=ensure_utc(row.sla_due_at),
            is_overdue=is_overdue,
            remaining_seconds=remaining_seconds,
            is_sensitive=is_sensitive,
            identity_hiding=identity_hiding,
            active_assignment=summary,
            is_assigned=summary is not None,
        )

    def _authorize_and_lock_grievance(
        self,
        current_user: AuthenticatedUserContext,
        grievance_id: UUID,
    ):
        AuthorizationService.require_staff(current_user, allow_admin=False)
        AuthorizationService.require_any_department_role(
            current_user,
            allowed_roles=(DepartmentRole.OFFICER, DepartmentRole.SUPERVISOR),
        )
        authorized_depts = current_user.department_ids()
        if not authorized_depts:
            raise AuthorizationError("Active department membership is required.")

        grievance = self._workflow.lock_grievance_for_update(grievance_id)
        if grievance is None or grievance.department_id not in authorized_depts:
            self._workflow.rollback()
            raise GrievanceNotFoundError("Grievance was not found.")

        actor_db = self._workflow.get_active_membership_for_user_in_department(
            current_user.user_id,
            grievance.department_id,
        )
        if (
            actor_db is None
            or not actor_db.membership_active
            or not actor_db.profile_active
            or actor_db.platform_role != "STAFF"
        ):
            self._workflow.rollback()
            raise AuthorizationError("Active department membership is required.")
        return grievance, actor_db

    def _effective_sensitivity_for_locked(self, grievance) -> tuple[bool, bool]:
        cat = self._categories.get_by_id(grievance.category_id)
        is_sensitive = bool(
            grievance.is_sensitive or (cat is not None and cat.sensitive)
        )
        identity_hiding = bool(
            grievance.identity_hiding or (cat is not None and cat.identity_hiding)
        )
        return is_sensitive, identity_hiding

    def _validate_target_officer(
        self,
        *,
        officer_membership_id: UUID,
        department_id: str,
        supervisor_membership_id: UUID,
    ) -> StaffMembershipSnapshot:
        target = self._workflow.get_membership_with_profile(officer_membership_id)
        if (
            target is None
            or target.department_id != department_id
            or target.department_role != DepartmentRole.OFFICER.value
            or not target.membership_active
            or target.platform_role != "STAFF"
            or not target.profile_active
            or target.membership_id == supervisor_membership_id
        ):
            raise OfficerNotEligibleError(
                "Target officer is not an active OFFICER in the grievance department."
            )
        return target

    def _build_action_response(
        self,
        *,
        grievance,
        action: WorkflowAction,
        previous_status: GrievanceStatus,
        actor_db: StaffMembershipSnapshot,
        idempotent_replay: bool,
    ) -> StaffWorkflowActionResponse:
        active_map = self._workflow.get_active_assignments_for_grievances([grievance.id])
        active_row = active_map.get(grievance.id)
        resolution_row = self._workflow.get_latest_resolution_for_grievance(grievance.id)
        is_sensitive, identity_hiding = self._effective_sensitivity_for_locked(grievance)
        workflow_restricted, _ = get_workflow_restriction(
            is_sensitive=is_sensitive,
            identity_hiding=identity_hiding,
        )
        current_status = GrievanceStatus(grievance.status)
        allowed = compute_allowed_workflow_actions(
            status=current_status,
            actor_department_role=actor_db.department_role,
            actor_membership_id=actor_db.membership_id,
            active_officer_membership_id=(
                active_row.officer_membership_id if active_row is not None else None
            ),
            is_sensitive=is_sensitive,
            identity_hiding=identity_hiding,
        )
        return StaffWorkflowActionResponse(
            grievance_id=grievance.id,
            tracking_number=grievance.tracking_number,
            action=action,
            previous_status=previous_status,
            status=current_status,
            version=grievance.version,
            department_id=grievance.department_id,
            active_assignment=_to_assignment_summary(active_row),
            resolution=_to_resolution_summary(
                resolution_row,
                sla_due_at=grievance.sla_due_at,
            ),
            allowed_actions=allowed,
            workflow_restricted=workflow_restricted,
            idempotent_replay=idempotent_replay,
            updated_at=ensure_utc(grievance.updated_at),
        )

    def assign_grievance(
        self,
        current_user: AuthenticatedUserContext,
        grievance_id: UUID,
        payload: GrievanceAssignRequest,
        *,
        idempotency_key: UUID,
    ) -> StaffWorkflowActionResponse:
        spec = WORKFLOW_ACTION_SPECS[WorkflowAction.ASSIGN]
        now = ensure_utc(self._clock())
        try:
            grievance, actor_db = self._authorize_and_lock_grievance(current_user, grievance_id)
            if actor_db.department_role != spec.required_department_role:
                raise WorkflowActionForbiddenError(
                    "Only an active department SUPERVISOR may assign a grievance."
                )

            fingerprint = compute_workflow_request_fingerprint(
                action=WorkflowAction.ASSIGN,
                grievance_id=grievance_id,
                expected_version=payload.expected_version,
                payload={
                    "officer_membership_id": str(payload.officer_membership_id),
                    "assignment_reason": payload.assignment_reason,
                },
            )
            existing_req = self._workflow.get_workflow_request_by_idempotency_key(
                actor_user_id=actor_db.user_id,
                grievance_id=grievance_id,
                action_type=WorkflowAction.ASSIGN.value,
                idempotency_key=idempotency_key,
            )
            if existing_req is not None:
                if existing_req.request_fingerprint != fingerprint:
                    raise IdempotencyConflictError(
                        "Idempotency-Key was already used with different assignment parameters."
                    )
                response = self._build_action_response(
                    grievance=grievance,
                    action=WorkflowAction.ASSIGN,
                    previous_status=GrievanceStatus.SUBMITTED,
                    actor_db=actor_db,
                    idempotent_replay=True,
                )
                self._workflow.rollback()
                return response

            active_assignment = self._workflow.get_active_assignment_for_update(grievance_id)
            if grievance.version != payload.expected_version:
                raise GrievanceVersionConflictError(
                    "Grievance version has changed; refresh before assigning."
                )
            previous_status = GrievanceStatus(grievance.status)
            if active_assignment is not None:
                raise AssignmentConflictError(
                    "Grievance already has an active assignment; use reassign instead."
                )
            if previous_status not in spec.allowed_previous_statuses:
                raise InvalidStatusTransitionError(
                    f"Cannot assign grievance in status {previous_status.value}."
                )

            target = self._validate_target_officer(
                officer_membership_id=payload.officer_membership_id,
                department_id=grievance.department_id,
                supervisor_membership_id=actor_db.membership_id,
            )

            assignment = GrievanceAssignment(
                grievance_id=grievance.id,
                department_id=grievance.department_id,
                officer_membership_id=target.membership_id,
                assigned_by_membership_id=actor_db.membership_id,
                officer_role_snapshot="OFFICER",
                assigned_by_role_snapshot="SUPERVISOR",
                assigned_at=now,
                assignment_reason=payload.assignment_reason,
                is_active=True,
                created_at=now,
                updated_at=now,
            )
            self._workflow.add_and_flush(assignment)

            new_version = grievance.version + 1
            grievance.status = spec.next_status.value
            grievance.version = new_version
            grievance.updated_at = now
            self._workflow.flush()

            event_seq = self._workflow.get_next_event_sequence(grievance.id)
            self._workflow.add_and_flush(
                GrievanceEvent(
                    grievance_id=grievance.id,
                    event_type=spec.event_type.value,
                    previous_status=previous_status.value,
                    new_status=spec.next_status.value,
                    actor_type=GrievanceActorType.STAFF.value,
                    actor_user_id=actor_db.user_id,
                    occurred_at=now,
                    event_sequence=event_seq,
                    citizen_visible=True,
                    metadata_json={"department_id": grievance.department_id},
                )
            )
            self._workflow.add_and_flush(
                GrievanceWorkflowAudit(
                    grievance_id=grievance.id,
                    assignment_id=assignment.id,
                    action_type=WorkflowAction.ASSIGN.value,
                    previous_status=previous_status.value,
                    new_status=spec.next_status.value,
                    actor_membership_id=actor_db.membership_id,
                    actor_role_snapshot=actor_db.department_role,
                    department_id=grievance.department_id,
                    target_officer_membership_id=target.membership_id,
                    internal_reason=payload.assignment_reason,
                    grievance_version=new_version,
                    occurred_at=now,
                )
            )
            self._workflow.add_and_flush(
                GrievanceWorkflowRequest(
                    actor_user_id=actor_db.user_id,
                    grievance_id=grievance.id,
                    action_type=WorkflowAction.ASSIGN.value,
                    idempotency_key=idempotency_key,
                    request_fingerprint=fingerprint,
                    resulting_version=new_version,
                    result_status=spec.next_status.value,
                    result_reference=assignment.id,
                    created_at=now,
                )
            )
            self._workflow.commit()
            return self._build_action_response(
                grievance=grievance,
                action=WorkflowAction.ASSIGN,
                previous_status=previous_status,
                actor_db=actor_db,
                idempotent_replay=False,
            )
        except (
            AuthorizationError,
            GrievanceNotFoundError,
            WorkflowActionForbiddenError,
            IdempotencyConflictError,
            GrievanceVersionConflictError,
            AssignmentConflictError,
            InvalidStatusTransitionError,
            OfficerNotEligibleError,
        ):
            self._workflow.rollback()
            raise
        except (RepositoryValidationError, RepositoryIntegrityError, RepositoryDatabaseError, SQLAlchemyError) as exc:
            self._workflow.rollback()
            raise self._translate_repo_error(exc) from None

    def reassign_grievance(
        self,
        current_user: AuthenticatedUserContext,
        grievance_id: UUID,
        payload: GrievanceReassignRequest,
        *,
        idempotency_key: UUID,
    ) -> StaffWorkflowActionResponse:
        spec = WORKFLOW_ACTION_SPECS[WorkflowAction.REASSIGN]
        now = ensure_utc(self._clock())
        try:
            grievance, actor_db = self._authorize_and_lock_grievance(current_user, grievance_id)
            if actor_db.department_role != spec.required_department_role:
                raise WorkflowActionForbiddenError(
                    "Only an active department SUPERVISOR may reassign a grievance."
                )

            fingerprint = compute_workflow_request_fingerprint(
                action=WorkflowAction.REASSIGN,
                grievance_id=grievance_id,
                expected_version=payload.expected_version,
                payload={
                    "officer_membership_id": str(payload.officer_membership_id),
                    "reason": payload.reason,
                },
            )
            existing_req = self._workflow.get_workflow_request_by_idempotency_key(
                actor_user_id=actor_db.user_id,
                grievance_id=grievance_id,
                action_type=WorkflowAction.REASSIGN.value,
                idempotency_key=idempotency_key,
            )
            if existing_req is not None:
                if existing_req.request_fingerprint != fingerprint:
                    raise IdempotencyConflictError(
                        "Idempotency-Key was already used with different reassignment parameters."
                    )
                response = self._build_action_response(
                    grievance=grievance,
                    action=WorkflowAction.REASSIGN,
                    previous_status=GrievanceStatus(grievance.status),
                    actor_db=actor_db,
                    idempotent_replay=True,
                )
                self._workflow.rollback()
                return response

            active_assignment = self._workflow.get_active_assignment_for_update(grievance_id)
            if grievance.version != payload.expected_version:
                raise GrievanceVersionConflictError(
                    "Grievance version has changed; refresh before reassigning."
                )
            previous_status = GrievanceStatus(grievance.status)
            if previous_status not in spec.allowed_previous_statuses:
                if previous_status == GrievanceStatus.SUBMITTED:
                    raise AssignmentRequiredError(
                        "Grievance must be assigned before it can be reassigned."
                    )
                raise InvalidStatusTransitionError(
                    f"Cannot reassign grievance in status {previous_status.value}."
                )
            if active_assignment is None:
                raise AssignmentRequiredError(
                    "Grievance does not have an active assignment to reassign."
                )
            if payload.officer_membership_id == active_assignment.officer_membership_id:
                raise AssignmentConflictError(
                    "Grievance is already actively assigned to the requested officer."
                )

            target = self._validate_target_officer(
                officer_membership_id=payload.officer_membership_id,
                department_id=grievance.department_id,
                supervisor_membership_id=actor_db.membership_id,
            )

            end_reason = payload.reason or "Reassigned to another department officer"
            active_assignment.is_active = False
            active_assignment.ended_at = now
            active_assignment.ended_by_membership_id = actor_db.membership_id
            active_assignment.end_reason = end_reason
            active_assignment.updated_at = now
            self._workflow.flush()

            new_assignment = GrievanceAssignment(
                grievance_id=grievance.id,
                department_id=grievance.department_id,
                officer_membership_id=target.membership_id,
                assigned_by_membership_id=actor_db.membership_id,
                officer_role_snapshot="OFFICER",
                assigned_by_role_snapshot="SUPERVISOR",
                assigned_at=now,
                assignment_reason=payload.reason,
                is_active=True,
                created_at=now,
                updated_at=now,
            )
            self._workflow.add_and_flush(new_assignment)

            new_version = grievance.version + 1
            grievance.status = spec.next_status.value
            grievance.version = new_version
            grievance.updated_at = now
            self._workflow.flush()

            event_seq = self._workflow.get_next_event_sequence(grievance.id)
            self._workflow.add_and_flush(
                GrievanceEvent(
                    grievance_id=grievance.id,
                    event_type=spec.event_type.value,
                    previous_status=previous_status.value,
                    new_status=spec.next_status.value,
                    actor_type=GrievanceActorType.STAFF.value,
                    actor_user_id=actor_db.user_id,
                    occurred_at=now,
                    event_sequence=event_seq,
                    citizen_visible=True,
                    metadata_json={"department_id": grievance.department_id},
                )
            )
            self._workflow.add_and_flush(
                GrievanceWorkflowAudit(
                    grievance_id=grievance.id,
                    assignment_id=new_assignment.id,
                    action_type=WorkflowAction.REASSIGN.value,
                    previous_status=previous_status.value,
                    new_status=spec.next_status.value,
                    actor_membership_id=actor_db.membership_id,
                    actor_role_snapshot=actor_db.department_role,
                    department_id=grievance.department_id,
                    target_officer_membership_id=target.membership_id,
                    internal_reason=end_reason,
                    grievance_version=new_version,
                    occurred_at=now,
                )
            )
            self._workflow.add_and_flush(
                GrievanceWorkflowRequest(
                    actor_user_id=actor_db.user_id,
                    grievance_id=grievance.id,
                    action_type=WorkflowAction.REASSIGN.value,
                    idempotency_key=idempotency_key,
                    request_fingerprint=fingerprint,
                    resulting_version=new_version,
                    result_status=spec.next_status.value,
                    result_reference=new_assignment.id,
                    created_at=now,
                )
            )
            self._workflow.commit()
            return self._build_action_response(
                grievance=grievance,
                action=WorkflowAction.REASSIGN,
                previous_status=previous_status,
                actor_db=actor_db,
                idempotent_replay=False,
            )
        except (
            AuthorizationError,
            GrievanceNotFoundError,
            WorkflowActionForbiddenError,
            IdempotencyConflictError,
            GrievanceVersionConflictError,
            AssignmentRequiredError,
            AssignmentConflictError,
            InvalidStatusTransitionError,
            OfficerNotEligibleError,
        ):
            self._workflow.rollback()
            raise
        except (RepositoryValidationError, RepositoryIntegrityError, RepositoryDatabaseError, SQLAlchemyError) as exc:
            self._workflow.rollback()
            raise self._translate_repo_error(exc) from None

    def start_work(
        self,
        current_user: AuthenticatedUserContext,
        grievance_id: UUID,
        payload: GrievanceStartWorkRequest,
        *,
        idempotency_key: UUID,
    ) -> StaffWorkflowActionResponse:
        spec = WORKFLOW_ACTION_SPECS[WorkflowAction.START_WORK]
        now = ensure_utc(self._clock())
        try:
            grievance, actor_db = self._authorize_and_lock_grievance(current_user, grievance_id)
            if actor_db.department_role != spec.required_department_role:
                raise WorkflowActionForbiddenError(
                    "Only an assigned department OFFICER may start work on a grievance."
                )

            fingerprint = compute_workflow_request_fingerprint(
                action=WorkflowAction.START_WORK,
                grievance_id=grievance_id,
                expected_version=payload.expected_version,
                payload={},
            )
            existing_req = self._workflow.get_workflow_request_by_idempotency_key(
                actor_user_id=actor_db.user_id,
                grievance_id=grievance_id,
                action_type=WorkflowAction.START_WORK.value,
                idempotency_key=idempotency_key,
            )
            if existing_req is not None:
                if existing_req.request_fingerprint != fingerprint:
                    raise IdempotencyConflictError(
                        "Idempotency-Key was already used with different workflow parameters."
                    )
                response = self._build_action_response(
                    grievance=grievance,
                    action=WorkflowAction.START_WORK,
                    previous_status=GrievanceStatus.ASSIGNED,
                    actor_db=actor_db,
                    idempotent_replay=True,
                )
                self._workflow.rollback()
                return response

            active_assignment = self._workflow.get_active_assignment_for_update(grievance_id)
            if active_assignment is not None:
                if active_assignment.officer_membership_id != actor_db.membership_id:
                    raise WorkflowActionForbiddenError(
                        "Only the currently assigned officer may start work on this grievance."
                    )

            is_sensitive, identity_hiding = self._effective_sensitivity_for_locked(grievance)
            restricted, restriction_reason = get_workflow_restriction(
                is_sensitive=is_sensitive,
                identity_hiding=identity_hiding,
            )
            if spec.restrict_when_sensitive and restricted:
                raise SensitiveWorkflowRestrictedError(
                    restriction_reason or "Sensitive grievance workflow is restricted."
                )

            if active_assignment is None:
                if GrievanceStatus(grievance.status) == GrievanceStatus.SUBMITTED:
                    raise AssignmentRequiredError(
                        "Grievance must be assigned to an officer before starting work."
                    )
                raise InvalidStatusTransitionError(
                    f"Cannot start work on grievance in status {grievance.status}."
                )

            if grievance.version != payload.expected_version:
                raise GrievanceVersionConflictError(
                    "Grievance version has changed; refresh before starting work."
                )

            previous_status = GrievanceStatus(grievance.status)
            if previous_status not in spec.allowed_previous_statuses:
                raise InvalidStatusTransitionError(
                    f"Cannot start work on grievance in status {previous_status.value}."
                )

            new_version = grievance.version + 1
            grievance.status = spec.next_status.value
            grievance.version = new_version
            grievance.updated_at = now
            self._workflow.flush()

            event_seq = self._workflow.get_next_event_sequence(grievance.id)
            self._workflow.add_and_flush(
                GrievanceEvent(
                    grievance_id=grievance.id,
                    event_type=spec.event_type.value,
                    previous_status=previous_status.value,
                    new_status=spec.next_status.value,
                    actor_type=GrievanceActorType.STAFF.value,
                    actor_user_id=actor_db.user_id,
                    occurred_at=now,
                    event_sequence=event_seq,
                    citizen_visible=True,
                    metadata_json={"department_id": grievance.department_id},
                )
            )
            self._workflow.add_and_flush(
                GrievanceWorkflowAudit(
                    grievance_id=grievance.id,
                    assignment_id=active_assignment.id,
                    action_type=WorkflowAction.START_WORK.value,
                    previous_status=previous_status.value,
                    new_status=spec.next_status.value,
                    actor_membership_id=actor_db.membership_id,
                    actor_role_snapshot=actor_db.department_role,
                    department_id=grievance.department_id,
                    target_officer_membership_id=actor_db.membership_id,
                    internal_reason=None,
                    grievance_version=new_version,
                    occurred_at=now,
                )
            )
            self._workflow.add_and_flush(
                GrievanceWorkflowRequest(
                    actor_user_id=actor_db.user_id,
                    grievance_id=grievance.id,
                    action_type=WorkflowAction.START_WORK.value,
                    idempotency_key=idempotency_key,
                    request_fingerprint=fingerprint,
                    resulting_version=new_version,
                    result_status=spec.next_status.value,
                    result_reference=active_assignment.id,
                    created_at=now,
                )
            )
            self._workflow.commit()
            return self._build_action_response(
                grievance=grievance,
                action=WorkflowAction.START_WORK,
                previous_status=previous_status,
                actor_db=actor_db,
                idempotent_replay=False,
            )
        except (
            AuthorizationError,
            GrievanceNotFoundError,
            WorkflowActionForbiddenError,
            SensitiveWorkflowRestrictedError,
            IdempotencyConflictError,
            GrievanceVersionConflictError,
            AssignmentRequiredError,
            InvalidStatusTransitionError,
        ):
            self._workflow.rollback()
            raise
        except (RepositoryValidationError, RepositoryIntegrityError, RepositoryDatabaseError, SQLAlchemyError) as exc:
            self._workflow.rollback()
            raise self._translate_repo_error(exc) from None

    def resolve_grievance(
        self,
        current_user: AuthenticatedUserContext,
        grievance_id: UUID,
        payload: GrievanceResolveRequest,
        *,
        idempotency_key: UUID,
    ) -> StaffWorkflowActionResponse:
        spec = WORKFLOW_ACTION_SPECS[WorkflowAction.RESOLVE]
        now = ensure_utc(self._clock())
        try:
            grievance, actor_db = self._authorize_and_lock_grievance(current_user, grievance_id)
            if actor_db.department_role != spec.required_department_role:
                raise WorkflowActionForbiddenError(
                    "Only an assigned department OFFICER may resolve a grievance."
                )

            fingerprint = compute_workflow_request_fingerprint(
                action=WorkflowAction.RESOLVE,
                grievance_id=grievance_id,
                expected_version=payload.expected_version,
                payload={
                    "public_resolution_summary": payload.public_resolution_summary,
                    "internal_resolution_notes": payload.internal_resolution_notes,
                },
            )
            existing_req = self._workflow.get_workflow_request_by_idempotency_key(
                actor_user_id=actor_db.user_id,
                grievance_id=grievance_id,
                action_type=WorkflowAction.RESOLVE.value,
                idempotency_key=idempotency_key,
            )
            if existing_req is not None:
                if existing_req.request_fingerprint != fingerprint:
                    raise IdempotencyConflictError(
                        "Idempotency-Key was already used with different resolution parameters."
                    )
                response = self._build_action_response(
                    grievance=grievance,
                    action=WorkflowAction.RESOLVE,
                    previous_status=GrievanceStatus.IN_PROGRESS,
                    actor_db=actor_db,
                    idempotent_replay=True,
                )
                self._workflow.rollback()
                return response

            active_assignment = self._workflow.get_active_assignment_for_update(grievance_id)
            if active_assignment is not None:
                if active_assignment.officer_membership_id != actor_db.membership_id:
                    raise WorkflowActionForbiddenError(
                        "Only the currently assigned officer may resolve this grievance."
                    )

            is_sensitive, identity_hiding = self._effective_sensitivity_for_locked(grievance)
            restricted, restriction_reason = get_workflow_restriction(
                is_sensitive=is_sensitive,
                identity_hiding=identity_hiding,
            )
            if spec.restrict_when_sensitive and restricted:
                raise SensitiveWorkflowRestrictedError(
                    restriction_reason or "Sensitive grievance resolution is restricted."
                )

            if active_assignment is None:
                if GrievanceStatus(grievance.status) == GrievanceStatus.RESOLVED:
                    raise ResolutionAlreadyExistsError(
                        "Grievance has already been resolved."
                    )
                if GrievanceStatus(grievance.status) == GrievanceStatus.SUBMITTED:
                    raise AssignmentRequiredError(
                        "Grievance must be assigned and started before resolution."
                    )
                raise InvalidStatusTransitionError(
                    f"Cannot resolve grievance in status {grievance.status}."
                )

            if grievance.version != payload.expected_version:
                raise GrievanceVersionConflictError(
                    "Grievance version has changed; refresh before resolving."
                )

            previous_status = GrievanceStatus(grievance.status)
            if previous_status not in spec.allowed_previous_statuses:
                if previous_status == GrievanceStatus.RESOLVED:
                    raise ResolutionAlreadyExistsError(
                        "Grievance has already been resolved."
                    )
                raise InvalidStatusTransitionError(
                    f"Cannot resolve grievance in status {previous_status.value}."
                )

            next_cycle = self._workflow.get_next_resolution_cycle(grievance.id)
            resolution = GrievanceResolution(
                grievance_id=grievance.id,
                assignment_id=active_assignment.id,
                resolved_by_membership_id=actor_db.membership_id,
                department_id=grievance.department_id,
                resolution_cycle=next_cycle,
                public_resolution_summary=payload.public_resolution_summary,
                internal_resolution_notes=payload.internal_resolution_notes,
                resolved_at=now,
                created_at=now,
            )
            self._workflow.add_and_flush(resolution)

            active_assignment.is_active = False
            active_assignment.ended_at = now
            active_assignment.ended_by_membership_id = actor_db.membership_id
            active_assignment.end_reason = "Resolved by assigned officer"
            active_assignment.updated_at = now
            self._workflow.flush()

            new_version = grievance.version + 1
            grievance.status = spec.next_status.value
            grievance.version = new_version
            grievance.updated_at = now
            self._workflow.flush()

            event_seq = self._workflow.get_next_event_sequence(grievance.id)
            self._workflow.add_and_flush(
                GrievanceEvent(
                    grievance_id=grievance.id,
                    event_type=spec.event_type.value,
                    previous_status=previous_status.value,
                    new_status=spec.next_status.value,
                    actor_type=GrievanceActorType.STAFF.value,
                    actor_user_id=actor_db.user_id,
                    occurred_at=now,
                    event_sequence=event_seq,
                    citizen_visible=True,
                    metadata_json={"department_id": grievance.department_id},
                )
            )
            self._workflow.add_and_flush(
                GrievanceWorkflowAudit(
                    grievance_id=grievance.id,
                    assignment_id=active_assignment.id,
                    action_type=WorkflowAction.RESOLVE.value,
                    previous_status=previous_status.value,
                    new_status=spec.next_status.value,
                    actor_membership_id=actor_db.membership_id,
                    actor_role_snapshot=actor_db.department_role,
                    department_id=grievance.department_id,
                    target_officer_membership_id=actor_db.membership_id,
                    internal_reason=None,
                    grievance_version=new_version,
                    occurred_at=now,
                )
            )
            self._workflow.add_and_flush(
                GrievanceWorkflowRequest(
                    actor_user_id=actor_db.user_id,
                    grievance_id=grievance.id,
                    action_type=WorkflowAction.RESOLVE.value,
                    idempotency_key=idempotency_key,
                    request_fingerprint=fingerprint,
                    resulting_version=new_version,
                    result_status=spec.next_status.value,
                    result_reference=resolution.id,
                    created_at=now,
                )
            )
            self._workflow.commit()
            return self._build_action_response(
                grievance=grievance,
                action=WorkflowAction.RESOLVE,
                previous_status=previous_status,
                actor_db=actor_db,
                idempotent_replay=False,
            )
        except (
            AuthorizationError,
            GrievanceNotFoundError,
            WorkflowActionForbiddenError,
            SensitiveWorkflowRestrictedError,
            IdempotencyConflictError,
            GrievanceVersionConflictError,
            AssignmentRequiredError,
            ResolutionAlreadyExistsError,
            InvalidStatusTransitionError,
        ):
            self._workflow.rollback()
            raise
        except (RepositoryValidationError, RepositoryIntegrityError, RepositoryDatabaseError, SQLAlchemyError) as exc:
            self._workflow.rollback()
            raise self._translate_repo_error(exc) from None

    def get_workflow_history(
        self,
        current_user: AuthenticatedUserContext,
        grievance_id: UUID,
    ) -> StaffGrievanceWorkflowHistoryResponse:
        AuthorizationService.require_staff(current_user, allow_admin=False)
        AuthorizationService.require_any_department_role(
            current_user,
            allowed_roles=(DepartmentRole.OFFICER, DepartmentRole.SUPERVISOR),
        )
        authorized_depts = current_user.department_ids()
        if not authorized_depts:
            raise AuthorizationError("Active department membership is required.")

        try:
            row = self._grievances.get_for_staff_departments(authorized_depts, grievance_id)
            if row is None:
                raise GrievanceNotFoundError("Grievance was not found.")
            assignments = self._workflow.list_assignment_history(grievance_id)
            resolution_row = self._workflow.get_latest_resolution_for_grievance(grievance_id)
            audit_rows = self._workflow.list_workflow_audit(grievance_id)
            actor_db = self._workflow.get_active_membership_for_user_in_department(
                current_user.user_id,
                row.department_id,
            )
        except GrievanceNotFoundError:
            raise
        except (RepositoryValidationError, RepositoryDatabaseError, SQLAlchemyError) as exc:
            raise self._translate_repo_error(exc) from None

        is_sensitive, identity_hiding, _ = effective_privacy_flags(row)
        workflow_restricted, restriction_reason = get_workflow_restriction(
            is_sensitive=is_sensitive,
            identity_hiding=identity_hiding,
        )
        active_row = next((a for a in assignments if a.is_active), None)
        fallback_role = current_user.role_for_department(row.department_id)
        allowed = compute_allowed_workflow_actions(
            status=GrievanceStatus(row.status),
            actor_department_role=(
                actor_db.department_role
                if actor_db is not None
                else (fallback_role.value if fallback_role is not None else None)
            ),
            actor_membership_id=(
                actor_db.membership_id if actor_db is not None else None
            ),
            active_officer_membership_id=(
                active_row.officer_membership_id if active_row is not None else None
            ),
            is_sensitive=is_sensitive,
            identity_hiding=identity_hiding,
        )
        return StaffGrievanceWorkflowHistoryResponse(
            grievance_id=row.id,
            tracking_number=row.tracking_number,
            department_id=row.department_id,
            status=GrievanceStatus(row.status),
            version=row.version,
            workflow_restricted=workflow_restricted,
            workflow_restriction_reason=restriction_reason,
            active_assignment=_to_assignment_summary(active_row),
            assignment_history=[
                StaffWorkflowAssignmentHistoryItem(
                    assignment_id=a.id,
                    officer_membership_id=a.officer_membership_id,
                    officer_display_name=a.officer_display_name,
                    assigned_by_membership_id=a.assigned_by_membership_id,
                    assigned_by_display_name=a.assigned_by_display_name,
                    department_id=a.department_id,
                    assigned_at=ensure_utc(a.assigned_at),
                    assignment_reason=a.assignment_reason,
                    is_active=a.is_active,
                    ended_at=ensure_utc(a.ended_at) if a.ended_at is not None else None,
                    ended_by_membership_id=a.ended_by_membership_id,
                    ended_by_display_name=a.ended_by_display_name,
                    end_reason=a.end_reason,
                )
                for a in assignments
            ],
            resolution=_to_resolution_summary(
                resolution_row,
                sla_due_at=row.sla_due_at,
            ),
            audit_trail=[
                StaffWorkflowAuditItem(
                    audit_id=au.id,
                    action_type=WorkflowAction(au.action_type),
                    previous_status=GrievanceStatus(au.previous_status),
                    new_status=GrievanceStatus(au.new_status),
                    actor_membership_id=au.actor_membership_id,
                    actor_display_name=au.actor_display_name,
                    actor_role_snapshot=au.actor_role_snapshot,  # type: ignore[arg-type]
                    department_id=au.department_id,
                    target_officer_membership_id=au.target_officer_membership_id,
                    target_officer_display_name=au.target_officer_display_name,
                    internal_reason=au.internal_reason,
                    grievance_version=au.grievance_version,
                    occurred_at=ensure_utc(au.occurred_at),
                )
                for au in audit_rows
            ],
            allowed_actions=allowed,
        )


__all__ = ["GrievanceWorkflowService"]
