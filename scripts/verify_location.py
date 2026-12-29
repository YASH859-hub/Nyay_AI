"""Phase 6.6 Offline Verification Script for Location-Assisted Citizen Onboarding.

Executes strictly offline with zero hosted Supabase access, zero external network
requests, zero model downloads, and zero database mutations.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import socket
import sys
import uuid

from fastapi.testclient import TestClient
import httpx
from pydantic import ValidationError

import backend.app.api.v1.location as location_api_mod
from backend.app.api.auth_dependencies import get_current_user
from backend.app.api.dependencies import get_reference_db
from backend.app.core.config import Settings
from backend.app.integrations.geocoding import (
    DisabledGeocodingProvider,
    GeocodingUnavailableError,
    NominatimCompatibleGeocodingProvider,
    NormalizedAdministrativeCandidate,
    build_geocoding_provider,
)
from backend.app.intelligence.orchestration.contracts import CatalogPolicyMasterAdapter
from backend.app.main import app
from backend.app.schemas.auth import AuthenticatedUserContext, DepartmentMembershipSummary
from backend.app.schemas.identity import DepartmentRole, PlatformRole, PreferredLanguage
from backend.app.schemas.location import LocationResolveRequest
from backend.app.services.exceptions import LocationRateLimitError
from backend.app.services.location import (
    InMemoryLocationRateLimiter,
    LocationResolutionService,
    classify_administrative_candidate,
)

MANDATORY_CHECKS: tuple[str, ...] = (
    "config_defaults_and_secret_redaction",
    "schema_validation_and_repr_redaction",
    "auth_and_role_enforcement",
    "nanded_taluka_normalization_and_aliases",
    "unsupported_ambiguous_and_low_accuracy_handling",
    "provider_fault_injection_and_zero_network",
    "rate_limiting_and_retry_after",
    "privacy_and_zero_db_session_retention",
    "openapi_registration_and_parity",
    "manual_profile_fallback_compatibility",
    "foreground_reuse_and_cross_pipeline_privacy",
)

_TALUKAS = CatalogPolicyMasterAdapter.DEFAULT_TALUKAS


@dataclass(frozen=True)
class _CheckOutcome:
    name: str
    status: str  # PASS | FAIL | SKIP
    detail: str


def _citizen_user(*, is_active: bool = True, role: PlatformRole = PlatformRole.CITIZEN) -> AuthenticatedUserContext:
    memberships = (
        (DepartmentMembershipSummary(department_id="D001", department_role=DepartmentRole.OFFICER),)
        if role == PlatformRole.STAFF
        else ()
    )
    return AuthenticatedUserContext(
        user_id=uuid.UUID("33333333-4444-4555-8666-777777777777"),
        display_name=None,
        platform_role=role,
        preferred_language=PreferredLanguage.MARATHI,
        taluka_name=None,
        is_active=is_active,
        department_memberships=memberships,
    )


def run_offline_verification() -> list[_CheckOutcome]:
    outcomes: list[_CheckOutcome] = []
    orig_create_conn = socket.create_connection

    def _forbid_network(*args, **kwargs):
        raise AssertionError("External network connection attempted during offline verification!")

    socket.create_connection = _forbid_network  # type: ignore[assignment]
    try:
        # 1. Configuration defaults & secret redaction
        cfg = Settings(_env_file=None)
        cfg_ok = (
            cfg.location_enabled is False
            and cfg.location_provider == "disabled"
            and isinstance(build_geocoding_provider(cfg), DisabledGeocodingProvider)
        )
        sec_cfg = Settings(
            _env_file=None,
            location_enabled=True,
            location_provider="nominatim",
            location_geocoding_base_url="https://geo.example.gov.in",
            location_geocoding_api_key="verify-secret-key-999",
            location_geocoding_user_agent="NyaySaathi/1.0",
        )
        cfg_ok = cfg_ok and ("verify-secret-key-999" not in repr(sec_cfg))
        outcomes.append(_CheckOutcome("config_defaults_and_secret_redaction", "PASS" if cfg_ok else "FAIL", "disabled by default; SecretStr redacted"))

        # 2. Schema validation & repr redaction
        valid_req = LocationResolveRequest(latitude=19.1383, longitude=77.3210, accuracy_meters=35, locale=PreferredLanguage.MARATHI)
        rejected_bad = True
        for bad in (
            {"latitude": True, "longitude": 77.32},
            {"latitude": float("nan"), "longitude": 77.32},
            {"latitude": 91.0, "longitude": 77.32},
            {"latitude": 19.13, "longitude": 77.32, "role": "ADMIN"},
        ):
            try:
                LocationResolveRequest.model_validate(bad)
                rejected_bad = False
            except ValidationError:
                pass
        schema_ok = rejected_bad and ("19.1383" not in repr(valid_req)) and ("77.321" not in repr(valid_req))
        outcomes.append(_CheckOutcome("schema_validation_and_repr_redaction", "PASS" if schema_ok else "FAIL", "strict bounds, no bool/NaN/extra, redacted repr"))

        # 3. Auth & role enforcement
        client = TestClient(app)
        app.dependency_overrides.clear()
        r401 = client.post("/api/v1/location/resolve", json={"latitude": 19.1383, "longitude": 77.3210})
        app.dependency_overrides[get_current_user] = lambda: _citizen_user(role=PlatformRole.STAFF)
        r403_staff = client.post("/api/v1/location/resolve", json={"latitude": 19.1383, "longitude": 77.3210})
        app.dependency_overrides[get_current_user] = lambda: _citizen_user(is_active=False)
        r403_inactive = client.post("/api/v1/location/resolve", json={"latitude": 19.1383, "longitude": 77.3210})
        app.dependency_overrides.clear()
        auth_ok = r401.status_code == 401 and r403_staff.status_code == 403 and r403_inactive.status_code == 403
        outcomes.append(_CheckOutcome("auth_and_role_enforcement", "PASS" if auth_ok else "FAIL", f"401={r401.status_code} 403_staff={r403_staff.status_code} 403_inactive={r403_inactive.status_code}"))

        # 4. Nanded taluka normalization & EN/MR/HI aliases
        r_en = classify_administrative_candidate(
            NormalizedAdministrativeCandidate(country_code="IN", state="Maharashtra", district="Nanded", subdistrict_candidates=("Hadgaon Taluka",)),
            supported_talukas=_TALUKAS,
        )
        r_mr = classify_administrative_candidate(
            NormalizedAdministrativeCandidate(country_code="IN", state="महाराष्ट्र", district="नांदेड जिल्हा", subdistrict_candidates=("नांदेड तालुका",)),
            supported_talukas=_TALUKAS,
        )
        r_hi = classify_administrative_candidate(
            NormalizedAdministrativeCandidate(country_code="IN", state="Maharashtra", district="नांदेड़ जिला", subdistrict_candidates=("कंधार तहसील",)),
            supported_talukas=_TALUKAS,
        )
        norm_ok = (
            r_en.resolution_status == "MATCHED" and r_en.location.taluka_name == "Hadgaon"
            and r_mr.resolution_status == "MATCHED" and r_mr.location.taluka_name == "Nanded"
            and r_hi.resolution_status == "MATCHED" and r_hi.location.taluka_name == "Kandhar"
        )
        outcomes.append(_CheckOutcome("nanded_taluka_normalization_and_aliases", "PASS" if norm_ok else "FAIL", "EN/MR/HI canonical matching OK"))

        # 5. Unsupported, ambiguous, outside, & low accuracy handling
        r_out = classify_administrative_candidate(
            NormalizedAdministrativeCandidate(country_code="IN", state="Maharashtra", district="Pune", subdistrict_candidates=("Nanded",)),
            supported_talukas=_TALUKAS,
        )
        r_amb = classify_administrative_candidate(
            NormalizedAdministrativeCandidate(country_code="IN", state="Maharashtra", district="Nanded", subdistrict_candidates=("Hadgaon", "Loha")),
            supported_talukas=_TALUKAS,
        )
        r_no_tal = classify_administrative_candidate(
            NormalizedAdministrativeCandidate(country_code="IN", state="Maharashtra", district="Nanded", subdistrict_candidates=("Nanded District",), locality="Nanded"),
            supported_talukas=_TALUKAS,
        )

        class _NeverCalledProvider:
            provider_name = "stub"

            def reverse_geocode(self, **kw):
                raise AssertionError("Low-accuracy request should not invoke external provider!")

        r_low = LocationResolutionService(
            provider=_NeverCalledProvider(),
            supported_talukas=_TALUKAS,
            max_accuracy_meters=1000.0,
            enabled=True,
        ).resolve(_citizen_user(), LocationResolveRequest(latitude=19.1383, longitude=77.3210, accuracy_meters=2500.0))

        edge_ok = (
            r_out.resolution_status == "OUTSIDE_SERVICE_AREA" and r_out.supported_district is False
            and r_amb.resolution_status == "AMBIGUOUS" and r_amb.reason_code == "AMBIGUOUS_TALUKA"
            and r_no_tal.resolution_status == "PARTIAL" and r_no_tal.reason_code == "TALUKA_NOT_IDENTIFIED"
            and r_low.resolution_status == "LOW_ACCURACY" and r_low.reason_code == "LOCATION_ACCURACY_LOW"
        )
        outcomes.append(_CheckOutcome("unsupported_ambiguous_and_low_accuracy_handling", "PASS" if edge_ok else "FAIL", "outside/ambiguous/district-echo/low-accuracy verified"))

        # 6. Provider fault injection (redirect, 503, oversized, invalid JSON) + zero network
        fault_ok = True
        for handler in (
            lambda req: httpx.Response(302, headers={"Location": "https://evil.invalid"}),
            lambda req: httpx.Response(503, text="down"),
            lambda req: httpx.Response(200, text="not-json"),
            lambda req: httpx.Response(200, content=b"{" + b" " * 5000 + b"}"),
        ):
            prov = NominatimCompatibleGeocodingProvider(
                base_url="https://geo.example.invalid",
                user_agent="NyaySaathi-Verify/1.0",
                api_key="verify-secret-key-999",
                max_response_bytes=1024,
                transport=httpx.MockTransport(handler),
            )
            try:
                prov.reverse_geocode(latitude=19.1383, longitude=77.3210)
                fault_ok = False
            except GeocodingUnavailableError as exc:
                if "19.1383" in str(exc) or "verify-secret-key-999" in str(exc):
                    fault_ok = False
        outcomes.append(_CheckOutcome("provider_fault_injection_and_zero_network", "PASS" if fault_ok else "FAIL", "redirect/503/invalid-json/oversized sanitized"))

        # 7. Rate limiting & Retry-After
        clock = [100.0]
        limiter = InMemoryLocationRateLimiter(per_user_per_minute=1, provider_requests_per_second=1.0, clock=lambda: clock[0])
        limiter.check_and_consume(user_id="verify-user-1")
        rl_ok = False
        try:
            clock[0] += 2.0
            limiter.check_and_consume(user_id="verify-user-1")
        except LocationRateLimitError as exc:
            rl_ok = exc.status_code == 429 and exc.error_code == "LOCATION_RATE_LIMITED" and (exc.retry_after_seconds or 0) >= 1
        outcomes.append(_CheckOutcome("rate_limiting_and_retry_after", "PASS" if rl_ok else "FAIL", "429 + Retry-After verified"))

        # 8. Privacy & zero DB session retention during provider call
        open_sessions = 0
        observed_during_call: list[int] = []

        def _track_ref_db():
            nonlocal open_sessions
            open_sessions += 1
            try:
                yield object()
            finally:
                open_sessions -= 1

        class _TrackProvider:
            provider_name = "track"

            def reverse_geocode(self, **kw):
                observed_during_call.append(open_sessions)
                return NormalizedAdministrativeCandidate(
                    country_code="IN",
                    state="Maharashtra",
                    district="Nanded",
                    subdistrict_candidates=("Nanded",),
                    locality="Vishnupuri",
                    postal_code="431606",
                )

        orig_get_settings = location_api_mod.get_settings
        orig_build_prov = location_api_mod.build_geocoding_provider
        orig_load_tal = location_api_mod.load_supported_talukas_from_repository
        orig_get_lim = location_api_mod.get_shared_location_rate_limiter
        try:
            location_api_mod.get_settings = lambda: sec_cfg  # type: ignore[assignment]
            location_api_mod.build_geocoding_provider = lambda s: _TrackProvider()  # type: ignore[assignment]
            location_api_mod.load_supported_talukas_from_repository = lambda r: _TALUKAS  # type: ignore[assignment]
            location_api_mod.get_shared_location_rate_limiter = lambda s: InMemoryLocationRateLimiter(per_user_per_minute=10, provider_requests_per_second=100.0)  # type: ignore[assignment]
            app.dependency_overrides[get_current_user] = lambda: _citizen_user()
            app.dependency_overrides[get_reference_db] = _track_ref_db
            r_ok = client.post("/api/v1/location/resolve", json={"latitude": 19.138345, "longitude": 77.321098})
        finally:
            location_api_mod.get_settings = orig_get_settings
            location_api_mod.build_geocoding_provider = orig_build_prov
            location_api_mod.load_supported_talukas_from_repository = orig_load_tal
            location_api_mod.get_shared_location_rate_limiter = orig_get_lim
            app.dependency_overrides.clear()

        priv_ok = (
            r_ok.status_code == 200
            and open_sessions == 0
            and observed_during_call == [0]
            and r_ok.headers.get("cache-control") == "no-store, private"
            and "19.138345" not in r_ok.text
            and "77.321098" not in r_ok.text
        )
        outcomes.append(_CheckOutcome("privacy_and_zero_db_session_retention", "PASS" if priv_ok else "FAIL", f"status={r_ok.status_code} sessions_open_during_http={observed_during_call}"))

        # 9. OpenAPI registration & parity
        repo_root = Path(__file__).resolve().parents[1]
        runtime_spec = app.openapi()
        exported_spec = json.loads((repo_root / "artifacts" / "openapi.json").read_text(encoding="utf-8"))
        openapi_ok = "/api/v1/location/resolve" in runtime_spec["paths"] and runtime_spec == exported_spec
        outcomes.append(_CheckOutcome("openapi_registration_and_parity", "PASS" if openapi_ok else "FAIL", f"paths={len(runtime_spec['paths'])}"))

        # 10. Manual fallback compatibility when disabled
        orig_get_settings2 = location_api_mod.get_settings
        try:
            location_api_mod.get_settings = lambda: cfg  # type: ignore[assignment]
            app.dependency_overrides[get_current_user] = lambda: _citizen_user()
            r_dis = client.post("/api/v1/location/resolve", json={"latitude": 19.1383, "longitude": 77.3210})
        finally:
            location_api_mod.get_settings = orig_get_settings2
            app.dependency_overrides.clear()
        manual_ok = (
            r_dis.status_code == 503
            and r_dis.json().get("error", {}).get("code") == "LOCATION_SERVICE_DISABLED"
            and "/api/v1/profiles/me" in runtime_spec["paths"]
            and "/api/v1/talukas" in runtime_spec["paths"]
        )
        outcomes.append(_CheckOutcome("manual_profile_fallback_compatibility", "PASS" if manual_ok else "FAIL", "503 LOCATION_SERVICE_DISABLED preserves manual onboarding routes"))

        # 11. Foreground multi-workflow reuse, non-overwrite rules & cross-pipeline coordinate privacy
        from backend.app.automation.events import DeliveryEvent
        from backend.app.intelligence.observability.privacy import (
            contains_forbidden_telemetry_pattern,
            project_langfuse_metadata,
        )
        from backend.app.intelligence.orchestration.redaction import (
            redact_text,
            sanitize_trace_metadata,
        )
        from backend.app.services.location import resolve_incident_location_suggestion

        purposes_ok = all(
            LocationResolveRequest(latitude=19.1383, longitude=77.3210, purpose=p).purpose == p  # type: ignore[arg-type]
            for p in ("onboarding", "profile_edit", "grievance_intake", "voice_intake", "clarification", "incident_matching")
        )
        perm_rejected = False
        try:
            LocationResolveRequest.model_validate({"latitude": 19.1383, "longitude": 77.3210, "permission_state": "granted"})
        except ValidationError:
            perm_rejected = True

        dec_explicit = resolve_incident_location_suggestion(
            saved_residential_taluka="Nanded",
            device_resolution=r_en,  # Hadgaon
            explicit_incident_taluka="Kinwat",
            supported_talukas=_TALUKAS,
        )
        dec_travel = resolve_incident_location_suggestion(
            saved_residential_taluka="Nanded",
            device_resolution=r_out,  # Pune (OUTSIDE_SERVICE_AREA)
            explicit_incident_taluka=None,
            supported_talukas=_TALUKAS,
        )
        redacted_msg = redact_text("Leak at 19.138345, 77.321098 and geo:19.1383,77.3210")
        scrub_ok = (
            "19.138345" not in redacted_msg
            and "77.321098" not in redacted_msg
            and "[REDACTED_LOCATION]" in redacted_msg
            and sanitize_trace_metadata({"latitude": 19.1383, "permission_state": "granted", "ok": True}) == {"ok": True}
            and contains_forbidden_telemetry_pattern("lat=19.1383")
            and "latitude" not in project_langfuse_metadata({"latitude": 19.1383, "status": "COMPLETED"})
        )
        notif_rejected = False
        try:
            DeliveryEvent.model_validate(
                {
                    "event_id": "evt-1",
                    "action_key": "act-1",
                    "delivery_id": "dlv-1",
                    "trace_id": "trc-1",
                    "alias": "citizen-demo",
                    "locale": "mr",
                    "template": "grievance_registered",
                    "channel": "sms",
                    "latitude": 19.1383,
                }
            )
        except ValidationError:
            notif_rejected = True

        fg_ok = (
            purposes_ok
            and perm_rejected
            and dec_explicit.suggested_incident_taluka == "Kinwat"
            and dec_explicit.saved_residential_taluka == "Nanded"
            and dec_explicit.explicit_incident_preserved is True
            and dec_travel.saved_residential_taluka == "Nanded"
            and dec_travel.manual_entry_allowed is True
            and scrub_ok
            and notif_rejected
        )
        outcomes.append(
            _CheckOutcome(
                "foreground_reuse_and_cross_pipeline_privacy",
                "PASS" if fg_ok else "FAIL",
                "6 foreground purposes, non-overwrite separation, AI/Langfuse/notification coord scrub verified",
            )
        )
    finally:
        socket.create_connection = orig_create_conn  # type: ignore[assignment]
        app.dependency_overrides.clear()

    return outcomes


def main() -> int:
    outcomes = run_offline_verification()
    seen = {o.name for o in outcomes}
    for req in MANDATORY_CHECKS:
        if req not in seen:
            outcomes.append(_CheckOutcome(req, "FAIL", "mandatory check did not execute"))

    passed = sum(1 for o in outcomes if o.status == "PASS")
    failed = sum(1 for o in outcomes if o.status == "FAIL")
    skipped = sum(1 for o in outcomes if o.status == "SKIP")

    print("PHASE 6.6 LOCATION RESOLUTION VERIFICATION (OFFLINE)")
    for o in outcomes:
        print(f"{o.name:<50} {o.status}  ({o.detail})")
    print(f"Mandatory checks passed: {passed}/{len(MANDATORY_CHECKS)}")
    print(f"Mandatory checks failed: {failed}")
    print(f"Mandatory checks skipped: {skipped}")
    overall_ok = (failed == 0) and (skipped == 0) and (passed == len(MANDATORY_CHECKS))
    print(f"FINAL RESULT: {'PASS' if overall_ok else 'FAIL'}")
    return 0 if overall_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
