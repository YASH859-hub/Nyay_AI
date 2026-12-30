"""Authenticated FastAPI endpoint for Extension 06 recurring hotspot analytics."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy.orm import Session

from ...schemas.api import ApiErrorResponse
from ...schemas.auth import AuthenticatedUserContext
from ...schemas.hotspots import HotspotAnalysisResponse
from ...services.authorization import AuthorizationService
from ...services.hotspots import HotspotAnalyticsService
from ...services.live_policy import DatabaseLivePolicyResolver
from ..auth_dependencies import require_active_user
from ..dependencies import (
    get_reference_db,
    set_private_cache_headers,
    validate_reference_query,
)

hotspots_router = APIRouter(
    prefix="/staff/analytics",
    tags=["Recurring Hotspots (E06)"],
)


def validate_hotspots_query(request: Request) -> None:
    validate_reference_query(
        request,
        {
            "taluka_name",
            "category_id",
            "episode_window_days",
            "recurrence_gap_days",
            "min_hotspot_episodes",
            "include_history",
            "limit",
        },
    )


def require_hotspot_staff(
    current_user: Annotated[AuthenticatedUserContext, Depends(require_active_user)],
) -> AuthenticatedUserContext:
    return AuthorizationService.require_staff(current_user, allow_admin=True)


def get_hotspots_service(
    session: Annotated[Session, Depends(get_reference_db)],
) -> HotspotAnalyticsService:
    return HotspotAnalyticsService(
        session,
        policy_resolver=DatabaseLivePolicyResolver(session),
    )


@hotspots_router.get(
    "/hotspots",
    response_model=HotspotAnalysisResponse,
    responses={
        401: {"model": ApiErrorResponse},
        403: {"model": ApiErrorResponse},
        422: {"model": ApiErrorResponse},
        503: {"model": ApiErrorResponse},
    },
    summary="Analyze recurring grievance hotspots and officer-review inspection proposals",
    operation_id="getStaffRecurringHotspots",
)
def get_staff_recurring_hotspots(
    response: Response,
    _: Annotated[None, Depends(validate_hotspots_query)],
    current_user: Annotated[AuthenticatedUserContext, Depends(require_hotspot_staff)],
    service: Annotated[HotspotAnalyticsService, Depends(get_hotspots_service)],
    taluka_name: Annotated[str | None, Query(max_length=120)] = None,
    category_id: Annotated[str | None, Query(max_length=32)] = None,
    episode_window_days: Annotated[int, Query(ge=1, le=90)] = 14,
    recurrence_gap_days: Annotated[int, Query(ge=1, le=180)] = 15,
    min_hotspot_episodes: Annotated[int, Query(ge=2, le=20)] = 2,
    include_history: Annotated[bool, Query()] = True,
    limit: Annotated[int, Query(ge=1, le=1000)] = 500,
) -> HotspotAnalysisResponse:
    set_private_cache_headers(response)
    return service.analyze(
        current_user,
        taluka_name=taluka_name,
        category_id=category_id,
        episode_window_days=episode_window_days,
        recurrence_gap_days=recurrence_gap_days,
        min_hotspot_episodes=min_hotspot_episodes,
        include_history=include_history,
        limit=limit,
    )


__all__ = ["hotspots_router"]
