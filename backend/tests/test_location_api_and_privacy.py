"""Phase 6.6 offline API, authorization, privacy, session-release, and profile-integration tests."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from types import SimpleNamespace
import uuid

from fastapi.testclient import TestClient
import httpx
import pytest

import backend.app.api.v1.location as location_api_mod
from backend.app.api.auth_dependencies import get_current_user, get_jwt_verifier
from backend.app.api.dependencies import get_reference_db, get_writable_session_opener
from backend.app.core.config import Settings
from backend.app.core.exceptions import AuthenticationError
from backend.app.integrations.geocoding import (
    NominatimCompatibleGeocodingProvider,
    NormalizedAdministrativeCandidate,
)
from backend.app.intelligence.observability import contains_forbidden_telemetry_pattern
from backend.app.intelligence.orchestration.contracts import CatalogPolicyMasterAdapter
from backend.app.main import app
from backend.app.schemas.auth import AuthenticatedUserContext, DepartmentMembershipSummary
from backend.app.schemas.identity import DepartmentRole, PlatformRole, PreferredLanguage
from backend.app.services.location import (
    InMemoryLocationRateLimiter,
    LocationResolutionService,
    reset_shared_location_rate_limiter,
)

SUPPORTED_NANDED_TALUKAS = CatalogPolicyMasterAdapter.DEFAULT_TALUKAS
_CANARY_LAT = 19.138345
_CANARY_LON = 77.321098
_CANARY_API_KEY = "geo-secret-canary-do-not-leak-777"


def _make_user(
    *,
    role: PlatformRole = PlatformRole.CITIZEN,
    is_active: bool = True,
    display_name: str | None = None,
    taluka_name: str | None = None,
    dept_role: DepartmentRole | None = None,
) -> AuthenticatedUserContext:
    memberships = (
        (DepartmentMembershipSummary(department_id="D001", department_role=dept_role),)
        if dept_role is not None
        else ()
    )
    return AuthenticatedUserContext(
        user_id=uuid.UUID("22222222-3333-4444-8555-666666666666"),
        display_name=display_name,
        platform_role=role,
        preferred_language=PreferredLanguage.MARATHI,
        taluka_name=taluka_name,
        is_active=is_active,
        department_memberships=memberships,
    )


class _SpyProvider:
    def __init__(
        self,
        candidate: NormalizedAdministrativeCandidate | None = None,
        *,
        on_call=None,
    ) -> None:
        self.candidate = candidate or NormalizedAdministrativeCandidate(
            country_code="IN",
            state="Maharashtra",
            district="Nanded",
            subdistrict_candidates=("Nanded Taluka",),
            locality="Vishnupuri",
            postal_code="431606",
        )
        self.on_call = on_call
        self.call_count = 0

    @property
    def provider_name(self) -> str:
        return "spy"

    def reverse_geocode(self, *, latitude: float, longitude: float, locale: str = "en"):
        self.call_count += 1
        if self.on_call is not None:
            self.on_call()
        return self.candidate


@pytest.fixture(autouse=True)
def _clean_overrides():
    app.dependency_overrides.clear()
    reset_shared_location_rate_limiter()
    yield
    app.dependency_overrides.clear()
    reset_shared_location_rate_limiter()


# ---------------------------------------------------------------------------
# 40-49. Authentication, Authorization & Pre-Auth External Call Protection
# ---------------------------------------------------------------------------
def test_location_api_auth_rejects_unauthenticated_invalid_jwt_inactive_and_non_citizens(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spy = _SpyProvider()
    monkeypatch.setattr(location_api_mod, "build_geocoding_provider", lambda settings: spy)

    client = TestClient(app)

    # 40. Missing JWT -> 401; zero provider calls
    r_missing = client.post(
        "/api/v1/location/resolve",
        json={"latitude": _CANARY_LAT, "longitude": _CANARY_LON},
    )
    assert r_missing.status_code == 401
    assert r_missing.json()["error"]["code"] == "AUTHENTICATION_REQUIRED"
    assert spy.call_count == 0

    # 41. Invalid JWT -> 401; zero provider calls
    class _RejectingVerifier:
        def verify_access_token(self, token: str):
            raise AuthenticationError("Invalid JWT")

    app.dependency_overrides[get_jwt_verifier] = lambda: _RejectingVerifier()
    r_invalid = client.post(
        "/api/v1/location/resolve",
        headers={"Authorization": "Bearer bad.jwt.token"},
        json={"latitude": _CANARY_LAT, "longitude": _CANARY_LON},
    )
    assert r_invalid.status_code == 401
    assert spy.call_count == 0
    app.dependency_overrides.clear()

    # 44-46. Inactive citizen, Officer, Supervisor, and Admin -> 403; zero provider calls!
    for bad_user in (
        _make_user(role=PlatformRole.CITIZEN, is_active=False),
        _make_user(role=PlatformRole.STAFF, dept_role=DepartmentRole.OFFICER),
        _make_user(role=PlatformRole.STAFF, dept_role=DepartmentRole.SUPERVISOR),
        _make_user(role=PlatformRole.ADMIN),
    ):
        app.dependency_overrides[get_current_user] = lambda u=bad_user: u
        resp = client.post(
            "/api/v1/location/resolve",
            json={"latitude": _CANARY_LAT, "longitude": _CANARY_LON},
        )
        assert resp.status_code == 403
        assert resp.json()["error"]["code"] == "AUTHORIZATION_DENIED"
        assert spy.call_count == 0


# ---------------------------------------------------------------------------
# 42-43, 47-55, 60. Active Incomplete Citizen, Privacy, Rate Limit & Session Release
# ---------------------------------------------------------------------------
def test_location_api_active_incomplete_citizen_releases_db_before_provider_and_hides_coords(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    open_db_sessions = 0
    sessions_open_during_provider: list[int] = []

    def _fake_ref_db():
        nonlocal open_db_sessions
        open_db_sessions += 1
        try:
            yield object()
        finally:
            open_db_sessions -= 1

    spy = _SpyProvider(on_call=lambda: sessions_open_during_provider.append(open_db_sessions))
    clock_now = [1000.0]
    limiter = InMemoryLocationRateLimiter(
        per_user_per_minute=2,
        provider_requests_per_second=1.0,
        clock=lambda: clock_now[0],
    )
    enabled_settings = Settings(
        _env_file=None,
        location_enabled=True,
        location_provider="nominatim",
        location_geocoding_base_url="https://geo.example.invalid",
        location_geocoding_api_key=_CANARY_API_KEY,
        location_geocoding_user_agent="NyaySaathi-Test/1.0",
        location_max_accuracy_meters=1000.0,
        location_rate_limit_per_minute=2,
    )

    monkeypatch.setattr(location_api_mod, "get_settings", lambda: enabled_settings)
    monkeypatch.setattr(location_api_mod, "build_geocoding_provider", lambda cfg: spy)
    monkeypatch.setattr(location_api_mod, "get_shared_location_rate_limiter", lambda cfg: limiter)
    monkeypatch.setattr(
        location_api_mod,
        "load_supported_talukas_from_repository",
        lambda repo: SUPPORTED_NANDED_TALUKAS,
    )

    # 43. Incomplete citizen profile (display_name=None, taluka_name=None) is permitted!
    incomplete_citizen = _make_user(display_name=None, taluka_name=None)
    app.dependency_overrides[get_current_user] = lambda: incomplete_citizen
    app.dependency_overrides[get_reference_db] = _fake_ref_db

    client = TestClient(app)
    with caplog.at_level(logging.DEBUG):
        resp = client.post(
            "/api/v1/location/resolve",
            json={
                "latitude": _CANARY_LAT,
                "longitude": _CANARY_LON,
                "accuracy_meters": 28,
                "locale": "mr",
            },
        )

    assert resp.status_code == 200
    assert resp.headers.get("cache-control") == "no-store, private"
    assert resp.headers.get("pragma") == "no-cache"
    body = resp.json()
    assert body == {
        "resolution_status": "MATCHED",
        "location": {
            "country_code": "IN",
            "state": "Maharashtra",
            "district": "Nanded",
            "taluka_name": "Nanded",
            "locality": "Vishnupuri",
            "postal_code": "431606",
        },
        "supported_district": True,
        "taluka_valid": True,
        "requires_confirmation": True,
        "manual_entry_allowed": True,
        "reason_code": None,
    }

    # 60. DB session was CLOSED BEFORE slow external provider HTTP call!
    assert open_db_sessions == 0
    assert sessions_open_during_provider == [0]

    # 50-53. Zero coordinates or secrets in API response or logs!
    raw_resp_text = json.dumps(body)
    assert str(_CANARY_LAT) not in raw_resp_text
    assert str(_CANARY_LON) not in raw_resp_text
    assert _CANARY_API_KEY not in raw_resp_text
    assert str(_CANARY_LAT) not in caplog.text
    assert str(_CANARY_LON) not in caplog.text
    assert _CANARY_API_KEY not in caplog.text

    # 47. Client role/extra field injection rejected (422) without echoing coordinates,
    #     consuming rate-limit capacity, or invoking the provider
    r_extra = client.post(
        "/api/v1/location/resolve",
        json={"latitude": _CANARY_LAT, "longitude": _CANARY_LON, "role": "ADMIN"},
    )
    assert r_extra.status_code == 422
    assert r_extra.headers.get("cache-control") == "no-store, private"
    assert str(_CANARY_LAT) not in r_extra.text
    assert str(_CANARY_LON) not in r_extra.text
    assert spy.call_count == 1

    # 48. Deterministic per-user rate limiting via fake monotonic clock (no provider throttle interference):
    #     advance beyond 1.0s provider throttle -> 2nd valid call succeeds (200)
    clock_now[0] += 2.0
    r_second = client.post(
        "/api/v1/location/resolve",
        json={"latitude": _CANARY_LAT, "longitude": _CANARY_LON},
    )
    assert r_second.status_code == 200
    assert spy.call_count == 2

    # Advance beyond 1.0s provider throttle again so 3rd call hits ONLY the per-user 60s window -> 429
    clock_now[0] += 2.0
    r_third = client.post(
        "/api/v1/location/resolve",
        json={"latitude": _CANARY_LAT, "longitude": _CANARY_LON},
    )
    assert r_third.status_code == 429
    assert r_third.json()["error"]["code"] == "LOCATION_RATE_LIMITED"
    assert int(r_third.headers["retry-after"]) >= 50
    assert r_third.headers.get("cache-control") == "no-store, private"
    assert spy.call_count == 2

    # Advance past the 60s sliding window -> next valid call succeeds (200)
    clock_now[0] += 61.0
    r_after_window = client.post(
        "/api/v1/location/resolve",
        json={"latitude": _CANARY_LAT, "longitude": _CANARY_LON},
    )
    assert r_after_window.status_code == 200
    assert spy.call_count == 3


# ---------------------------------------------------------------------------
# 55-59. Disabled/Unavailable Manual Fallback, No Profile Mutation, & OpenAPI
# ---------------------------------------------------------------------------
def test_disabled_location_service_returns_503_while_manual_profile_update_remains_functional(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    disabled_settings = Settings(_env_file=None, location_enabled=False, location_provider="disabled")
    monkeypatch.setattr(location_api_mod, "get_settings", lambda: disabled_settings)

    citizen = _make_user(display_name=None, taluka_name=None)
    app.dependency_overrides[get_current_user] = lambda: citizen

    client = TestClient(app)

    # Location resolve cleanly signals LOCATION_SERVICE_DISABLED (503)
    r_loc = client.post(
        "/api/v1/location/resolve",
        json={"latitude": _CANARY_LAT, "longitude": _CANARY_LON},
    )
    assert r_loc.status_code == 503
    assert r_loc.json()["error"]["code"] == "LOCATION_SERVICE_DISABLED"

    # 55-58. Existing PATCH /api/v1/profiles/me still works independently with manual taluka selection!
    import backend.app.api.v1.profiles as profiles_api_mod

    profile_row = SimpleNamespace(
        id=citizen.user_id,
        display_name=None,
        preferred_language="mr",
        taluka_name=None,
        platform_role="CITIZEN",
        is_active=True,
    )
    committed = False

    class _FakeProfileRepo:
        def __init__(self, session) -> None:
            pass

        def get_profile_by_id(self, uid):
            return profile_row if uid == profile_row.id else None

        def update_citizen_profile(self, uid, *, updates):
            if uid != profile_row.id:
                return SimpleNamespace(status="missing", profile=None)
            for k, v in updates.items():
                setattr(profile_row, k, v)
            return SimpleNamespace(status="updated", profile=profile_row)

        def commit(self) -> None:
            nonlocal committed
            committed = True

    class _FakeTalukaRepo:
        def __init__(self, session) -> None:
            pass

        def get_by_name(self, name: str):
            for t in SUPPORTED_NANDED_TALUKAS:
                if t.casefold() == name.strip().casefold():
                    return SimpleNamespace(name=t)
            return None

    from contextlib import contextmanager

    @contextmanager
    def _fake_writable():
        yield object()

    monkeypatch.setattr(profiles_api_mod, "ProfileRepository", _FakeProfileRepo)
    monkeypatch.setattr(profiles_api_mod, "TalukaRepository", _FakeTalukaRepo)
    app.dependency_overrides[get_writable_session_opener] = lambda: _fake_writable

    r_patch = client.patch(
        "/api/v1/profiles/me",
        json={
            "display_name": "संजय पाटील",
            "preferred_language": "mr",
            "taluka_name": "Nanded",
        },
    )
    assert r_patch.status_code == 200
    data = r_patch.json()
    assert data["profile_complete"] is True
    assert data["taluka_name"] == "Nanded"
    assert data["missing_fields"] == []
    assert committed is True

    # 59. AI_SYSTEM / Langfuse privacy detector still blocks raw GPS coordinates
    assert contains_forbidden_telemetry_pattern(f"{_CANARY_LAT}, {_CANARY_LON}") is True


def test_location_endpoint_registered_in_runtime_and_exported_openapi() -> None:
    runtime_spec = app.openapi()
    exported_spec = json.loads(
        (Path(__file__).resolve().parents[2] / "artifacts" / "openapi.json").read_text(
            encoding="utf-8"
        )
    )
    assert "/api/v1/location/resolve" in runtime_spec["paths"]
    op = runtime_spec["paths"]["/api/v1/location/resolve"]["post"]
    assert op["operationId"] == "resolveCitizenLocation"
    assert op["tags"] == ["Citizen Location"]
    assert runtime_spec == exported_spec


def test_repeated_on_demand_resolution_across_session_workflows_and_no_profile_overwrite(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify foreground repeated calls across onboarding, profile edit, grievance intake,
    voice intake, clarification, and travel outside Nanded never mutate saved citizen profile."""
    sequence = [
        NormalizedAdministrativeCandidate(
            country_code="IN", state="Maharashtra", district="Nanded", subdistrict_candidates=("Nanded",), locality="Vishnupuri"
        ),
        NormalizedAdministrativeCandidate(
            country_code="IN", state="Maharashtra", district="Nanded", subdistrict_candidates=("Hadgaon",), locality="Hadgaon Town"
        ),
        NormalizedAdministrativeCandidate(
            country_code="IN", state="Maharashtra", district="Pune", subdistrict_candidates=("Haveli",), locality="Shivajinagar"
        ),
        NormalizedAdministrativeCandidate(
            country_code="IN", state="Maharashtra", district="Nanded", subdistrict_candidates=("Kinwat",), locality="Kinwat"
        ),
    ]
    call_idx = 0

    class _SeqProvider:
        provider_name = "seq"

        def reverse_geocode(self, **kwargs):
            nonlocal call_idx
            cand = sequence[call_idx]
            call_idx += 1
            return cand

    enabled_settings = Settings(
        _env_file=None,
        location_enabled=True,
        location_provider="nominatim",
        location_geocoding_base_url="https://geo.example.invalid",
        location_geocoding_user_agent="NyaySaathi-Test/1.0",
    )
    clock_now = [100.0]
    limiter = InMemoryLocationRateLimiter(
        per_user_per_minute=20,
        provider_requests_per_second=1.0,
        clock=lambda: clock_now[0],
    )
    monkeypatch.setattr(location_api_mod, "get_settings", lambda: enabled_settings)
    monkeypatch.setattr(location_api_mod, "build_geocoding_provider", lambda s: _SeqProvider())
    monkeypatch.setattr(location_api_mod, "get_shared_location_rate_limiter", lambda s: limiter)
    monkeypatch.setattr(
        location_api_mod,
        "load_supported_talukas_from_repository",
        lambda repo: SUPPORTED_NANDED_TALUKAS,
    )

    def _ref_db():
        yield object()

    # Citizen already has a completed profile in Nanded — repeated foreground lookups must work
    # AND must never mutate their saved residential taluka even when travelling outside Nanded!
    citizen = _make_user(display_name="संजय पाटील", taluka_name="Nanded")
    app.dependency_overrides[get_current_user] = lambda: citizen
    app.dependency_overrides[get_reference_db] = _ref_db

    client = TestClient(app)

    purposes_and_expected = [
        ("onboarding", "MATCHED", "Nanded", True),
        ("grievance_intake", "MATCHED", "Hadgaon", True),
        ("voice_intake", "OUTSIDE_SERVICE_AREA", None, False),
        ("clarification", "MATCHED", "Kinwat", True),
    ]
    for purpose, exp_status, exp_taluka, exp_dist in purposes_and_expected:
        clock_now[0] += 2.0
        resp = client.post(
            "/api/v1/location/resolve",
            json={
                "latitude": _CANARY_LAT,
                "longitude": _CANARY_LON,
                "accuracy_meters": 20,
                "purpose": purpose,
            },
        )
        assert resp.status_code == 200
        assert resp.headers.get("cache-control") == "no-store, private"
        body = resp.json()
        assert body["resolution_status"] == exp_status
        assert body["location"]["taluka_name"] == exp_taluka
        assert body["supported_district"] is exp_dist
        assert body["requires_confirmation"] is True
        assert body["manual_entry_allowed"] is True
        # Saved residential profile taluka remains untouched across all foreground calls!
        assert citizen.taluka_name == "Nanded"

    # Invalid purpose or permission_state is rejected 422 without leaking raw values or calling provider
    r_bad_purpose = client.post(
        "/api/v1/location/resolve",
        json={"latitude": _CANARY_LAT, "longitude": _CANARY_LON, "purpose": "continuous_gps"},
    )
    assert r_bad_purpose.status_code == 422
    assert "continuous_gps" not in r_bad_purpose.text
    assert str(_CANARY_LAT) not in r_bad_purpose.text
    assert call_idx == 4


def test_a01_intake_scrubs_precise_coordinates_before_llm_prompt_and_extraction() -> None:
    """Requirement 16: No precise GPS coordinates are transmitted to AI models (Ollama/A01)."""
    from backend.app.database.catalog import load_catalog
    from backend.app.intelligence.agents.a01_intake import run_a01_intake
    from backend.app.intelligence.orchestration.contracts import (
        AgentId,
        CallerScope,
        CatalogPolicyMasterAdapter,
    )

    captured_prompts: list[str] = []

    class _SpyLLMClient:
        model_name = "spy-qwen"

        def extract_structured(self, *, system_prompt: str, user_prompt: str, schema, **kwargs):
            captured_prompts.append(system_prompt + "\n" + user_prompt)
            return schema.model_validate(
                {
                    "title": "Water pipeline leak in Hadgaon",
                    "preferred_language": "en",
                    "category_id": "CAT_WATER_SUPPLY",
                    "taluka_name": "Hadgaon",
                    "location_description": "Near main square",
                    "survival_risk_signal": False,
                    "confidence": 0.9,
                }
            )

    master = CatalogPolicyMasterAdapter(load_catalog())
    caller_scope = CallerScope(
        caller_id=str(_make_user().user_id),
        role="CITIZEN",
        agent_id=AgentId.A01,
        trace_id="trace-a01-loc-privacy",
    )
    state = {
        "caller_scope": caller_scope.model_dump(mode="json"),
        "raw_text": (
            f"Drinking water pipeline is leaking at {_CANARY_LAT}, {_CANARY_LON} "
            f"and geo:19.1383,77.3210 in Hadgaon taluka since yesterday."
        ),
        "location_description": f"lat={_CANARY_LAT}, lon={_CANARY_LON} near water tank",
        "locale": "en",
        "trace": [],
    }
    out = run_a01_intake(state, master_port=master, llm_client=_SpyLLMClient())
    assert len(captured_prompts) == 1
    assert str(_CANARY_LAT) not in captured_prompts[0]
    assert str(_CANARY_LON) not in captured_prompts[0]
    assert "19.1383" not in captured_prompts[0]
    assert "77.3210" not in captured_prompts[0]
    assert "[REDACTED_LOCATION]" in captured_prompts[0]
    assert str(_CANARY_LAT) not in (out["a01"].get("description_redacted") or "")
    assert str(_CANARY_LON) not in (out["a01"].get("location_description_redacted") or "")


def test_production_session_factory_path_closes_readonly_session_before_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify the REAL production session-opening path (not dependency override) enforces
    SET TRANSACTION READ ONLY and closes the session before external HTTP geocoding."""
    events: list[str] = []

    class _FakeScalar:
        def __init__(self, value):
            self._value = value

        def scalar_one(self):
            return self._value

    class _FakeConn:
        def execute(self, stmt):
            sql_text = str(stmt)
            if "SET TRANSACTION READ ONLY" in sql_text:
                events.append("set_ro")
                return _FakeScalar(None)
            if "SHOW transaction_read_only" in sql_text:
                events.append("show_ro")
                return _FakeScalar("on")
            raise AssertionError(f"Unexpected SQL: {sql_text}")

    class _FakeSession:
        def connection(self):
            return _FakeConn()

        def rollback(self):
            events.append("rollback")

        def close(self):
            events.append("session_closed")

    def _fake_session_factory():
        events.append("session_opened")
        return _FakeSession()

    spy = _SpyProvider(on_call=lambda: events.append("provider_called"))
    clock_now = [100.0]
    limiter = InMemoryLocationRateLimiter(
        per_user_per_minute=10,
        provider_requests_per_second=1.0,
        clock=lambda: clock_now[0],
    )
    enabled_settings = Settings(
        _env_file=None,
        location_enabled=True,
        location_provider="nominatim",
        location_geocoding_base_url="https://geo.example.invalid",
        location_geocoding_user_agent="NyaySaathi-Test/1.0",
    )
    monkeypatch.setattr(location_api_mod, "get_settings", lambda: enabled_settings)
    monkeypatch.setattr(location_api_mod, "get_session_factory", lambda: _fake_session_factory)
    monkeypatch.setattr(location_api_mod, "build_geocoding_provider", lambda cfg: spy)
    monkeypatch.setattr(location_api_mod, "get_shared_location_rate_limiter", lambda cfg: limiter)
    monkeypatch.setattr(
        location_api_mod,
        "load_supported_talukas_from_repository",
        lambda repo: SUPPORTED_NANDED_TALUKAS,
    )
    # Intentionally do NOT override get_reference_db so production get_session_factory() runs!
    app.dependency_overrides[get_current_user] = lambda: _make_user(display_name=None, taluka_name=None)

    client = TestClient(app)
    resp = client.post("/api/v1/location/resolve", json={"latitude": _CANARY_LAT, "longitude": _CANARY_LON})
    assert resp.status_code == 200
    assert events == ["session_opened", "set_ro", "show_ro", "session_closed", "provider_called"]


def test_cors_exposes_retry_after_and_enforces_private_headers_across_status_codes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """IMP-01: Allowed origin sees Retry-After exposed via CORS; unauthorized origin gets no access;
    401/403/422/429/503/200 location responses consistently apply private/no-store headers."""
    from backend.app.core.config import get_settings

    allowed_origin = get_settings().cors_allowed_origins[0]
    evil_origin = "https://untrusted-evil.example"

    clock_now = [500.0]
    limiter = InMemoryLocationRateLimiter(
        per_user_per_minute=1,
        provider_requests_per_second=1.0,
        clock=lambda: clock_now[0],
    )
    spy = _SpyProvider()
    enabled_settings = Settings(
        _env_file=None,
        location_enabled=True,
        location_provider="nominatim",
        location_geocoding_base_url="https://geo.example.invalid",
        location_geocoding_user_agent="NyaySaathi-Test/1.0",
    )
    monkeypatch.setattr(location_api_mod, "get_settings", lambda: enabled_settings)
    monkeypatch.setattr(location_api_mod, "build_geocoding_provider", lambda cfg: spy)
    monkeypatch.setattr(location_api_mod, "get_shared_location_rate_limiter", lambda cfg: limiter)
    monkeypatch.setattr(
        location_api_mod,
        "load_supported_talukas_from_repository",
        lambda repo: SUPPORTED_NANDED_TALUKAS,
    )

    def _ref_db():
        yield object()

    client = TestClient(app)

    # Preflight OPTIONS for allowed origin
    r_opt = client.options(
        "/api/v1/location/resolve",
        headers={
            "Origin": allowed_origin,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "Authorization, Content-Type",
        },
    )
    assert r_opt.status_code == 200
    assert r_opt.headers.get("access-control-allow-origin") == allowed_origin

    # 401 unauthenticated includes private cache-control
    r_401 = client.post(
        "/api/v1/location/resolve",
        headers={"Origin": allowed_origin},
        json={"latitude": _CANARY_LAT, "longitude": _CANARY_LON},
    )
    assert r_401.status_code == 401
    assert r_401.headers.get("cache-control") == "no-store, private"
    assert r_401.headers.get("access-control-allow-origin") == allowed_origin

    # 403 staff includes private cache-control & rejects unauthorized origin
    app.dependency_overrides[get_current_user] = lambda: _make_user(
        role=PlatformRole.STAFF, dept_role=DepartmentRole.OFFICER
    )
    r_403 = client.post(
        "/api/v1/location/resolve",
        headers={"Origin": evil_origin},
        json={"latitude": _CANARY_LAT, "longitude": _CANARY_LON},
    )
    assert r_403.status_code == 403
    assert r_403.headers.get("cache-control") == "no-store, private"
    assert "access-control-allow-origin" not in r_403.headers

    # Active citizen: 200 then 429 with Retry-After exposed to allowed origin
    app.dependency_overrides[get_current_user] = lambda: _make_user()
    app.dependency_overrides[get_reference_db] = _ref_db

    r_200 = client.post(
        "/api/v1/location/resolve",
        headers={"Origin": allowed_origin},
        json={"latitude": _CANARY_LAT, "longitude": _CANARY_LON},
    )
    assert r_200.status_code == 200
    assert r_200.headers.get("cache-control") == "no-store, private"
    assert r_200.headers.get("access-control-allow-origin") == allowed_origin
    assert "retry-after" in (r_200.headers.get("access-control-expose-headers") or "").lower()

    clock_now[0] += 2.0
    r_429 = client.post(
        "/api/v1/location/resolve",
        headers={"Origin": allowed_origin},
        json={"latitude": _CANARY_LAT, "longitude": _CANARY_LON},
    )
    assert r_429.status_code == 429
    assert int(r_429.headers["retry-after"]) >= 1
    assert r_429.headers.get("access-control-allow-origin") == allowed_origin
    assert "retry-after" in (r_429.headers.get("access-control-expose-headers") or "").lower()
    assert r_429.headers.get("cache-control") == "no-store, private"
    assert "authorization" in (r_429.headers.get("vary") or "").lower()
    assert "origin" in (r_429.headers.get("vary") or "").lower()

    # Unauthorized origin on 429 gets NO CORS grant
    r_429_evil = client.post(
        "/api/v1/location/resolve",
        headers={"Origin": evil_origin},
        json={"latitude": _CANARY_LAT, "longitude": _CANARY_LON},
    )
    assert r_429_evil.status_code == 429
    assert "access-control-allow-origin" not in r_429_evil.headers


def test_extreme_numeric_json_inputs_return_422_never_500_and_never_call_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FIX-06: Extreme integers (10**400), huge exponents, inf/nan, booleans, and malformed JSON
    must return sanitized 422 without HTTP 500 or provider calls."""
    spy = _SpyProvider()
    enabled_settings = Settings(
        _env_file=None,
        location_enabled=True,
        location_provider="nominatim",
        location_geocoding_base_url="https://geo.example.invalid",
        location_geocoding_user_agent="NyaySaathi-Test/1.0",
    )
    monkeypatch.setattr(location_api_mod, "get_settings", lambda: enabled_settings)
    monkeypatch.setattr(location_api_mod, "build_geocoding_provider", lambda cfg: spy)
    app.dependency_overrides[get_current_user] = lambda: _make_user()

    client = TestClient(app, raise_server_exceptions=False)
    huge_int = "1" + ("0" * 400)
    raw_payloads = [
        f'{{"latitude": {huge_int}, "longitude": 77.32}}',
        f'{{"latitude": -{huge_int}, "longitude": 77.32}}',
        f'{{"latitude": 19.13, "longitude": {huge_int}}}',
        f'{{"latitude": 19.13, "longitude": -{huge_int}}}',
        f'{{"latitude": 19.13, "longitude": 77.32, "accuracy_meters": {huge_int}}}',
        '{"latitude": 1e400, "longitude": 77.32}',
        '{"latitude": -1e400, "longitude": 77.32}',
        '{"latitude": 19.13, "longitude": 1e400}',
        '{"latitude": true, "longitude": 77.32}',
        '{"latitude": "19.138345", "longitude": 77.32}',
        '{"latitude": null, "longitude": 77.32}',
        '{"latitude": 19.13, "longitude": 77.32, "accuracy_meters": 0}',
        '{"latitude": 19.13, "longitude": 77.32, "accuracy_meters": -5}',
        '{"latitude": 19.13, "longitude": 77.32, "accuracy_meters": 100001}',
        '{"latitude": 19.13, broken json',
    ]
    for raw_body in raw_payloads:
        resp = client.post(
            "/api/v1/location/resolve",
            content=raw_body.encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        assert resp.status_code == 422, f"Expected 422 for {raw_body[:40]}, got {resp.status_code}"
        assert resp.json()["error"]["code"] == "VALIDATION_ERROR"
        assert resp.headers.get("cache-control") == "no-store, private"
        assert "19.138345" not in resp.text
        assert huge_int[:30] not in resp.text
    assert spy.call_count == 0


def test_ai_orchestration_production_precedence_and_checkpoint_coordinate_redaction() -> None:
    """IMP-02 & FIX-03: Verify real AIOrchestrationService enforces incident location precedence
    AND scrubs all GPS coordinate formats from A01 prompts, initial & resumed checkpoints,
    interrupt payloads, AI_SYSTEM audit store, and Langfuse telemetry."""
    from langgraph.checkpoint.memory import MemorySaver

    from backend.app.database.catalog import load_catalog
    from backend.app.intelligence.observability import InMemoryObservabilityAdapter
    from backend.app.intelligence.orchestration.contracts import CatalogPolicyMasterAdapter
    from backend.app.repositories.ai_audit import InMemoryAIAuditStore
    from backend.app.schemas.ai import (
        AIConfirmationClarifications,
        AIIntakeAnalyzeRequest,
        AIIntakeConfirmRequest,
    )
    from backend.app.services.ai_audit import AIAuditService
    from backend.app.services.ai_orchestration import AIOrchestrationService

    catalog = load_catalog()
    valid_cat_id = next(iter(catalog.categories.keys()))
    master = CatalogPolicyMasterAdapter(catalog)
    cp = MemorySaver()
    audit_store = InMemoryAIAuditStore()
    audit_svc = AIAuditService(memory_store=audit_store)
    obs = InMemoryObservabilityAdapter()

    svc = AIOrchestrationService(
        master_port=master,
        llm_client=None,
        checkpointer=cp,
        audit_service=audit_svc,
        observability=obs,
    )
    citizen = _make_user(display_name="रमेश देशमुख", taluka_name="Kinwat")

    # Case 1: Invalid explicit taluka_hint MUST require clarification — NEVER silently replaced by GPS ("Hadgaon") or profile ("Kinwat")!
    r_invalid = svc.analyze_citizen_intake(
        citizen,
        AIIntakeAnalyzeRequest(
            raw_text=(
                "Streetlight outage near 19.123456 77.123456 and 19°08'18\"N 77°19'15\"E "
                "and https://maps.google.com/?q=19.123456,77.123456 since two days."
            ),
            title="Streetlight outage in lane",
            category_id_hint=valid_cat_id,
            taluka_hint="NonexistentManualTaluka",
            suggested_device_taluka="Hadgaon",
            location_description="lat 19.123456 lon 77.123456 near temple",
        ),
    )
    assert r_invalid.status == "CLARIFICATION_REQUIRED"
    assert "taluka_name" in r_invalid.draft.missing_fields
    assert r_invalid.draft.taluka_name is None
    assert citizen.taluka_name == "Kinwat"

    # Inspect initial checkpoint state in MemorySaver: zero raw coordinates!
    ckpt_initial = cp.get({"configurable": {"thread_id": r_invalid.thread_id}})
    ckpt_initial_blob = json.dumps(ckpt_initial, default=str)
    for leaked in ("19.123456", "77.123456", "19°08", "maps.google.com"):
        assert leaked not in ckpt_initial_blob
        assert leaked not in json.dumps(r_invalid.model_dump(mode="json"))

    # Case 2: Resume with clarification containing another coordinate format + explicit valid taluka
    r_resumed = svc.confirm_citizen_intake(
        citizen,
        thread_id=r_invalid.thread_id,
        payload=AIIntakeConfirmRequest(
            confirmed=True,
            clarifications=AIConfirmationClarifications(
                taluka_name="Loha",
                location_description='{"latitude":19.123456,"longitude":77.123456} near bus stand',
            ),
        ),
    )
    ckpt_resumed = cp.get({"configurable": {"thread_id": r_invalid.thread_id}})
    ckpt_resumed_blob = json.dumps(ckpt_resumed, default=str)
    for leaked in ("19.123456", "77.123456"):
        assert leaked not in ckpt_resumed_blob
        assert leaked not in json.dumps(r_resumed.model_dump(mode="json"))
    assert r_resumed.draft.taluka_name == "Loha"
    assert citizen.taluka_name == "Kinwat"

    # Case 3: Missing explicit taluka_hint + valid suggested_device_taluka -> editable suggestion requiring confirmation
    r_suggested = svc.analyze_citizen_intake(
        citizen,
        AIIntakeAnalyzeRequest(
            raw_text="Water pipeline leakage near main square causing flooding since yesterday morning.",
            title="Water pipeline leakage near square",
            category_id_hint=valid_cat_id,
            taluka_hint=None,
            suggested_device_taluka="Hadgaon",
        ),
    )
    assert r_suggested.status == "AWAITING_CONFIRMATION"
    assert r_suggested.submission_ready is False
    assert r_suggested.requires_confirmation is True
    assert r_suggested.draft.taluka_name == "Hadgaon"
    assert citizen.taluka_name == "Kinwat"

    # Case 4: Valid explicit taluka_hint="Biloli" is preserved over suggested_device_taluka="Hadgaon" & profile="Kinwat"
    r_explicit = svc.analyze_citizen_intake(
        citizen,
        AIIntakeAnalyzeRequest(
            raw_text="Drainage blockage causing water logging on the road for three days.",
            title="Drainage blockage on road",
            category_id_hint=valid_cat_id,
            taluka_hint="Biloli",
            suggested_device_taluka="Hadgaon",
        ),
    )
    assert r_explicit.draft.taluka_name == "Biloli"
    assert r_explicit.submission_ready is False
    assert citizen.taluka_name == "Kinwat"

    # Verify AI_SYSTEM audit store & Langfuse observations contain ZERO coordinates!
    audit_blob = json.dumps(
        [(r.__dict__, [e.__dict__ for e in audit_store.list_events_for_run(r.id)]) for r in audit_store.list_runs()],
        default=str,
    )
    obs_blob = json.dumps(
        {
            "traces": obs.traces,
            "observations": obs.observations,
            "generations": obs.generations,
            "fallbacks": obs.fallbacks,
            "failures": obs.failures,
        },
        default=str,
    )
    for leaked in ("19.123456", "77.123456", "19°08", "maps.google.com"):
        assert leaked not in audit_blob
        assert leaked not in obs_blob
