"""Nominatim-compatible reverse geocoding provider with strict security & privacy guards.

Safety guarantees:
- Configured strictly from a trusted origin URL (never user-controlled).
- Redirects disabled (`follow_redirects=False`); any 3xx response fails closed.
- Explicit bounded connect/read timeouts and streaming response size cap.
- Zero automatic retries; zero external requests on import or startup.
- Coordinates, provider URLs, and API keys are never included in exceptions or logs.
- Drops precise residential details (house_number, road, display_name, OSM IDs, lat/lon).
"""

from __future__ import annotations

import json
import re
from typing import Any

import httpx

from .base import NormalizedAdministrativeCandidate
from .exceptions import GeocodingConfigurationError, GeocodingUnavailableError

_ALLOWED_LOCALES = {
    "mr": "mr,en",
    "hi": "hi,en",
    "en": "en",
}
_POSTCODE_RE = re.compile(r"^[A-Za-z0-9 -]{3,20}$")
_COUNTRY_CODE_RE = re.compile(r"^[A-Za-z]{2,3}$")


def _clean_label(raw: Any, *, max_len: int = 120) -> str | None:
    if not isinstance(raw, str):
        return None
    cleaned = " ".join(raw.strip().split())
    if not cleaned:
        return None
    return cleaned[:max_len]


def _clean_postcode(raw: Any) -> str | None:
    label = _clean_label(raw, max_len=20)
    if label is None or not _POSTCODE_RE.fullmatch(label):
        return None
    return label


def _clean_country_code(raw: Any) -> str | None:
    label = _clean_label(raw, max_len=8)
    if label is None or not _COUNTRY_CODE_RE.fullmatch(label):
        return None
    return label.upper()


class NominatimCompatibleGeocodingProvider:
    """Adapter targeting a configured self-hosted or approved Nominatim-compatible `/reverse` API."""

    def __init__(
        self,
        *,
        base_url: str,
        user_agent: str,
        api_key: str | None = None,
        timeout_seconds: float = 5.0,
        max_response_bytes: int = 65536,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        cleaned_url = (base_url or "").strip().rstrip("/")
        cleaned_ua = (user_agent or "").strip()
        if not cleaned_url or not cleaned_ua or "\r" in cleaned_ua or "\n" in cleaned_ua:
            raise GeocodingConfigurationError(
                "Reverse geocoding provider configuration is incomplete or invalid."
            )
        self._base_url = cleaned_url
        self._user_agent = cleaned_ua
        self._api_key = (api_key or "").strip() or None
        self._timeout_seconds = float(timeout_seconds)
        self._max_response_bytes = int(max_response_bytes)
        self._transport = transport

    @property
    def provider_name(self) -> str:
        return "nominatim"

    def _build_headers(self, locale: str) -> dict[str, str]:
        accept_lang = _ALLOWED_LOCALES.get(locale.strip().casefold(), "en")
        headers = {
            "User-Agent": self._user_agent,
            "Accept": "application/json",
            "Accept-Language": accept_lang,
        }
        if self._api_key is not None:
            headers["X-API-Key"] = self._api_key
        return headers

    def reverse_geocode(
        self,
        *,
        latitude: float,
        longitude: float,
        locale: str = "en",
    ) -> NormalizedAdministrativeCandidate:
        connect_timeout = min(self._timeout_seconds, 3.0)
        timeout = httpx.Timeout(
            connect=connect_timeout,
            read=self._timeout_seconds,
            write=connect_timeout,
            pool=connect_timeout,
        )
        params = {
            "format": "jsonv2",
            "lat": f"{latitude:.6f}",
            "lon": f"{longitude:.6f}",
            "addressdetails": "1",
            "zoom": "14",
        }

        raw_chunks = bytearray()
        try:
            with httpx.Client(
                base_url=self._base_url,
                timeout=timeout,
                follow_redirects=False,
                transport=self._transport,
            ) as client:
                with client.stream(
                    "GET",
                    "/reverse",
                    params=params,
                    headers=self._build_headers(locale),
                ) as response:
                    if 300 <= response.status_code < 400:
                        raise GeocodingUnavailableError(
                            "Geocoding provider returned an unexpected redirect."
                        )
                    if response.status_code == 429:
                        raise GeocodingUnavailableError(
                            "Geocoding provider rate limit was exceeded."
                        )
                    if response.status_code >= 500:
                        raise GeocodingUnavailableError(
                            "Geocoding provider returned a server error."
                        )
                    if response.status_code != 200:
                        raise GeocodingUnavailableError(
                            "Geocoding provider rejected the request."
                        )

                    content_length_hdr = response.headers.get("content-length")
                    if content_length_hdr is not None:
                        try:
                            if int(content_length_hdr) > self._max_response_bytes:
                                raise GeocodingUnavailableError(
                                    "Geocoding provider response exceeded the maximum size."
                                )
                        except ValueError:
                            pass

                    for chunk in response.iter_bytes():
                        raw_chunks.extend(chunk)
                        if len(raw_chunks) > self._max_response_bytes:
                            raise GeocodingUnavailableError(
                                "Geocoding provider response exceeded the maximum size."
                            )
        except GeocodingUnavailableError:
            raise
        except httpx.TimeoutException as exc:
            raise GeocodingUnavailableError(
                "Geocoding provider request timed out."
            ) from None
        except httpx.HTTPError:
            raise GeocodingUnavailableError(
                "Geocoding provider is unreachable."
            ) from None

        try:
            payload = json.loads(raw_chunks.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise GeocodingUnavailableError(
                "Geocoding provider returned invalid JSON."
            ) from None

        if not isinstance(payload, dict):
            raise GeocodingUnavailableError(
                "Geocoding provider returned an unexpected payload structure."
            )

        # Provider explicitly reports unresolved location (e.g., open ocean / unmapped area)
        if "error" in payload and "address" not in payload:
            return NormalizedAdministrativeCandidate(resolved=False)

        address = payload.get("address")
        if address is None:
            return NormalizedAdministrativeCandidate(resolved=False)
        if not isinstance(address, dict):
            raise GeocodingUnavailableError(
                "Geocoding provider returned a malformed address structure."
            )

        return self._normalize_address(address)

    @staticmethod
    def _normalize_address(address: dict[str, Any]) -> NormalizedAdministrativeCandidate:
        """Map Nominatim-compatible address fields into bounded administrative candidates.

        Deliberately excludes house_number, road, display_name, osm_id, lat, and lon.
        Keeps subdistrict-level fields strictly separate from district and locality fields.
        """
        country_code = _clean_country_code(address.get("country_code"))
        state = _clean_label(address.get("state"))
        district = _clean_label(address.get("state_district")) or _clean_label(
            address.get("district")
        )

        # Subdistrict/taluka-level fields ONLY (never district, city, town, village, or postcode)
        subdistrict_candidates: list[str] = []
        for field_name in ("subdistrict", "taluka", "tahsil", "tehsil", "county", "municipality"):
            val = _clean_label(address.get(field_name))
            if val is not None and val not in subdistrict_candidates:
                subdistrict_candidates.append(val)

        # Coarse locality for citizen display only (never house numbers or street addresses)
        locality = None
        for loc_field in ("suburb", "neighbourhood", "village", "town", "city"):
            val = _clean_label(address.get(loc_field))
            if val is not None:
                locality = val
                break

        postal_code = _clean_postcode(address.get("postcode"))
        has_any = any(
            (
                country_code,
                state,
                district,
                subdistrict_candidates,
                locality,
                postal_code,
            )
        )
        return NormalizedAdministrativeCandidate(
            resolved=has_any,
            country_code=country_code,
            state=state,
            district=district,
            subdistrict_candidates=tuple(subdistrict_candidates),
            locality=locality,
            postal_code=postal_code,
        )
