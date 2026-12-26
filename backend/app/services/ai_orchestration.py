"""Application service bridging FastAPI auth/repositories with LangGraph A01-A06."""

from __future__ import annotations

import threading
from typing import Literal
import uuid

from langgraph.checkpoint.memory import MemorySaver

from ..core.exceptions import AuthorizationError
from ..intelligence.llm.base import StructuredLLMClient
from ..intelligence.orchestration import (
    AgentId,
    CallerScope,
    IncidentSearchPort,
    NyaySaathiOrchestrator,
    OrchestrationRunResult,
    PolicyMasterPort,
    RetrievalSearchPort,
    WorkflowTrack,
)
from ..schemas.ai import (
    AICopilotAnalyzeRequest,
    AIIntakeAnalyzeRequest,
    AIIntakeConfirmRequest,
    AIOrchestrationResponse,
)
from ..schemas.auth import AuthenticatedUserContext
from ..schemas.identity import DepartmentRole, PlatformRole

_CHECKPOINTER_LOCK = threading.Lock()
_SHARED_CHECKPOINTER: MemorySaver | None = None


def get_shared_ai_checkpointer() -> MemorySaver:
    """Return process-scoped LangGraph checkpointer shared across analyze/confirm calls."""
    global _SHARED_CHECKPOINTER
    with _CHECKPOINTER_LOCK:
        if _SHARED_CHECKPOINTER is None:
            _SHARED_CHECKPOINTER = MemorySaver()
        return _SHARED_CHECKPOINTER


def reset_shared_ai_checkpointer() -> None:
    """Reset the shared LangGraph checkpointer (intended strictly for test isolation)."""
    global _SHARED_CHECKPOINTER
    with _CHECKPOINTER_LOCK:
        _SHARED_CHECKPOINTER = None


def _derive_server_caller_scope(
    current_user: AuthenticatedUserContext,
    *,
    case_id: str | None = None,
) -> CallerScope:
    """Construct an authoritative CallerScope strictly from verified user claims."""
    trace_id = f"trace-{uuid.uuid4().hex[:16]}"
    if current_user.platform_role == PlatformRole.CITIZEN:
        return CallerScope(
            caller_id=str(current_user.user_id),
            role="CITIZEN",
            agent_id=AgentId.A01,
            allowed_departments=(),
            allowed_talukas=(),
            include_sensitive=False,
            case_id=case_id,
            trace_id=trace_id,
        )

    dept_ids = tuple(sorted(current_user.department_ids()))
    if current_user.platform_role == PlatformRole.ADMIN:
        return CallerScope(
            caller_id=str(current_user.user_id),
            role="ADMIN",
            agent_id=AgentId.A02,
            allowed_departments=dept_ids,
            allowed_talukas=(),
            include_sensitive=False,
            case_id=case_id,
            trace_id=trace_id,
        )

    has_supervisor = any(
        m.department_role == DepartmentRole.SUPERVISOR
        for m in current_user.department_memberships
    )
    derived_role: Literal["SUPERVISOR", "OFFICER"] = (
        "SUPERVISOR" if has_supervisor else "OFFICER"
    )
    if not dept_ids:
        raise AuthorizationError("Active staff department membership is required.")
    return CallerScope(
        caller_id=str(current_user.user_id),
        role=derived_role,
        agent_id=AgentId.A02,
        allowed_departments=dept_ids,
        allowed_talukas=(),
        include_sensitive=False,
        case_id=case_id,
        trace_id=trace_id,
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
    """Service coordinating authenticated V9 LangGraph multi-agent runs."""

    def __init__(
        self,
        *,
        master_port: PolicyMasterPort,
        llm_client: StructuredLLMClient | None = None,
        retrieval_port: RetrievalSearchPort | None = None,
        incident_port: IncidentSearchPort | None = None,
        checkpointer: MemorySaver | None = None,
    ) -> None:
        self._orchestrator = NyaySaathiOrchestrator(
            master_port=master_port,
            llm_client=llm_client,
            retrieval_port=retrieval_port,
            incident_port=incident_port,
            checkpointer=checkpointer if checkpointer is not None else get_shared_ai_checkpointer(),
        )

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
        return _to_response(result)

    def confirm_citizen_intake(
        self,
        current_user: AuthenticatedUserContext,
        *,
        thread_id: str,
        payload: AIIntakeConfirmRequest,
    ) -> AIOrchestrationResponse:
        if current_user.platform_role != PlatformRole.CITIZEN:
            raise AuthorizationError("Only active citizens can confirm citizen intake drafts.")
        clarifications = (
            payload.clarifications.model_dump(exclude_none=True)
            if payload.clarifications is not None
            else None
        )
        if clarifications and "locale" in clarifications and hasattr(clarifications["locale"], "value"):
            clarifications["locale"] = clarifications["locale"].value
        result = self._orchestrator.resume_confirmation(
            thread_id=thread_id,
            caller_id=str(current_user.user_id),
            confirmed=payload.confirmed,
            clarifications=clarifications,
        )
        return _to_response(result)

    def analyze_staff_copilot(
        self,
        current_user: AuthenticatedUserContext,
        payload: AICopilotAnalyzeRequest,
    ) -> AIOrchestrationResponse:
        if current_user.platform_role == PlatformRole.CITIZEN:
            raise AuthorizationError("Staff copilot workflows are restricted to staff or administrators.")
        scope = _derive_server_caller_scope(
            current_user,
            case_id=payload.existing_grievance_id,
        )
        result = self._orchestrator.start_workflow(
            track=payload.track,
            caller_scope=scope,
            raw_text=payload.raw_text,
            locale=payload.locale.value if payload.locale is not None else None,
            category_id_hint=payload.category_id,
            taluka_hint=payload.taluka_name,
            survival_risk_hint=payload.survival_risk_hint,
            existing_grievance_id=payload.existing_grievance_id,
            existing_status=payload.existing_status,
            submitted_at=payload.submitted_at,
            sla_due_at=payload.sla_due_at,
            proposed_resolution_summary=payload.proposed_resolution_summary,
            top_k=payload.top_k,
            days_window=payload.days_window,
            requires_confirmation=False,
        )
        return _to_response(result)
