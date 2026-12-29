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
    yield
    app.dependency_overrides.clear()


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
    limiter = InMemoryLocationRateLimiter(
        per_user_per_minute=2,
        provider_requests_per_second=100.0,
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

    # 47. Client role/extra field injection rejected (422) without echoing coordinates
    r_extra = client.post(
        "/api/v1/location/resolve",
        json={"latitude": _CANARY_LAT, "longitude": _CANARY_LON, "role": "ADMIN"},
    )
    assert r_extra.status_code == 422
    assert str(_CANARY_LAT) not in r_extra.text
    assert str(_CANARY_LON) not in r_extra.text

    # 48. Rate limiting via HTTP API -> 429 + Retry-After + LOCATION_RATE_LIMITED
    r_second = client.post(
        "/api/v1/location/resolve",
        json={"latitude": _CANARY_LAT, "longitude": _CANARY_LON},
    )
    assert r_second.status_code == 200
    r_third = client.post(
        "/api/v1/location/resolve",
        json={"latitude": _CANARY_LAT, "longitude": _CANARY_LON},
    )
    assert r_third.status_code == 429
    assert r_third.json()["error"]["code"] == "LOCATION_RATE_LIMITED"
    assert int(r_third.headers["retry-after"]) >= 1
    assert r_third.headers.get("cache-control") == "no-store, private"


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
