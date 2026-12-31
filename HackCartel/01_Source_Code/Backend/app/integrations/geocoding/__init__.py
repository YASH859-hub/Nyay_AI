"""Provider-independent reverse geocoding adapters for Nyay Saathi Phase 6.6."""

from __future__ import annotations

import httpx

from ...core.config import Settings, get_settings
from .base import (
    NormalizedAdministrativeCandidate,
    ReverseGeocodingProvider,
    sanitize_administrative_label,
    sanitize_candidate,
    sanitize_country_code,
    sanitize_postal_code,
)
from .disabled import DisabledGeocodingProvider
from .exceptions import (
    GeocodingConfigurationError,
    GeocodingDisabledError,
    GeocodingError,
    GeocodingUnavailableError,
)
from .nominatim import (
    NominatimCompatibleGeocodingProvider,
    ensure_geocoding_http_log_boundary_installed,
)


def build_geocoding_provider(
    settings: Settings | None = None,
    *,
    transport: httpx.BaseTransport | None = None,
) -> ReverseGeocodingProvider:
    """Instantiate the configured ReverseGeocodingProvider without performing network calls."""
    cfg = settings or get_settings()
    if not cfg.location_enabled or cfg.location_provider == "disabled":
        return DisabledGeocodingProvider()

    if cfg.location_provider == "nominatim":
        base_url = (cfg.location_geocoding_base_url or "").strip()
        user_agent = (cfg.location_geocoding_user_agent or "").strip()
        if not base_url or not user_agent:
            raise GeocodingConfigurationError(
                "LOCATION_GEOCODING_BASE_URL and LOCATION_GEOCODING_USER_AGENT are required "
                "when LOCATION_PROVIDER=nominatim and LOCATION_ENABLED=true."
            )
        api_key = (
            cfg.location_geocoding_api_key.get_secret_value().strip()
            if cfg.location_geocoding_api_key is not None
            else None
        )
        return NominatimCompatibleGeocodingProvider(
            base_url=base_url,
            user_agent=user_agent,
            api_key=api_key,
            timeout_seconds=cfg.location_timeout_seconds,
            max_response_bytes=cfg.location_max_response_bytes,
            transport=transport,
        )

    raise GeocodingConfigurationError("Unsupported reverse geocoding provider configured.")


__all__ = [
    "DisabledGeocodingProvider",
    "GeocodingConfigurationError",
    "GeocodingDisabledError",
    "GeocodingError",
    "GeocodingUnavailableError",
    "NominatimCompatibleGeocodingProvider",
    "NormalizedAdministrativeCandidate",
    "ReverseGeocodingProvider",
    "build_geocoding_provider",
    "ensure_geocoding_http_log_boundary_installed",
    "sanitize_administrative_label",
    "sanitize_candidate",
    "sanitize_country_code",
    "sanitize_postal_code",
]
