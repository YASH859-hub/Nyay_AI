"""Extension 05 — Citizen Follow-Up Lifecycle, E01 Reconciliation & Human Intervention Service."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import datetime
import math
from uuid import UUID

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from ..core.config import Settings, get_settings
from ..models.citizen_followup import CitizenFollowup
from ..models.grievance import Grievance
from ..policies.live.contracts import (
    EffectivePolicy,
    GrievancePolicyChangedEvent,
    LivePolicyResolverPort,
    PolicyChangeReconciliationHook,
)
from ..repositories.citizen_followup import CitizenFollowupRepository, FollowupJoinedRow
from ..schemas.auth import AuthenticatedUserContext
from ..schemas.citizen_followup import (
    ACTIVE_FOLLOWUP_STATUSES,
    CitizenFollowupListResponse,
    CitizenFollowupResponse,
    FollowupType,
    StaffFollowupAcknowledgeRequest,
    StaffFollowupAcknowledgeResponse,
    StaffFollowupCreateRequest,
    StaffFollowupDetailResponse,
    StaffFollowupEventItem,
    StaffFollowupItem,
    StaffFollowupListResponse,
    StaffFollowupSummaryResponse,
)
from ..schemas.common import PaginationParams
from ..schemas.identity import DepartmentRole, PreferredLanguage
from .authorization import AuthorizationService
from .exceptions import (
    GrievanceNotFoundError,
    InvalidStatusTransitionError,
    ResourceNotFoundError,
)
from .followup_policy import (
    ReminderScheduleConfig,
    classify_followup_urgency,
    compute_next_reminder_at,
    render_localized_followup_message,
    resolve_citizen_action_code,
)
from .grievance_policy import Clock, ensure_utc, utc_now
from .notification_outbox import NotificationOutboxService


def _parse_lang(raw: str | None) -> PreferredLanguage:
    try:
        return PreferredLanguage(str(raw or "mr").strip().lower())
    except ValueError:
        return PreferredLanguage.MARATHI


def _allowed_staff_departments(
    current_user: AuthenticatedUserContext,
    *,
    requested_department_id: str | None = None,
) -> tuple[str, ...]:
    AuthorizationService.require_staff(current_user, allow_admin=False)
    AuthorizationService.require_any_department_role(
        current_user,
        allowed_roles=(DepartmentRole.OFFICER, DepartmentRole.SUPERVISOR),
    )
    if requested_department_id is not None:
        cleaned = requested_department_id.strip()
        AuthorizationService.require_department_membership(
            current_user,
            cleaned,
            allowed_roles=(DepartmentRole.OFFICER, DepartmentRole.SUPERVISOR),
        )
        return (cleaned,)
    return tuple(
        sorted(
            {
                m.department_id
                for m in current_user.department_memberships
                if m.department_role in {DepartmentRole.OFFICER, DepartmentRole.SUPERVISOR}
            }
        )
    )


def _to_citizen_response(row: FollowupJoinedRow) -> CitizenFollowupResponse:
    fu = row.followup
    lang = _parse_lang(row.preferred_language)
    masked = bool(fu.is_sensitive_masked or row.grievance_is_sensitive or row.grievance_identity_hiding)
    fields = tuple(str(f) for f in (fu.requested_field_ids or ()))
    requires_action = fu.status in ACTIVE_FOLLOWUP_STATUSES
    return CitizenFollowupResponse(
        followup_id=fu.id,
        grievance_id=fu.grievance_id,
        tracking_number=row.tracking_number,
        followup_type=fu.followup_type,  # type: ignore[arg-type]
        status=fu.status,  # type: ignore[arg-type]
        requires_action=requires_action,
        requested_fields=fields,
        reminder_count=int(fu.reminder_count),
        next_reminder_at=fu.next_reminder_at,
        human_review_required=bool(fu.human_review_required),
        preferred_language=lang,
        message=render_localized_followup_message(
            followup_type=fu.followup_type,  # type: ignore[arg-type]
            status=fu.status,
            requested_fields=fields,
            language=lang,
            is_sensitive_masked=masked,
        ),
        action=resolve_citizen_action_code(fu.followup_type, fu.status),  # type: ignore[arg-type]
        original_requested_at=fu.original_requested_at,
        responded_at=fu.responded_at,
        completed_at=fu.completed_at,
    )


def _to_staff_item(row: FollowupJoinedRow) -> StaffFollowupItem:
    fu = row.followup
    masked = bool(fu.is_sensitive_masked or row.grievance_is_sensitive or row.grievance_identity_hiding)
    return StaffFollowupItem(
        followup_id=fu.id,
        grievance_id=fu.grievance_id,
        tracking_number=row.tracking_number,
        department_id=row.department_id,
        grievance_status=row.grievance_status,
        grievance_priority=row.grievance_priority,
        followup_type=fu.followup_type,  # type: ignore[arg-type]
        request_generation=int(fu.request_generation),
        status=fu.status,  # type: ignore[arg-type]
        requested_fields=tuple(str(f) for f in (fu.requested_field_ids or ())),
        policy_version=fu.policy_version,
        policy_revision=fu.policy_revision,
        original_requested_at=fu.original_requested_at,
        response_due_at=fu.response_due_at,
        next_reminder_at=fu.next_reminder_at,
        last_reminder_at=fu.last_reminder_at,
        reminder_count=int(fu.reminder_count),
        maximum_reminders=int(fu.maximum_reminders),
        urgency_level=fu.urgency_level,  # type: ignore[arg-type]
        is_sensitive_masked=masked,
        human_review_required=bool(fu.human_review_required),
        human_review_reason=fu.human_review_reason,
        human_acknowledged_at=fu.human_acknowledged_at,
        responded_at=fu.responded_at,
        completed_at=fu.completed_at,
        version=int(fu.version),
    )


class CitizenFollowupService:
    """Authoritative server-side lifecycle manager for E05 citizen follow-ups & interventions."""

    def __init__(
        self,
        session: Session,
        *,
        settings: Settings | None = None,
        policy_resolver: LivePolicyResolverPort | None = None,
        clock: Clock = utc_now,
    ) -> None:
        self._session = session
        self._repo = CitizenFollowupRepository(session)
        self._settings = settings or get_settings()
        self._schedule = ReminderScheduleConfig.from_settings(self._settings)
        self._policy_resolver = policy_resolver
        self._clock = clock

    # ------------------------------------------------------------------
    # Citizen read APIs (strict ownership enforcement)
    # ------------------------------------------------------------------
    def list_citizen_followups(
        self,
        current_user: AuthenticatedUserContext,
        *,
        grievance_id: UUID | None = None,
        pagination: PaginationParams,
        active_only: bool = False,
    ) -> CitizenFollowupListResponse:
        AuthorizationService.require_citizen(current_user)
        if grievance_id is not None:
            grievance = self._repo.get_grievance(grievance_id)
            if grievance is None or grievance.citizen_id != current_user.user_id:
                raise GrievanceNotFoundError("Grievance was not found.")

        rows, total_items, action_count = self._repo.list_for_citizen(
            citizen_id=current_user.user_id,
            grievance_id=grievance_id,
            page=pagination.page,
            page_size=pagination.page_size,
            active_only=active_only,
        )
        total_pages = math.ceil(total_items / pagination.page_size) if total_items > 0 else 0
        return CitizenFollowupListResponse(
            items=tuple(_to_citizen_response(r) for r in rows),
            page=pagination.page,
            page_size=pagination.page_size,
            total_items=total_items,
            total_pages=total_pages,
            has_next=pagination.page < total_pages,
            has_previous=pagination.page > 1 and total_pages > 0,
            action_required_count=action_count,
        )

    # ------------------------------------------------------------------
    # Staff read & operational APIs (strict department membership RBAC)
    # ------------------------------------------------------------------
    def list_staff_followups(
        self,
        current_user: AuthenticatedUserContext,
        *,
        pagination: PaginationParams,
        department_id: str | None = None,
        awaiting_only: bool = False,
        reminder_overdue: bool = False,
        human_review_only: bool = False,
        critical_only: bool = False,
        followup_type: str | None = None,
    ) -> StaffFollowupListResponse:
        dept_ids = _allowed_staff_departments(
            current_user, requested_department_id=department_id
        )
        now = ensure_utc(self._clock())
        rows, total_items = self._repo.list_for_staff(
            department_ids=dept_ids,
            page=pagination.page,
            page_size=pagination.page_size,
            awaiting_only=awaiting_only,
            reminder_overdue=reminder_overdue,
            human_review_only=human_review_only,
            critical_only=critical_only,
            followup_type=followup_type,
            now=now,
        )
        total_pages = math.ceil(total_items / pagination.page_size) if total_items > 0 else 0
        return StaffFollowupListResponse(
            items=tuple(_to_staff_item(r) for r in rows),
            page=pagination.page,
            page_size=pagination.page_size,
            total_items=total_items,
            total_pages=total_pages,
            has_next=pagination.page < total_pages,
            has_previous=pagination.page > 1 and total_pages > 0,
        )

    def get_staff_followup_detail(
        self,
        current_user: AuthenticatedUserContext,
        *,
        followup_id: UUID,
    ) -> StaffFollowupDetailResponse:
        dept_ids = _allowed_staff_departments(current_user)
        joined = self._repo.get_joined_for_staff(
            followup_id=followup_id, department_ids=dept_ids
        )
        if joined is None:
            raise ResourceNotFoundError("Follow-up was not found in your authorized departments.")
        events = self._repo.list_events_for_followup(followup_id)
        base = _to_staff_item(joined)
        return StaffFollowupDetailResponse(
            **base.model_dump(),
            events=tuple(
                StaffFollowupEventItem(
                    id=e.id,
                    event_type=e.event_type,
                    actor_role=e.actor_role,
                    reason_code=e.reason_code,
                    summary_redacted=e.summary_redacted,
                    policy_revision=e.policy_revision,
                    occurred_at=e.occurred_at,
                )
                for e in events
            ),
        )

    def get_staff_followup_summary(
        self,
        current_user: AuthenticatedUserContext,
        *,
        department_id: str | None = None,
    ) -> StaffFollowupSummaryResponse:
        dept_ids = _allowed_staff_departments(
            current_user, requested_department_id=department_id
        )
        now = ensure_utc(self._clock())
        awaiting, overdue, human_rev, critical, unack = self._repo.summarize_for_staff(
            department_ids=dept_ids, now=now
        )
        return StaffFollowupSummaryResponse(
            awaiting_response_count=awaiting,
            reminder_overdue_count=overdue,
            human_review_required_count=human_rev,
            critical_active_count=critical,
            unacknowledged_intervention_count=unack,
        )

    def create_followup_for_staff(
        self,
        current_user: AuthenticatedUserContext,
        *,
        grievance_id: UUID,
        payload: StaffFollowupCreateRequest,
    ) -> StaffFollowupDetailResponse:
        dept_ids = _allowed_staff_departments(current_user)
        grievance = self._repo.get_grievance(grievance_id)
        if grievance is None or grievance.department_id not in dept_ids:
            raise GrievanceNotFoundError("Grievance was not found in your authorized departments.")
        if grievance.status == "CLOSED":
            raise InvalidStatusTransitionError(
                "Closed grievances cannot receive new citizen follow-up requests."
            )

        fu = self.ensure_followup(
            grievance=grievance,
            followup_type=payload.followup_type,
            requested_fields=payload.requested_fields,
            actor_role="OFFICER",
            actor_user_id=current_user.user_id,
            reason_code=payload.reason_code or "STAFF_REQUESTED_FOLLOWUP",
        )
        self._repo.commit()
        return self.get_staff_followup_detail(current_user, followup_id=fu.id)

    def acknowledge_followup_for_staff(
        self,
        current_user: AuthenticatedUserContext,
        *,
        followup_id: UUID,
        payload: StaffFollowupAcknowledgeRequest | None = None,
    ) -> StaffFollowupAcknowledgeResponse:
        """Accept human-intervention attention responsibility (NEVER auto-closes grievance)."""
        dept_ids = _allowed_staff_departments(current_user)
        joined = self._repo.get_joined_for_staff(
            followup_id=followup_id, department_ids=dept_ids
        )
        if joined is None:
            raise ResourceNotFoundError("Follow-up was not found in your authorized departments.")

        fu = joined.followup
        now = ensure_utc(self._clock())
        if fu.human_acknowledged_at is None:
            fu.human_acknowledged_at = now
            fu.human_acknowledged_by = current_user.user_id
            fu.updated_at = now
            fu.version = int(fu.version) + 1
            note_summary = "staff_acknowledged_human_intervention"
            if payload and payload.note and payload.note.strip():
                from ..intelligence.orchestration.redaction import redact_text

                safe_note = redact_text(payload.note.strip())[:180]
                note_summary = f"staff_acknowledged; note={safe_note}"
            self._repo.add_event(
                followup_id=fu.id,
                grievance_id=fu.grievance_id,
                event_type="HUMAN_ACKNOWLEDGED",
                actor_role="SUPERVISOR"
                if any(
                    m.department_id == joined.department_id
                    and m.department_role == DepartmentRole.SUPERVISOR
                    for m in current_user.department_memberships
                )
                else "OFFICER",
                actor_user_id=current_user.user_id,
                reason_code="HUMAN_ATTENTION_ACCEPTED",
                summary_redacted=note_summary,
                policy_revision=fu.policy_revision,
                occurred_at=now,
            )
            self._repo.commit()

        return StaffFollowupAcknowledgeResponse(
            followup_id=fu.id,
            grievance_id=fu.grievance_id,
            status=fu.status,  # type: ignore[arg-type]
            human_review_required=bool(fu.human_review_required),
            human_acknowledged_at=fu.human_acknowledged_at or now,
            grievance_auto_closed=False,
        )

    # ------------------------------------------------------------------
    # Authoritative lifecycle transitions (used by APIs, E01 hooks, & tests)
    # ------------------------------------------------------------------
    def ensure_followup(
        self,
        *,
        grievance: Grievance,
        followup_type: FollowupType,
        requested_fields: Sequence[str] = (),
        policy_version: str = "V1",
        policy_revision: str | None = None,
        policy_event_id: UUID | None = None,
        policy_human_review_required: bool = False,
        survival_risk: bool = False,
        actor_role: str = "SYSTEM",
        actor_user_id: UUID | None = None,
        reason_code: str = "FOLLOWUP_REQUIRED",
        emit_outbox: bool = True,
    ) -> CitizenFollowup:
        """Idempotently create or supersede a follow-up without resetting grievance SLA."""
        if grievance.status == "CLOSED":
            raise InvalidStatusTransitionError(
                "Closed grievances cannot receive new follow-up requests."
            )

        now = ensure_utc(self._clock())
        norm_fields = list(dict.fromkeys(str(f).strip() for f in requested_fields if str(f).strip()))
        masked = bool(grievance.is_sensitive or grievance.identity_hiding)
        urgency, immediate_intervention, intervention_reason = classify_followup_urgency(
            grievance_priority=grievance.priority,
            survival_risk=survival_risk,
            policy_human_review_required=policy_human_review_required,
            is_sensitive_or_protected=masked,
        )

        existing = self._repo.get_active_followup(
            grievance_id=grievance.id,
            followup_type=followup_type,
        )
        if existing is not None:
            same_fields = list(existing.requested_field_ids or ()) == norm_fields
            same_policy = (existing.policy_revision == policy_revision) or (
                policy_revision is None
            )
            if same_fields and same_policy:
                # Strict idempotency: repeated request never duplicates or resets timers
                return existing

            # Policy/field change supersedes obsolete active follow-up cleanly while preserving history
            existing.status = "SUPERSEDED"
            existing.next_reminder_at = None
            existing.updated_at = now
            existing.version = int(existing.version) + 1
            self._repo.add_event(
                followup_id=existing.id,
                grievance_id=grievance.id,
                event_type="FOLLOWUP_SUPERSEDED",
                actor_role=actor_role,
                actor_user_id=actor_user_id,
                reason_code="POLICY_OR_FIELDS_UPDATED",
                summary_redacted=f"superseded_by_next_generation; fields={','.join(norm_fields) or 'none'}",
                policy_revision=policy_revision,
                occurred_at=now,
            )

        gen = self._repo.next_generation(
            grievance_id=grievance.id,
            followup_type=followup_type,
        )
        max_rem = self._schedule.max_reminders
        next_rem = compute_next_reminder_at(
            original_requested_at=now,
            reminder_count=0,
            maximum_reminders=max_rem,
            schedule=self._schedule,
        )
        status = "HUMAN_REVIEW_REQUIRED" if immediate_intervention else "AWAITING_RESPONSE"

        fu = CitizenFollowup(
            grievance_id=grievance.id,
            followup_type=followup_type,
            request_generation=gen,
            status=status,
            requested_field_ids=norm_fields,
            policy_version=policy_version,
            policy_revision=policy_revision,
            policy_event_id=policy_event_id,
            original_requested_at=now,
            response_due_at=ensure_utc(grievance.sla_due_at),
            next_reminder_at=next_rem,
            reminder_count=0,
            maximum_reminders=max_rem,
            urgency_level=urgency,
            is_sensitive_masked=masked,
            human_review_required=immediate_intervention,
            human_review_reason=intervention_reason,
            created_at=now,
            updated_at=now,
            version=1,
        )
        self._repo.add_followup(fu)
        self._repo.add_event(
            followup_id=fu.id,
            grievance_id=grievance.id,
            event_type="FOLLOWUP_CREATED",
            actor_role=actor_role,
            actor_user_id=actor_user_id,
            reason_code=reason_code,
            summary_redacted=(
                f"type={followup_type}; gen={gen}; fields={','.join(norm_fields) or 'none'}; "
                f"urgency={urgency}"
            ),
            policy_revision=policy_revision,
            occurred_at=now,
        )

        if emit_outbox:
            outbox_svc = NotificationOutboxService(
                self._session,
                enabled=True,
                settings=self._settings,
                clock=self._clock,
            )
            init_key = f"e05:init:{fu.id.hex}:g{gen}:s0"
            outbox = outbox_svc.enqueue_intent(
                action_key=init_key,
                grievance_id=grievance.id,
                source_event_id=None,
                event_type="CITIZEN_INFORMATION_REQUESTED",
                recipient_alias="citizen-demo",
                preferred_language=grievance.original_language,
                template="citizen_information_requested",
                is_sensitive_masked=masked,
                occurred_at=now,
            )
            self._repo.claim_reminder_idempotent(
                idempotency_key=init_key,
                followup_id=fu.id,
                grievance_id=grievance.id,
                request_generation=gen,
                reminder_sequence=0,
                claim_kind="INITIAL_REQUEST",
                outbox_id=outbox.id if outbox is not None else None,
                claimed_at=now,
            )

        if immediate_intervention:
            self._flag_human_intervention_internal(
                followup=fu,
                grievance=grievance,
                reason_code=intervention_reason or "CRITICAL_UNANSWERED_FOLLOWUP",
                occurred_at=now,
                emit_outbox=emit_outbox,
            )

        return fu

    def _flag_human_intervention_internal(
        self,
        *,
        followup: CitizenFollowup,
        grievance: Grievance,
        reason_code: str,
        occurred_at: datetime,
        emit_outbox: bool = True,
    ) -> bool:
        """Idempotently flag urgent/exhausted follow-up for immediate human intervention."""
        int_key = f"e05:human:{followup.id.hex}:g{followup.request_generation}"
        outbox_id: UUID | None = None
        if emit_outbox:
            outbox_svc = NotificationOutboxService(
                self._session,
                enabled=True,
                settings=self._settings,
                clock=self._clock,
            )
            outbox = outbox_svc.enqueue_intent(
                action_key=int_key,
                grievance_id=grievance.id,
                source_event_id=None,
                event_type="HUMAN_INTERVENTION_REQUIRED",
                recipient_alias="supervisor-demo",
                preferred_language="en",
                template="human_intervention_required",
                is_sensitive_masked=bool(
                    followup.is_sensitive_masked or grievance.is_sensitive or grievance.identity_hiding
                ),
                occurred_at=occurred_at,
            )
            outbox_id = outbox.id if outbox is not None else None

        claim_id = self._repo.claim_reminder_idempotent(
            idempotency_key=int_key,
            followup_id=followup.id,
            grievance_id=grievance.id,
            request_generation=int(followup.request_generation),
            reminder_sequence=0,
            claim_kind="HUMAN_INTERVENTION",
            outbox_id=outbox_id,
            claimed_at=occurred_at,
        )
        if claim_id is None:
            return False

        followup.human_review_required = True
        followup.human_review_reason = reason_code
        followup.status = "HUMAN_REVIEW_REQUIRED"
        followup.updated_at = occurred_at
        followup.version = int(followup.version) + 1
        self._repo.add_event(
            followup_id=followup.id,
            grievance_id=grievance.id,
            event_type="HUMAN_INTERVENTION_FLAGGED",
            actor_role="SYSTEM",
            reason_code=reason_code,
            summary_redacted=f"human_intervention_flagged; urgency={followup.urgency_level}; reason={reason_code}",
            policy_revision=followup.policy_revision,
            occurred_at=occurred_at,
        )
        return True

    def sync_after_answer_update(
        self,
        *,
        grievance: Grievance,
        effective: EffectivePolicy,
        actor_user_id: UUID,
    ) -> None:
        """Re-evaluate active information follow-ups immediately after citizen submits answers.

        - All required fields valid -> completes active MISSING_INFORMATION/INVALID_INFORMATION
          follow-ups and cancels future reminders immediately.
        - Partial or invalid answers -> keeps outstanding fields active (never falsely completes).
        """
        now = ensure_utc(self._clock())
        active = self._repo.list_active_for_grievance(grievance.id)
        info_followups = [
            f
            for f in active
            if f.followup_type in {"MISSING_INFORMATION", "INVALID_INFORMATION"}
        ]
        if not info_followups:
            return

        missing = list(effective.missing_fields)
        invalid_ids = [iss.field_id for iss in effective.invalid_fields]
        outstanding = list(dict.fromkeys(missing + invalid_ids))

        if not outstanding:
            for fu in info_followups:
                fu.status = "COMPLETED"
                fu.requested_field_ids = []
                fu.next_reminder_at = None
                fu.responded_at = now
                fu.completed_at = now
                fu.updated_at = now
                fu.version = int(fu.version) + 1
                self._repo.add_event(
                    followup_id=fu.id,
                    grievance_id=grievance.id,
                    event_type="FOLLOWUP_COMPLETED",
                    actor_role="CITIZEN",
                    actor_user_id=actor_user_id,
                    reason_code="ALL_REQUIRED_FIELDS_SATISFIED",
                    summary_redacted="citizen_supplied_all_required_fields; future_reminders_cancelled=True",
                    policy_revision=effective.policy_revision,
                    occurred_at=now,
                )
        else:
            for fu in info_followups:
                fu.requested_field_ids = outstanding
                fu.responded_at = now
                fu.policy_version = effective.policy_version
                fu.policy_revision = effective.policy_revision
                fu.updated_at = now
                fu.version = int(fu.version) + 1
                self._repo.add_event(
                    followup_id=fu.id,
                    grievance_id=grievance.id,
                    event_type="PARTIAL_RESPONSE_RECEIVED",
                    actor_role="CITIZEN",
                    actor_user_id=actor_user_id,
                    reason_code="OUTSTANDING_FIELDS_REMAIN",
                    summary_redacted=f"partial_or_invalid_response; remaining={','.join(outstanding)}",
                    policy_revision=effective.policy_revision,
                    occurred_at=now,
                )

    def handle_policy_changed_event(
        self,
        event: GrievancePolicyChangedEvent,
    ) -> None:
        """Consume E01 GrievancePolicyChangedEvent idempotently without touching closed cases."""
        grievance = self._repo.get_grievance(event.grievance_id)
        if grievance is None or grievance.status == "CLOSED":
            return

        now = ensure_utc(self._clock())
        missing_fields: tuple[str, ...] = ()
        requires_follow_up = bool(event.follow_up_required)
        policy_human_review = False

        if self._policy_resolver is not None:
            try:
                eff = self._policy_resolver.get_effective_policy_for_grievance(
                    grievance_id=grievance.id
                )
                ctx = eff.to_sla_evidence_context()
                missing_fields = tuple(ctx.missing_fields)
                requires_follow_up = bool(ctx.requires_follow_up)
                policy_human_review = bool(ctx.human_review_required)
            except Exception:
                pass

        if requires_follow_up:
            self.ensure_followup(
                grievance=grievance,
                followup_type="MISSING_INFORMATION",
                requested_fields=missing_fields,
                policy_version=event.policy_version,
                policy_revision=event.policy_revision,
                policy_event_id=event.event_id,
                policy_human_review_required=policy_human_review,
                actor_role="SYSTEM",
                reason_code="E01_POLICY_REQUIRES_FOLLOWUP",
            )
        else:
            # Policy update removed previously required fields -> cancel obsolete active follow-ups
            active = self._repo.list_active_for_grievance(grievance.id)
            for fu in active:
                if fu.followup_type in {"MISSING_INFORMATION", "INVALID_INFORMATION"}:
                    fu.status = "CANCELLED"
                    fu.next_reminder_at = None
                    fu.completed_at = now
                    fu.updated_at = now
                    fu.version = int(fu.version) + 1
                    self._repo.add_event(
                        followup_id=fu.id,
                        grievance_id=grievance.id,
                        event_type="FOLLOWUP_CANCELLED",
                        actor_role="SYSTEM",
                        reason_code="POLICY_REQUIREMENT_REMOVED",
                        summary_redacted=f"cancelled_by_policy={event.policy_version}",
                        policy_revision=event.policy_revision,
                        occurred_at=now,
                    )

        self._repo.commit()


class E05FollowupReconciliationHook:
    """E01 PolicyChangeReconciliationHook implementation for E05 citizen follow-ups."""

    def __init__(
        self,
        service_factory: Callable[[], CitizenFollowupService],
    ) -> None:
        self._service_factory = service_factory

    def on_grievance_policy_changed(self, event: GrievancePolicyChangedEvent) -> None:
        self._service_factory().handle_policy_changed_event(event)


class CompositePolicyReconciliationHook:
    """Shared dispatcher allowing E05 (Yash) and future E07 (Raj) to coexist on RAJ_E05_E07_CONSUMER."""

    def __init__(self, hooks: Sequence[PolicyChangeReconciliationHook] = ()) -> None:
        self._hooks: list[PolicyChangeReconciliationHook] = list(hooks)

    def add_hook(self, hook: PolicyChangeReconciliationHook) -> None:
        if hook not in self._hooks:
            self._hooks.append(hook)

    def on_grievance_policy_changed(self, event: GrievancePolicyChangedEvent) -> None:
        for hook in list(self._hooks):
            hook.on_grievance_policy_changed(event)


def safe_sync_followups_after_answer_update(
    *,
    session: Session,
    grievance: Grievance,
    effective: EffectivePolicy,
    actor_user_id: UUID,
) -> None:
    """Best-effort transactional savepoint sync so E01-only DBs without migration 016 never fail."""
    nested = session.begin_nested()
    try:
        CitizenFollowupService(session).sync_after_answer_update(
            grievance=grievance,
            effective=effective,
            actor_user_id=actor_user_id,
        )
        nested.commit()
    except SQLAlchemyError:
        nested.rollback()
