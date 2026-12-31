"""Authenticated citizen location resolution endpoint (Phase 6.6)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy import text

from ...core.config import get_settings
from ...core.exceptions import DatabaseConfigurationError
from ...database.session import get_session_factory
from ...integrations.geocoding import GeocodingConfigurationError, build_geocoding_provider
from ...repositories import TalukaRepository
from ...schemas.api import ApiErrorResponse
from ...schemas.auth import AuthenticatedUserContext
from ...schemas.location import LocationResolveRequest, LocationResolveResponse
from ...services.exceptions import (
    LocationServiceDisabledError,
    LocationServiceUnavailableError,
)
from ...services.location import (
    LocationResolutionService,
    get_shared_location_rate_limiter,
    load_supported_talukas_from_repository,
)
from ..auth_dependencies import require_citizen_released
from ..dependencies import (
    get_reference_db,
    reject_detail_query,
    set_private_cache_headers,
)

router = APIRouter(prefix="/location", tags=["Citizen Location"])


def _load_supported_talukas_released(request: Request) -> tuple[str, ...]:
    """Load canonical talukas from `app.talukas` in a short read-only session and close BEFORE HTTP I/O."""
    overrides = getattr(request.app, "dependency_overrides", {}) or {}
    if get_reference_db in overrides:
        gen = overrides[get_reference_db]()
        session = next(gen)
        try:
            return load_supported_talukas_from_repository(TalukaRepository(session))
        finally:
            try:
                gen.close()
            except Exception:
                pass

    session = get_session_factory()()
    try:
        conn = session.connection()
        conn.execute(text("SET TRANSACTION READ ONLY"))
        read_only = conn.execute(text("SHOW transaction_read_only")).scalar_one()
        if read_only != "on":
            raise DatabaseConfigurationError(
                "The location reference transaction could not be set read-only."
            )
        return load_supported_talukas_from_repository(TalukaRepository(session))
    except BaseException:
        session.rollback()
        raise
    finally:
        session.close()


def get_location_resolver_runner(
    request: Request,
) -> Callable[[AuthenticatedUserContext, LocationResolveRequest], LocationResolveResponse]:
    """Build request runner releasing DB sessions before any reverse geocoding HTTP call."""

    def _run(
        current_user: AuthenticatedUserContext,
        payload: LocationResolveRequest,
    ) -> LocationResolveResponse:
        settings = get_settings()
        if not settings.location_enabled or settings.location_provider == "disabled":
            raise LocationServiceDisabledError(
                "Location resolution is currently disabled. Please select your taluka manually."
            )

        try:
            provider = build_geocoding_provider(settings)
        except GeocodingConfigurationError:
            raise LocationServiceUnavailableError(
                "Location resolution provider is not properly configured."
            ) from None

        # Short-lived read-only DB session closes completely BEFORE external HTTP geocoding!
        supported_talukas = _load_supported_talukas_released(request)

        service = LocationResolutionService(
            provider=provider,
            supported_talukas=supported_talukas,
            max_accuracy_meters=settings.location_max_accuracy_meters,
            rate_limiter=get_shared_location_rate_limiter(settings),
            enabled=True,
        )
        return service.resolve(current_user, payload)

    return _run


@router.post(
    "/resolve",
    response_model=LocationResolveResponse,
    responses={
        401: {"model": ApiErrorResponse},
        403: {"model": ApiErrorResponse},
        422: {"model": ApiErrorResponse},
        429: {"model": ApiErrorResponse},
        503: {"model": ApiErrorResponse},
    },
    summary="Resolve foreground device coordinates into an editable Nanded district location suggestion",
    description=(
        "Supports repeated, foreground, permission-based on-demand location resolution "
        "throughout an authenticated citizen session (first-time onboarding, profile editing, "
        "new grievance registration, voice intake, missing incident location clarification, "
        "and future incident matching). Browser/OS manages location permission; the backend "
        "never stores permission state or raw coordinates, never performs background tracking, "
        "and never automatically overwrites a citizen's saved residential profile or an "
        "explicitly provided grievance incident location. Returns an editable suggestion "
        "requiring explicit citizen confirmation."
    ),
    operation_id="resolveCitizenLocation",
)
def resolve_citizen_location(
    payload: LocationResolveRequest,
    response: Response,
    _: Annotated[None, Depends(reject_detail_query)],
    current_user: Annotated[AuthenticatedUserContext, Depends(require_citizen_released)],
    runner: Annotated[
        Callable[[AuthenticatedUserContext, LocationResolveRequest], LocationResolveResponse],
        Depends(get_location_resolver_runner),
    ],
) -> LocationResolveResponse:
    set_private_cache_headers(response)
    return runner(current_user, payload)
