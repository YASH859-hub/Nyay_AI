"""FastAPI endpoints for Phase 6.3 secure citizen and officer grievance image evidence."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager
from typing import Annotated
from uuid import UUID

import anyio
from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    Query,
    Request,
    Response,
    UploadFile,
    status,
)
from sqlalchemy.orm import Session

from ...core.config import Settings, get_settings
from ...schemas.api import ApiErrorResponse
from ...schemas.auth import AuthenticatedUserContext
from ...schemas.common import PaginationParams
from ...schemas.evidence import (
    AttachmentDeleteResponse,
    AttachmentListResponse,
    AttachmentResponse,
    EvidenceAccessResponse,
    EvidenceComparisonResponse,
    EvidenceType,
    EvidenceVariant,
    EvidenceAssessmentPairResponse,
    EvidenceAssessmentResponse,
)
from ...services.evidence import EvidenceService
from ...services.evidence_image_processing import (
    EvidenceUploadTooLargeError,
    process_uploaded_image,
)
from ...services.exceptions import EvidenceFeatureDisabledError, EvidenceStorageUnavailableError
from ...storage.base import EvidenceStoragePort
from ...storage.supabase_storage import SupabaseStorageAdapter
from ..auth_dependencies import require_active_user, require_citizen_released
from ..dependencies import (
    get_pagination,
    get_reference_db,
    get_reference_session_opener,
    get_writable_session_opener,
    reject_detail_query,
    set_private_cache_headers,
    validate_reference_query,
)
from .grievances import require_idempotency_key
from .grievance_workflow import require_department_staff, require_workflow_idempotency_key

grievance_evidence_router = APIRouter(
    prefix="/grievances",
    tags=["Grievance Evidence"],
)
attachment_evidence_router = APIRouter(
    prefix="/attachments",
    tags=["Grievance Evidence"],
)
staff_evidence_router = APIRouter(
    prefix="/staff/grievances",
    tags=["Staff Grievance Evidence"],
)


def get_evidence_storage() -> Iterator[EvidenceStoragePort | None]:
    """Build request-scoped private Supabase Storage adapter cleanly, failing closed if enabled & unconfigured."""
    settings = get_settings()
    if not settings.evidence_enabled:
        yield None
        return
    try:
        supabase_url, secret_key, _ = settings.require_evidence_storage_credentials()
    except ValueError:
        raise EvidenceStorageUnavailableError(
            "Evidence storage credentials are incomplete or unavailable."
        ) from None
    adapter = SupabaseStorageAdapter(
        supabase_url=supabase_url,
        secret_key=secret_key,
        connect_timeout_seconds=settings.evidence_storage_connect_timeout_seconds,
        read_timeout_seconds=settings.evidence_storage_read_timeout_seconds,
    )
    try:
        yield adapter
    finally:
        adapter.close()


def validate_attachment_list_query(request: Request) -> None:
    validate_reference_query(
        request,
        {"page", "page_size", "evidence_type", "resolution_id"},
    )


def validate_attachment_access_query(request: Request) -> None:
    validate_reference_query(request, {"variant"})


async def _read_bounded_upload_bytes(
    request: Request,
    file: UploadFile,
    *,
    settings: Settings,
) -> tuple[bytes, str | None, str | None]:
    raw_content_length = request.headers.get("content-length")
    if raw_content_length is not None:
        try:
            declared_len = int(raw_content_length)
        except ValueError:
            declared_len = -1
        # Enforce early ceiling before buffering oversized multipart requests in memory
        if declared_len > settings.evidence_max_file_bytes + 65536:
            await file.close()
            raise EvidenceUploadTooLargeError("Upload request exceeds maximum permitted size.")

    max_bytes = settings.evidence_max_file_bytes
    try:
        data = await file.read(max_bytes + 1)
    finally:
        await file.close()

    if len(data) > max_bytes:
        raise EvidenceUploadTooLargeError(
            f"Uploaded image exceeds maximum size of {max_bytes} bytes."
        )
    return data, file.content_type, file.filename


def _read_session_opener(
    session: Session,
) -> Callable[[], AbstractContextManager[Session]]:
    from contextlib import contextmanager

    @contextmanager
    def _open() -> Iterator[Session]:
        yield session

    return _open


@grievance_evidence_router.post(
    "/{grievance_id}/attachments",
    status_code=status.HTTP_201_CREATED,
    response_model=AttachmentResponse,
    responses={
        200: {"model": AttachmentResponse, "description": "Idempotent replay of an earlier upload."},
        400: {"model": ApiErrorResponse},
        401: {"model": ApiErrorResponse},
        403: {"model": ApiErrorResponse},
        404: {"model": ApiErrorResponse},
        409: {"model": ApiErrorResponse},
        413: {"model": ApiErrorResponse},
        415: {"model": ApiErrorResponse},
        422: {"model": ApiErrorResponse},
        503: {"model": ApiErrorResponse},
    },
    summary="Upload citizen grievance photograph evidence",
    description=(
        "Validates, EXIF-strips, normalizes, and uploads a single citizen photograph "
        "(JPEG/PNG/WEBP <= 5 MiB) into private Storage with staged PostgreSQL metadata."
    ),
    operation_id="uploadCitizenGrievanceAttachment",
)
async def upload_citizen_grievance_attachment(
    request: Request,
    response: Response,
    grievance_id: UUID,
    _: Annotated[None, Depends(reject_detail_query)],
    current_user: Annotated[AuthenticatedUserContext, Depends(require_citizen_released)],
    idempotency_key: Annotated[UUID, Depends(require_idempotency_key)],
    open_writable_session: Annotated[
        Callable[[], AbstractContextManager[Session]],
        Depends(get_writable_session_opener),
    ],
    storage: Annotated[EvidenceStoragePort | None, Depends(get_evidence_storage)],
    file: UploadFile = File(...),
    caption: str | None = Form(default=None),
    evidence_type: EvidenceType | None = Form(default=None),
) -> AttachmentResponse:
    set_private_cache_headers(response)
    settings = get_settings()
    if not settings.evidence_enabled:
        await file.close()
        raise EvidenceFeatureDisabledError("Grievance evidence storage feature is disabled.")

    raw_bytes, mime_type, filename = await _read_bounded_upload_bytes(
        request, file, settings=settings
    )
    processed = await anyio.to_thread.run_sync(
        lambda: process_uploaded_image(
            raw_bytes=raw_bytes,
            declared_mime_type=mime_type,
            original_filename=filename,
            settings=settings,
        )
    )
    service = EvidenceService(open_writable_session, storage=storage, settings=settings)
    result = await anyio.to_thread.run_sync(
        lambda: service.upload_citizen_attachment(
            current_user,
            grievance_id,
            processed,
            caption=caption,
            requested_evidence_type=evidence_type,
            idempotency_key=idempotency_key,
        )
    )
    if result.idempotent_replay:
        response.status_code = status.HTTP_200_OK
        response.headers["Idempotency-Replayed"] = "true"
    return result.attachment


@staff_evidence_router.post(
    "/{grievance_id}/resolution-evidence",
    status_code=status.HTTP_201_CREATED,
    response_model=AttachmentResponse,
    responses={
        200: {"model": AttachmentResponse, "description": "Idempotent replay of an earlier upload."},
        400: {"model": ApiErrorResponse},
        401: {"model": ApiErrorResponse},
        403: {"model": ApiErrorResponse},
        404: {"model": ApiErrorResponse},
        409: {"model": ApiErrorResponse},
        413: {"model": ApiErrorResponse},
        415: {"model": ApiErrorResponse},
        422: {"model": ApiErrorResponse},
        503: {"model": ApiErrorResponse},
    },
    summary="Upload assigned officer resolution evidence photograph",
    description=(
        "Validates, normalizes, and prepares resolution proof imagery in READY state "
        "bound to the active assignment; must later be linked via POST /resolve."
    ),
    operation_id="uploadStaffResolutionEvidence",
)
async def upload_staff_resolution_evidence(
    request: Request,
    response: Response,
    grievance_id: UUID,
    _: Annotated[None, Depends(reject_detail_query)],
    current_user: Annotated[AuthenticatedUserContext, Depends(require_department_staff)],
    idempotency_key: Annotated[UUID, Depends(require_workflow_idempotency_key)],
    open_writable_session: Annotated[
        Callable[[], AbstractContextManager[Session]],
        Depends(get_writable_session_opener),
    ],
    storage: Annotated[EvidenceStoragePort | None, Depends(get_evidence_storage)],
    expected_version: int = Form(..., ge=1),
    file: UploadFile = File(...),
    caption: str | None = Form(default=None),
) -> AttachmentResponse:
    set_private_cache_headers(response)
    settings = get_settings()
    if not settings.evidence_enabled:
        await file.close()
        raise EvidenceFeatureDisabledError("Grievance evidence storage feature is disabled.")

    raw_bytes, mime_type, filename = await _read_bounded_upload_bytes(
        request, file, settings=settings
    )
    processed = await anyio.to_thread.run_sync(
        lambda: process_uploaded_image(
            raw_bytes=raw_bytes,
            declared_mime_type=mime_type,
            original_filename=filename,
            settings=settings,
        )
    )
    service = EvidenceService(open_writable_session, storage=storage, settings=settings)
    result = await anyio.to_thread.run_sync(
        lambda: service.upload_officer_resolution_evidence(
            current_user,
            grievance_id,
            processed,
            expected_version=expected_version,
            caption=caption,
            idempotency_key=idempotency_key,
        )
    )
    if result.idempotent_replay:
        response.status_code = status.HTTP_200_OK
        response.headers["Idempotency-Replayed"] = "true"
    return result.attachment


@grievance_evidence_router.get(
    "/{grievance_id}/attachments",
    response_model=AttachmentListResponse,
    responses={
        401: {"model": ApiErrorResponse},
        403: {"model": ApiErrorResponse},
        404: {"model": ApiErrorResponse},
        422: {"model": ApiErrorResponse},
        503: {"model": ApiErrorResponse},
    },
    summary="List authorized grievance evidence attachments",
    description="Returns paginated, role-filtered metadata projections without private object keys.",
    operation_id="listGrievanceAttachments",
)
def list_grievance_attachments(
    response: Response,
    grievance_id: UUID,
    _: Annotated[None, Depends(validate_attachment_list_query)],
    current_user: Annotated[AuthenticatedUserContext, Depends(require_active_user)],
    pagination: Annotated[PaginationParams, Depends(get_pagination)],
    session: Annotated[Session, Depends(get_reference_db)],
    evidence_type: EvidenceType | None = Query(default=None),
    resolution_id: UUID | None = Query(default=None),
) -> AttachmentListResponse:
    set_private_cache_headers(response)
    service = EvidenceService(_read_session_opener(session), settings=get_settings())
    return service.list_grievance_attachments(
        current_user,
        grievance_id,
        pagination=pagination,
        evidence_type=evidence_type,
        resolution_id=resolution_id,
    )


@grievance_evidence_router.get(
    "/{grievance_id}/evidence-comparison",
    response_model=EvidenceComparisonResponse,
    responses={
        401: {"model": ApiErrorResponse},
        403: {"model": ApiErrorResponse},
        404: {"model": ApiErrorResponse},
        503: {"model": ApiErrorResponse},
    },
    summary="Compare original citizen evidence against per-cycle resolution and dispute photos",
    operation_id="getGrievanceEvidenceComparison",
)
def get_grievance_evidence_comparison(
    response: Response,
    grievance_id: UUID,
    _: Annotated[None, Depends(reject_detail_query)],
    current_user: Annotated[AuthenticatedUserContext, Depends(require_active_user)],
    session: Annotated[Session, Depends(get_reference_db)],
) -> EvidenceComparisonResponse:
    set_private_cache_headers(response)
    service = EvidenceService(_read_session_opener(session), settings=get_settings())
    return service.get_evidence_comparison(current_user, grievance_id)


@attachment_evidence_router.get(
    "/{attachment_id}/access",
    response_model=EvidenceAccessResponse,
    responses={
        401: {"model": ApiErrorResponse},
        403: {"model": ApiErrorResponse},
        404: {"model": ApiErrorResponse},
        422: {"model": ApiErrorResponse},
        503: {"model": ApiErrorResponse},
    },
    summary="Generate short-lived private signed URL for authorized thumbnail or full image access",
    operation_id="getEvidenceAccessUrl",
)
def get_evidence_access_url(
    response: Response,
    attachment_id: UUID,
    _: Annotated[None, Depends(validate_attachment_access_query)],
    current_user: Annotated[AuthenticatedUserContext, Depends(require_active_user)],
    open_writable_session: Annotated[
        Callable[[], AbstractContextManager[Session]],
        Depends(get_writable_session_opener),
    ],
    storage: Annotated[EvidenceStoragePort | None, Depends(get_evidence_storage)],
    variant: EvidenceVariant = Query(default=EvidenceVariant.THUMBNAIL),
) -> EvidenceAccessResponse:
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Pragma"] = "no-cache"
    response.headers["Vary"] = "Authorization"
    service = EvidenceService(open_writable_session, storage=storage, settings=get_settings())
    return service.get_attachment_access(current_user, attachment_id, variant=variant)


@attachment_evidence_router.delete(
    "/{attachment_id}",
    response_model=AttachmentDeleteResponse,
    responses={
        401: {"model": ApiErrorResponse},
        403: {"model": ApiErrorResponse},
        404: {"model": ApiErrorResponse},
        503: {"model": ApiErrorResponse},
    },
    summary="Delete pending or unlocked grievance evidence attachment",
    operation_id="deleteGrievanceAttachment",
)
def delete_grievance_attachment(
    response: Response,
    attachment_id: UUID,
    _: Annotated[None, Depends(reject_detail_query)],
    current_user: Annotated[AuthenticatedUserContext, Depends(require_active_user)],
    open_writable_session: Annotated[
        Callable[[], AbstractContextManager[Session]],
        Depends(get_writable_session_opener),
    ],
    storage: Annotated[EvidenceStoragePort | None, Depends(get_evidence_storage)],
) -> AttachmentDeleteResponse:
    set_private_cache_headers(response)
    service = EvidenceService(open_writable_session, storage=storage, settings=get_settings())
    return service.delete_attachment(current_user, attachment_id)


__all__ = [
    "attachment_evidence_router",
    "get_evidence_storage",
    "grievance_evidence_router",
    "staff_evidence_router",
]

@staff_evidence_router.get(
    "/{grievance_id}/evidence-assessment",
    response_model=EvidenceAssessmentResponse,
    responses={
        401: {"model": ApiErrorResponse},
        403: {"model": ApiErrorResponse},
        404: {"model": ApiErrorResponse},
        503: {"model": ApiErrorResponse},
    },
    summary="Assess linked before-and-after evidence for authorized department staff",
    operation_id="getStaffGrievanceEvidenceAssessment",
)
def get_staff_grievance_evidence_assessment(
    response: Response,
    grievance_id: UUID,
    _: Annotated[None, Depends(reject_detail_query)],
    current_user: Annotated[AuthenticatedUserContext, Depends(require_department_staff)],
    open_read_session: Annotated[
        Callable[[], AbstractContextManager[Session]],
        Depends(get_reference_session_opener),
    ],
    storage: Annotated[EvidenceStoragePort | None, Depends(get_evidence_storage)],
) -> EvidenceAssessmentResponse:
    set_private_cache_headers(response)
    service = EvidenceService(
        open_read_session,
        storage=storage,
        settings=get_settings(),
    )
    linked_results = service.assess_grievance_evidence(current_user, grievance_id)

    return EvidenceAssessmentResponse(
        grievance_id=grievance_id,
        pairs=[
            EvidenceAssessmentPairResponse(
                before_attachment_id=item.before_attachment_id,
                after_attachment_id=item.after_attachment_id,
                assessment=item.result.assessment.value,
                possible_reuse=item.result.possible_reuse,
                location_consistency=item.result.location_consistency.value,
                timestamp_consistency=item.result.timestamp_consistency.value,
                quality_observations=list(item.result.quality_observations),
                observations=list(item.result.observations),
                repair_proven=item.result.repair_proven,
                officer_note=item.officer_note,
            )
            for item in linked_results
        ],
    )
