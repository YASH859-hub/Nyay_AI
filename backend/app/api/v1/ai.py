"""Authenticated V9 LangGraph multi-agent orchestration endpoints."""

from __future__ import annotations

from collections.abc import Callable
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Response
from sqlalchemy.orm import Session

from ...core.config import get_settings
from ...intelligence.llm import build_llm_client
from ...intelligence.orchestration import (
    GrievanceIncidentSearchAdapter,
    PgVectorRetrievalSearchAdapter,
    RepositoryPolicyMasterAdapter,
    get_postgres_checkpointer,
    get_shared_e5_embedder,
)
from ...repositories import (
    CategoryRepository,
    DepartmentRepository,
    GrievanceFeedbackRepository,
    GrievanceRepository,
    GrievanceWorkflowRepository,
    HistoricalGrievanceRepository,
    TalukaRepository,
)
from ...repositories.embedding import HistoricalEmbeddingRepository
from ...schemas.ai import (
    AICopilotAnalyzeRequest,
    AIIntakeAnalyzeRequest,
    AIIntakeConfirmRequest,
    AIOrchestrationResponse,
)
from ...schemas.api import ApiErrorResponse
from ...schemas.auth import AuthenticatedUserContext
from ...schemas.identity import PlatformRole
from ...services.ai_orchestration import (
    AIOrchestrationService,
    execute_citizen_intake_released,
)
from ...services.embedding import HistoricalEmbeddingService
from ..auth_dependencies import require_citizen, require_staff
from ..dependencies import (
    get_reference_db,
    reject_detail_query,
    set_private_cache_headers,
)

router = APIRouter(prefix="/ai", tags=["AI Orchestration"])


def get_ai_orchestration_service(
    session: Annotated[Session, Depends(get_reference_db)],
) -> AIOrchestrationService:
    """Build live PostgreSQL + pgvector + PostgresSaver orchestration service."""
    settings = get_settings()
    master_port = RepositoryPolicyMasterAdapter(
        CategoryRepository(session),
        DepartmentRepository(session),
        TalukaRepository(session),
    )
    retrieval_port = PgVectorRetrievalSearchAdapter(
        HistoricalEmbeddingService(HistoricalEmbeddingRepository(session)),
        history_repository=HistoricalGrievanceRepository(session),
        embedder=get_shared_e5_embedder(model_version=settings.embedding_model_version),
        model_version=settings.embedding_model_version,
    )
    grievance_repo = GrievanceRepository(session)
    incident_port = GrievanceIncidentSearchAdapter(grievance_repo)
    llm_client = build_llm_client(settings)
    checkpointer = get_postgres_checkpointer(settings)

    return AIOrchestrationService(
        master_port=master_port,
        llm_client=llm_client,
        retrieval_port=retrieval_port,
        incident_port=incident_port,
        grievance_repository=grievance_repo,
        workflow_repository=GrievanceWorkflowRepository(session),
        feedback_repository=GrievanceFeedbackRepository(session),
        checkpointer=checkpointer,
    )


def get_citizen_intake_runner() -> Callable[[AuthenticatedUserContext, AIIntakeAnalyzeRequest], AIOrchestrationResponse]:
    """Dependency executing citizen intake while closing DB connections prior to Ollama calls."""

    def _run(
        current_user: AuthenticatedUserContext,
        payload: AIIntakeAnalyzeRequest,
    ) -> AIOrchestrationResponse:
        if current_user.platform_role != PlatformRole.CITIZEN:
            from ...core.exceptions import AuthorizationError

            raise AuthorizationError("Only active citizens can start citizen intake drafts.")
        settings = get_settings()
        llm_client = build_llm_client(settings)
        return execute_citizen_intake_released(
            current_user,
            payload,
            llm_client=llm_client,
            embedding_model_version=settings.embedding_model_version,
            checkpointer=get_postgres_checkpointer(settings),
        )

    return _run


@router.post(
    "/intake/analyze",
    response_model=AIOrchestrationResponse,
    responses={
        401: {"model": ApiErrorResponse},
        403: {"model": ApiErrorResponse},
        422: {"model": ApiErrorResponse},
        503: {"model": ApiErrorResponse},
    },
    summary="Run LangGraph citizen intake pipeline (A01-A04) up to confirmation interrupt",
    operation_id="analyzeCitizenIntake",
)
def analyze_citizen_intake(
    payload: AIIntakeAnalyzeRequest,
    response: Response,
    _: Annotated[None, Depends(reject_detail_query)],
    current_user: Annotated[AuthenticatedUserContext, Depends(require_citizen)],
    runner: Annotated[
        Callable[[AuthenticatedUserContext, AIIntakeAnalyzeRequest], AIOrchestrationResponse],
        Depends(get_citizen_intake_runner),
    ],
) -> AIOrchestrationResponse:
    set_private_cache_headers(response)
    return runner(current_user, payload)


@router.post(
    "/intake/{thread_id}/confirm",
    response_model=AIOrchestrationResponse,
    responses={
        401: {"model": ApiErrorResponse},
        403: {"model": ApiErrorResponse},
        404: {"model": ApiErrorResponse},
        422: {"model": ApiErrorResponse},
        503: {"model": ApiErrorResponse},
    },
    summary="Resume checkpointed LangGraph citizen intake confirmation gate",
    operation_id="confirmCitizenIntake",
)
def confirm_citizen_intake(
    thread_id: Annotated[str, Path(min_length=8, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")],
    payload: AIIntakeConfirmRequest,
    response: Response,
    _: Annotated[None, Depends(reject_detail_query)],
    current_user: Annotated[AuthenticatedUserContext, Depends(require_citizen)],
    service: Annotated[AIOrchestrationService, Depends(get_ai_orchestration_service)],
) -> AIOrchestrationResponse:
    set_private_cache_headers(response)
    return service.confirm_citizen_intake(
        current_user,
        thread_id=thread_id,
        payload=payload,
    )


@router.post(
    "/copilot/analyze",
    response_model=AIOrchestrationResponse,
    responses={
        401: {"model": ApiErrorResponse},
        403: {"model": ApiErrorResponse},
        404: {"model": ApiErrorResponse},
        422: {"model": ApiErrorResponse},
        503: {"model": ApiErrorResponse},
    },
    summary="Run staff/supervisor LangGraph copilot track (A02-A06)",
    operation_id="analyzeStaffCopilot",
)
def analyze_staff_copilot(
    payload: AICopilotAnalyzeRequest,
    response: Response,
    _: Annotated[None, Depends(reject_detail_query)],
    current_user: Annotated[AuthenticatedUserContext, Depends(require_staff)],
    service: Annotated[AIOrchestrationService, Depends(get_ai_orchestration_service)],
) -> AIOrchestrationResponse:
    set_private_cache_headers(response)
    return service.analyze_staff_copilot(current_user, payload)
