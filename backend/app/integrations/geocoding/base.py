"""Provider-independent reverse geocoding interfaces and normalized administrative output.

Designed so future authoritative GIS / boundary point-in-polygon providers can
implement `ReverseGeocodingProvider` without modifying the API or frontend contract.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable


@dataclass(frozen=True)
class NormalizedAdministrativeCandidate:
    """Provider-agnostic administrative fields extracted from reverse geocoding.

    Explicitly separates subdistrict/taluka-level fields from district and
    locality fields so downstream resolution never guesses a taluka from a
    district name, nearest city, or postal code.
    """

    resolved: bool = True
    country_code: str | None = None
    state: str | None = None
    district: str | None = None
    subdistrict_candidates: tuple[str, ...] = ()
    locality: str | None = None
    postal_code: str | None = None


@runtime_checkable
class ReverseGeocodingProvider(Protocol):
    """Contract implemented by all reverse geocoding backends (disabled, Nominatim, future GIS)."""

    @property
    def provider_name(self) -> str: ...

    def reverse_geocode(
        self,
        *,
        latitude: float,
        longitude: float,
        locale: str = "en",
    ) -> NormalizedAdministrativeCandidate: ...
