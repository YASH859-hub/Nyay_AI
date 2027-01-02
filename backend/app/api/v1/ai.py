"""Authenticated V9 LangGraph multi-agent orchestration endpoints."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Annotated
from uuid import UUID

import anyio
from fastapi import APIRouter, Depends, File, Form, Path, Response, UploadFile
import httpx
from sqlalchemy.orm import Session

from ...core.config import get_settings
from ...intelligence.llm import build_llm_client
from ...intelligence.llm.base import StructuredLLMClient
from ...intelligence.observability import get_observability_adapter
from ...intelligence.orchestration import (
    GrievanceIncidentSearchAdapter,
    PgVectorRetrievalSearchAdapter,
    RepositoryPolicyMasterAdapter,
    build_e5_embedder,
    get_postgres_checkpointer,
)
from ...intelligence.orchestration.redaction import redact_text
from ...intelligence.speech.input_handler import prepare_input
from ...intelligence.speech.resolution_translation import (
    detect_summary_language,
    translate_resolution_for_playback,
)
from ...intelligence.speech.sarvam_client import MAX_BYTES as SPEECH_MAX_BYTES
from ...intelligence.speech.sarvam_tts import (
    LANGUAGE_TO_LOCALE as TTS_LANGUAGE_TO_LOCALE,
    SAFE_UI_MESSAGES,
    TTSUnavailable,
    build_draft_summary_text,
    build_submission_confirmation_text,
    synthesize_speech,
    text_matches_tts_language,
)
from ...intelligence.speech.title_generator import generate_title_from_transcript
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
    AISpeechSynthesizeRequest,
    AISpeechSynthesizeResponse,
    AISpeechTranscribeResponse,
    CitizenAIIntakeResponse,
    CitizenAIResolutionGuidanceResponse,
    CitizenResolutionSpeechTextResponse,
)
from ...schemas.api import ApiErrorResponse
from ...schemas.auth import AuthenticatedUserContext
from ...schemas.identity import PlatformRole, PreferredLanguage
from ...services.ai_audit import build_ai_audit_service
from ...services.ai_orchestration import (
    AIOrchestrationService,
    execute_citizen_intake_released,
)
from ...services.embedding import HistoricalEmbeddingService
from ...services.exceptions import ResourceNotFoundError, ServiceValidationError
from ..auth_dependencies import require_citizen_released, require_staff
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
    history_repo = HistoricalGrievanceRepository(session)
    retrieval_port = PgVectorRetrievalSearchAdapter(
        HistoricalEmbeddingService(HistoricalEmbeddingRepository(session)),
        history_repository=history_repo,
        embedder=build_e5_embedder(settings),
        model_version=settings.embedding_model_version,
    )
    grievance_repo = GrievanceRepository(session)
    incident_port = GrievanceIncidentSearchAdapter(grievance_repo)
    llm_client = build_llm_client(settings)
    checkpointer = get_postgres_checkpointer(settings)
    audit_service = build_ai_audit_service(settings)
    observability = get_observability_adapter(settings)

    return AIOrchestrationService(
        master_port=master_port,
        llm_client=llm_client,
        retrieval_port=retrieval_port,
        incident_port=incident_port,
        grievance_repository=grievance_repo,
        workflow_repository=GrievanceWorkflowRepository(session),
        feedback_repository=GrievanceFeedbackRepository(session),
        history_repository=history_repo,
        checkpointer=checkpointer,
        audit_service=audit_service,
        observability=observability,
    )


def get_citizen_intake_runner() -> Callable[[AuthenticatedUserContext, AIIntakeAnalyzeRequest], CitizenAIIntakeResponse]:
    """Dependency executing citizen intake while closing DB connections prior to Ollama calls."""

    def _run(
        current_user: AuthenticatedUserContext,
        payload: AIIntakeAnalyzeRequest,
    ) -> CitizenAIIntakeResponse:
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
            embedder=build_e5_embedder(settings),
            checkpointer=get_postgres_checkpointer(settings),
            audit_service=build_ai_audit_service(settings),
            observability=get_observability_adapter(settings),
        )

    return _run


_SPEECH_LOCALE_ALIASES = {
    "mr": "mr-IN",
    "mr-in": "mr-IN",
    "hi": "hi-IN",
    "hi-in": "hi-IN",
    "en": "en-IN",
    "en-in": "en-IN",
    "auto": "auto",
}
_ALLOWED_WAV_MIMES = frozenset({"audio/wav", "audio/x-wav"})


def get_speech_httpx_client() -> Iterator[httpx.Client]:
    """Provide a bounded, disposable HTTP client for Sarvam speech transcription."""
    with httpx.Client(timeout=15.0) as client:
        yield client


def get_tts_httpx_client() -> Iterator[httpx.Client]:
    """Provide a bounded, disposable HTTP client for Sarvam TTS synthesis."""
    settings = get_settings()
    with httpx.Client(timeout=settings.sarvam_tts_timeout_seconds) as client:
        yield client


@router.post(
    "/speech/transcribe",
    response_model=AISpeechTranscribeResponse,
    responses={
        401: {"model": ApiErrorResponse},
        403: {"model": ApiErrorResponse},
        422: {"model": ApiErrorResponse},
    },
    summary="Transcribe consented citizen WAV audio via Sarvam into an editable draft (no auto-submission)",
    operation_id="transcribeCitizenSpeech",
)
async def transcribe_citizen_speech(
    response: Response,
    _: Annotated[None, Depends(reject_detail_query)],
    current_user: Annotated[AuthenticatedUserContext, Depends(require_citizen_released)],
    client: Annotated[httpx.Client, Depends(get_speech_httpx_client)],
    file: UploadFile = File(...),
    locale: str = Form(default="mr-IN"),
    consent: bool = Form(default=False),
) -> AISpeechTranscribeResponse:
    set_private_cache_headers(response)
    if current_user.platform_role != PlatformRole.CITIZEN:
        from ...core.exceptions import AuthorizationError

        raise AuthorizationError("Only active citizens can transcribe voice intake drafts.")

    if consent is not True:
        await file.close()
        raise ServiceValidationError("Explicit citizen voice consent is required.")

    normalized_locale = _SPEECH_LOCALE_ALIASES.get(locale.strip().casefold())
    if normalized_locale is None:
        await file.close()
        raise ServiceValidationError("Unsupported speech locale.")

    mime = (file.content_type or "").split(";", 1)[0].strip().casefold()
    if mime not in _ALLOWED_WAV_MIMES:
        await file.close()
        raise ServiceValidationError("Unsupported audio MIME type; PCM WAV required.")

    try:
        audio_bytes = await file.read(SPEECH_MAX_BYTES + 1)
    finally:
        await file.close()

    if not audio_bytes or len(audio_bytes) > SPEECH_MAX_BYTES:
        raise ServiceValidationError("Audio size must be between 1 byte and 2 MiB.")

    settings = get_settings()
    raw_key = settings.sarvam_api_key.get_secret_value() if settings.sarvam_api_key is not None else ""
    api_key = raw_key.strip() or None

    try:
        result = await anyio.to_thread.run_sync(
            lambda: prepare_input(
                audio=audio_bytes,
                mime=mime,
                locale=normalized_locale,
                consent=consent,
                api_key=api_key,
                client=client,
            )
        )
    except ValueError as exc:
        raise ServiceValidationError("Audio clip failed WAV or consent validation.") from exc

    raw_transcript = result.get("complaint_text")
    safe_transcript = (
        redact_text(raw_transcript) or None
        if isinstance(raw_transcript, str) and raw_transcript.strip()
        else None
    )
    suggested_title = (
        generate_title_from_transcript(safe_transcript)
        if safe_transcript is not None
        else None
    )
    return AISpeechTranscribeResponse(
        source="voice",
        complaint_text=safe_transcript,
        suggested_title=suggested_title,
        language=result.get("language"),
        language_probability=result.get("language_probability"),
        language_detection_method=result.get("language_detection_method", "explicit"),
        needs_review=bool(result.get("needs_review", True)),
        fallback=result.get("fallback"),
        language_fallback_used=bool(result.get("language_fallback_used", False)),
        uncertainty=result.get("uncertainty"),
        editable=bool(result.get("editable", True)),
    )


@router.post(
    "/intake/analyze",
    response_model=CitizenAIIntakeResponse,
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
    current_user: Annotated[AuthenticatedUserContext, Depends(require_citizen_released)],
    runner: Annotated[
        Callable[[AuthenticatedUserContext, AIIntakeAnalyzeRequest], CitizenAIIntakeResponse],
        Depends(get_citizen_intake_runner),
    ],
) -> CitizenAIIntakeResponse:
    set_private_cache_headers(response)
    return runner(current_user, payload)


@router.post(
    "/intake/{thread_id}/confirm",
    response_model=CitizenAIIntakeResponse,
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
    current_user: Annotated[AuthenticatedUserContext, Depends(require_citizen_released)],
    service: Annotated[AIOrchestrationService, Depends(get_ai_orchestration_service)],
) -> CitizenAIIntakeResponse:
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


def get_resolution_translation_llm_client() -> StructuredLLMClient | None:
    """Return local/private Ollama client only; never auto-call paid external LLMs."""
    settings = get_settings()
    if settings.llm_provider != "ollama":
        return None
    return build_llm_client(settings)


@router.get(
    "/grievances/{grievance_id}/resolution-speech-text",
    response_model=CitizenResolutionSpeechTextResponse,
    responses={
        401: {"model": ApiErrorResponse},
        403: {"model": ApiErrorResponse},
        404: {"model": ApiErrorResponse},
    },
    summary="Get playback-only officer resolution text in the citizen's complaint language (preserves stored text)",
    operation_id="getCitizenResolutionSpeechText",
)
def get_citizen_resolution_speech_text(
    grievance_id: UUID,
    response: Response,
    _: Annotated[None, Depends(reject_detail_query)],
    current_user: Annotated[AuthenticatedUserContext, Depends(require_citizen_released)],
    session: Annotated[Session, Depends(get_reference_db)],
    llm_client: Annotated[StructuredLLMClient | None, Depends(get_resolution_translation_llm_client)],
) -> CitizenResolutionSpeechTextResponse:
    set_private_cache_headers(response)
    if current_user.platform_role != PlatformRole.CITIZEN:
        from ...core.exceptions import AuthorizationError

        raise AuthorizationError("Only active citizens can access resolution speech playback.")

    grievance_repo = GrievanceRepository(session)
    feedback_repo = GrievanceFeedbackRepository(session)
    grievance = grievance_repo.get_for_citizen_by_id(current_user.user_id, grievance_id)
    if grievance is None:
        raise ResourceNotFoundError("Grievance was not found.")
    latest_res = feedback_repo.get_latest_resolution_projection(grievance_id)
    if latest_res is None:
        raise ResourceNotFoundError("No officer resolution is available for this grievance.")

    summary = latest_res.public_resolution_summary
    target_language = str(grievance.original_language)
    is_sensitive = bool(grievance.is_sensitive or grievance.identity_hiding)
    resolution_id = latest_res.id
    # Release DB connection before calling local Ollama translation.
    session.close()
    settings = get_settings()
    result = translate_resolution_for_playback(
        summary=summary,
        target_language=target_language,
        is_sensitive=is_sensitive,
        llm_provider=settings.llm_provider,
        llm_client=llm_client,
    )
    return CitizenResolutionSpeechTextResponse(
        grievance_id=grievance_id,
        resolution_id=resolution_id,
        original_language=PreferredLanguage(result.original_language),
        playback_language=PreferredLanguage(result.playback_language),
        playback_text=result.playback_text,
        translated=result.translated,
        translation_available=result.translation_available,
        translation_provider=result.translation_provider,
        original_text_preserved=True,
        fallback_reason=result.fallback_reason,
    )


@router.get(
    "/grievances/{grievance_id}/resolution-guidance",
    response_model=CitizenAIResolutionGuidanceResponse,
    responses={
        401: {"model": ApiErrorResponse},
        403: {"model": ApiErrorResponse},
        404: {"model": ApiErrorResponse},
    },
    summary="Get citizen-safe advisory AI expected resolution steps for an owned grievance",
    operation_id="getCitizenResolutionGuidance",
)
def get_citizen_resolution_guidance(
    grievance_id: UUID,
    response: Response,
    _: Annotated[None, Depends(reject_detail_query)],
    current_user: Annotated[AuthenticatedUserContext, Depends(require_citizen_released)],
    service: Annotated[AIOrchestrationService, Depends(get_ai_orchestration_service)],
) -> CitizenAIResolutionGuidanceResponse:
    set_private_cache_headers(response)
    return service.get_citizen_resolution_guidance(
        current_user,
        grievance_id=grievance_id,
    )


@router.post(
    "/speech/synthesize",
    response_model=AISpeechSynthesizeResponse,
    responses={
        401: {"model": ApiErrorResponse},
        403: {"model": ApiErrorResponse},
        404: {"model": ApiErrorResponse},
        422: {"model": ApiErrorResponse},
    },
    summary="Synthesize authorized citizen-visible text via Sarvam TTS without storing audio or sending sensitive content",
    operation_id="synthesizeCitizenSpeech",
)
async def synthesize_citizen_speech(
    payload: AISpeechSynthesizeRequest,
    response: Response,
    _: Annotated[None, Depends(reject_detail_query)],
    current_user: Annotated[AuthenticatedUserContext, Depends(require_citizen_released)],
    session: Annotated[Session, Depends(get_reference_db)],
    client: Annotated[httpx.Client, Depends(get_tts_httpx_client)],
    llm_client: Annotated[StructuredLLMClient | None, Depends(get_resolution_translation_llm_client)],
) -> AISpeechSynthesizeResponse:
    set_private_cache_headers(response)
    if current_user.platform_role != PlatformRole.CITIZEN:
        session.close()
        from ...core.exceptions import AuthorizationError

        raise AuthorizationError("Only active citizens can synthesize citizen speech playback.")

    settings = get_settings()
    translated = False

    if payload.kind == "ui_message":
        session.close()
        assert payload.message_key is not None and payload.language is not None
        target_lang = payload.language.value
        playback_lang = target_lang
        safe_text = SAFE_UI_MESSAGES[payload.message_key][target_lang]
    elif payload.kind == "draft_summary":
        assert payload.category_id is not None and payload.language is not None
        target_lang = payload.language.value
        category_repo = CategoryRepository(session)
        category_row = category_repo.get_with_department(payload.category_id)
        if category_row is None:
            session.close()
            raise ResourceNotFoundError("Category was not found.")
        if category_row.sensitive or category_row.identity_hiding:
            session.close()
            return AISpeechSynthesizeResponse(
                available=False,
                provider="none",
                language=PreferredLanguage(target_lang),
                locale=TTS_LANGUAGE_TO_LOCALE[target_lang],
                original_text_preserved=True,
                fallback_reason="sensitive_grievance_excluded",
            )
        canonical_taluka: str | None = None
        if payload.taluka_name is not None:
            taluka_repo = TalukaRepository(session)
            taluka_row = taluka_repo.get_by_name(payload.taluka_name)
            if taluka_row is None:
                session.close()
                raise ServiceValidationError("Taluka was not found in the official master.")
            canonical_taluka = str(taluka_row.name)
        cat_id = str(category_row.category_id)
        cat_name = str(category_row.category)
        dept_name = str(category_row.responsible_department)
        session.close()
        playback_lang = target_lang
        safe_text = build_draft_summary_text(
            language=playback_lang,
            category_id=cat_id,
            category_name=cat_name,
            department_name=dept_name,
            taluka_name=canonical_taluka,
        )
    else:
        assert payload.grievance_id is not None
        grievance_repo = GrievanceRepository(session)
        grievance = grievance_repo.get_for_citizen_by_id(current_user.user_id, payload.grievance_id)
        if grievance is None:
            session.close()
            raise ResourceNotFoundError("Grievance was not found.")

        is_sensitive = bool(grievance.is_sensitive or grievance.identity_hiding)
        grievance_lang = str(grievance.original_language)
        if grievance_lang not in TTS_LANGUAGE_TO_LOCALE:
            grievance_lang = "en"
        requested_lang = payload.language.value if payload.language is not None else grievance_lang

        if is_sensitive:
            session.close()
            return AISpeechSynthesizeResponse(
                available=False,
                provider="none",
                language=PreferredLanguage(requested_lang),
                locale=TTS_LANGUAGE_TO_LOCALE[requested_lang],
                original_text_preserved=True,
                fallback_reason="sensitive_grievance_excluded",
            )

        if payload.kind == "grievance_title":
            raw_title = redact_text(str(grievance.title)).strip()
            session.close()
            detected_lang = detect_summary_language(raw_title, requested_lang)
            if detected_lang != requested_lang or not text_matches_tts_language(raw_title, requested_lang):
                return AISpeechSynthesizeResponse(
                    available=False,
                    provider="none",
                    language=PreferredLanguage(detected_lang),
                    locale=TTS_LANGUAGE_TO_LOCALE[detected_lang],
                    original_text_preserved=True,
                    fallback_reason="language_script_mismatch",
                )
            playback_lang = requested_lang
            safe_text = raw_title
        elif payload.kind == "submission_confirmation":
            tracking_number = str(grievance.tracking_number)
            status_val = str(grievance.status)
            dept_name = redact_text(str(grievance.department_name)).strip() if getattr(grievance, "department_name", None) else None
            raw_sla = getattr(grievance, "resolved_sla_days", getattr(grievance, "sla_days", None))
            sla_days = int(raw_sla) if isinstance(raw_sla, int) and not isinstance(raw_sla, bool) and raw_sla > 0 else None
            session.close()
            playback_lang = requested_lang
            safe_text = build_submission_confirmation_text(
                language=playback_lang,
                tracking_number=tracking_number,
                status=status_val,
                department_name=dept_name,
                sla_days=sla_days,
            )
        else:
            feedback_repo = GrievanceFeedbackRepository(session)
            latest_res = feedback_repo.get_latest_resolution_projection(payload.grievance_id)
            if latest_res is None:
                session.close()
                raise ResourceNotFoundError("No officer resolution is available for this grievance.")
            stored_summary = latest_res.public_resolution_summary
            session.close()

            translation = translate_resolution_for_playback(
                summary=stored_summary,
                target_language=requested_lang,
                is_sensitive=False,
                llm_provider=settings.llm_provider,
                llm_client=llm_client,
            )
            if translation.playback_language != requested_lang:
                return AISpeechSynthesizeResponse(
                    available=False,
                    provider="none",
                    language=PreferredLanguage(translation.playback_language),
                    locale=TTS_LANGUAGE_TO_LOCALE[translation.playback_language],
                    translated=False,
                    original_text_preserved=True,
                    fallback_reason=translation.fallback_reason or "translation_unavailable",
                )
            playback_lang = translation.playback_language
            translated = translation.translated
            safe_text = redact_text(translation.playback_text).strip()

    playback_locale = TTS_LANGUAGE_TO_LOCALE[playback_lang]
    if not settings.sarvam_tts_enabled:
        return AISpeechSynthesizeResponse(
            available=False,
            provider="none",
            language=PreferredLanguage(playback_lang),
            locale=playback_locale,
            translated=translated,
            original_text_preserved=True,
            fallback_reason="tts_disabled",
        )

    raw_key = settings.sarvam_api_key.get_secret_value() if settings.sarvam_api_key is not None else ""
    api_key = raw_key.strip() or None
    if not api_key:
        return AISpeechSynthesizeResponse(
            available=False,
            provider="none",
            language=PreferredLanguage(playback_lang),
            locale=playback_locale,
            translated=translated,
            original_text_preserved=True,
            fallback_reason="provider_not_configured",
        )

    try:
        audio = await anyio.to_thread.run_sync(
            lambda: synthesize_speech(
                text=safe_text,
                language=playback_lang,
                api_key=api_key,
                client=client,
                model=settings.sarvam_tts_model,
                timeout_seconds=settings.sarvam_tts_timeout_seconds,
                max_retries=settings.sarvam_tts_max_retries,
            )
        )
    except TTSUnavailable as exc:
        return AISpeechSynthesizeResponse(
            available=False,
            provider="none",
            language=PreferredLanguage(playback_lang),
            locale=playback_locale,
            translated=translated,
            original_text_preserved=True,
            fallback_reason=exc.reason,
        )

    return AISpeechSynthesizeResponse(
        available=True,
        provider="sarvam",
        language=PreferredLanguage(audio.language),
        locale=audio.locale,
        audio_base64=audio.audio_base64,
        content_type=audio.content_type,
        model=audio.model,
        speaker=audio.speaker,
        translated=translated,
        original_text_preserved=True,
        fallback_reason=None,
    )
