"""Explicitly disabled reverse geocoding provider (zero network calls)."""

from __future__ import annotations

from .base import NormalizedAdministrativeCandidate
from .exceptions import GeocodingDisabledError


class DisabledGeocodingProvider:
    """Default provider used when LOCATION_ENABLED=false or LOCATION_PROVIDER=disabled."""

    @property
    def provider_name(self) -> str:
        return "disabled"

    def reverse_geocode(
        self,
        *,
        latitude: float,
        longitude: float,
        locale: str = "en",
    ) -> NormalizedAdministrativeCandidate:
        del latitude, longitude, locale
        raise GeocodingDisabledError("Location resolution service is disabled.")
