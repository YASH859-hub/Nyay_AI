"""Live Policy Resolver, Atomic Activation Service, and Grievance Policy/Answers Service (E01)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy.orm import Session

from ..core.exceptions import AuthorizationError
from ..policies.live.contracts import (
    ActivePolicySummary,
    DynamicAnswerValidationResult,
    EffectivePolicy,
    EvidenceMode,
    FieldValidationIssue,
    GrievancePolicyChangedEvent,
    PolicyChangeReconciliationHook,
    compute_policy_change_event_id,
)
from ..policies.live.loader import (
    PolicyLoadResult,
    PolicySnapshot,
    load_policy_snapshot_from_zip,
)
from ..policies.live.resolver import resolve_effective_policy
from ..policies.live.validator import validate_dynamic_answers
from ..repositories.live_policy import LivePolicyRepository
from ..schemas.auth import AuthenticatedUserContext
from ..schemas.identity import PlatformRole
from ..schemas.live_policy import (
    AdminPolicyActivateResponse,
    AdminPolicyHistoryItem,
    AdminPolicyHistoryResponse,
    AdminPolicyPreviewResponse,
    AdminPolicyValidateResponse,
    GrievanceAnswersPatchRequest,
    GrievanceAnswersPatchResponse,
    GrievancePolicyCitizenResponse,
    GrievancePolicyStaffResponse,
)
from .exceptions import (
    GrievanceNotFoundError,
    GrievanceVersionConflictError,
    InvalidCategoryError,
    InvalidTalukaError,
    PolicyConflictError,
    PolicyValidationError,
    ServiceUnavailableError,
)
from .policy_reconciliation import (
    PolicyReconciliationRegistry,
    build_reconciliation_intents,
)


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


class DatabaseLivePolicyResolver:
    """Authoritative PostgreSQL-backed implementation of ``LivePolicyResolverPort``."""

    def __init__(self, session: Session) -> None:
        self._session = session
        self._repo = LivePolicyRepository(session)

    def get_active_policy(self) -> ActivePolicySummary:
        _, summary, _ = self._repo.load_active_snapshot()
        return summary

    def get_active_snapshot_and_summary(self) -> tuple[PolicySnapshot, ActivePolicySummary, UUID | None]:
        return self._repo.load_active_snapshot()

    def resolve_policy(
        self,
        *,
        category_id: str,
        taluka_name: str,
        submitted_at: datetime | None = None,
        answers: Mapping[str, object] | None = None,
    ) -> EffectivePolicy:
        snapshot, summary, _ = self._repo.load_active_snapshot()
        if category_id not in snapshot.categories:
            raise InvalidCategoryError(
                f"Category {category_id!r} does not exist in active policy {summary.policy_version}."
            )
        try:
            return resolve_effective_policy(
                snapshot,
                category_id=category_id,
                taluka_name=taluka_name,
                policy_revision=summary.policy_revision,
                submitted_at=submitted_at,
                answers=answers,
            )
        except KeyError as exc:
            raise InvalidCategoryError(str(exc)) from None

    def validate_answers(
        self,
        *,
        category_id: str,
        taluka_name: str,
        answers: Mapping[str, object],
    ) -> DynamicAnswerValidationResult:
        eff = self.resolve_policy(
            category_id=category_id,
            taluka_name=taluka_name,
            answers=answers,
        )
        return validate_dynamic_answers(eff.required_fields, answers)

    def get_effective_policy_for_grievance(
        self,
        *,
        grievance_id: UUID,
    ) -> EffectivePolicy:
        grievance = self._repo.get_grievance_by_id(grievance_id)
        if grievance is None:
            raise GrievanceNotFoundError("Grievance was not found.")
        snapshot, summary, _ = self._repo.load_active_snapshot()
        stored_answers = self._repo.get_answers_for_grievance(grievance_id)
        eff_row = self._repo.get_effective_policy_row(grievance_id)

        # For CLOSED grievances, preserve persisted historical policy snapshot if recorded.
        if grievance.status == "CLOSED" and eff_row is not None:
            cat = snapshot.categories.get(grievance.category_id)
            req_fields = (
                tuple(snapshot.fields[fid] for fid in cat.required_field_ids if fid in snapshot.fields)
                if cat is not None
                else ()
            )
            return EffectivePolicy(
                policy_version=eff_row.policy_version,
                policy_revision=eff_row.policy_revision,
                category_id=grievance.category_id,
                category=cat.category if cat else grievance.category_id,
                subcategory=cat.subcategory if cat else grievance.category_id,
                taluka_name=grievance.taluka_name,
                master_department_id=cat.responsible_department_id if cat else eff_row.effective_department_id,
                effective_department_id=eff_row.effective_department_id,
                effective_department_name=eff_row.effective_department_name,
                effective_assignee=eff_row.effective_assignee,
                mock_webhook_id=eff_row.mock_webhook_id,
                master_sla_days=int(grievance.sla_days),
                effective_sla_days=int(eff_row.effective_sla_days),
                original_submitted_at=_ensure_utc(eff_row.original_submitted_at),
                original_deadline=_ensure_utc(eff_row.original_deadline),
                effective_deadline=_ensure_utc(eff_row.effective_deadline),
                local_rule_applied=bool(eff_row.local_rule_applied),
                sensitive=bool(eff_row.sensitive),
                identity_hiding=bool(eff_row.identity_hiding),
                identity_protected=bool(eff_row.identity_protected),
                master_auto_resolution_allowed=bool(eff_row.master_auto_resolution_allowed),
                human_review_required=bool(eff_row.human_review_required),
                auto_resolution_eligible=bool(eff_row.auto_resolution_eligible),
                review_reasons=tuple(str(r) for r in (eff_row.review_reasons or ())),
                required_fields=req_fields,
                missing_fields=tuple(str(x) for x in (eff_row.missing_fields or ())),
                invalid_fields=tuple(
                    FieldValidationIssue.model_validate(item)
                    for item in (eff_row.invalid_fields or ())
                ),
                requires_follow_up=bool(eff_row.requires_follow_up),
                evidence_mode=EvidenceMode(eff_row.evidence_mode),
                supervisor_hours=int(eff_row.supervisor_hours),
                senior_officer_hours=int(eff_row.senior_officer_hours),
                resolved_at=_ensure_utc(eff_row.resolved_at),
            )

        return resolve_effective_policy(
            snapshot,
            category_id=grievance.category_id,
            taluka_name=grievance.taluka_name,
            policy_revision=summary.policy_revision,
            submitted_at=_ensure_utc(grievance.submitted_at),
            original_deadline=_ensure_utc(grievance.sla_due_at),
            answers=stored_answers,
        )


class LivePolicyAdminService:
    """Administrator-only validation, impact preview, atomic activation, and history service."""

    def __init__(
        self,
        session: Session,
        *,
        hooks: Sequence[PolicyChangeReconciliationHook] = (),
        reconciliation_registry: PolicyReconciliationRegistry | None = None,
    ) -> None:
        self._session = session
        self._repo = LivePolicyRepository(session)
        self._hooks = tuple(hooks)
        self._registry = reconciliation_registry

    def _compute_impact_counts(
        self,
        *,
        current_snapshot: PolicySnapshot,
        current_revision: str,
        target_snapshot: PolicySnapshot,
        target_revision: str,
    ) -> dict[str, int]:
        open_grievances = self._repo.list_open_grievances()
        affected = 0
        routing_changes = 0
        deadline_changes = 0
        follow_ups_required = 0
        review_changes = 0

        for g in open_grievances:
            if g.category_id not in target_snapshot.categories:
                continue
            answers = self._repo.get_answers_for_grievance(g.id)
            prev_row = self._repo.get_effective_policy_row(g.id)
            if prev_row is not None:
                prev_dept = prev_row.effective_department_id
                prev_deadline = _ensure_utc(prev_row.effective_deadline)
                prev_review = bool(prev_row.human_review_required)
            else:
                prev_eff = resolve_effective_policy(
                    current_snapshot,
                    category_id=g.category_id,
                    taluka_name=g.taluka_name,
                    policy_revision=current_revision,
                    submitted_at=_ensure_utc(g.submitted_at),
                    original_deadline=_ensure_utc(g.sla_due_at),
                    answers=answers,
                )
                prev_dept = prev_eff.effective_department_id
                prev_deadline = prev_eff.effective_deadline
                prev_review = prev_eff.human_review_required

            new_eff = resolve_effective_policy(
                target_snapshot,
                category_id=g.category_id,
                taluka_name=g.taluka_name,
                policy_revision=target_revision,
                submitted_at=_ensure_utc(g.submitted_at),
                original_deadline=_ensure_utc(g.sla_due_at),
                answers=answers,
            )
            r_chg = new_eff.effective_department_id != prev_dept
            d_chg = new_eff.effective_deadline != prev_deadline
            rev_chg = new_eff.human_review_required != prev_review
            fu = new_eff.requires_follow_up

            affected += 1
            if r_chg:
                routing_changes += 1
            if d_chg:
                deadline_changes += 1
            if rev_chg:
                review_changes += 1
            if fu:
                follow_ups_required += 1

        return {
            "affected_open_cases": affected,
            "routing_changes": routing_changes,
            "deadline_changes": deadline_changes,
            "follow_ups_required": follow_ups_required,
            "review_changes": review_changes,
        }

    def validate_archive(
        self,
        *,
        zip_bytes: bytes,
        requested_version: str,
    ) -> AdminPolicyValidateResponse:
        _, active_summary, _ = self._repo.load_active_snapshot()
        load_res = load_policy_snapshot_from_zip(
            zip_bytes,
            requested_version=requested_version,
        )
        if not load_res.valid or load_res.snapshot is None:
            return AdminPolicyValidateResponse(
                valid=False,
                requested_version=load_res.requested_version,
                active_version=active_summary.policy_version,
                active_revision=active_summary.policy_revision,
                snapshot_fingerprint=None,
                errors=list(load_res.errors),
            )
        snap = load_res.snapshot
        return AdminPolicyValidateResponse(
            valid=True,
            requested_version=snap.policy_version,
            active_version=active_summary.policy_version,
            active_revision=active_summary.policy_revision,
            snapshot_fingerprint=snap.snapshot_fingerprint,
            department_count=len(snap.departments),
            category_count=len(snap.categories),
            local_rule_count=len(snap.local_rules),
            field_count=len(snap.fields),
            errors=[],
        )

    def preview_archive(
        self,
        *,
        zip_bytes: bytes,
        requested_version: str,
    ) -> AdminPolicyPreviewResponse:
        current_snap, active_summary, _ = self._repo.load_active_snapshot()
        load_res = load_policy_snapshot_from_zip(
            zip_bytes,
            requested_version=requested_version,
        )
        if not load_res.valid or load_res.snapshot is None:
            return AdminPolicyPreviewResponse(
                current_version=active_summary.policy_version,
                current_revision=active_summary.policy_revision,
                requested_version=load_res.requested_version,
                valid=False,
                snapshot_fingerprint=None,
                errors=list(load_res.errors),
            )
        target_snap = load_res.snapshot
        target_rev = f"{target_snap.policy_version.lower()}-{target_snap.snapshot_fingerprint[:12]}"
        counts = self._compute_impact_counts(
            current_snapshot=current_snap,
            current_revision=active_summary.policy_revision,
            target_snapshot=target_snap,
            target_revision=target_rev,
        )
        return AdminPolicyPreviewResponse(
            current_version=active_summary.policy_version,
            current_revision=active_summary.policy_revision,
            requested_version=target_snap.policy_version,
            valid=True,
            snapshot_fingerprint=target_snap.snapshot_fingerprint,
            **counts,
            errors=[],
        )

    def activate_snapshot(
        self,
        *,
        load_result: PolicyLoadResult,
        actor_user_id: UUID,
        expected_policy_revision: str,
        expected_snapshot_fingerprint: str,
    ) -> tuple[AdminPolicyActivateResponse, list[GrievancePolicyChangedEvent]]:
        """Atomically activate a validated policy snapshot inside the caller's DB transaction."""
        if not self._repo.tables_present():
            raise ServiceUnavailableError(
                "Live policy persistence tables (migration 013) are not installed."
            )

        if not load_result.valid or load_result.snapshot is None:
            raise PolicyValidationError(
                "Policy snapshot failed deterministic validation and was not activated.",
                fields=tuple(
                    {
                        "file": err.file,
                        "line": str(err.line or ""),
                        "identifier": err.identifier or "",
                        "code": err.code,
                        "message": err.message,
                    }
                    for err in load_result.errors[:20]
                ),
            )

        target_snap = load_result.snapshot
        if target_snap.snapshot_fingerprint != expected_snapshot_fingerprint.strip().lower():
            raise PolicyConflictError(
                "Uploaded snapshot fingerprint does not match the validated fingerprint.",
                error_code="POLICY_FINGERPRINT_MISMATCH",
            )

        # Acquire exclusive transaction-scoped advisory lock to serialize against submissions & activations
        self._repo.acquire_exclusive_policy_lock()

        current_snap, active_summary, _ = self._repo.load_active_snapshot()

        # Idempotent replay check: exact same version + fingerprint already active!
        if (
            active_summary.policy_version == target_snap.policy_version
            and active_summary.snapshot_fingerprint == target_snap.snapshot_fingerprint
        ):
            existing_row = self._repo.get_active_version_row()
            self._repo.record_activation_event(
                policy_version_id=existing_row.id if existing_row else None,
                policy_version=active_summary.policy_version,
                policy_revision=active_summary.policy_revision,
                previous_version=active_summary.policy_version,
                previous_revision=active_summary.policy_revision,
                snapshot_fingerprint=active_summary.snapshot_fingerprint,
                event_status="IDEMPOTENT_REPLAY",
                actor_user_id=actor_user_id,
                details={"reason": "identical_snapshot_already_active"},
            )
            return (
                AdminPolicyActivateResponse(
                    activated=True,
                    idempotent_replay=True,
                    previous_version=active_summary.policy_version,
                    active_version=active_summary.policy_version,
                    policy_revision=active_summary.policy_revision,
                    snapshot_fingerprint=active_summary.snapshot_fingerprint,
                    activated_at=active_summary.activated_at,
                    affected_open_cases=0,
                    routing_changes=0,
                    deadline_changes=0,
                    follow_ups_required=0,
                    review_changes=0,
                ),
                [],
            )

        # Reject stale expected_policy_revision
        if active_summary.policy_revision != expected_policy_revision.strip():
            raise PolicyConflictError(
                "Active policy revision has changed since preview; re-validate and preview again.",
                error_code="STALE_POLICY_REVISION",
            )

        # Reject different content claiming an already-activated version name
        existing_same_ver = self._repo.get_version_row_by_name(target_snap.policy_version)
        if existing_same_ver is not None:
            if existing_same_ver.snapshot_fingerprint != target_snap.snapshot_fingerprint:
                raise PolicyConflictError(
                    f"Policy version {target_snap.policy_version} already exists with different content.",
                    error_code="POLICY_VERSION_CONTENT_CONFLICT",
                )
            raise PolicyConflictError(
                f"Policy version {target_snap.policy_version} was already activated previously.",
                error_code="POLICY_VERSION_ALREADY_USED",
            )

        # Ensure V1 baseline exists in app.policy_versions for clean audit lineage
        if active_summary.policy_version == "V1" and self._repo.get_active_version_row() is None:
            self._repo.ensure_v1_version_persisted()

        now_utc = datetime.now(UTC)
        new_revision = f"{target_snap.policy_version.lower()}-{target_snap.snapshot_fingerprint[:12]}"

        # 1. Sync backward-compatible master tables (adds D021-D028, C031-C060 while keeping historical FKs)
        self._repo.sync_live_master_tables_compat(target_snap)

        # 2. Persist new replacement snapshot and atomically flip active pointer
        new_ver_row = self._repo.persist_snapshot(
            snapshot=target_snap,
            policy_revision=new_revision,
            activated_by_user_id=actor_user_id,
            activated_at=now_utc,
            make_active=True,
        )

        # 3. Re-evaluate all applicable open grievances (leave CLOSED untouched)
        open_grievances = self._repo.list_open_grievances()
        affected = 0
        routing_changes = 0
        deadline_changes = 0
        follow_ups_required = 0
        review_changes = 0
        emitted_events: list[GrievancePolicyChangedEvent] = []

        for g in open_grievances:
            if g.category_id not in target_snap.categories:
                continue
            existing_answers = self._repo.get_answers_for_grievance(g.id)
            prev_row = self._repo.get_effective_policy_row(g.id)
            if prev_row is not None:
                prev_version = prev_row.policy_version
                prev_revision = prev_row.policy_revision
                prev_dept = prev_row.effective_department_id
                prev_deadline = _ensure_utc(prev_row.effective_deadline)
                prev_review = bool(prev_row.human_review_required)
            else:
                prev_eff = resolve_effective_policy(
                    current_snap,
                    category_id=g.category_id,
                    taluka_name=g.taluka_name,
                    policy_revision=active_summary.policy_revision,
                    submitted_at=_ensure_utc(g.submitted_at),
                    original_deadline=_ensure_utc(g.sla_due_at),
                    answers=existing_answers,
                    resolved_at=now_utc,
                )
                prev_version = prev_eff.policy_version
                prev_revision = prev_eff.policy_revision
                prev_dept = g.department_id
                prev_deadline = prev_eff.effective_deadline or _ensure_utc(g.sla_due_at)
                prev_review = prev_eff.human_review_required

            new_eff = resolve_effective_policy(
                target_snap,
                category_id=g.category_id,
                taluka_name=g.taluka_name,
                policy_revision=new_revision,
                submitted_at=_ensure_utc(g.submitted_at),
                original_deadline=_ensure_utc(g.sla_due_at),
                answers=existing_answers,
                resolved_at=now_utc,
            )

            # Revalidate existing stored answers without deleting citizen data
            invalid_codes = {iss.field_id: iss.code.value for iss in new_eff.invalid_fields}
            self._repo.update_answer_validity_flags(
                grievance_id=g.id,
                invalid_codes_by_field=invalid_codes,
            )

            # Upsert effective policy (original snapshot on app.grievances remains immutable!)
            self._repo.upsert_effective_policy(
                grievance_id=g.id,
                policy_version_id=new_ver_row.id,
                effective=new_eff,
            )

            r_chg = new_eff.effective_department_id != prev_dept
            d_chg = new_eff.effective_deadline != prev_deadline
            rev_chg = new_eff.human_review_required != prev_review

            if r_chg:
                self._repo.reroute_open_grievance_safely(
                    grievance=g,
                    new_department_id=new_eff.effective_department_id,
                    effective_sla_days=new_eff.effective_sla_days,
                    actor_user_id=actor_user_id,
                    now_utc=now_utc,
                )

            affected += 1
            if r_chg:
                routing_changes += 1
            if d_chg:
                deadline_changes += 1
            if rev_chg:
                review_changes += 1
            if new_eff.requires_follow_up:
                follow_ups_required += 1

            event = GrievancePolicyChangedEvent(
                event_id=compute_policy_change_event_id(
                    grievance_id=g.id,
                    previous_policy_revision=prev_revision,
                    policy_revision=new_revision,
                ),
                grievance_id=g.id,
                previous_policy_version=prev_version,
                policy_version=new_eff.policy_version,
                previous_policy_revision=prev_revision,
                policy_revision=new_revision,
                previous_department_id=prev_dept,
                effective_department_id=new_eff.effective_department_id,
                effective_deadline=new_eff.effective_deadline,
                routing_changed=r_chg,
                deadline_changed=d_chg,
                review_changed=rev_chg,
                follow_up_required=new_eff.requires_follow_up,
                evidence_mode=new_eff.evidence_mode,
                supervisor_hours=new_eff.supervisor_hours,
                senior_officer_hours=new_eff.senior_officer_hours,
                occurred_at=now_utc,
            )
            inserted = self._repo.record_policy_history_event(
                event=event,
                previous_deadline=prev_deadline,
            )
            if inserted and (r_chg or d_chg or rev_chg or new_eff.requires_follow_up):
                emitted_events.append(event)
                registered = (
                    frozenset(self._registry.registered_names())
                    if self._registry is not None
                    else frozenset()
                )
                intents = build_reconciliation_intents(event)
                self._repo.enqueue_reconciliation_deliveries(
                    event=event,
                    intents=intents,
                    registered_consumers=registered,
                )

        # 4. Append immutable activation audit event
        self._repo.record_activation_event(
            policy_version_id=new_ver_row.id,
            policy_version=target_snap.policy_version,
            policy_revision=new_revision,
            previous_version=active_summary.policy_version,
            previous_revision=active_summary.policy_revision,
            snapshot_fingerprint=target_snap.snapshot_fingerprint,
            event_status="ACTIVATED",
            actor_user_id=actor_user_id,
            affected_open_cases=affected,
            routing_changes=routing_changes,
            deadline_changes=deadline_changes,
            follow_ups_required=follow_ups_required,
            review_changes=review_changes,
            details={
                "department_count": len(target_snap.departments),
                "category_count": len(target_snap.categories),
                "local_rule_count": len(target_snap.local_rules),
                "field_count": len(target_snap.fields),
            },
        )

        response = AdminPolicyActivateResponse(
            activated=True,
            idempotent_replay=False,
            previous_version=active_summary.policy_version,
            active_version=target_snap.policy_version,
            policy_revision=new_revision,
            snapshot_fingerprint=target_snap.snapshot_fingerprint,
            activated_at=now_utc,
            affected_open_cases=affected,
            routing_changes=routing_changes,
            deadline_changes=deadline_changes,
            follow_ups_required=follow_ups_required,
            review_changes=review_changes,
        )
        return response, emitted_events

    def dispatch_post_commit_hooks(self, events: Sequence[GrievancePolicyChangedEvent]) -> None:
        """Invoke Deven/Raj reconciliation hooks strictly AFTER transaction commit."""
        for hook in self._hooks:
            for ev in events:
                hook.on_grievance_policy_changed(ev)

    def get_history(self, *, limit: int = 50) -> AdminPolicyHistoryResponse:
        _, active_summary, _ = self._repo.load_active_snapshot()
        rows = self._repo.list_activation_history(limit=limit)
        return AdminPolicyHistoryResponse(
            active_version=active_summary.policy_version,
            active_revision=active_summary.policy_revision,
            items=[
                AdminPolicyHistoryItem(
                    event_id=r.id,
                    policy_version=r.policy_version,
                    policy_revision=r.policy_revision,
                    previous_version=r.previous_version,
                    snapshot_fingerprint=r.snapshot_fingerprint,
                    status=r.event_status,
                    affected_open_cases=int(r.affected_open_cases),
                    routing_changes=int(r.routing_changes),
                    deadline_changes=int(r.deadline_changes),
                    follow_ups_required=int(r.follow_ups_required),
                    review_changes=int(r.review_changes),
                    occurred_at=_ensure_utc(r.occurred_at),
                )
                for r in rows
            ],
        )


class GrievancePolicyService:
    """Authorized grievance policy inspection and partial dynamic answer update service."""

    def __init__(self, session: Session) -> None:
        self._session = session
        self._repo = LivePolicyRepository(session)
        self._resolver = DatabaseLivePolicyResolver(session)

    def get_grievance_policy(
        self,
        current_user: AuthenticatedUserContext,
        grievance_id: UUID,
    ) -> GrievancePolicyCitizenResponse | GrievancePolicyStaffResponse:
        grievance = self._repo.get_grievance_by_id(grievance_id)
        if grievance is None:
            raise GrievanceNotFoundError("Grievance was not found.")

        is_citizen = current_user.platform_role == PlatformRole.CITIZEN
        if is_citizen:
            if grievance.citizen_id != current_user.user_id:
                raise GrievanceNotFoundError("Grievance was not found.")
        elif current_user.platform_role == PlatformRole.STAFF:
            if grievance.department_id not in current_user.department_ids():
                raise GrievanceNotFoundError("Grievance was not found within authorized departments.")
        elif current_user.platform_role != PlatformRole.ADMIN:
            raise AuthorizationError("Caller is not authorized to view grievance policy.")

        eff = self._resolver.get_effective_policy_for_grievance(grievance_id=grievance_id)
        submitted_answers = self._repo.get_answers_for_grievance(grievance_id)
        assert eff.original_submitted_at is not None
        assert eff.original_deadline is not None
        assert eff.effective_deadline is not None

        base_kwargs = {
            "grievance_id": grievance.id,
            "policy_version": eff.policy_version,
            "policy_revision": eff.policy_revision,
            "category_id": eff.category_id,
            "taluka_name": eff.taluka_name,
            "department_id": eff.effective_department_id,
            "department_name": eff.effective_department_name,
            "original_submitted_at": eff.original_submitted_at,
            "original_deadline": eff.original_deadline,
            "effective_deadline": eff.effective_deadline,
            "effective_sla_days": eff.effective_sla_days,
            "human_review_required": eff.human_review_required,
            "identity_protected": eff.identity_protected,
            "requires_follow_up": eff.requires_follow_up,
            "required_fields": list(eff.required_fields),
            "submitted_answers": submitted_answers,
            "missing_fields": list(eff.missing_fields),
            "invalid_fields": list(eff.invalid_fields),
            "grievance_version": int(grievance.version),
        }
        if is_citizen:
            return GrievancePolicyCitizenResponse(**base_kwargs)
        return GrievancePolicyStaffResponse(
            **base_kwargs,
            effective_assignee=eff.effective_assignee,
            local_rule_applied=eff.local_rule_applied,
            evidence_mode=eff.evidence_mode,
            supervisor_hours=eff.supervisor_hours,
            senior_officer_hours=eff.senior_officer_hours,
            review_reasons=list(eff.review_reasons),
        )

    def patch_grievance_answers(
        self,
        current_user: AuthenticatedUserContext,
        grievance_id: UUID,
        payload: GrievanceAnswersPatchRequest,
    ) -> GrievanceAnswersPatchResponse:
        if current_user.platform_role != PlatformRole.CITIZEN:
            raise AuthorizationError("Only the owning citizen can submit follow-up answers.")
        if not self._repo.tables_present():
            raise ServiceUnavailableError("Live policy persistence tables are not installed.")

        self._repo.acquire_shared_policy_lock()

        grievance = self._repo.get_grievance_by_id(grievance_id)
        if grievance is None or grievance.citizen_id != current_user.user_id:
            raise GrievanceNotFoundError("Grievance was not found.")
        if grievance.status == "CLOSED":
            raise PolicyConflictError(
                "Closed grievances cannot accept follow-up answer updates.",
                error_code="GRIEVANCE_CLOSED",
            )
        if int(grievance.version) != payload.expected_version:
            raise GrievanceVersionConflictError(
                "Grievance has been modified concurrently; reload policy state and retry."
            )

        snapshot, summary, active_ver_id = self._repo.load_active_snapshot()
        if payload.policy_revision is not None and payload.policy_revision != summary.policy_revision:
            raise PolicyConflictError(
                "Active policy revision changed; refresh required fields and retry.",
                error_code="POLICY_REVISION_STALE",
                fields=(
                    {
                        "field": "policy_revision",
                        "active_policy_revision": summary.policy_revision,
                        "active_policy_version": summary.policy_version,
                        "message": "Refresh GET /api/v1/grievances/{id}/policy before retrying.",
                    },
                ),
            )

        # Reject unknown keys on incoming PATCH answers while preserving earlier stored answers
        cat_rec = snapshot.categories.get(grievance.category_id)
        active_req_fields = (
            tuple(snapshot.fields[fid] for fid in cat_rec.required_field_ids if fid in snapshot.fields)
            if cat_rec is not None
            else ()
        )
        incoming_check = validate_dynamic_answers(
            active_req_fields,
            payload.answers,
            reject_unknown_fields=True,
        )
        from ..policies.live.contracts import FieldValidationCode

        unknown_incoming = [
            iss
            for iss in incoming_check.invalid_fields
            if iss.code
            in {FieldValidationCode.UNKNOWN_FIELD, FieldValidationCode.INVALID_ANSWER_OBJECT}
        ]
        if unknown_incoming:
            raise PolicyValidationError(
                "Submitted answers contain unsupported fields for the active policy.",
                error_code="INVALID_DYNAMIC_ANSWERS",
                fields=tuple(
                    {"field": iss.field_id, "code": iss.code.value, "message": iss.message}
                    for iss in unknown_incoming
                ),
            )

        existing = self._repo.get_answers_for_grievance(grievance_id)
        merged: dict[str, Any] = dict(existing)
        merged.update(payload.answers)

        eff = resolve_effective_policy(
            snapshot,
            category_id=grievance.category_id,
            taluka_name=grievance.taluka_name,
            policy_revision=summary.policy_revision,
            submitted_at=_ensure_utc(grievance.submitted_at),
            original_deadline=_ensure_utc(grievance.sla_due_at),
            answers=merged,
        )

        # Persist merged answers (preserve normalized values where valid, raw where invalid for auditability)
        validation = validate_dynamic_answers(eff.required_fields, merged)
        to_persist: dict[str, Any] = {}
        for k, v in merged.items():
            if k in validation.normalized_answers:
                to_persist[k] = validation.normalized_answers[k]
            else:
                to_persist[k] = v

        invalid_codes = {iss.field_id: iss.code.value for iss in eff.invalid_fields}
        self._repo.upsert_grievance_answers(
            grievance_id=grievance.id,
            answers=to_persist,
            policy_version=summary.policy_version,
            invalid_codes_by_field=invalid_codes,
            updated_by_user_id=current_user.user_id,
        )

        ver_id = active_ver_id if active_ver_id is not None else self._repo.ensure_v1_version_persisted().id
        self._repo.upsert_effective_policy(
            grievance_id=grievance.id,
            policy_version_id=ver_id,
            effective=eff,
        )

        grievance.version = int(grievance.version) + 1
        self._session.flush()

        return GrievanceAnswersPatchResponse(
            grievance_id=grievance.id,
            policy_version=eff.policy_version,
            policy_revision=eff.policy_revision,
            grievance_version=int(grievance.version),
            submitted_answers=to_persist,
            missing_fields=list(eff.missing_fields),
            invalid_fields=list(eff.invalid_fields),
            requires_follow_up=eff.requires_follow_up,
        )
