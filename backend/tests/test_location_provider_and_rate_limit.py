"""Phase 6.6 offline fault-injection tests for reverse geocoding providers and rate limiting."""

from __future__ import annotations

import socket

import httpx
import pytest

from backend.app.core.config import Settings
from backend.app.integrations.geocoding import (
    DisabledGeocodingProvider,
    GeocodingConfigurationError,
    GeocodingDisabledError,
    GeocodingUnavailableError,
    NominatimCompatibleGeocodingProvider,
    build_geocoding_provider,
)
from backend.app.services.exceptions import LocationRateLimitError
from backend.app.services.location import InMemoryLocationRateLimiter


_SYNTH_LAT = 19.138311
_SYNTH_LON = 77.321044
_SECRET_API_KEY = "geo-secret-key-canary-987654"
_BASE_URL = "https://geo-provider.example.invalid"


def _assert_sanitized_exception(exc: Exception) -> None:
    msg = str(exc)
    assert "19.138311" not in msg
    assert "77.321044" not in msg
    assert _SECRET_API_KEY not in msg
    assert "geo-provider.example.invalid" not in msg


# ---------------------------------------------------------------------------
# 27-39. Provider fault injection & zero external network access
# ---------------------------------------------------------------------------
def test_disabled_and_misconfigured_providers_fail_closed_without_network(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 39. Block all real sockets to prove zero external network calls
    monkeypatch.setattr(
        socket,
        "create_connection",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("Unexpected external network call!")),
    )

    # 27. Provider disabled
    disabled = DisabledGeocodingProvider()
    with pytest.raises(GeocodingDisabledError):
        disabled.reverse_geocode(latitude=_SYNTH_LAT, longitude=_SYNTH_LON)

    # 28. Missing provider configuration
    bad_cfg = Settings(
        _env_file=None,
        location_enabled=True,
        location_provider="nominatim",
        location_geocoding_base_url=None,
        location_geocoding_user_agent=None,
    )
    with pytest.raises(GeocodingConfigurationError):
        build_geocoding_provider(bad_cfg)

    with pytest.raises(GeocodingConfigurationError):
        NominatimCompatibleGeocodingProvider(base_url="", user_agent="")


def test_nominatim_provider_normalizes_valid_payload_and_strips_sensitive_details() -> None:
    captured_headers: dict[str, str] = {}

    def _handler(request: httpx.Request) -> httpx.Response:
        captured_headers.update(dict(request.headers))
        return httpx.Response(
            200,
            json={
                "place_id": 999999,
                "osm_type": "node",
                "osm_id": 123456789,
                "lat": "19.138311",
                "lon": "77.321044",
                "display_name": "House 42, Gandhi Lane, Vishnupuri, Nanded, Maharashtra, 431606, India",
                "address": {
                    "house_number": "42",
                    "road": "Gandhi Lane",
                    "suburb": "Vishnupuri",
                    "county": "Nanded Taluka",
                    "state_district": "Nanded",
                    "state": "Maharashtra",
                    "postcode": "431606",
                    "country_code": "in",
                },
            },
        )

    provider = NominatimCompatibleGeocodingProvider(
        base_url=_BASE_URL,
        user_agent="NyaySaathi-Test/1.0",
        api_key=_SECRET_API_KEY,
        transport=httpx.MockTransport(_handler),
    )
    cand = provider.reverse_geocode(latitude=_SYNTH_LAT, longitude=_SYNTH_LON, locale="mr")
    assert cand.resolved is True
    assert cand.country_code == "IN"
    assert cand.state == "Maharashtra"
    assert cand.district == "Nanded"
    assert cand.subdistrict_candidates == ("Nanded Taluka",)
    assert cand.locality == "Vishnupuri"
    assert cand.postal_code == "431606"
    assert captured_headers.get("user-agent") == "NyaySaathi-Test/1.0"
    assert captured_headers.get("accept-language") == "mr,en"
    assert captured_headers.get("x-api-key") == _SECRET_API_KEY
    # House numbers, road names, OSM IDs, and coordinates must not appear
    cand_dump = repr(cand)
    assert "42" not in cand_dump
    assert "Gandhi Lane" not in cand_dump
    assert "123456789" not in cand_dump
    assert "19.138311" not in cand_dump


@pytest.mark.parametrize(
    ("scenario", "handler"),
    [
        (
            "timeout",
            lambda req: (_ for _ in ()).throw(
                httpx.ReadTimeout(f"timeout reaching {_BASE_URL}?lat={_SYNTH_LAT}&key={_SECRET_API_KEY}")
            ),
        ),
        (
            "dns_connection_error",
            lambda req: (_ for _ in ()).throw(
                httpx.ConnectError(f"DNS failure for {_BASE_URL} lat={_SYNTH_LAT}")
            ),
        ),
        ("http_429", lambda req: httpx.Response(429, text="rate limited")),
        ("http_500", lambda req: httpx.Response(500, text="internal error")),
        ("http_503", lambda req: httpx.Response(503, text="service unavailable")),
        (
            "unexpected_redirect",
            lambda req: httpx.Response(302, headers={"Location": "https://evil.invalid/steal"}),
        ),
        ("invalid_json", lambda req: httpx.Response(200, text="<html>not json</html>")),
        ("unexpected_json_list", lambda req: httpx.Response(200, json=["unexpected"])),
        (
            "malformed_address_type",
            lambda req: httpx.Response(200, json={"address": "not-an-object"}),
        ),
        (
            "oversized_content_length",
            lambda req: httpx.Response(
                200,
                headers={"Content-Length": "999999"},
                content=b"{}",
            ),
        ),
        (
            "oversized_streaming_body",
            lambda req: httpx.Response(200, content=b"{" + (b" " * 70000) + b"}"),
        ),
    ],
)
def test_nominatim_provider_fault_injection_sanitizes_all_failures(
    scenario: str,
    handler,
) -> None:
    provider = NominatimCompatibleGeocodingProvider(
        base_url=_BASE_URL,
        user_agent="NyaySaathi-Test/1.0",
        api_key=_SECRET_API_KEY,
        max_response_bytes=4096,
        transport=httpx.MockTransport(handler),
    )
    with pytest.raises(GeocodingUnavailableError) as exc_info:
        provider.reverse_geocode(latitude=_SYNTH_LAT, longitude=_SYNTH_LON)
    _assert_sanitized_exception(exc_info.value)


def test_nominatim_provider_distinguishes_unresolved_empty_location_from_outage() -> None:
    # 38. Empty or unresolved provider response -> resolved=False (HTTP 200 UNRESOLVED, not 503)
    for body in (
        {"error": "Unable to geocode"},
        {"address": {}},
        {},
    ):
        provider = NominatimCompatibleGeocodingProvider(
            base_url=_BASE_URL,
            user_agent="NyaySaathi-Test/1.0",
            transport=httpx.MockTransport(lambda req, b=body: httpx.Response(200, json=b)),
        )
        cand = provider.reverse_geocode(latitude=0.0, longitude=0.0)
        assert cand.resolved is False


# ---------------------------------------------------------------------------
# Rate limiting (per-user sliding window + provider-wide throttle + privacy)
# ---------------------------------------------------------------------------
def test_location_rate_limiter_per_user_window_provider_throttle_and_hashed_keys() -> None:
    now = [1000.0]
    limiter = InMemoryLocationRateLimiter(
        per_user_per_minute=2,
        provider_requests_per_second=1.0,
        clock=lambda: now[0],
    )
    raw_uid_a = "11111111-2222-4333-8444-555555555555"
    raw_uid_b = "99999999-8888-4777-8666-555555555555"

    # First call succeeds
    limiter.check_and_consume(user_id=raw_uid_a)
    # Raw user ID must NEVER be stored directly as a key
    assert raw_uid_a not in limiter._user_hits

    # Immediate call (< 1.0s) hits provider-wide throttle even for another user!
    with pytest.raises(LocationRateLimitError) as exc_prov:
        limiter.check_and_consume(user_id=raw_uid_b)
    assert exc_prov.value.status_code == 429
    assert exc_prov.value.error_code == "LOCATION_RATE_LIMITED"
    assert exc_prov.value.retry_after_seconds is not None and exc_prov.value.retry_after_seconds >= 1

    # Advance 1.5s -> second call for user A succeeds
    now[0] += 1.5
    limiter.check_and_consume(user_id=raw_uid_a)

    # Advance 1.5s -> third call for user A within 60s hits per-user limit
    now[0] += 1.5
    with pytest.raises(LocationRateLimitError) as exc_user:
        limiter.check_and_consume(user_id=raw_uid_a)
    assert exc_user.value.retry_after_seconds is not None and exc_user.value.retry_after_seconds >= 1

    # User B is NOT blocked by user A's per-user limit
    limiter.check_and_consume(user_id=raw_uid_b)

    # Advance past 60s window -> user A allowed again
    now[0] += 61.0
    limiter.check_and_consume(user_id=raw_uid_a)
