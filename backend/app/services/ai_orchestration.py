"""Application service bridging FastAPI auth/repositories with LangGraph A01-A06."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager, contextmanager
from typing import Literal
import uuid

from langgraph.checkpoint.base import BaseCheckpointSaver
from sqlalchemy import text
from sqlalchemy.orm import Session

from ..core.exceptions import AuthorizationError, DatabaseNotConfiguredError
from ..database.session import get_session_factory
from ..intelligence.agents.a01_intake import run_a01_intake
from ..intelligence.llm.base import StructuredLLMClient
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
from ..intelligence.orchestration.redaction import redact_text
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
)
from ..schemas.auth import AuthenticatedUserContext
from ..schemas.identity import PlatformRole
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


def _project_citizen_response(result: OrchestrationRunResult) -> AIOrchestrationResponse:
    """Redact peer-grievance references and cluster IDs before returning to a citizen caller."""
    a04_safe = (
        result.a04.model_copy(
            update={
                "candidate_incident_id": None,
                "member_grievance_refs": (),
                "review_recommendation": "NONE",
            }
        )
        if result.a04 is not None
        else None
    )
    trace_safe = tuple(
        entry.model_copy(update={"evidence_refs": ()})
        if entry.agent_id == AgentId.A04
        else entry
        for entry in result.trace
    )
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
        a04=a04_safe,
        a05=result.a05,
        a06=result.a06,
        trace=trace_safe,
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
        checkpointer: BaseCheckpointSaver | None = None,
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
        self._orchestrator = NyaySaathiOrchestrator(
            master_port=master_port,
            llm_client=llm_client,
            retrieval_port=retrieval_port,
            incident_port=incident_port,
            checkpointer=resolved_checkpointer,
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

        sensitive = bool(
            row.is_sensitive
            or row.identity_hiding
            or row.current_category_sensitive
            or row.current_category_identity_hiding
        )
        return {
            "grievance_id": str(row.id),
            "tracking_number": row.tracking_number,
            "category_id": row.category_id,
            "department_id": row.department_id,
            "department_name": row.department_name,
            "taluka_name": row.taluka_name,
            "status": row.status,
            "priority": row.priority,
            "sla_days": int(row.sla_days),
            "submitted_at": row.submitted_at.isoformat(),
            "sla_due_at": row.sla_due_at.isoformat(),
            "is_sensitive": bool(row.is_sensitive or row.current_category_sensitive),
            "identity_hiding": bool(row.identity_hiding or row.current_category_identity_hiding),
            "description_redacted": (
                "Protected sensitive grievance content redacted."
                if sensitive
                else redact_text(f"{row.title}. {row.description}")
            ),
            "assigned_officer_membership_id": assigned_officer_membership_id,
            "resolution_cycle": resolution_cycle,
            "public_resolution_summary": public_resolution_summary,
            "reopening_count": reopening_count,
            "latest_feedback_decision": latest_feedback_decision,
        }

    def analyze_citizen_intake(
        self,
        current_user: AuthenticatedUserContext,
        payload: AIIntakeAnalyzeRequest,
    ) -> AIOrchestrationResponse:
        if current_user.platform_role != PlatformRole.CITIZEN:
            raise AuthorizationError("Only active citizens can start citizen intake drafts.")
        scope = _derive_server_caller_scope(current_user)
        result = self._orchestrator.start_workflow(
            track=WorkflowTrack.INTAKE_DRAFT,
            caller_scope=scope,
            raw_text=payload.raw_text,
            locale=payload.locale.value if payload.locale is not None else None,
            title=payload.title,
            category_id_hint=payload.category_id_hint,
            taluka_hint=payload.taluka_hint,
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
    ) -> AIOrchestrationResponse:
        if not current_user.is_active:
            raise AuthorizationError("Deactivated users cannot resume citizen intake workflows.")
        if current_user.platform_role != PlatformRole.CITIZEN:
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
            raise AuthorizationError("Staff copilot workflows are restricted to staff or administrators.")
        scope = _derive_server_caller_scope(
            current_user,
            case_id=str(payload.existing_grievance_id) if payload.existing_grievance_id else None,
        )

        if payload.existing_grievance_id is not None:
            verified_case = self._load_verified_case(
                current_user, payload.existing_grievance_id
            )
            result = self._orchestrator.start_workflow_with_verified_case(
                track=payload.track,
                caller_scope=scope,
                verified_case=verified_case,
                raw_text=str(verified_case.get("description_redacted") or payload.raw_text),
                locale=payload.locale.value if payload.locale is not None else None,
                survival_risk_hint=payload.survival_risk_hint,
                proposed_resolution_summary=payload.proposed_resolution_summary,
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
            raise AuthorizationError(
                "Caller is not authorized for the requested category's department."
            )

        result = self._orchestrator.start_workflow(
            track=payload.track,
            caller_scope=scope,
            raw_text=payload.raw_text,
            locale=payload.locale.value if payload.locale is not None else None,
            category_id_hint=category.category_id,
            taluka_hint=payload.taluka_name,
            survival_risk_hint=payload.survival_risk_hint,
            proposed_resolution_summary=payload.proposed_resolution_summary,
            top_k=payload.top_k,
            days_window=payload.days_window,
            requires_confirmation=False,
        )
        return _to_response(result)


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
) -> AIOrchestrationResponse:
    """Execute intake with DB sessions closed before Ollama inference (`5D`) and live ports attached."""
    factory = session_factory or get_session_factory()

    # Phase 1: Snapshot master catalogue quickly and release DB session BEFORE Ollama HTTP latency.
    with _readonly_session(factory) as snap_session:
        master_snapshot = build_snapshot_master_from_repos(
            CategoryRepository(snap_session),
            DepartmentRepository(snap_session),
            TalukaRepository(snap_session),
        )

    # Phase 2: Run Agent A01 (LLM extraction) with zero DB connections held open.
    scope = _derive_server_caller_scope(current_user)
    raw_text_redacted = redact_text(payload.raw_text)
    title_redacted = redact_text(payload.title) or None if payload.title else None
    loc_redacted = redact_text(payload.location_description) or None if payload.location_description else None
    a01_state = {
        "trace_id": scope.trace_id,
        "track": WorkflowTrack.INTAKE_DRAFT.value,
        "caller_scope": scope.model_dump(mode="json"),
        "raw_text": raw_text_redacted,
        "locale": payload.locale.value if payload.locale is not None else None,
        "title": title_redacted,
        "category_id_hint": payload.category_id_hint,
        "taluka_hint": payload.taluka_hint,
        "location_description": loc_redacted,
        "survival_risk_hint": payload.survival_risk_hint,
        "requires_confirmation": True,
        "trace": [],
    }
    a01_result = run_a01_intake(
        a01_state,  # type: ignore[arg-type]
        master_port=master_snapshot,
        llm_client=llm_client,
    )
    extracted = a01_result["a01"]

    # Phase 3: Open fresh short-lived read-only DB session for live A02 master recheck + A03/A04 search.
    with _readonly_session(factory) as live_session:
        live_master = RepositoryPolicyMasterAdapter(
            CategoryRepository(live_session),
            DepartmentRepository(live_session),
            TalukaRepository(live_session),
        )
        embedder_kwargs = (
            {"model_version": embedding_model_version}
            if embedding_model_version
            else {}
        )
        retrieval_port = PgVectorRetrievalSearchAdapter(
            HistoricalEmbeddingService(HistoricalEmbeddingRepository(live_session)),
            history_repository=HistoricalGrievanceRepository(live_session),
            embedder=embedder if embedder is not None else get_shared_e5_embedder(**embedder_kwargs),
            **embedder_kwargs,
        )
        incident_port = GrievanceIncidentSearchAdapter(
            GrievanceRepository(live_session)
        )
        resolved_cp = checkpointer if checkpointer is not None else get_postgres_checkpointer()
        orchestrator = NyaySaathiOrchestrator(
            master_port=live_master,
            llm_client=None,  # Already extracted above; A01 merges/preserves extracted fields deterministically!
            retrieval_port=retrieval_port,
            incident_port=incident_port,
            checkpointer=resolved_cp,
        )
        # Seed pre-extracted A01 state + preserve confidence & model metadata into checkpointed workflow
        thread_id = uuid.uuid4().hex
        config = {"configurable": {"thread_id": thread_id}}
        initial_state = {
            **a01_state,
            "raw_text": extracted.get("description_redacted") or payload.raw_text,
            "title": extracted.get("title") or payload.title,
            "category_id_hint": extracted.get("category_id") or payload.category_id_hint,
            "taluka_hint": extracted.get("taluka_name") or payload.taluka_hint,
            "location_description": extracted.get("location_description_redacted") or payload.location_description,
            "survival_risk_hint": payload.survival_risk_hint,
            "a01": extracted,
            "risk_conflict_detected": bool(a01_result.get("risk_conflict_detected", False)),
            "top_k": payload.top_k,
            "days_window": 14,
            "allow_risk_downgrade": False,
        }
        output = orchestrator._graph.invoke(initial_state, config=config)
        run_result = orchestrator._to_result(thread_id=thread_id, raw_output=output)
        return _project_citizen_response(run_result)
