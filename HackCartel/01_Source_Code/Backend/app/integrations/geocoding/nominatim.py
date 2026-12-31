"""Nominatim-compatible reverse geocoding provider with strict security & privacy guards.

Safety guarantees:
- Configured strictly from a trusted origin URL (never user-controlled).
- Redirects disabled (`follow_redirects=False`); any 3xx response fails closed.
- Explicit bounded connect/read timeouts and streaming response size cap.
- Zero automatic retries; zero external requests on import or startup.
- Thread-safe, ContextVar-scoped HTTPX/HTTPCore log privacy boundary prevents raw
  coordinates, query strings, API keys, and headers from ever reaching logs while
  leaving unrelated application HTTPX logging unaffected.
- Suppresses OpenTelemetry HTTP client auto-instrumentation during reverse geocoding
  so `url.full` / `http.url` telemetry attributes cannot capture coordinates.
- Emits privacy-safe structured operational diagnostics (operation, provider, status,
  outcome, duration_ms, opaque correlation_id) only.
- Treats every provider-returned field as untrusted input, validates before truncation,
  drops precise residential fields, preserves contradictory district/state evidence,
  and excludes municipality/city/village/postcode from taluka-level evidence.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
import json
import logging
import threading
import time
from typing import Any, Iterator
import uuid

import httpx

from .base import (
    NormalizedAdministrativeCandidate,
    sanitize_administrative_label,
    sanitize_country_code,
    sanitize_postal_code,
)
from .exceptions import GeocodingConfigurationError, GeocodingUnavailableError

_ALLOWED_LOCALES = {
    "mr": "mr,en",
    "hi": "hi,en",
    "en": "en",
}

_ISO_STATE_PREFIX_MAP: dict[str, str] = {
    "IN-MH": "Maharashtra",
    "IN-KA": "Karnataka",
    "IN-TG": "Telangana",
    "IN-TS": "Telangana",
    "IN-AP": "Andhra Pradesh",
    "IN-GJ": "Gujarat",
    "IN-MP": "Madhya Pradesh",
    "IN-GA": "Goa",
}

_PROVIDER_LOGGER = logging.getLogger(__name__)

# Thread- and task-isolated flag scoping the HTTPX/HTTPCore log suppression boundary
# strictly to active reverse-geocoding requests (zero global level mutation, zero races).
_GEOCODING_HTTP_ACTIVE: ContextVar[bool] = ContextVar(
    "_nyay_geocoding_http_active", default=False
)

_HTTP_CLIENT_LOGGER_NAMES: tuple[str, ...] = (
    "httpx",
    "httpcore",
    "httpcore.connection",
    "httpcore.http11",
    "httpcore.http2",
    "httpcore.proxy",
    "httpcore.socks",
    "httpcore.sync",
    "httpcore.async",
    "hpack",
)


class _GeocodingHttpLogBoundaryFilter(logging.Filter):
    """Suppresses raw httpx/httpcore URL & header logs ONLY during active geocoding calls."""

    def filter(self, record: logging.LogRecord) -> bool:
        del record
        return not _GEOCODING_HTTP_ACTIVE.get()


_FILTER_INSTALL_LOCK = threading.Lock()
_FILTER_SINGLETON = _GeocodingHttpLogBoundaryFilter()


def ensure_geocoding_http_log_boundary_installed() -> None:
    """Idempotently attach the ContextVar-scoped privacy filter once per HTTP client logger."""
    with _FILTER_INSTALL_LOCK:
        for logger_name in _HTTP_CLIENT_LOGGER_NAMES:
            target = logging.getLogger(logger_name)
            if not any(isinstance(f, _GeocodingHttpLogBoundaryFilter) for f in target.filters):
                target.addFilter(_FILTER_SINGLETON)


@contextmanager
def _geocoding_privacy_boundary() -> Iterator[None]:
    """Scope HTTPX/HTTPCore log suppression & OTel HTTP suppression to this single call."""
    ensure_geocoding_http_log_boundary_installed()
    ctx_token = _GEOCODING_HTTP_ACTIVE.set(True)
    otel_token = None
    otel_ctx_mod = None
    otel_span_cm = None
    try:
        try:
            from opentelemetry import context as otel_context
            from opentelemetry import trace as otel_trace

            otel_ctx_mod = otel_context
            suppressed_ctx = otel_context.set_value("suppress_http_instrumentation", True)
            otel_token = otel_context.attach(suppressed_ctx)
            otel_span_cm = otel_trace.use_span(
                otel_trace.NonRecordingSpan(otel_trace.INVALID_SPAN_CONTEXT),
                end_on_exit=False,
            )
            otel_span_cm.__enter__()
        except Exception:
            otel_token = None
            otel_span_cm = None
        yield
    finally:
        if otel_span_cm is not None:
            try:
                otel_span_cm.__exit__(None, None, None)
            except Exception:
                pass
        if otel_token is not None and otel_ctx_mod is not None:
            try:
                otel_ctx_mod.detach(otel_token)
            except Exception:
                pass
        _GEOCODING_HTTP_ACTIVE.reset(ctx_token)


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
        ensure_geocoding_http_log_boundary_installed()

    def __repr__(self) -> str:
        return (
            "NominatimCompatibleGeocodingProvider("
            "provider_name='nominatim', "
            f"has_api_key={self._api_key is not None!r}, "
            f"timeout_seconds={self._timeout_seconds!r}, "
            f"max_response_bytes={self._max_response_bytes!r})"
        )

    __str__ = __repr__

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

    def _log_outcome(
        self,
        *,
        correlation_id: str,
        outcome: str,
        status_code: int | None,
        started_monotonic: float,
    ) -> None:
        duration_ms = max(0, int((time.monotonic() - started_monotonic) * 1000))
        _PROVIDER_LOGGER.info(
            "operation=reverse_geocode provider=%s status_code=%s outcome=%s duration_ms=%d correlation_id=%s",
            self.provider_name,
            status_code if status_code is not None else "none",
            outcome,
            duration_ms,
            correlation_id,
        )

    def reverse_geocode(
        self,
        *,
        latitude: float,
        longitude: float,
        locale: str = "en",
    ) -> NormalizedAdministrativeCandidate:
        started = time.monotonic()
        correlation_id = f"geo-{uuid.uuid4().hex[:12]}"
        status_code: int | None = None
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
            with _geocoding_privacy_boundary():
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
                        status_code = int(response.status_code)
                        if 300 <= status_code < 400:
                            self._log_outcome(
                                correlation_id=correlation_id,
                                outcome="redirect_rejected",
                                status_code=status_code,
                                started_monotonic=started,
                            )
                            raise GeocodingUnavailableError(
                                "Geocoding provider returned an unexpected redirect."
                            )
                        if status_code == 429:
                            self._log_outcome(
                                correlation_id=correlation_id,
                                outcome="provider_rate_limited",
                                status_code=status_code,
                                started_monotonic=started,
                            )
                            raise GeocodingUnavailableError(
                                "Geocoding provider rate limit was exceeded."
                            )
                        if status_code >= 500:
                            self._log_outcome(
                                correlation_id=correlation_id,
                                outcome="provider_server_error",
                                status_code=status_code,
                                started_monotonic=started,
                            )
                            raise GeocodingUnavailableError(
                                "Geocoding provider returned a server error."
                            )
                        if status_code != 200:
                            self._log_outcome(
                                correlation_id=correlation_id,
                                outcome="provider_client_error",
                                status_code=status_code,
                                started_monotonic=started,
                            )
                            raise GeocodingUnavailableError(
                                "Geocoding provider rejected the request."
                            )

                        content_length_hdr = response.headers.get("content-length")
                        if content_length_hdr is not None:
                            try:
                                if int(content_length_hdr) > self._max_response_bytes:
                                    self._log_outcome(
                                        correlation_id=correlation_id,
                                        outcome="oversized_response",
                                        status_code=status_code,
                                        started_monotonic=started,
                                    )
                                    raise GeocodingUnavailableError(
                                        "Geocoding provider response exceeded the maximum size."
                                    )
                            except ValueError:
                                pass

                        for chunk in response.iter_bytes():
                            raw_chunks.extend(chunk)
                            if len(raw_chunks) > self._max_response_bytes:
                                self._log_outcome(
                                    correlation_id=correlation_id,
                                    outcome="oversized_response",
                                    status_code=status_code,
                                    started_monotonic=started,
                                )
                                raise GeocodingUnavailableError(
                                    "Geocoding provider response exceeded the maximum size."
                                )
        except GeocodingUnavailableError:
            raise
        except httpx.TimeoutException:
            self._log_outcome(
                correlation_id=correlation_id,
                outcome="timeout",
                status_code=status_code,
                started_monotonic=started,
            )
            raise GeocodingUnavailableError(
                "Geocoding provider request timed out."
            ) from None
        except httpx.HTTPError:
            self._log_outcome(
                correlation_id=correlation_id,
                outcome="connection_error",
                status_code=status_code,
                started_monotonic=started,
            )
            raise GeocodingUnavailableError(
                "Geocoding provider is unreachable."
            ) from None

        try:
            payload = json.loads(raw_chunks.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._log_outcome(
                correlation_id=correlation_id,
                outcome="invalid_json",
                status_code=status_code,
                started_monotonic=started,
            )
            raise GeocodingUnavailableError(
                "Geocoding provider returned invalid JSON."
            ) from None

        if not isinstance(payload, dict):
            self._log_outcome(
                correlation_id=correlation_id,
                outcome="malformed_payload",
                status_code=status_code,
                started_monotonic=started,
            )
            raise GeocodingUnavailableError(
                "Geocoding provider returned an unexpected payload structure."
            )

        # Provider explicitly reports unresolved location (e.g., open ocean / unmapped area)
        if "error" in payload and "address" not in payload:
            self._log_outcome(
                correlation_id=correlation_id,
                outcome="unresolved",
                status_code=status_code,
                started_monotonic=started,
            )
            return NormalizedAdministrativeCandidate(resolved=False)

        address = payload.get("address")
        if address is None:
            self._log_outcome(
                correlation_id=correlation_id,
                outcome="unresolved",
                status_code=status_code,
                started_monotonic=started,
            )
            return NormalizedAdministrativeCandidate(resolved=False)
        if not isinstance(address, dict):
            self._log_outcome(
                correlation_id=correlation_id,
                outcome="malformed_address",
                status_code=status_code,
                started_monotonic=started,
            )
            raise GeocodingUnavailableError(
                "Geocoding provider returned a malformed address structure."
            )

        candidate = self._normalize_address(address)
        self._log_outcome(
            correlation_id=correlation_id,
            outcome="ok" if candidate.resolved else "unresolved",
            status_code=status_code,
            started_monotonic=started,
        )
        return candidate

    @staticmethod
    def _normalize_address(address: dict[str, Any]) -> NormalizedAdministrativeCandidate:
        """Map Nominatim-compatible address fields into sanitized administrative candidates.

        Deliberately excludes house_number, road, display_name, osm_id, lat, and lon.
        Preserves ALL district and state candidates so contradictions are detected downstream.
        Excludes municipality, city, town, village, suburb, and postcode from taluka evidence.
        """
        country_code = sanitize_country_code(address.get("country_code"))

        # Preserve all state evidence (including ISO3166-2-lvl4 if provided) so conflicts surface
        state_candidates: list[str] = []
        raw_state = sanitize_administrative_label(address.get("state"))
        if raw_state is not None:
            state_candidates.append(raw_state)
        raw_iso_state = address.get("ISO3166-2-lvl4")
        if isinstance(raw_iso_state, str):
            iso_clean = raw_iso_state.strip().upper()
            mapped_state = _ISO_STATE_PREFIX_MAP.get(iso_clean)
            if mapped_state is not None and mapped_state not in state_candidates:
                state_candidates.append(mapped_state)
        state = state_candidates[0] if state_candidates else None

        # Preserve ALL district evidence (`state_district` AND `district`) without discarding conflicts
        district_candidates: list[str] = []
        for dist_field in ("state_district", "district"):
            val = sanitize_administrative_label(address.get(dist_field))
            if val is not None and val not in district_candidates:
                district_candidates.append(val)
        district = district_candidates[0] if district_candidates else None

        # Subdistrict/taluka-level fields ONLY.
        # Municipality, city, town, village, suburb, locality, and postcode are NEVER taluka evidence.
        subdistrict_candidates: list[str] = []
        for field_name in ("subdistrict", "taluka", "tahsil", "tehsil", "county"):
            val = sanitize_administrative_label(address.get(field_name))
            if val is not None and val not in subdistrict_candidates:
                subdistrict_candidates.append(val)

        # Coarse locality for citizen display only (never house numbers or street addresses)
        locality = None
        for loc_field in ("suburb", "neighbourhood", "village", "town", "city", "municipality"):
            val = sanitize_administrative_label(address.get(loc_field))
            if val is not None:
                locality = val
                break

        postal_code = sanitize_postal_code(address.get("postcode"))
        has_any = any(
            (
                country_code,
                state,
                state_candidates,
                district,
                district_candidates,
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
            district_candidates=tuple(district_candidates),
            state_candidates=tuple(state_candidates),
        )
