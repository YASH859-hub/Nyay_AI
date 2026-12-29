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


# ---------------------------------------------------------------------------
# FIX-02: Actual NominatimCompatibleGeocodingProvider HTTPX/HTTPCore log privacy
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("scenario", "handler", "expect_error"),
    [
        (
            "http_200",
            lambda req: httpx.Response(
                200,
                json={
                    "address": {
                        "country_code": "in",
                        "state": "Maharashtra",
                        "state_district": "Nanded",
                        "subdistrict": "Hadgaon",
                        "suburb": "Hadgaon Town",
                    }
                },
            ),
            False,
        ),
        ("http_301", lambda req: httpx.Response(301, headers={"Location": "https://evil.invalid/?lat=19.138311"}), True),
        ("http_302", lambda req: httpx.Response(302, headers={"Location": "https://evil.invalid/?lon=77.321044"}), True),
        ("http_400", lambda req: httpx.Response(400, text="bad lat=19.138311 lon=77.321044"), True),
        ("http_401", lambda req: httpx.Response(401, text=f"unauthorized {_SECRET_API_KEY}"), True),
        ("http_403", lambda req: httpx.Response(403, text="forbidden"), True),
        ("http_429", lambda req: httpx.Response(429, text="rate limit"), True),
        ("http_500", lambda req: httpx.Response(500, text="server crash 19.138311"), True),
        ("http_503", lambda req: httpx.Response(503, text="unavailable 77.321044"), True),
        (
            "read_timeout",
            lambda req: (_ for _ in ()).throw(
                httpx.ReadTimeout(f"timeout {_BASE_URL}/reverse?lat=19.138311&lon=77.321044&key={_SECRET_API_KEY}")
            ),
            True,
        ),
        (
            "connect_error",
            lambda req: (_ for _ in ()).throw(
                httpx.ConnectError(f"failed {_BASE_URL}/reverse?lat=19.138311")
            ),
            True,
        ),
        ("invalid_json", lambda req: httpx.Response(200, text="<html>19.138311, 77.321044</html>"), True),
        ("malformed_payload", lambda req: httpx.Response(200, json=["19.138311"]), True),
        ("oversized_response", lambda req: httpx.Response(200, content=b"{" + b"19.138311" * 1000 + b"}"), True),
    ],
)
def test_nominatim_httpx_and_httpcore_logging_never_leaks_coords_or_secrets(
    scenario: str,
    handler,
    expect_error: bool,
    caplog: pytest.LogCaptureFixture,
) -> None:
    import logging

    provider = NominatimCompatibleGeocodingProvider(
        base_url=_BASE_URL,
        user_agent="NyaySaathi-LogTest/1.0",
        api_key=_SECRET_API_KEY,
        max_response_bytes=1024,
        transport=httpx.MockTransport(handler),
    )
    caplog.clear()
    with caplog.at_level(logging.DEBUG):
        if expect_error:
            with pytest.raises(GeocodingUnavailableError):
                provider.reverse_geocode(latitude=_SYNTH_LAT, longitude=_SYNTH_LON)
        else:
            cand = provider.reverse_geocode(latitude=_SYNTH_LAT, longitude=_SYNTH_LON)
            assert cand.resolved is True

    combined_logs = "\n".join(rec.getMessage() for rec in caplog.records)
    for forbidden in (
        "19.138311",
        "77.321044",
        "19.1383",
        "77.3210",
        "lat%3D",
        "lon%3D",
        _SECRET_API_KEY,
        _BASE_URL,
        "X-API-Key",
        "evil.invalid",
    ):
        assert forbidden not in combined_logs, f"Leaked {forbidden!r} in scenario={scenario}"

    # Verify safe structured operational diagnostic WAS emitted
    assert "operation=reverse_geocode" in combined_logs
    assert "provider=nominatim" in combined_logs
    assert "correlation_id=geo-" in combined_logs


def test_httpx_log_boundary_preserves_unrelated_httpx_logging_and_thread_safety(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Prove unrelated HTTPX requests still emit INFO logs AND concurrent geocoding calls
    never leak coordinates across threads."""
    from concurrent.futures import ThreadPoolExecutor
    import logging

    # 1. Concurrent geocoding calls under DEBUG logging leak ZERO coordinates
    provider = NominatimCompatibleGeocodingProvider(
        base_url=_BASE_URL,
        user_agent="NyaySaathi-ThreadTest/1.0",
        api_key=_SECRET_API_KEY,
        transport=httpx.MockTransport(
            lambda req: httpx.Response(
                200,
                json={"address": {"country_code": "in", "state": "Maharashtra", "state_district": "Nanded", "subdistrict": "Hadgaon"}},
            )
        ),
    )

    caplog.clear()
    with caplog.at_level(logging.DEBUG):
        with ThreadPoolExecutor(max_workers=6) as pool:
            futs = [
                pool.submit(
                    provider.reverse_geocode,
                    latitude=19.110001 + i * 0.001,
                    longitude=77.310001 + i * 0.001,
                )
                for i in range(12)
            ]
            for fut in futs:
                assert fut.result().resolved is True

    geo_logs = "\n".join(rec.getMessage() for rec in caplog.records)
    assert "19.11" not in geo_logs
    assert "77.31" not in geo_logs
    assert _SECRET_API_KEY not in geo_logs

    # 2. Unrelated HTTPX client request OUTSIDE geocoding still logs normally at INFO!
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="httpx"):
        with httpx.Client(
            transport=httpx.MockTransport(lambda req: httpx.Response(200, text="ok"))
        ) as unrelated_client:
            r = unrelated_client.get("https://public-health.example.invalid/ping")
            assert r.status_code == 200
    unrelated_logs = "\n".join(rec.getMessage() for rec in caplog.records)
    assert "public-health.example.invalid/ping" in unrelated_logs


# ---------------------------------------------------------------------------
# FIX-04: Untrusted geocoding provider output sanitization
# ---------------------------------------------------------------------------
def test_provider_sanitizes_untrusted_malicious_administrative_fields() -> None:
    from backend.app.integrations.geocoding import NormalizedAdministrativeCandidate
    from backend.app.intelligence.orchestration.contracts import CatalogPolicyMasterAdapter
    from backend.app.services.location import classify_administrative_candidate

    talukas = CatalogPolicyMasterAdapter.DEFAULT_TALUKAS

    # 1. Coordinate-containing suburb & village + precise residential address in locality
    #    with independently valid Nanded/Hadgaon evidence -> unsafe locality dropped, safe taluka kept!
    for malicious_locality in (
        "19.123456, 77.123456",
        "19.123456 77.123456",
        "House 42, Example Street",
        "Flat 302, Gandhi Lane",
        "https://evil.example/track",
        "citizen@example.com",
        "+91 9876543210",
        f"sk-live-{_SECRET_API_KEY}",
        "<script>alert(1)</script>",
        "Vishnupuri\r\nX-Injected: 1",
        "A" * 250 + " 19.123456, 77.123456",
        12345,
        {"nested": "object"},
    ):
        provider = NominatimCompatibleGeocodingProvider(
            base_url=_BASE_URL,
            user_agent="NyaySaathi-SanitizeTest/1.0",
            transport=httpx.MockTransport(
                lambda req, loc=malicious_locality: httpx.Response(
                    200,
                    json={
                        "address": {
                            "country_code": "in",
                            "state": "Maharashtra",
                            "state_district": "Nanded",
                            "subdistrict": "Hadgaon",
                            "suburb": loc,
                            "village": loc,
                        }
                    },
                )
            ),
        )
        cand = provider.reverse_geocode(latitude=_SYNTH_LAT, longitude=_SYNTH_LON)
        assert cand.locality is None
        res = classify_administrative_candidate(cand, supported_talukas=talukas)
        assert res.resolution_status == "MATCHED"
        assert res.location.taluka_name == "Hadgaon"
        assert res.location.locality is None

    # 2. Sensitive information in state/district/subdistrict -> NEVER contributes to MATCHED!
    direct_unsafe = NormalizedAdministrativeCandidate(
        country_code="IN",
        state="Maharashtra <script>",
        district="Nanded 19.123456, 77.123456",
        subdistrict_candidates=("Hadgaon api_key=secret123",),
        locality="House 42, Example Street",
        postal_code="9876543210",
    )
    res_unsafe = classify_administrative_candidate(direct_unsafe, supported_talukas=talukas)
    assert res_unsafe.resolution_status != "MATCHED"
    assert res_unsafe.taluka_valid is False
    assert res_unsafe.location.state is None
    assert res_unsafe.location.district is None
    assert res_unsafe.location.locality is None
    assert res_unsafe.location.postal_code is None
    # Dataclass repr must NOT dump raw untrusted strings
    assert "House 42" not in repr(direct_unsafe)
    assert "19.123456" not in repr(direct_unsafe)

    # 3. Valid Marathi, Hindi, and English labels are preserved cleanly
    valid_mr = NormalizedAdministrativeCandidate(
        country_code="IN",
        state="महाराष्ट्र",
        district="नांदेड जिल्हा",
        subdistrict_candidates=("हदगाव उपजिल्हा",),
        locality="विष्णुपुरी",
        postal_code="431606",
    )
    res_mr = classify_administrative_candidate(valid_mr, supported_talukas=talukas)
    assert res_mr.resolution_status == "MATCHED"
    assert res_mr.location.taluka_name == "Hadgaon"
    assert res_mr.location.locality == "विष्णुपुरी"


# ---------------------------------------------------------------------------
# IMP-03: Rate limiter boundaries, stale cleanup, bounded memory & thread safety
# ---------------------------------------------------------------------------
def test_rate_limiter_boundaries_low_accuracy_bounded_memory_and_concurrency() -> None:
    from concurrent.futures import ThreadPoolExecutor

    now = [100.0]
    limiter = InMemoryLocationRateLimiter(
        per_user_per_minute=2,
        provider_requests_per_second=1.0,
        clock=lambda: now[0],
        max_tracked_users=20,
    )

    # Low-accuracy request consumes user quota but NOT provider slot -> another user can call immediately!
    limiter.check_and_consume(user_id="user-low", consume_provider_slot=False)
    limiter.check_and_consume(user_id="user-real", consume_provider_slot=True)

    # Exact 60.0s window boundary: hits[0] <= now - 60.0 expires cleanly
    now[0] += 10.0
    limiter.check_and_consume(user_id="user-real", consume_provider_slot=True)
    now[0] += 50.0  # exactly 60.0s after first hit at 100.0 -> allowed!
    limiter.check_and_consume(user_id="user-real", consume_provider_slot=True)

    # Stale bucket cleanup & hard bounded memory even under repeated provider-throttle rejections
    for i in range(40):
        now[0] += 2.0
        limiter.check_and_consume(user_id=f"synthetic-user-{i}", consume_provider_slot=True)
    assert limiter.tracked_user_count <= 20
    # Verify stale cleanup runs even when provider throttle rejects
    now[0] += 0.1
    with pytest.raises(LocationRateLimitError):
        limiter.check_and_consume(user_id="burst-user", consume_provider_slot=True)
    assert limiter.tracked_user_count <= 20
    # Verify no raw user IDs or coordinates appear in limiter internal keys
    assert all(not k.startswith("synthetic-user-") for k in limiter._user_hits)

    # Thread safety under concurrent synthetic requests
    conc_limiter = InMemoryLocationRateLimiter(
        per_user_per_minute=5,
        provider_requests_per_second=0.0,  # isolate per-user concurrency safety
        clock=lambda: 500.0,
    )
    successes = 0
    rejections = 0

    def _hit(_):
        try:
            conc_limiter.check_and_consume(user_id="same-concurrent-user", consume_provider_slot=False)
            return "ok"
        except LocationRateLimitError:
            return "rl"

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(_hit, range(20)))
    successes = results.count("ok")
    rejections = results.count("rl")
    assert successes == 5
    assert rejections == 15
