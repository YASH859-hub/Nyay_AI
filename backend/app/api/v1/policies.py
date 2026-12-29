"""Authenticated Extension 01 REST endpoints for Live Policy, Dynamic Intake, and Admin Activation."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, Query, Request, Response, UploadFile
from sqlalchemy.orm import Session

from ...policies.live.loader import MAX_ZIP_COMPRESSED_BYTES, load_policy_snapshot_from_zip
from ...schemas.api import ApiErrorResponse
from ...schemas.auth import AuthenticatedUserContext
from ...schemas.live_policy import (
    ActivePolicyResponse,
    AdminPolicyActivateResponse,
    AdminPolicyHistoryResponse,
    AdminPolicyPreviewResponse,
    AdminPolicyValidateResponse,
    GrievanceAnswersPatchRequest,
    GrievanceAnswersPatchResponse,
    GrievancePolicyCitizenResponse,
    GrievancePolicyStaffResponse,
    PolicyEvaluateRequest,
    PolicyEvaluateResponse,
    PolicyIntakeSchemaResponse,
)
from ...services.exceptions import BadRequestError
from ...services.live_policy import (
    DatabaseLivePolicyResolver,
    GrievancePolicyService,
    LivePolicyAdminService,
)
from ...services.policy_reconciliation import (
    PolicyReconciliationRegistry,
    dispatch_pending_reconciliation_deliveries,
    get_policy_reconciliation_registry,
)
from ..auth_dependencies import require_active_user, require_admin, require_citizen
from ..dependencies import (
    get_reference_db,
    get_writable_session_opener,
    reject_detail_query,
    set_private_cache_headers,
    validate_reference_query,
)

policies_router = APIRouter(prefix="/policies", tags=["Live Policy"])
grievance_policy_router = APIRouter(prefix="/grievances", tags=["Live Policy"])
admin_policies_router = APIRouter(prefix="/admin/policies", tags=["Admin Live Policy"])


def validate_intake_schema_query(request: Request) -> None:
    validate_reference_query(request, {"category_id", "taluka_name"})


def validate_history_query(request: Request) -> None:
    validate_reference_query(request, {"limit"})


async def _read_bounded_archive(upload: UploadFile) -> bytes:
    try:
        data = await upload.read(MAX_ZIP_COMPRESSED_BYTES + 1)
    finally:
        await upload.close()
    if not data:
        raise BadRequestError("Uploaded policy archive must not be empty.", error_code="EMPTY_ARCHIVE")
    if len(data) > MAX_ZIP_COMPRESSED_BYTES:
        raise BadRequestError(
            f"Uploaded policy archive exceeds {MAX_ZIP_COMPRESSED_BYTES} bytes.",
            error_code="ARCHIVE_TOO_LARGE",
        )
    return data


@policies_router.get(
    "/active",
    response_model=ActivePolicyResponse,
    responses={
        401: {"model": ApiErrorResponse},
        403: {"model": ApiErrorResponse},
        503: {"model": ApiErrorResponse},
    },
    summary="Get active live policy metadata",
    operation_id="getActiveLivePolicy",
)
def get_active_policy(
    response: Response,
    _: Annotated[None, Depends(reject_detail_query)],
    _user: Annotated[AuthenticatedUserContext, Depends(require_active_user)],
    session: Annotated[Session, Depends(get_reference_db)],
) -> ActivePolicyResponse:
    set_private_cache_headers(response)
    summary = DatabaseLivePolicyResolver(session).get_active_policy()
    return ActivePolicyResponse(
        policy_version=summary.policy_version,
        policy_revision=summary.policy_revision,
        activated_at=summary.activated_at,
        category_count=summary.category_count,
        department_count=summary.department_count,
        field_count=summary.field_count,
    )


@policies_router.get(
    "/intake-schema",
    response_model=PolicyIntakeSchemaResponse,
    responses={
        401: {"model": ApiErrorResponse},
        403: {"model": ApiErrorResponse},
        422: {"model": ApiErrorResponse},
        503: {"model": ApiErrorResponse},
    },
    summary="Get dynamic intake questions and effective routing for a category and taluka",
    operation_id="getPolicyIntakeSchema",
)
def get_policy_intake_schema(
    response: Response,
    _: Annotated[None, Depends(validate_intake_schema_query)],
    _user: Annotated[AuthenticatedUserContext, Depends(require_active_user)],
    session: Annotated[Session, Depends(get_reference_db)],
    category_id: Annotated[str, Query(min_length=1, max_length=100)],
    taluka_name: Annotated[str, Query(min_length=1, max_length=200)],
) -> PolicyIntakeSchemaResponse:
    set_private_cache_headers(response)
    eff = DatabaseLivePolicyResolver(session).resolve_policy(
        category_id=category_id.strip(),
        taluka_name=taluka_name.strip(),
    )
    return PolicyIntakeSchemaResponse.from_effective_policy(eff)


@policies_router.post(
    "/evaluate",
    response_model=PolicyEvaluateResponse,
    responses={
        401: {"model": ApiErrorResponse},
        403: {"model": ApiErrorResponse},
        422: {"model": ApiErrorResponse},
        503: {"model": ApiErrorResponse},
    },
    summary="Preview effective policy routing and validate dynamic answers without mutating state",
    operation_id="evaluateLivePolicy",
)
def evaluate_live_policy(
    payload: PolicyEvaluateRequest,
    response: Response,
    _: Annotated[None, Depends(reject_detail_query)],
    _user: Annotated[AuthenticatedUserContext, Depends(require_active_user)],
    session: Annotated[Session, Depends(get_reference_db)],
) -> PolicyEvaluateResponse:
    set_private_cache_headers(response)
    eff = DatabaseLivePolicyResolver(session).resolve_policy(
        category_id=payload.category_id,
        taluka_name=payload.taluka_name,
        answers=payload.answers,
    )
    return PolicyEvaluateResponse.from_effective_policy(eff)


@grievance_policy_router.get(
    "/{grievance_id}/policy",
    response_model=GrievancePolicyStaffResponse | GrievancePolicyCitizenResponse,
    responses={
        401: {"model": ApiErrorResponse},
        403: {"model": ApiErrorResponse},
        404: {"model": ApiErrorResponse},
        503: {"model": ApiErrorResponse},
    },
    summary="Inspect effective live policy, deadlines, and follow-up status for an authorized grievance",
    operation_id="getGrievanceEffectivePolicy",
)
def get_grievance_effective_policy(
    grievance_id: UUID,
    response: Response,
    _: Annotated[None, Depends(reject_detail_query)],
    current_user: Annotated[AuthenticatedUserContext, Depends(require_active_user)],
    session: Annotated[Session, Depends(get_reference_db)],
) -> GrievancePolicyStaffResponse | GrievancePolicyCitizenResponse:
    set_private_cache_headers(response)
    return GrievancePolicyService(session).get_grievance_policy(current_user, grievance_id)


@grievance_policy_router.patch(
    "/{grievance_id}/answers",
    response_model=GrievanceAnswersPatchResponse,
    responses={
        401: {"model": ApiErrorResponse},
        403: {"model": ApiErrorResponse},
        404: {"model": ApiErrorResponse},
        409: {"model": ApiErrorResponse},
        422: {"model": ApiErrorResponse},
        503: {"model": ApiErrorResponse},
    },
    summary="Submit partial or updated dynamic follow-up answers for an owned grievance",
    operation_id="patchGrievanceAnswers",
)
def patch_grievance_answers(
    grievance_id: UUID,
    payload: GrievanceAnswersPatchRequest,
    response: Response,
    _: Annotated[None, Depends(reject_detail_query)],
    current_user: Annotated[AuthenticatedUserContext, Depends(require_citizen)],
    open_writable_session: Annotated[
        Callable[[], AbstractContextManager[Session]],
        Depends(get_writable_session_opener),
    ],
) -> GrievanceAnswersPatchResponse:
    set_private_cache_headers(response)
    with open_writable_session() as session:
        return GrievancePolicyService(session).patch_grievance_answers(
            current_user,
            grievance_id,
            payload,
        )


@admin_policies_router.post(
    "/validate",
    response_model=AdminPolicyValidateResponse,
    responses={
        400: {"model": ApiErrorResponse},
        401: {"model": ApiErrorResponse},
        403: {"model": ApiErrorResponse},
        503: {"model": ApiErrorResponse},
    },
    summary="Validate a replacement policy ZIP snapshot without activating it (ADMIN only)",
    operation_id="adminValidatePolicySnapshot",
)
async def admin_validate_policy_snapshot(
    response: Response,
    _: Annotated[None, Depends(reject_detail_query)],
    _admin: Annotated[AuthenticatedUserContext, Depends(require_admin)],
    session: Annotated[Session, Depends(get_reference_db)],
    archive: UploadFile = File(...),
    version: str = Form(..., min_length=2, max_length=32),
) -> AdminPolicyValidateResponse:
    set_private_cache_headers(response)
    zip_bytes = await _read_bounded_archive(archive)
    return LivePolicyAdminService(session).validate_archive(
        zip_bytes=zip_bytes,
        requested_version=version,
    )


@admin_policies_router.post(
    "/preview",
    response_model=AdminPolicyPreviewResponse,
    responses={
        400: {"model": ApiErrorResponse},
        401: {"model": ApiErrorResponse},
        403: {"model": ApiErrorResponse},
        503: {"model": ApiErrorResponse},
    },
    summary="Preview open-case impact of activating a policy ZIP snapshot without mutating state (ADMIN only)",
    operation_id="adminPreviewPolicySnapshot",
)
async def admin_preview_policy_snapshot(
    response: Response,
    _: Annotated[None, Depends(reject_detail_query)],
    _admin: Annotated[AuthenticatedUserContext, Depends(require_admin)],
    session: Annotated[Session, Depends(get_reference_db)],
    archive: UploadFile = File(...),
    version: str = Form(..., min_length=2, max_length=32),
) -> AdminPolicyPreviewResponse:
    set_private_cache_headers(response)
    zip_bytes = await _read_bounded_archive(archive)
    return LivePolicyAdminService(session).preview_archive(
        zip_bytes=zip_bytes,
        requested_version=version,
    )


@admin_policies_router.post(
    "/activate",
    response_model=AdminPolicyActivateResponse,
    responses={
        400: {"model": ApiErrorResponse},
        401: {"model": ApiErrorResponse},
        403: {"model": ApiErrorResponse},
        409: {"model": ApiErrorResponse},
        422: {"model": ApiErrorResponse},
        503: {"model": ApiErrorResponse},
    },
    summary="Atomically activate a validated replacement policy snapshot and reassess open grievances (ADMIN only)",
    operation_id="adminActivatePolicySnapshot",
)
async def admin_activate_policy_snapshot(
    response: Response,
    _: Annotated[None, Depends(reject_detail_query)],
    admin_user: Annotated[AuthenticatedUserContext, Depends(require_admin)],
    open_writable_session: Annotated[
        Callable[[], AbstractContextManager[Session]],
        Depends(get_writable_session_opener),
    ],
    reconciliation_registry: Annotated[
        PolicyReconciliationRegistry,
        Depends(get_policy_reconciliation_registry),
    ],
    archive: UploadFile = File(...),
    version: str = Form(..., min_length=2, max_length=32),
    expected_policy_revision: str = Form(..., min_length=1, max_length=128),
    expected_snapshot_fingerprint: str = Form(..., min_length=64, max_length=64),
) -> AdminPolicyActivateResponse:
    set_private_cache_headers(response)
    zip_bytes = await _read_bounded_archive(archive)
    load_res = load_policy_snapshot_from_zip(
        zip_bytes,
        requested_version=version,
        enforce_completeness=True,
    )

    with open_writable_session() as session:
        admin_service = LivePolicyAdminService(
            session,
            reconciliation_registry=reconciliation_registry,
        )
        result, emitted_events = admin_service.activate_snapshot(
            load_result=load_res,
            actor_user_id=admin_user.user_id,
            expected_policy_revision=expected_policy_revision,
            expected_snapshot_fingerprint=expected_snapshot_fingerprint,
        )
    # Post-commit durable delivery dispatch (zero external work inside DB tx)
    if emitted_events:
        dispatch_pending_reconciliation_deliveries(
            open_writable_session,
            reconciliation_registry,
        )
    return result


@admin_policies_router.get(
    "/history",
    response_model=AdminPolicyHistoryResponse,
    responses={
        401: {"model": ApiErrorResponse},
        403: {"model": ApiErrorResponse},
        503: {"model": ApiErrorResponse},
    },
    summary="List chronological live policy activation history (ADMIN only)",
    operation_id="adminGetPolicyHistory",
)
def admin_get_policy_history(
    response: Response,
    _: Annotated[None, Depends(validate_history_query)],
    _admin: Annotated[AuthenticatedUserContext, Depends(require_admin)],
    session: Annotated[Session, Depends(get_reference_db)],
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> AdminPolicyHistoryResponse:
    set_private_cache_headers(response)
    return LivePolicyAdminService(session).get_history(limit=limit)
