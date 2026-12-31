from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Response

from ...schemas.api import ApiErrorResponse
from ...schemas.auth import AuthenticatedUserContext, CurrentUserResponse
from ..auth_dependencies import require_active_user

router = APIRouter(prefix="/auth", tags=["Authentication"])


@router.get(
    "/me",
    response_model=CurrentUserResponse,
    responses={
        401: {"model": ApiErrorResponse},
        403: {"model": ApiErrorResponse},
        503: {"model": ApiErrorResponse},
    },
    operation_id="getCurrentUser",
)
def get_current_user_profile(
    response: Response,
    current_user: Annotated[AuthenticatedUserContext, Depends(require_active_user)],
) -> CurrentUserResponse:
    """Return the authenticated caller's sanitized application identity context."""
    response.headers["Cache-Control"] = "no-store, private"
    response.headers["Pragma"] = "no-cache"
    response.headers["Vary"] = "Authorization"
    return current_user.to_current_user_response()
