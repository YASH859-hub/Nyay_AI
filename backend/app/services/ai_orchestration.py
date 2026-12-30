"""Application service bridging FastAPI auth/repositories with LangGraph A01-A06."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager, contextmanager
import time
from typing import Literal
import uuid

from langgraph.checkpoint.base import BaseCheckpointSaver
from sqlalchemy import text
from sqlalchemy.orm import Session

from ..core.exceptions import AuthorizationError, DatabaseNotConfiguredError
from ..database.session import get_session_factory
from ..intelligence.agents.a01_intake import run_a01_intake
from ..intelligence.llm.base import StructuredLLMClient
from ..intelligence.observability import (
    AIObservabilityPort,
    NoOpObservabilityAdapter,
    ORCHESTRATION_VERSION,
    POLICY_VERSION,
)
from ..intelligence.observability.privacy import sanitize_reason_code, sanitize_trace_id
from ..intelligence.orchestration import (
    AgentId,
    CallerScope,
    GrievanceIncidentSearchAdapter,
    IncidentSearchPort,
    NyaySaathiOrchestrator,
    OrchestrationRunResult,
    PgVectorRetrievalSearchAdapter,
    PolicyMasterPort,
    RepositoryPolicyMasterAdapter,
    RetrievalSearchPort,
    WorkflowTrack,
    build_snapshot_master_from_repos,
    get_postgres_checkpointer,
    get_shared_e5_embedder,
)
from ..intelligence.orchestration.redaction import (
    prepare_initial_checkpoint_state,
    redact_text,
)
from ..intelligence.prediction.deadline import CohortCase
from ..repositories import (
    CategoryRepository,
    DepartmentRepository,
    GrievanceFeedbackRepository,
    GrievanceRepository,
    GrievanceWorkflowRepository,
    HistoricalGrievanceRepository,
    TalukaRepository,
)
from ..repositories.embedding import HistoricalEmbeddingRepository
from ..schemas.ai import (
    AICopilotAnalyzeRequest,
    AIIntakeAnalyzeRequest,
    AIIntakeConfirmRequest,
    AIOrchestrationResponse,
    CitizenAIClarification,
    CitizenAIConfirmationPreview,
    CitizenAIIntakeDraft,
    CitizenAIIntakeResponse,
)
from .location import resolve_incident_location_suggestion
from ..schemas.auth import AuthenticatedUserContext
from ..schemas.embedding import sanitize_grievance_text
from ..schemas.identity import PlatformRole, PreferredLanguage
from ..services.ai_audit import AIAuditServiceProtocol, NoOpAIAuditService
from ..services.embedding import HistoricalEmbeddingService
from ..services.exceptions import (
    ResourceNotFoundError,
    ServiceUnavailableError,
    ServiceValidationError,
)


def _derive_server_caller_scope(
    current_user: AuthenticatedUserContext,
    *,
    case_id: str | None = None,
) -> CallerScope:
    """Construct an authoritative CallerScope with per-department roles strictly server-side."""
    trace_id = f"trace-{uuid.uuid4().hex[:16]}"
    if current_user.platform_role == PlatformRole.CITIZEN:
        return CallerScope(
            caller_id=str(current_user.user_id),
            role="CITIZEN",
            agent_id=AgentId.A01,
            allowed_departments=(),
            department_roles={},
            allowed_talukas=(),
            include_sensitive=False,
            case_id=case_id,
            trace_id=trace_id,
        )

    dept_roles: dict[str, Literal["OFFICER", "SUPERVISOR"]] = {
        m.department_id: (
            "SUPERVISOR"
            if m.department_role.value == "SUPERVISOR"
            else "OFFICER"
        )
        for m in current_user.department_memberships
    }
    dept_ids = tuple(sorted(dept_roles.keys()))

    if current_user.platform_role == PlatformRole.ADMIN:
        return CallerScope(
            caller_id=str(current_user.user_id),
            role="ADMIN",
            agent_id=AgentId.A02,
            allowed_departments=dept_ids,
            department_roles=dept_roles,
            allowed_talukas=(),
            include_sensitive=False,
            case_id=case_id,
            trace_id=trace_id,
        )

    if not dept_ids:
        raise AuthorizationError("Active staff department membership is required.")

    has_supervisor = any(r == "SUPERVISOR" for r in dept_roles.values())
    derived_role: Literal["SUPERVISOR", "OFFICER"] = (
        "SUPERVISOR" if has_supervisor else "OFFICER"
    )
    return CallerScope(
        caller_id=str(current_user.user_id),
        role=derived_role,
        agent_id=AgentId.A02,
        allowed_departments=dept_ids,
        department_roles=dept_roles,
        allowed_talukas=(),
        include_sensitive=False,
        case_id=case_id,
        trace_id=trace_id,
    )


def _project_citizen_response(
    result: OrchestrationRunResult,
) -> CitizenAIIntakeResponse:
    """Build an explicit allowlist citizen response excluding internal evidence, rules, incidents & traces."""
    a01 = result.a01
    a02 = result.a02
    resolved_cat_id = (
        (a02.category_id if a02 is not None else None)
        or (a01.category_id if a01 is not None else None)
    )
    preferred_lang = (
        a01.preferred_language
        if a01 is not None
        else PreferredLanguage.MARATHI
    )
    draft = CitizenAIIntakeDraft(
        title=a01.title if a01 is not None else None,
        description_redacted=a01.description_redacted if a01 is not None else None,
        category_id=resolved_cat_id,
        category_name=a02.category_name if a02 is not None else None,
        taluka_name=a01.taluka_name if a01 is not None else None,
        location_description_redacted=(
            a01.location_description_redacted if a01 is not None else None
        ),
        preferred_language=preferred_lang,
        department_id=a02.department_id if a02 is not None else None,
        department_name=a02.department_name if a02 is not None else None,
        priority=(
            (a02.effective_review_priority or a02.priority)
            if a02 is not None
            else None
        ),
        sla_days=a02.sla_days if a02 is not None else None,
        missing_fields=a01.missing_fields if a01 is not None else (),
        clarification_questions=(
            a01.clarification_questions if a01 is not None else ()
        ),
        fallback_used=bool(a01.fallback_used) if a01 is not None else False,
    )

    clarification: CitizenAIClarification | None = None
    if result.interrupt_payload is not None:
        raw_preview = dict(result.interrupt_payload.get("draft_preview") or {})
        raw_lang = raw_preview.get("preferred_language") or preferred_lang.value
        try:
            preview_lang = PreferredLanguage(str(raw_lang))
        except ValueError:
            preview_lang = preferred_lang
        preview = CitizenAIConfirmationPreview(
            title=raw_preview.get("title") if isinstance(raw_preview.get("title"), str) else draft.title,
            description_redacted=(
                raw_preview.get("description_redacted")
                if isinstance(raw_preview.get("description_redacted"), str)
                else draft.description_redacted
            ),
            category_id=(
                raw_preview.get("category_id")
                if isinstance(raw_preview.get("category_id"), str)
                else draft.category_id
            ),
            category_name=(
                raw_preview.get("category_name")
                if isinstance(raw_preview.get("category_name"), str)
                else draft.category_name
            ),
            taluka_name=(
                raw_preview.get("taluka_name")
                if isinstance(raw_preview.get("taluka_name"), str)
                else draft.taluka_name
            ),
            location_description_redacted=(
                raw_preview.get("location_description_redacted")
                if isinstance(raw_preview.get("location_description_redacted"), str)
                else draft.location_description_redacted
            ),
            preferred_language=preview_lang,
            department_id=(
                raw_preview.get("department_id")
                if isinstance(raw_preview.get("department_id"), str)
                else draft.department_id
            ),
            department_name=(
                raw_preview.get("department_name")
                if isinstance(raw_preview.get("department_name"), str)
                else draft.department_name
            ),
            priority=(
                raw_preview.get("priority")
                if isinstance(raw_preview.get("priority"), str)
                else draft.priority
            ),
            sla_days=(
                raw_preview.get("sla_days")
                if isinstance(raw_preview.get("sla_days"), int)
                else draft.sla_days
            ),
        )
        clarification = CitizenAIClarification(
            kind="EXPLICIT_CITIZEN_CONFIRMATION",
            requires_clarification=bool(
                result.interrupt_payload.get(
                    "requires_clarification",
                    result.status == "CLARIFICATION_REQUIRED",
                )
            ),
            missing_fields=tuple(
                str(x)
                for x in (
                    result.interrupt_payload.get("missing_fields")
                    or draft.missing_fields
                )
            ),
            clarification_questions=tuple(
                str(x)
                for x in (
                    result.interrupt_payload.get("clarification_questions")
                    or draft.clarification_questions
                )
            ),
            draft_preview=preview,
        )

    return CitizenAIIntakeResponse(
        thread_id=result.thread_id,
        trace_id=result.trace_id,
        status=result.status,
        submission_ready=result.submission_ready,
        requires_clarification=result.status == "CLARIFICATION_REQUIRED",
        requires_confirmation=not result.submission_ready and result.status in {
            "AWAITING_CONFIRMATION",
            "CLARIFICATION_REQUIRED",
        },
        human_review_required=result.human_review_required,
        draft=draft,
        clarification=clarification,
        security_notices=result.security_notices,
    )


def _to_response(result: OrchestrationRunResult) -> AIOrchestrationResponse:
    return AIOrchestrationResponse(
        thread_id=result.thread_id,
        trace_id=result.trace_id,
        track=result.track,
        status=result.status,
        submission_ready=result.submission_ready,
        human_review_required=result.human_review_required,
        halted_reason=result.halted_reason,
        interrupt_payload=result.interrupt_payload,
        a01=result.a01,
        a02=result.a02,
        a03=result.a03,
        a04=result.a04,
        a05=result.a05,
        a06=result.a06,
        security_notices=result.security_notices,
        trace=result.trace,
    )


class AIOrchestrationService:
    """Service coordinating authenticated V9 LangGraph runs across PostgreSQL checkpoints."""

    def __init__(
        self,
        *,
        master_port: PolicyMasterPort,
        llm_client: StructuredLLMClient | None = None,
        retrieval_port: RetrievalSearchPort | None = None,
        incident_port: IncidentSearchPort | None = None,
        grievance_repository: GrievanceRepository | None = None,
        workflow_repository: GrievanceWorkflowRepository | None = None,
        feedback_repository: GrievanceFeedbackRepository | None = None,
        history_repository: HistoricalGrievanceRepository | None = None,
        checkpointer: BaseCheckpointSaver | None = None,
        audit_service: AIAuditServiceProtocol | None = None,
        observability: AIObservabilityPort | None = None,
    ) -> None:
        resolved_checkpointer = (
            checkpointer
            if checkpointer is not None
            else get_postgres_checkpointer()
        )
        self._master_port = master_port
        self._grievance_repository = grievance_repository
        self._workflow_repository = workflow_repository
        self._feedback_repository = feedback_repository
        self._history_repository = history_repository
        self._audit = audit_service if audit_service is not None else NoOpAIAuditService()
        self._obs = observability if observability is not None else NoOpObservabilityAdapter()
        self._orchestrator = NyaySaathiOrchestrator(
            master_port=master_port,
            llm_client=llm_client,
            retrieval_port=retrieval_port,
            incident_port=incident_port,
            checkpointer=resolved_checkpointer,
            audit_service=self._audit,
            observability=self._obs,
        )

    def _load_verified_case(
        self,
        current_user: AuthenticatedUserContext,
        grievance_id: uuid.UUID,
    ) -> dict[str, object]:
        if self._grievance_repository is None:
            raise ServiceUnavailableError(
                "Operational grievance repository is required for existing case analysis."
            )
        if current_user.platform_role == PlatformRole.ADMIN:
            # Admins without explicit department memberships cannot bypass missing dept list in repository calls
            dept_ids = current_user.department_ids()
            if not dept_ids:
                raise AuthorizationError(
                    "Staff or department-scoped membership is required to inspect grievance records."
                )
        else:
            dept_ids = current_user.department_ids()
        if not dept_ids:
            raise AuthorizationError("Active staff department membership is required.")

        row = self._grievance_repository.get_for_staff_departments(
            dept_ids, grievance_id
        )
        if row is None:
            raise ResourceNotFoundError(
                "Grievance was not found within authorized departments."
            )

        assigned_officer_membership_id: str | None = None
        if self._workflow_repository is not None:
            assignments = self._workflow_repository.get_active_assignments_for_grievances(
                (row.id,)
            )
            active = assignments.get(row.id)
            if active is not None:
                assigned_officer_membership_id = str(active.officer_membership_id)

        resolution_cycle: int | None = None
        public_resolution_summary: str | None = None
        reopening_count = 0
        latest_feedback_decision: str | None = None
        if self._feedback_repository is not None and self._feedback_repository.feedback_tables_present():
            latest_res = self._feedback_repository.get_latest_resolution_projection(row.id)
            if latest_res is not None:
                resolution_cycle = int(latest_res.resolution_cycle)
                public_resolution_summary = latest_res.public_resolution_summary
            reopening_count = self._feedback_repository.count_reopenings_for_grievance(row.id)
            latest_fb = self._feedback_repository.get_latest_feedback_for_grievance(row.id)
            if latest_fb is not None:
                latest_feedback_decision = latest_fb.decision

        eff_identity_protected = getattr(row, "effective_identity_protected", None) is True
        sensitive = bool(
            row.is_sensitive
            or row.identity_hiding
            or row.current_category_sensitive
            or row.current_category_identity_hiding
            or eff_identity_protected
        )
        eff_sla_days = int(getattr(row, "resolved_sla_days", row.sla_days))
        eff_sla_due_at = getattr(row, "resolved_sla_due_at", row.sla_due_at)
        return {
            "grievance_id": str(row.id),
            "tracking_number": row.tracking_number,
            "category_id": row.category_id,
            "department_id": row.department_id,
            "department_name": row.department_name,
            "taluka_name": row.taluka_name,
            "status": row.status,
            "priority": row.priority,
            "sla_days": eff_sla_days,
            "submitted_at": row.submitted_at.isoformat(),
            "sla_due_at": eff_sla_due_at.isoformat(),
            "is_sensitive": bool(
                row.is_sensitive
                or row.current_category_sensitive
                or eff_identity_protected
            ),
            "identity_hiding": bool(row.identity_hiding or row.current_category_identity_hiding),
            "title": (
                "Protected sensitive grievance title redacted."
                if sensitive
                else redact_text(row.title)
            ),
            "description_redacted": (
                "Protected sensitive grievance content redacted."
                if sensitive
                else redact_text(row.description)
            ),
            "location_description_redacted": (
                None
                if sensitive
                else (redact_text(row.location_description) or None)
            ),
            "assigned_officer_membership_id": assigned_officer_membership_id,
            "resolution_cycle": resolution_cycle,
            "public_resolution_summary": public_resolution_summary,
            "reopening_count": reopening_count,
            "latest_feedback_decision": latest_feedback_decision,
        }

    def _load_prediction_cohort(
        self, *, category_id: str | None
    ) -> list[dict[str, object]] | None:
        if self._history_repository is None or not category_id:
            return None
        try:
            from ..repositories.history import HistoricalGrievanceFilters

            meta_rows = self._history_repository.list_evidence_metadata(
                filters=HistoricalGrievanceFilters(category_id=category_id),
                limit=20,
            )
        except Exception:
            return None
        cohort: list[dict[str, object]] = []
        for item in meta_rows:
            if item.resolution_date is None or item.submission_date is None:
                continue
            from datetime import UTC, datetime

            sub_dt = datetime(
                item.submission_date.year,
                item.submission_date.month,
                item.submission_date.day,
                tzinfo=UTC,
            )
            res_dt = datetime(
                item.resolution_date.year,
                item.resolution_date.month,
                item.resolution_date.day,
                tzinfo=UTC,
            )
            cohort.append(
                {
                    "submitted_at": sub_dt.isoformat(),
                    "resolved_at": res_dt.isoformat(),
                    "sla_days": int(item.sla_days),
                }
            )
        return cohort

    def analyze_citizen_intake(
        self,
        current_user: AuthenticatedUserContext,
        payload: AIIntakeAnalyzeRequest,
    ) -> CitizenAIIntakeResponse:
        if current_user.platform_role != PlatformRole.CITIZEN:
            self._orchestrator._record_standalone_denial(
                initiating_role=current_user.platform_role.value,
                action="citizen_intake_auth",
                reason_code="CITIZEN_ROLE_REQUIRED",
            )
            raise AuthorizationError("Only active citizens can start citizen intake drafts.")
        scope = _derive_server_caller_scope(current_user)
        loc_decision = resolve_incident_location_suggestion(
            saved_residential_taluka=current_user.taluka_name,
            explicit_incident_taluka=payload.taluka_hint,
            device_suggested_taluka=payload.suggested_device_taluka,
            supported_talukas=self._master_port.list_taluka_names(),
        )
        effective_taluka_hint = (
            payload.taluka_hint
            if loc_decision.explicit_incident_invalid
            else loc_decision.suggested_incident_taluka
        )
        result = self._orchestrator.start_workflow(
            track=WorkflowTrack.INTAKE_DRAFT,
            caller_scope=scope,
            raw_text=payload.raw_text,
            locale=payload.locale.value if payload.locale is not None else None,
            title=payload.title,
            category_id_hint=payload.category_id_hint,
            taluka_hint=effective_taluka_hint,
            location_description=payload.location_description,
            survival_risk_hint=payload.survival_risk_hint,
            top_k=payload.top_k,
            requires_confirmation=True,
        )
        return _project_citizen_response(result)

    def confirm_citizen_intake(
        self,
        current_user: AuthenticatedUserContext,
        *,
        thread_id: str,
        payload: AIIntakeConfirmRequest,
    ) -> CitizenAIIntakeResponse:
        if not current_user.is_active:
            self._orchestrator._record_standalone_denial(
                initiating_role=current_user.platform_role.value,
                action="citizen_confirm_auth",
                reason_code="INACTIVE_CALLER",
            )
            raise AuthorizationError("Deactivated users cannot resume citizen intake workflows.")
        if current_user.platform_role != PlatformRole.CITIZEN:
            self._orchestrator._record_standalone_denial(
                initiating_role=current_user.platform_role.value,
                action="citizen_confirm_auth",
                reason_code="CITIZEN_ROLE_REQUIRED",
            )
            raise AuthorizationError("Only active citizens can confirm citizen intake drafts.")
        clarifications = (
            payload.clarifications.model_dump(exclude_none=True)
            if payload.clarifications is not None
            else None
        )
        if clarifications and "locale" in clarifications and hasattr(clarifications["locale"], "value"):
            clarifications["locale"] = clarifications["locale"].value
        scope = _derive_server_caller_scope(current_user)
        result = self._orchestrator.resume_confirmation(
            thread_id=thread_id,
            caller_id=str(current_user.user_id),
            confirmed=payload.confirmed,
            clarifications=clarifications,
            caller_scope=scope,
            is_active=current_user.is_active,
        )
        return _project_citizen_response(result)

    def analyze_staff_copilot(
        self,
        current_user: AuthenticatedUserContext,
        payload: AICopilotAnalyzeRequest,
    ) -> AIOrchestrationResponse:
        if current_user.platform_role == PlatformRole.CITIZEN:
            self._orchestrator._record_standalone_denial(
                initiating_role=current_user.platform_role.value,
                action="staff_copilot_auth",
                reason_code="STAFF_ROLE_REQUIRED",
                grievance_id=str(payload.existing_grievance_id) if payload.existing_grievance_id else None,
            )
            raise AuthorizationError("Staff copilot workflows are restricted to staff or administrators.")
        scope = _derive_server_caller_scope(
            current_user,
            case_id=str(payload.existing_grievance_id) if payload.existing_grievance_id else None,
        )

        if payload.existing_grievance_id is not None:
            verified_case = self._load_verified_case(
                current_user, payload.existing_grievance_id
            )
            cohort = self._load_prediction_cohort(
                category_id=str(verified_case.get("category_id") or "")
            )
            result = self._orchestrator.start_workflow_with_verified_case(
                track=payload.track,
                caller_scope=scope,
                verified_case=verified_case,
                raw_text=str(verified_case.get("description_redacted") or payload.raw_text),
                locale=payload.locale.value if payload.locale is not None else None,
                survival_risk_hint=payload.survival_risk_hint,
                proposed_resolution_summary=payload.proposed_resolution_summary,
                prediction_cohort=cohort,
                top_k=payload.top_k,
                days_window=payload.days_window,
                requires_confirmation=False,
            )
            return _to_response(result)

        assert payload.category_id is not None
        category = self._master_port.get_category(payload.category_id)
        if category is None:
            raise ServiceValidationError("Requested category does not exist in the current master.")
        if (
            current_user.platform_role != PlatformRole.ADMIN
            and category.responsible_department_id not in current_user.department_ids()
        ):
            self._orchestrator._record_standalone_denial(
                initiating_role=scope.role,
                action="staff_copilot_department_auth",
                reason_code="DEPARTMENT_SCOPE_DENIED",
            )
            raise AuthorizationError(
                "Caller is not authorized for the requested category's department."
            )

        cohort = self._load_prediction_cohort(category_id=category.category_id)
        result = self._orchestrator.start_workflow(
            track=payload.track,
            caller_scope=scope,
            raw_text=payload.raw_text,
            locale=payload.locale.value if payload.locale is not None else None,
            category_id_hint=category.category_id,
            taluka_hint=payload.taluka_name,
            survival_risk_hint=payload.survival_risk_hint,
            proposed_resolution_summary=payload.proposed_resolution_summary,
            prediction_cohort=cohort,
            top_k=payload.top_k,
            days_window=payload.days_window,
            requires_confirmation=False,
        )
        return _to_response(result)

    def get_citizen_resolution_guidance(
        self,
        current_user: AuthenticatedUserContext,
        *,
        grievance_id: uuid.UUID,
    ):
        """Run the 6-agent LangGraph pipeline (A01-A06) and return a citizen-safe allowlisted analysis."""
        from ..schemas.ai import (
            CitizenAgentStepSummary,
            CitizenAIPredictionSummary,
            CitizenAIResolutionGuidanceResponse,
        )

        if not current_user.is_active:
            raise AuthorizationError("Deactivated users cannot access resolution guidance.")
        if current_user.platform_role != PlatformRole.CITIZEN:
            raise AuthorizationError("Only active citizens can view citizen resolution guidance.")
        if self._grievance_repository is None:
            raise ServiceUnavailableError("Grievance repository is unavailable.")

        row = self._grievance_repository.get_for_citizen_by_id(
            current_user.user_id, grievance_id
        )
        if row is None:
            raise ResourceNotFoundError("Grievance was not found.")

        eff_identity_protected = getattr(row, "effective_identity_protected", None) is True
        sensitive = bool(
            row.is_sensitive
            or row.identity_hiding
            or row.current_category_sensitive
            or row.current_category_identity_hiding
            or eff_identity_protected
        )
        eff_sla_days = int(getattr(row, "resolved_sla_days", row.sla_days))

        if sensitive:
            return CitizenAIResolutionGuidanceResponse(
                grievance_id=row.id,
                tracking_number=row.tracking_number,
                status=row.status,
                guidance_available=False,
                is_sensitive=True,
                suggested_resolution=None,
                department_name=row.department_name,
                expected_sla_days=eff_sla_days,
                agent_pipeline=(
                    CitizenAgentStepSummary(
                        agent_id="A02",
                        label="Policy & Privacy Gate",
                        status="PROTECTED",
                        summary=(
                            "Privacy-protected case routed directly to an authorized "
                            "senior officer; automated analysis skipped."
                        ),
                    ),
                ),
                advisory_note=(
                    "This grievance is protected under privacy policy and is handled directly "
                    "by an authorized officer."
                ),
            )

        reopening_count = 0
        resolution_cycle: int | None = None
        public_resolution_summary: str | None = None
        latest_feedback_decision: str | None = None
        if (
            self._feedback_repository is not None
            and self._feedback_repository.feedback_tables_present()
        ):
            latest_res = self._feedback_repository.get_latest_resolution_projection(row.id)
            if latest_res is not None:
                resolution_cycle = int(latest_res.resolution_cycle)
                public_resolution_summary = latest_res.public_resolution_summary
            reopening_count = self._feedback_repository.count_reopenings_for_grievance(row.id)
            latest_fb = self._feedback_repository.get_latest_feedback_for_grievance(row.id)
            if latest_fb is not None:
                latest_feedback_decision = latest_fb.decision

        raw_title = getattr(row, "title", None)
        raw_desc = getattr(row, "description", None)
        raw_loc = getattr(row, "location_description", None)
        raw_taluka = getattr(row, "taluka_name", None)
        raw_submitted_at = getattr(row, "submitted_at", None)
        raw_sla_due_at = getattr(row, "resolved_sla_due_at", getattr(row, "sla_due_at", None))
        raw_lang = getattr(row, "original_language", None) or current_user.preferred_language.value

        title_redacted = redact_text(str(raw_title)) if raw_title else None
        desc_redacted = redact_text(str(raw_desc)) if raw_desc else None
        loc_redacted = (redact_text(str(raw_loc)) or None) if raw_loc else None

        verified_case: dict[str, object] = {
            "grievance_id": str(row.id),
            "tracking_number": row.tracking_number,
            "category_id": row.category_id,
            "department_id": row.department_id,
            "department_name": row.department_name,
            "taluka_name": str(raw_taluka) if raw_taluka else None,
            "status": row.status,
            "priority": row.priority,
            "sla_days": eff_sla_days,
            "is_sensitive": False,
            "identity_hiding": False,
            "auto_resolution_allowed": bool(row.auto_resolution_allowed),
            "title": title_redacted,
            "description_redacted": desc_redacted,
            "location_description_redacted": loc_redacted,
            "resolution_cycle": resolution_cycle,
            "public_resolution_summary": public_resolution_summary,
            "reopening_count": reopening_count,
            "latest_feedback_decision": latest_feedback_decision,
        }
        if raw_submitted_at is not None and hasattr(raw_submitted_at, "isoformat"):
            verified_case["submitted_at"] = raw_submitted_at.isoformat()
        if raw_sla_due_at is not None and hasattr(raw_sla_due_at, "isoformat"):
            verified_case["sla_due_at"] = raw_sla_due_at.isoformat()

        cohort = self._load_prediction_cohort(category_id=row.category_id)
        scope = _derive_server_caller_scope(current_user, case_id=str(row.id))

        result = self._orchestrator.start_workflow_with_verified_case(
            track=WorkflowTrack.FULL_LIFECYCLE,
            caller_scope=scope,
            verified_case=verified_case,
            raw_text=str(desc_redacted or title_redacted or row.category_id),
            locale=str(raw_lang),
            title=title_redacted,
            category_id_hint=row.category_id,
            taluka_hint=str(raw_taluka) if raw_taluka else None,
            location_description=loc_redacted,
            prediction_cohort=cohort,
            top_k=3,
            days_window=14,
            requires_confirmation=False,
        )

        a01 = result.a01
        a02 = result.a02
        a03 = result.a03
        a04 = result.a04
        a05 = result.a05
        a06 = result.a06

        precedents_count = len(a03.results) if a03 is not None else 0
        related_active_count = len(a04.member_grievance_refs) if a04 is not None else 0
        is_recurring = bool(
            reopening_count > 0
            or (a04 is not None and (related_active_count > 0 or a04.review_recommendation == "SUPERVISOR_CLUSTER_REVIEW"))
            or str(row.category_id or "").strip().upper() == "C029"
        )

        on_time_pct: int | None = None
        if a05 is not None and a05.late_fraction is not None:
            on_time_pct = max(0, min(100, round((1.0 - float(a05.late_fraction)) * 100)))

        prediction_summary = (
            CitizenAIPredictionSummary(
                official_sla_days=eff_sla_days,
                predicted_resolution_days=a05.median_resolution_days,
                deadline_risk=a05.deadline_risk,
                risk_level=a05.risk_level,
                on_time_probability_pct=on_time_pct,
                historical_sample_size=a05.historical_sample_size,
                recommended_queue_lane=a05.recommended_queue_lane,
                escalation_recommended=a05.escalation_recommended,
                prediction_available=a05.prediction_available,
                prediction_reason=a05.prediction_reason,
            )
            if a05 is not None
            else None
        )

        # Build privacy-safe 6-agent execution pipeline summary (no internal IDs, rules, or other citizens' refs)
        pipeline: list[CitizenAgentStepSummary] = []
        if a01 is not None:
            lang_code = a01.preferred_language.value.upper()
            pipeline.append(
                CitizenAgentStepSummary(
                    agent_id="A01",
                    label="Multilingual Intake",
                    status="FALLBACK" if a01.fallback_used else "COMPLETED",
                    summary=f"Extracted structured issue details ({lang_code}); location context verified.",
                )
            )
        if a02 is not None:
            pipeline.append(
                CitizenAgentStepSummary(
                    agent_id="A02",
                    label="Policy & Routing",
                    status="COMPLETED",
                    summary=f"Routed to {a02.department_name or row.department_name} under active master policy (SLA {eff_sla_days} day(s)).",
                )
            )
        if a03 is not None:
            pipeline.append(
                CitizenAgentStepSummary(
                    agent_id="A03",
                    label="Historical Precedents",
                    status="ABSTAINED" if a03.abstained else "MATCHED",
                    summary=(
                        f"Matched {precedents_count} similar past grievance pattern(s) as reference."
                        if precedents_count > 0
                        else "No closely matching historical precedent above confidence threshold."
                    ),
                )
            )
        if a04 is not None:
            pipeline.append(
                CitizenAgentStepSummary(
                    agent_id="A04",
                    label="Area Recurrence Scan",
                    status="RECURRING" if is_recurring else ("UNAVAILABLE" if not a04.backend_available else "CLEAR"),
                    summary=(
                        f"Detected {related_active_count} related active report(s) in this area; flagged for root-cause inspection."
                        if related_active_count > 0
                        else (
                            f"Case reopened {reopening_count} time(s); root-cause inspection prioritized."
                            if reopening_count > 0
                            else "No active duplicate cluster detected in the recent 14-day window."
                        )
                    ),
                )
            )
        if a05 is not None:
            pred_desc = (
                f"Predicted ~{a05.median_resolution_days:.1f} day(s) ({a05.risk_level or 'ASSESSED'} risk; {a05.historical_sample_size} sample(s))."
                if a05.prediction_available and a05.median_resolution_days is not None
                else f"Official SLA target {eff_sla_days} day(s); queue lane {a05.recommended_queue_lane.replace('_', ' ')}."
            )
            pipeline.append(
                CitizenAgentStepSummary(
                    agent_id="A05",
                    label="SLA & Prediction",
                    status="ESCALATED" if a05.escalation_recommended else "ASSESSED",
                    summary=pred_desc,
                )
            )
        if a06 is not None:
            mode_label = "Gemini-grounded" if a06.synthesis_mode == "LLM_GROUNDED" else "policy-grounded"
            pipeline.append(
                CitizenAgentStepSummary(
                    agent_id="A06",
                    label="Resolution Synthesis",
                    status="READY",
                    summary=f"Generated {len(a06.resolution_steps)} actionable step(s) ({mode_label}); officer verification required.",
                )
            )

        import re as _re

        raw_citizen_summary = (
            _re.sub(
                r"\s*Grounded in precedents:[^.]*\.",
                "",
                a06.proposed_action_redacted,
            ).strip()
            if a06 is not None
            else ""
        )
        safe_suggested = redact_text(raw_citizen_summary)[:400] or None if raw_citizen_summary else None
        return CitizenAIResolutionGuidanceResponse(
            grievance_id=row.id,
            tracking_number=row.tracking_number,
            status=row.status,
            guidance_available=bool(a06 is not None and (safe_suggested or a06.resolution_steps)),
            is_sensitive=False,
            suggested_resolution=safe_suggested,
            problem_assessment=a06.problem_assessment if a06 is not None else None,
            resolution_steps=a06.resolution_steps if a06 is not None else (),
            citizen_next_steps=a06.citizen_next_steps if a06 is not None else (),
            preventive_measures=a06.preventive_measures if a06 is not None else (),
            estimated_timeline_note=a06.estimated_timeline_note if a06 is not None else None,
            synthesis_mode=(
                a06.synthesis_mode if a06 is not None else "DETERMINISTIC_PLAYBOOK"
            ),
            prediction=prediction_summary,
            historical_precedents_used=precedents_count,
            is_recurring_area_issue=is_recurring,
            related_active_cases_count=related_active_count,
            agent_pipeline=tuple(pipeline),
            department_name=row.department_name,
            expected_sla_days=eff_sla_days,
            advisory_note=(
                "Synthesized by Nyay Saathi's 6-agent AI pipeline (A01-A06) using active policy, "
                "historical precedents, recurrence checks, and SLA prediction. Final resolution is "
                "verified by the assigned officer, and your confirm/dispute rights remain preserved."
            ),
        )


@contextmanager
def _readonly_session(session_factory: Callable[[], Session]):
    session = session_factory()
    try:
        conn = session.connection()
        conn.execute(text("SET TRANSACTION READ ONLY"))
        yield session
    except BaseException:
        session.rollback()
        raise
    finally:
        session.close()


def execute_citizen_intake_released(
    current_user: AuthenticatedUserContext,
    payload: AIIntakeAnalyzeRequest,
    *,
    llm_client: StructuredLLMClient,
    session_factory: Callable[[], Session] | None = None,
    embedding_model_version: str | None = None,
    embedder: object | None = None,
    checkpointer: BaseCheckpointSaver | None = None,
    audit_service: AIAuditServiceProtocol | None = None,
    observability: AIObservabilityPort | None = None,
) -> CitizenAIIntakeResponse:
    """Execute intake with DB sessions closed before Ollama/embedding work (`5D`/`FIX-07`) and live ports attached."""
    factory = session_factory or get_session_factory()
    active_audit = audit_service if audit_service is not None else NoOpAIAuditService()
    active_obs = observability if observability is not None else NoOpObservabilityAdapter()

    # Phase 1: Snapshot master catalogue quickly and release DB session BEFORE Ollama HTTP latency.
    with _readonly_session(factory) as snap_session:
        master_snapshot = build_snapshot_master_from_repos(
            CategoryRepository(snap_session),
            DepartmentRepository(snap_session),
            TalukaRepository(snap_session),
        )

    # Phase 1.5: Start logical AI_SYSTEM audit run in a short write tx & close BEFORE Ollama/E5!
    scope = _derive_server_caller_scope(current_user)
    thread_id = uuid.uuid4().hex
    logical_trace_id = sanitize_trace_id(scope.trace_id)
    run_rec = (
        active_audit.start_run(
            trace_id=logical_trace_id,
            initiating_role=scope.role,
            workflow_track=WorkflowTrack.INTAKE_DRAFT.value,
            logical_run_key=thread_id,
            grievance_id=None,
            orchestration_version=ORCHESTRATION_VERSION,
            policy_version=POLICY_VERSION,
        )
        if active_audit.enabled
        else None
    )
    audit_run_id = run_rec.id if run_rec is not None else None
    trace_handle = active_obs.start_trace(
        trace_id=logical_trace_id,
        workflow_track=WorkflowTrack.INTAKE_DRAFT.value,
        initiating_role=scope.role,
        logical_run_key=thread_id,
        grievance_id=None,
        orchestration_version=ORCHESTRATION_VERSION,
        policy_version=POLICY_VERSION,
    )
    segment_started = time.monotonic()

    try:
        # Phase 2: Resolve incident location precedence (explicit > device suggestion; never overwrite
        # explicit invalid input with GPS or residential profile) & run Agent A01 with zero DB open.
        loc_decision = resolve_incident_location_suggestion(
            saved_residential_taluka=current_user.taluka_name,
            explicit_incident_taluka=payload.taluka_hint,
            device_suggested_taluka=payload.suggested_device_taluka,
            supported_talukas=master_snapshot.list_taluka_names(),
        )
        effective_taluka_hint = (
            payload.taluka_hint
            if loc_decision.explicit_incident_invalid
            else loc_decision.suggested_incident_taluka
        )
        a01_state = prepare_initial_checkpoint_state(
            trace_id=logical_trace_id,
            logical_trace_id=logical_trace_id,
            audit_run_id=str(audit_run_id) if audit_run_id is not None else None,
            track_value=WorkflowTrack.INTAKE_DRAFT.value,
            caller_scope_dump=scope.model_dump(mode="json"),
            master_port=master_snapshot,
            raw_text=payload.raw_text,
            locale=payload.locale.value if payload.locale is not None else None,
            title=payload.title,
            category_id_hint=payload.category_id_hint,
            taluka_hint=effective_taluka_hint,
            location_description=payload.location_description,
            survival_risk_hint=payload.survival_risk_hint,
            top_k=payload.top_k,
            days_window=14,
            requires_confirmation=True,
        )
        a01_result = run_a01_intake(
            a01_state,  # type: ignore[arg-type]
            master_port=master_snapshot,
            llm_client=llm_client,
        )
        extracted = a01_result["a01"]
        initial_a01_trace = list(a01_result.get("trace") or ())
        initial_llm_metrics = a01_result.get("a01_preextracted_llm_metrics")

        # Phase 2.5 (FIX-07): Compute E5 query vector outside any DB transaction so slow model init/encoding
        # never holds a PostgreSQL connection.
        embedder_kwargs = (
            {"model_version": embedding_model_version}
            if embedding_model_version
            else {}
        )
        active_embedder = (
            embedder
            if embedder is not None
            else get_shared_e5_embedder(**embedder_kwargs)
        )
        precomputed_query_text = redact_text(
            extracted.get("description_redacted") or a01_state["raw_text"]
        )
        precomputed_keys: set[str] = set()
        if precomputed_query_text:
            precomputed_keys.add(precomputed_query_text)
            try:
                precomputed_keys.add(sanitize_grievance_text(precomputed_query_text))
            except ValueError:
                pass
        cached_vector: list[float] | None = None
        embed_attempted = False
        embed_error: Exception | None = None
        if precomputed_query_text:
            embed_fn = getattr(active_embedder, "embed_query", None)
            if callable(embed_fn):
                embed_attempted = True
                try:
                    cached_vector = list(embed_fn(precomputed_query_text, sanitize=True))
                except Exception as exc:
                    cached_vector = None
                    embed_error = exc

        class _PrecomputedQueryEmbedder:
            def embed_query(self, text_value: str, *, sanitize: bool = True):
                if text_value in precomputed_keys:
                    if cached_vector is not None:
                        return cached_vector
                    if embed_attempted and embed_error is not None:
                        raise embed_error
                return active_embedder.embed_query(text_value, sanitize=sanitize)  # type: ignore[attr-defined]

        # Phase 3: Open fresh short-lived read-only DB session for live A02 master recheck + A03/A04 search.
        with _readonly_session(factory) as live_session:
            live_master = RepositoryPolicyMasterAdapter(
                CategoryRepository(live_session),
                DepartmentRepository(live_session),
                TalukaRepository(live_session),
            )
            retrieval_port = PgVectorRetrievalSearchAdapter(
                HistoricalEmbeddingService(HistoricalEmbeddingRepository(live_session)),
                history_repository=HistoricalGrievanceRepository(live_session),
                embedder=_PrecomputedQueryEmbedder(),  # type: ignore[arg-type]
                **embedder_kwargs,
            )
            incident_port = GrievanceIncidentSearchAdapter(
                GrievanceRepository(live_session)
            )
            resolved_cp = checkpointer if checkpointer is not None else get_postgres_checkpointer()
            orchestrator = NyaySaathiOrchestrator(
                master_port=live_master,
                llm_client=None,  # Already extracted above; A01 deterministically revalidates without a 2nd LLM call!
                retrieval_port=retrieval_port,
                incident_port=incident_port,
                checkpointer=resolved_cp,
                audit_service=active_audit,
                observability=active_obs,
            )
            config = {"configurable": {"thread_id": thread_id}}
            initial_state = prepare_initial_checkpoint_state(
                trace_id=logical_trace_id,
                logical_trace_id=logical_trace_id,
                audit_run_id=str(audit_run_id) if audit_run_id is not None else None,
                track_value=WorkflowTrack.INTAKE_DRAFT.value,
                caller_scope_dump=scope.model_dump(mode="json"),
                master_port=live_master,
                raw_text=str(extracted.get("description_redacted") or a01_state["raw_text"]),
                locale=payload.locale.value if payload.locale is not None else None,
                title=extracted.get("title"),
                category_id_hint=extracted.get("category_id") or a01_state.get("category_id_hint"),
                taluka_hint=extracted.get("taluka_name") or a01_state.get("taluka_hint"),
                location_description=extracted.get("location_description_redacted"),
                survival_risk_hint=payload.survival_risk_hint,
                top_k=payload.top_k,
                days_window=14,
                requires_confirmation=True,
            )
            # FIX-01: Preserve initial A01 LLM extraction trace, metrics, & E02 security assessment
            # while marking graph-side A01 as revalidation.
            initial_state["a01"] = extracted
            initial_state["a01_already_extracted"] = True
            initial_state["a01_preextracted_llm_metrics"] = initial_llm_metrics
            initial_state["security_assessment"] = a01_result.get("security_assessment")
            initial_state["trace"] = initial_a01_trace
            initial_state["category_hint_invalid"] = bool(a01_state.get("category_hint_invalid", False))
            initial_state["taluka_hint_invalid"] = bool(a01_state.get("taluka_hint_invalid", False))
            initial_state["risk_conflict_detected"] = bool(a01_result.get("risk_conflict_detected", False))
            initial_state["survival_risk_detected"] = bool(
                a01_result.get("risk_conflict_detected", False)
                or extracted.get("survival_risk_signal") is True
                or payload.survival_risk_hint is True
            )
            output = orchestrator._graph.invoke(initial_state, config=config)
            run_result = orchestrator._to_result(thread_id=thread_id, raw_output=output)

        # Phase 4: Persist mandatory AI_SYSTEM audit events in short write tx AFTER live_session closed,
        # and close fail-open Langfuse observations BEFORE returning to confirmation wait!
        orchestrator.finalize_segment_telemetry(
            audit_run_id=audit_run_id,
            trace_handle=trace_handle,
            raw_output=output,
            result=run_result,
            prev_trace_count=0,
            segment_started_monotonic=segment_started,
        )
        return _project_citizen_response(run_result)
    except Exception as exc:
        err_code = sanitize_reason_code(type(exc).__name__) or "INTAKE_WORKFLOW_ERROR"
        elapsed_ms = max(0, int((time.monotonic() - segment_started) * 1000))
        if active_audit.enabled and audit_run_id is not None:
            try:
                active_audit.fail_run(
                    run_id=audit_run_id,
                    event_key=f"lifecycle:fail:{err_code}",
                    reason_code=err_code,
                    duration_ms=elapsed_ms,
                )
            except Exception:
                pass
        active_obs.record_failure(trace_handle, reason_code=err_code)
        active_obs.finish_trace(
            trace_handle,
            status="FAILED",
            submission_ready=False,
            human_review_required=True,
            reason_code=err_code,
        )
        raise
