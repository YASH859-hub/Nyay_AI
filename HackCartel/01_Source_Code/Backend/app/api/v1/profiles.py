from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from typing import Annotated

from fastapi import APIRouter, Depends, Response
from sqlalchemy.orm import Session

from ...repositories import TalukaRepository
from ...repositories.profile import ProfileRepository
from ...schemas.api import ApiErrorResponse
from ...schemas.auth import AuthenticatedUserContext
from ...schemas.profile import (
    CitizenProfileResponse,
    CitizenProfileUpdateRequest,
)
from ...services.profile import ProfileService
from ..auth_dependencies import require_citizen
from ..dependencies import (
    get_reference_db,
    get_writable_session_opener,
    reject_detail_query,
    set_private_cache_headers,
)

router = APIRouter(prefix="/profiles", tags=["Citizen Profiles"])


def get_profile_read_service(
    session: Annotated[Session, Depends(get_reference_db)],
) -> ProfileService:
    return ProfileService(
        ProfileRepository(session),
        TalukaRepository(session),
    )


_set_private_cache_headers = set_private_cache_headers


@router.get(
    "/me",
    response_model=CitizenProfileResponse,
    responses={
        401: {"model": ApiErrorResponse},
        403: {"model": ApiErrorResponse},
        422: {"model": ApiErrorResponse},
        503: {"model": ApiErrorResponse},
    },
    summary="Retrieve authenticated citizen profile",
    description=(
        "Returns the active citizen caller's profile fields and dynamic "
        "completion status using a read-only database transaction."
    ),
    operation_id="getCitizenProfile",
)
def get_my_citizen_profile(
    response: Response,
    _: Annotated[None, Depends(reject_detail_query)],
    current_user: Annotated[AuthenticatedUserContext, Depends(require_citizen)],
    service: Annotated[ProfileService, Depends(get_profile_read_service)],
) -> CitizenProfileResponse:
    _set_private_cache_headers(response)
    return service.get_my_profile(current_user)


@router.patch(
    "/me",
    response_model=CitizenProfileResponse,
    responses={
        401: {"model": ApiErrorResponse},
        403: {"model": ApiErrorResponse},
        422: {"model": ApiErrorResponse},
        503: {"model": ApiErrorResponse},
    },
    summary="Update authenticated citizen profile",
    description=(
        "Partially updates permitted fields (display_name, preferred_language, "
        "taluka_name) for the active citizen caller inside an atomic writable "
        "transaction."
    ),
    operation_id="updateCitizenProfile",
)
def patch_my_citizen_profile(
    response: Response,
    _: Annotated[None, Depends(reject_detail_query)],
    current_user: Annotated[AuthenticatedUserContext, Depends(require_citizen)],
    payload: CitizenProfileUpdateRequest,
    open_writable_session: Annotated[
        Callable[[], AbstractContextManager[Session]],
        Depends(get_writable_session_opener),
    ],
) -> CitizenProfileResponse:
    _set_private_cache_headers(response)
    with open_writable_session() as session:
        service = ProfileService(
            ProfileRepository(session),
            TalukaRepository(session),
        )
        return service.update_my_profile(current_user, payload)
