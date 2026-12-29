"""Phase 6.6 Offline Verification Script for Location-Assisted Citizen Onboarding.

Executes strictly offline with zero hosted Supabase access, zero external network
requests, zero model downloads, and zero database mutations. Every mandatory check
exercises actual production code with synthetic fixtures and mocked transports,
restores global state cleanly, and is repeatable within the same or separate processes.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import logging
from pathlib import Path
import socket
import uuid

from fastapi.testclient import TestClient
import httpx
from langgraph.checkpoint.memory import MemorySaver
from pydantic import ValidationError

import backend.app.api.v1.location as location_api_mod
from backend.app.api.auth_dependencies import get_current_user
from backend.app.api.dependencies import get_reference_db
from backend.app.automation.events import DeliveryEvent
from backend.app.core.config import Settings, get_settings
from backend.app.database.catalog import load_catalog
from backend.app.integrations.geocoding import (
    DisabledGeocodingProvider,
    GeocodingUnavailableError,
    NominatimCompatibleGeocodingProvider,
    NormalizedAdministrativeCandidate,
    build_geocoding_provider,
)
from backend.app.intelligence.agents.a01_intake import run_a01_intake
from backend.app.intelligence.observability import (
    InMemoryObservabilityAdapter,
    contains_forbidden_telemetry_pattern,
    project_langfuse_metadata,
)
from backend.app.intelligence.orchestration.contracts import (
    AgentId,
    CallerScope,
    CatalogPolicyMasterAdapter,
)
from backend.app.intelligence.orchestration.redaction import (
    redact_text,
    sanitize_trace_metadata,
)
from backend.app.main import app
from backend.app.repositories.ai_audit import InMemoryAIAuditStore
from backend.app.schemas.ai import (
    AIConfirmationClarifications,
    AIIntakeAnalyzeRequest,
    AIIntakeConfirmRequest,
)
from backend.app.schemas.auth import AuthenticatedUserContext, DepartmentMembershipSummary
from backend.app.schemas.identity import DepartmentRole, PlatformRole, PreferredLanguage
from backend.app.schemas.location import LocationResolveRequest
from backend.app.services.ai_audit import AIAuditService
from backend.app.services.ai_orchestration import AIOrchestrationService
from backend.app.services.exceptions import LocationRateLimitError
from backend.app.services.location import (
    InMemoryLocationRateLimiter,
    LocationResolutionService,
    classify_administrative_candidate,
    reset_shared_location_rate_limiter,
    resolve_incident_location_suggestion,
)

MANDATORY_CHECKS: tuple[str, ...] = (
    "config_defaults_and_secret_redaction",
    "schema_validation_and_repr_redaction",
    "extreme_integer_validation",
    "auth_and_role_enforcement_no_provider_call",
    "deterministic_user_rate_limits",
    "deterministic_provider_throttling",
    "rate_limiter_state_isolation_and_bounds",
    "httpx_logging_privacy_actual_adapter",
    "administrative_response_sanitization",
    "contradictory_district_and_state_handling",
    "municipality_only_and_missing_context_fallback",
    "multilingual_subdistrict_qualifiers",
    "coordinate_detection_across_formats",
    "a01_prompt_privacy",
    "initial_and_resumed_checkpoint_privacy",
    "ai_system_langfuse_and_notification_privacy",
    "browser_retry_after_cors_exposure",
    "explicit_incident_preservation_and_invalid_clarification",
    "privacy_and_zero_db_session_retention",
    "openapi_structural_consistency_and_manual_fallback",
)

_TALUKAS = CatalogPolicyMasterAdapter.DEFAULT_TALUKAS
_CANARY_LAT = 19.138345
_CANARY_LON = 77.321098
_CANARY_KEY = "verify-secret-canary-999"


@dataclass(frozen=True)
class _CheckOutcome:
    name: str
    status: str  # PASS | FAIL | SKIP
    detail: str


class _MemoryLogHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__(level=logging.DEBUG)
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(record.getMessage())


def _citizen_user(
    *,
    is_active: bool = True,
    role: PlatformRole = PlatformRole.CITIZEN,
    taluka_name: str | None = None,
) -> AuthenticatedUserContext:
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
        taluka_name=taluka_name,
        is_active=is_active,
        department_memberships=memberships,
    )


def run_offline_verification() -> list[_CheckOutcome]:
    outcomes: list[_CheckOutcome] = []
    orig_create_conn = socket.create_connection
    orig_overrides = dict(app.dependency_overrides)

    def _forbid_network(*args, **kwargs):
        raise AssertionError("External network connection attempted during offline verification!")

    socket.create_connection = _forbid_network  # type: ignore[assignment]
    reset_shared_location_rate_limiter()
    try:
        # 1. Configuration defaults & secret redaction
        cfg = Settings(_env_file=None)
        sec_cfg = Settings(
            _env_file=None,
            location_enabled=True,
            location_provider="nominatim",
            location_geocoding_base_url="https://geo.example.gov.in",
            location_geocoding_api_key=_CANARY_KEY,
            location_geocoding_user_agent="NyaySaathi/1.0",
        )
        cfg_ok = (
            cfg.location_enabled is False
            and cfg.location_provider == "disabled"
            and isinstance(build_geocoding_provider(cfg), DisabledGeocodingProvider)
            and (_CANARY_KEY not in repr(sec_cfg))
        )
        outcomes.append(
            _CheckOutcome(
                "config_defaults_and_secret_redaction",
                "PASS" if cfg_ok else "FAIL",
                "disabled by default; SecretStr redacted",
            )
        )

        # 2. Schema validation & repr redaction (including 6 foreground purposes & permission rejection)
        valid_req = LocationResolveRequest(
            latitude=_CANARY_LAT,
            longitude=_CANARY_LON,
            accuracy_meters=35,
            locale=PreferredLanguage.MARATHI,
            purpose="onboarding",
        )
        purposes_ok = all(
            LocationResolveRequest(latitude=19.13, longitude=77.32, purpose=p).purpose == p  # type: ignore[arg-type]
            for p in ("onboarding", "profile_edit", "grievance_intake", "voice_intake", "clarification", "incident_matching")
        )
        rejected_bad = True
        for bad in (
            {"latitude": True, "longitude": 77.32},
            {"latitude": float("nan"), "longitude": 77.32},
            {"latitude": 91.0, "longitude": 77.32},
            {"latitude": 19.13, "longitude": 77.32, "role": "ADMIN"},
            {"latitude": 19.13, "longitude": 77.32, "permission_state": "granted"},
        ):
            try:
                LocationResolveRequest.model_validate(bad)
                rejected_bad = False
            except ValidationError:
                pass
        schema_ok = (
            purposes_ok
            and rejected_bad
            and (str(_CANARY_LAT) not in repr(valid_req))
            and (str(_CANARY_LON) not in repr(valid_req))
        )
        outcomes.append(
            _CheckOutcome(
                "schema_validation_and_repr_redaction",
                "PASS" if schema_ok else "FAIL",
                "6 purposes, strict bounds, permission_state rejected, redacted repr",
            )
        )

        # 3. Extreme integer validation (10**400 -> 422, NEVER 500, zero provider calls)
        client = TestClient(app, raise_server_exceptions=False)
        extreme_schema_ok = True
        for extreme_payload in (
            {"latitude": 10**400, "longitude": 77.32},
            {"latitude": -(10**400), "longitude": 77.32},
            {"latitude": 19.13, "longitude": 10**400},
            {"latitude": 19.13, "longitude": 77.32, "accuracy_meters": 10**400},
        ):
            try:
                LocationResolveRequest.model_validate(extreme_payload)
                extreme_schema_ok = False
            except ValidationError:
                pass
        app.dependency_overrides[get_current_user] = lambda: _citizen_user()
        huge_str = "1" + ("0" * 400)
        r_huge = client.post(
            "/api/v1/location/resolve",
            content=f'{{"latitude": {huge_str}, "longitude": 77.32}}'.encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        app.dependency_overrides.clear()
        extreme_ok = (
            extreme_schema_ok
            and r_huge.status_code == 422
            and r_huge.json().get("error", {}).get("code") == "VALIDATION_ERROR"
            and (huge_str[:25] not in r_huge.text)
        )
        outcomes.append(
            _CheckOutcome(
                "extreme_integer_validation",
                "PASS" if extreme_ok else "FAIL",
                f"http_status={r_huge.status_code} (no 500)",
            )
        )

        # 4. Auth & role enforcement with zero unexpected provider invocation
        provider_invocations = 0

        class _CountingProvider:
            provider_name = "counting"

            def reverse_geocode(self, **kw):
                nonlocal provider_invocations
                provider_invocations += 1
                return NormalizedAdministrativeCandidate(resolved=False)

        orig_build_auth = location_api_mod.build_geocoding_provider
        orig_cfg_auth = location_api_mod.get_settings
        try:
            location_api_mod.get_settings = lambda: sec_cfg  # type: ignore[assignment]
            location_api_mod.build_geocoding_provider = lambda s: _CountingProvider()  # type: ignore[assignment]
            r401 = client.post("/api/v1/location/resolve", json={"latitude": 19.1383, "longitude": 77.3210})
            app.dependency_overrides[get_current_user] = lambda: _citizen_user(role=PlatformRole.STAFF)
            r403_staff = client.post("/api/v1/location/resolve", json={"latitude": 19.1383, "longitude": 77.3210})
            app.dependency_overrides[get_current_user] = lambda: _citizen_user(is_active=False)
            r403_inactive = client.post("/api/v1/location/resolve", json={"latitude": 19.1383, "longitude": 77.3210})
            app.dependency_overrides[get_current_user] = lambda: _citizen_user()
            r422_extra = client.post(
                "/api/v1/location/resolve",
                json={"latitude": 19.1383, "longitude": 77.3210, "role": "ADMIN"},
            )
        finally:
            location_api_mod.build_geocoding_provider = orig_build_auth
            location_api_mod.get_settings = orig_cfg_auth
            app.dependency_overrides.clear()

        auth_ok = (
            r401.status_code == 401
            and r403_staff.status_code == 403
            and r403_inactive.status_code == 403
            and r422_extra.status_code == 422
            and provider_invocations == 0
        )
        outcomes.append(
            _CheckOutcome(
                "auth_and_role_enforcement_no_provider_call",
                "PASS" if auth_ok else "FAIL",
                f"401={r401.status_code} 403_staff={r403_staff.status_code} 403_inact={r403_inactive.status_code} prov_calls={provider_invocations}",
            )
        )

        # 5. Deterministic user rate limits (fake clock, zero timing flakiness)
        u_clock = [1000.0]
        u_lim = InMemoryLocationRateLimiter(
            per_user_per_minute=2,
            provider_requests_per_second=1.0,
            clock=lambda: u_clock[0],
        )
        u_lim.check_and_consume(user_id="verify-u1")
        u_clock[0] += 2.0
        u_lim.check_and_consume(user_id="verify-u1")
        u_clock[0] += 2.0
        u_blocked = False
        try:
            u_lim.check_and_consume(user_id="verify-u1")
        except LocationRateLimitError as exc:
            u_blocked = exc.status_code == 429 and (exc.retry_after_seconds or 0) >= 50
        u_clock[0] += 61.0
        u_lim.check_and_consume(user_id="verify-u1")
        outcomes.append(
            _CheckOutcome(
                "deterministic_user_rate_limits",
                "PASS" if u_blocked else "FAIL",
                "200->200->429->window-reset->200 deterministic",
            )
        )

        # 6. Deterministic provider-wide throttling across different users
        p_clock = [2000.0]
        p_lim = InMemoryLocationRateLimiter(
            per_user_per_minute=10,
            provider_requests_per_second=1.0,
            clock=lambda: p_clock[0],
        )
        p_lim.check_and_consume(user_id="verify-user-a")
        p_clock[0] += 0.2
        p_blocked = False
        try:
            p_lim.check_and_consume(user_id="verify-user-b")
        except LocationRateLimitError as exc:
            p_blocked = exc.status_code == 429 and (exc.retry_after_seconds or 0) >= 1
        p_clock[0] += 1.0
        p_lim.check_and_consume(user_id="verify-user-b")
        outcomes.append(
            _CheckOutcome(
                "deterministic_provider_throttling",
                "PASS" if p_blocked else "FAIL",
                "cross-user provider throttle 429 + recovery verified",
            )
        )

        # 7. Rate limiter state isolation, hashed keys & bounded memory
        b_clock = [3000.0]
        b_lim = InMemoryLocationRateLimiter(
            per_user_per_minute=5,
            provider_requests_per_second=1.0,
            clock=lambda: b_clock[0],
            max_tracked_users=16,
        )
        for idx in range(30):
            b_clock[0] += 2.0
            b_lim.check_and_consume(user_id=f"raw-uuid-{idx}")
        bounds_ok = (
            b_lim.tracked_user_count <= 16
            and all(not k.startswith("raw-uuid-") for k in b_lim._user_hits)
        )
        b_lim.reset()
        bounds_ok = bounds_ok and b_lim.tracked_user_count == 0
        outcomes.append(
            _CheckOutcome(
                "rate_limiter_state_isolation_and_bounds",
                "PASS" if bounds_ok else "FAIL",
                "bounded<=16, hashed keys only, reset clean",
            )
        )

        # 8. HTTPX logging privacy using the ACTUAL NominatimCompatibleGeocodingProvider
        root_logger = logging.getLogger()
        httpx_logger = logging.getLogger("httpx")
        orig_root_level = root_logger.level
        orig_httpx_level = httpx_logger.level
        mem_handler = _MemoryLogHandler()
        root_logger.addHandler(mem_handler)
        try:
            root_logger.setLevel(logging.DEBUG)
            httpx_logger.setLevel(logging.DEBUG)
            log_ok = True
            for handler_fn, expect_err in (
                (
                    lambda req: httpx.Response(
                        200,
                        json={"address": {"country_code": "in", "state": "Maharashtra", "state_district": "Nanded", "subdistrict": "Hadgaon"}},
                    ),
                    False,
                ),
                (lambda req: httpx.Response(302, headers={"Location": "https://evil.invalid"}), True),
                (lambda req: httpx.Response(503, text="down 19.138345"), True),
                (lambda req: httpx.Response(200, text="bad-json 77.321098"), True),
                (lambda req: httpx.Response(200, content=b"{" + b" " * 2048 + b"}"), True),
            ):
                prov = NominatimCompatibleGeocodingProvider(
                    base_url="https://geo.example.invalid",
                    user_agent="NyaySaathi-Verify/1.0",
                    api_key=_CANARY_KEY,
                    max_response_bytes=1024,
                    transport=httpx.MockTransport(handler_fn),
                )
                try:
                    prov.reverse_geocode(latitude=_CANARY_LAT, longitude=_CANARY_LON)
                    if expect_err:
                        log_ok = False
                except GeocodingUnavailableError as exc:
                    if not expect_err or str(_CANARY_LAT) in str(exc) or _CANARY_KEY in str(exc):
                        log_ok = False
            joined_logs = "\n".join(mem_handler.messages)
            for secret_tok in (str(_CANARY_LAT), str(_CANARY_LON), _CANARY_KEY, "geo.example.invalid"):
                if secret_tok in joined_logs:
                    log_ok = False
            log_ok = log_ok and ("operation=reverse_geocode" in joined_logs)
        finally:
            root_logger.removeHandler(mem_handler)
            root_logger.setLevel(orig_root_level)
            httpx_logger.setLevel(orig_httpx_level)
        outcomes.append(
            _CheckOutcome(
                "httpx_logging_privacy_actual_adapter",
                "PASS" if log_ok else "FAIL",
                "INFO/DEBUG httpx logs leak zero coords/secrets; safe ops log emitted",
            )
        )

        # 9. Administrative response sanitization (coords & residential street in locality dropped)
        prov_dirty = NominatimCompatibleGeocodingProvider(
            base_url="https://geo.example.invalid",
            user_agent="NyaySaathi-Verify/1.0",
            transport=httpx.MockTransport(
                lambda req: httpx.Response(
                    200,
                    json={
                        "address": {
                            "country_code": "in",
                            "state": "Maharashtra",
                            "state_district": "Nanded",
                            "subdistrict": "Hadgaon",
                            "suburb": "House 42, Example Street",
                            "village": "19.138345, 77.321098",
                        }
                    },
                )
            ),
        )
        res_san = classify_administrative_candidate(
            prov_dirty.reverse_geocode(latitude=_CANARY_LAT, longitude=_CANARY_LON),
            supported_talukas=_TALUKAS,
        )
        san_ok = (
            res_san.resolution_status == "MATCHED"
            and res_san.location.taluka_name == "Hadgaon"
            and res_san.location.locality is None
        )
        outcomes.append(
            _CheckOutcome(
                "administrative_response_sanitization",
                "PASS" if san_ok else "FAIL",
                "unsafe locality dropped; verified taluka preserved",
            )
        )

        # 10. Contradictory district & state handling -> AMBIGUOUS (never MATCHED)
        prov_contra = NominatimCompatibleGeocodingProvider(
            base_url="https://geo.example.invalid",
            user_agent="NyaySaathi-Verify/1.0",
            transport=httpx.MockTransport(
                lambda req: httpx.Response(
                    200,
                    json={
                        "address": {
                            "country_code": "in",
                            "state": "Maharashtra",
                            "state_district": "Nanded",
                            "district": "Pune",
                            "taluka": "Hadgaon",
                        }
                    },
                )
            ),
        )
        res_contra = classify_administrative_candidate(
            prov_contra.reverse_geocode(latitude=_CANARY_LAT, longitude=_CANARY_LON),
            supported_talukas=_TALUKAS,
        )
        contra_ok = (
            res_contra.resolution_status == "AMBIGUOUS"
            and res_contra.taluka_valid is False
            and res_contra.location.taluka_name is None
        )
        outcomes.append(
            _CheckOutcome(
                "contradictory_district_and_state_handling",
                "PASS" if contra_ok else "FAIL",
                "Nanded+Pune contradiction rejected as AMBIGUOUS",
            )
        )

        # 11. Municipality-only & missing geographic context fallback -> PARTIAL (never MATCHED)
        prov_muni = NominatimCompatibleGeocodingProvider(
            base_url="https://geo.example.invalid",
            user_agent="NyaySaathi-Verify/1.0",
            transport=httpx.MockTransport(
                lambda req: httpx.Response(
                    200,
                    json={"address": {"country_code": "in", "state": "Maharashtra", "state_district": "Nanded", "municipality": "Nanded"}},
                )
            ),
        )
        res_muni = classify_administrative_candidate(
            prov_muni.reverse_geocode(latitude=_CANARY_LAT, longitude=_CANARY_LON),
            supported_talukas=_TALUKAS,
        )
        res_no_ctx = classify_administrative_candidate(
            NormalizedAdministrativeCandidate(country_code=None, state=None, district="Nanded", subdistrict_candidates=("Hadgaon",)),
            supported_talukas=_TALUKAS,
        )
        muni_ok = (
            res_muni.resolution_status == "PARTIAL"
            and res_muni.taluka_valid is False
            and res_no_ctx.resolution_status == "PARTIAL"
            and res_no_ctx.taluka_valid is False
        )
        outcomes.append(
            _CheckOutcome(
                "municipality_only_and_missing_context_fallback",
                "PASS" if muni_ok else "FAIL",
                "municipality-only & missing country/state -> PARTIAL",
            )
        )

        # 12. Multilingual subdistrict qualifiers (Sub-District, उपजिल्हा, Taluka, तहसील)
        qual_ok = True
        for sub_label, expected in (
            ("Hadgaon Sub-District", "Hadgaon"),
            ("हदगाव उपजिल्हा", "Hadgaon"),
            ("नांदेड तालुका", "Nanded"),
            ("कंधार तहसील", "Kandhar"),
        ):
            r_q = classify_administrative_candidate(
                NormalizedAdministrativeCandidate(
                    country_code="IN",
                    state="Maharashtra",
                    district="Nanded",
                    subdistrict_candidates=(sub_label,),
                ),
                supported_talukas=_TALUKAS,
            )
            if r_q.resolution_status != "MATCHED" or r_q.location.taluka_name != expected:
                qual_ok = False
        # District echo must still be excluded
        r_echo = classify_administrative_candidate(
            NormalizedAdministrativeCandidate(
                country_code="IN",
                state="Maharashtra",
                district="Nanded",
                subdistrict_candidates=("Nanded District",),
            ),
            supported_talukas=_TALUKAS,
        )
        qual_ok = qual_ok and r_echo.resolution_status == "PARTIAL" and r_echo.reason_code == "TALUKA_NOT_IDENTIFIED"
        outcomes.append(
            _CheckOutcome(
                "multilingual_subdistrict_qualifiers",
                "PASS" if qual_ok else "FAIL",
                "Sub-District / उपजिल्हा / तालुका / तहसील matched; district echo rejected",
            )
        )

        # 13. Coordinate detection across supported formats + false-positive preservation
        coord_samples = (
            "19.123456, 77.123456",
            "19.123456 77.123456",
            "19.123456;77.123456",
            "19.123456° N, 77.123456° E",
            "N 19.123456 E 77.123456",
            "lat 19.123456 lon 77.123456",
            '{"latitude":19.123456,"longitude":77.123456}',
            "geo:19.123456,77.123456",
            "https://maps.google.com/?q=19.123456,77.123456",
            "19°08'18.0\"N 77°19'15.6\"E",
        )
        fmt_ok = all(
            contains_forbidden_telemetry_pattern(s)
            and "[REDACTED_LOCATION]" in redact_text(s)
            and "19.123456" not in redact_text(s)
            for s in coord_samples
        )
        ordinary_text = "Tracking NYAY-2026-ABCD1234EFGH Ward 14 Rs 1500.50 dated 12/05/2026"
        fmt_ok = fmt_ok and ("[REDACTED_LOCATION]" not in redact_text(ordinary_text))
        outcomes.append(
            _CheckOutcome(
                "coordinate_detection_across_formats",
                "PASS" if fmt_ok else "FAIL",
                f"all {len(coord_samples)} formats redacted; ordinary numbers preserved",
            )
        )

        # 14. A01 prompt privacy (actual run_a01_intake with spy LLM)
        catalog = load_catalog()
        valid_cat_id = next(iter(catalog.categories.keys()))
        master = CatalogPolicyMasterAdapter(catalog)
        prompts_seen: list[str] = []

        class _VerifyLLM:
            model_name = "verify-spy"

            def extract_structured(self, *, system_prompt: str, user_prompt: str, schema, **kw):
                prompts_seen.append(system_prompt + "\n" + user_prompt)
                return schema.model_validate(
                    {
                        "title": "Water leak in Hadgaon",
                        "preferred_language": "en",
                        "category_id": "CAT_WATER_SUPPLY",
                        "taluka_name": "Hadgaon",
                        "location_description": "Near tank",
                        "survival_risk_signal": False,
                        "confidence": 0.9,
                    }
                )

        a01_scope = CallerScope(
            caller_id=str(_citizen_user().user_id),
            role="CITIZEN",
            agent_id=AgentId.A01,
            trace_id="trace-verify-a01",
        )
        a01_out = run_a01_intake(
            {
                "caller_scope": a01_scope.model_dump(mode="json"),
                "raw_text": "Pipe broken at 19.123456 77.123456 and lat 19.123456 lon 77.123456 in Hadgaon.",
                "location_description": "geo:19.123456,77.123456 near school",
                "locale": "en",
                "trace": [],
            },
            master_port=master,
            llm_client=_VerifyLLM(),
        )
        a01_ok = (
            len(prompts_seen) == 1
            and "19.123456" not in prompts_seen[0]
            and "77.123456" not in prompts_seen[0]
            and "[REDACTED_LOCATION]" in prompts_seen[0]
            and "19.123456" not in (a01_out["a01"].get("description_redacted") or "")
        )
        outcomes.append(
            _CheckOutcome(
                "a01_prompt_privacy",
                "PASS" if a01_ok else "FAIL",
                "A01 LLM prompt & extraction scrubbed",
            )
        )

        # 15. Initial & resumed LangGraph checkpoint privacy
        cp = MemorySaver()
        audit_store = InMemoryAIAuditStore()
        obs = InMemoryObservabilityAdapter()
        orch_svc = AIOrchestrationService(
            master_port=master,
            llm_client=None,
            checkpointer=cp,
            audit_service=AIAuditService(memory_store=audit_store),
            observability=obs,
        )
        citizen_kinwat = _citizen_user(taluka_name="Kinwat")
        r_init = orch_svc.analyze_citizen_intake(
            citizen_kinwat,
            AIIntakeAnalyzeRequest(
                raw_text="Broken drain at 19.123456 77.123456 and 19°08'18\"N 77°19'15\"E since three days.",
                title="Broken drain issue",
                category_id_hint=valid_cat_id,
                taluka_hint="InvalidManualTaluka",
                suggested_device_taluka="Hadgaon",
            ),
        )
        ckpt_1 = json.dumps(cp.get({"configurable": {"thread_id": r_init.thread_id}}), default=str)
        r_res = orch_svc.confirm_citizen_intake(
            citizen_kinwat,
            thread_id=r_init.thread_id,
            payload=AIIntakeConfirmRequest(
                confirmed=True,
                clarifications=AIConfirmationClarifications(
                    taluka_name="Loha",
                    location_description='{"lat":19.123456,"lng":77.123456} near square',
                ),
            ),
        )
        ckpt_2 = json.dumps(cp.get({"configurable": {"thread_id": r_init.thread_id}}), default=str)
        ckpt_ok = (
            "19.123456" not in ckpt_1
            and "77.123456" not in ckpt_1
            and "19.123456" not in ckpt_2
            and "77.123456" not in ckpt_2
            and r_init.status == "CLARIFICATION_REQUIRED"
            and r_init.draft.taluka_name is None
            and r_res.draft.taluka_name == "Loha"
        )
        outcomes.append(
            _CheckOutcome(
                "initial_and_resumed_checkpoint_privacy",
                "PASS" if ckpt_ok else "FAIL",
                "initial & resumed MemorySaver checkpoints coordinate-free",
            )
        )

        # 16. AI_SYSTEM audit, Langfuse & notification privacy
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
        notif_blocked = False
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
            notif_blocked = True
        nested_meta = sanitize_trace_metadata({"nested": {"Lat-itude": 19.13, "ok": True}})
        lf_meta = project_langfuse_metadata({"latitude": 19.13, "reason_code": "19.123456 77.123456", "status": "COMPLETED"})
        telem_ok = (
            "19.123456" not in audit_blob
            and "19.123456" not in obs_blob
            and notif_blocked
            and "Lat-itude" not in nested_meta.get("nested", {})
            and "latitude" not in lf_meta
            and "reason_code" not in lf_meta
        )
        outcomes.append(
            _CheckOutcome(
                "ai_system_langfuse_and_notification_privacy",
                "PASS" if telem_ok else "FAIL",
                "AI_SYSTEM, Langfuse & DeliveryEvent coordinate-free",
            )
        )

        # 17. Browser Retry-After CORS exposure
        allowed_origin = get_settings().cors_allowed_origins[0]
        cors_clock = [4000.0]
        cors_lim = InMemoryLocationRateLimiter(
            per_user_per_minute=1,
            provider_requests_per_second=1.0,
            clock=lambda: cors_clock[0],
        )

        class _OkProv:
            provider_name = "ok"

            def reverse_geocode(self, **kw):
                return NormalizedAdministrativeCandidate(
                    country_code="IN", state="Maharashtra", district="Nanded", subdistrict_candidates=("Nanded",)
                )

        orig_gs = location_api_mod.get_settings
        orig_bp = location_api_mod.build_geocoding_provider
        orig_lt = location_api_mod.load_supported_talukas_from_repository
        orig_gl = location_api_mod.get_shared_location_rate_limiter
        try:
            location_api_mod.get_settings = lambda: sec_cfg  # type: ignore[assignment]
            location_api_mod.build_geocoding_provider = lambda s: _OkProv()  # type: ignore[assignment]
            location_api_mod.load_supported_talukas_from_repository = lambda r: _TALUKAS  # type: ignore[assignment]
            location_api_mod.get_shared_location_rate_limiter = lambda s: cors_lim  # type: ignore[assignment]
            app.dependency_overrides[get_current_user] = lambda: _citizen_user()
            app.dependency_overrides[get_reference_db] = lambda: (yield object())
            _ = client.post("/api/v1/location/resolve", headers={"Origin": allowed_origin}, json={"latitude": 19.13, "longitude": 77.32})
            cors_clock[0] += 2.0
            r_cors_429 = client.post(
                "/api/v1/location/resolve",
                headers={"Origin": allowed_origin},
                json={"latitude": 19.13, "longitude": 77.32},
            )
            r_evil_429 = client.post(
                "/api/v1/location/resolve",
                headers={"Origin": "https://evil.example"},
                json={"latitude": 19.13, "longitude": 77.32},
            )
        finally:
            location_api_mod.get_settings = orig_gs
            location_api_mod.build_geocoding_provider = orig_bp
            location_api_mod.load_supported_talukas_from_repository = orig_lt
            location_api_mod.get_shared_location_rate_limiter = orig_gl
            app.dependency_overrides.clear()

        cors_ok = (
            r_cors_429.status_code == 429
            and int(r_cors_429.headers.get("retry-after", "0")) >= 1
            and r_cors_429.headers.get("access-control-allow-origin") == allowed_origin
            and "retry-after" in (r_cors_429.headers.get("access-control-expose-headers") or "").lower()
            and "access-control-allow-origin" not in r_evil_429.headers
        )
        outcomes.append(
            _CheckOutcome(
                "browser_retry_after_cors_exposure",
                "PASS" if cors_ok else "FAIL",
                "allowed origin exposes Retry-After; untrusted origin denied",
            )
        )

        # 18. Explicit incident location preservation & invalid explicit clarification
        res_hadgaon = classify_administrative_candidate(
            NormalizedAdministrativeCandidate(country_code="IN", state="Maharashtra", district="Nanded", subdistrict_candidates=("Hadgaon",)),
            supported_talukas=_TALUKAS,
        )
        dec_valid = resolve_incident_location_suggestion(
            saved_residential_taluka="Kinwat",
            device_resolution=res_hadgaon,
            explicit_incident_taluka="Biloli",
            supported_talukas=_TALUKAS,
        )
        dec_invalid = resolve_incident_location_suggestion(
            saved_residential_taluka="Kinwat",
            device_resolution=res_hadgaon,
            explicit_incident_taluka="UnknownPlace",
            supported_talukas=_TALUKAS,
        )
        prec_ok = (
            dec_valid.suggested_incident_taluka == "Biloli"
            and dec_valid.explicit_incident_preserved is True
            and dec_invalid.explicit_incident_invalid is True
            and dec_invalid.clarification_required is True
            and dec_invalid.suggested_incident_taluka is None
            and dec_invalid.saved_residential_taluka == "Kinwat"
        )
        outcomes.append(
            _CheckOutcome(
                "explicit_incident_preservation_and_invalid_clarification",
                "PASS" if prec_ok else "FAIL",
                "valid explicit kept; invalid explicit clarifies without GPS overwrite",
            )
        )

        # 19. Privacy & zero DB session retention during provider call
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

        orig_gs2 = location_api_mod.get_settings
        orig_bp2 = location_api_mod.build_geocoding_provider
        orig_lt2 = location_api_mod.load_supported_talukas_from_repository
        orig_gl2 = location_api_mod.get_shared_location_rate_limiter
        try:
            location_api_mod.get_settings = lambda: sec_cfg  # type: ignore[assignment]
            location_api_mod.build_geocoding_provider = lambda s: _TrackProvider()  # type: ignore[assignment]
            location_api_mod.load_supported_talukas_from_repository = lambda r: _TALUKAS  # type: ignore[assignment]
            location_api_mod.get_shared_location_rate_limiter = lambda s: InMemoryLocationRateLimiter(per_user_per_minute=10, provider_requests_per_second=1.0, clock=lambda: 5000.0)  # type: ignore[assignment]
            app.dependency_overrides[get_current_user] = lambda: _citizen_user()
            app.dependency_overrides[get_reference_db] = _track_ref_db
            r_ok = client.post("/api/v1/location/resolve", json={"latitude": _CANARY_LAT, "longitude": _CANARY_LON})
        finally:
            location_api_mod.get_settings = orig_gs2
            location_api_mod.build_geocoding_provider = orig_bp2
            location_api_mod.load_supported_talukas_from_repository = orig_lt2
            location_api_mod.get_shared_location_rate_limiter = orig_gl2
            app.dependency_overrides.clear()

        priv_ok = (
            r_ok.status_code == 200
            and open_sessions == 0
            and observed_during_call == [0]
            and r_ok.headers.get("cache-control") == "no-store, private"
            and str(_CANARY_LAT) not in r_ok.text
            and str(_CANARY_LON) not in r_ok.text
        )
        outcomes.append(
            _CheckOutcome(
                "privacy_and_zero_db_session_retention",
                "PASS" if priv_ok else "FAIL",
                f"status={r_ok.status_code} sessions_open_during_http={observed_during_call}",
            )
        )

        # 20. OpenAPI structural consistency & manual fallback when disabled
        repo_root = Path(__file__).resolve().parents[1]
        runtime_spec = app.openapi()
        exported_spec = json.loads((repo_root / "artifacts" / "openapi.json").read_text(encoding="utf-8"))
        orig_gs3 = location_api_mod.get_settings
        try:
            location_api_mod.get_settings = lambda: cfg  # type: ignore[assignment]
            app.dependency_overrides[get_current_user] = lambda: _citizen_user()
            r_dis = client.post("/api/v1/location/resolve", json={"latitude": 19.1383, "longitude": 77.3210})
        finally:
            location_api_mod.get_settings = orig_gs3
            app.dependency_overrides.clear()

        op_ids = [
            op["operationId"]
            for path_item in runtime_spec["paths"].values()
            for method, op in path_item.items()
            if isinstance(op, dict) and "operationId" in op
        ]
        openapi_ok = (
            "/api/v1/location/resolve" in runtime_spec["paths"]
            and runtime_spec == exported_spec
            and len(op_ids) == len(set(op_ids))
            and r_dis.status_code == 503
            and r_dis.json().get("error", {}).get("code") == "LOCATION_SERVICE_DISABLED"
            and "/api/v1/profiles/me" in runtime_spec["paths"]
            and "/api/v1/talukas" in runtime_spec["paths"]
        )
        outcomes.append(
            _CheckOutcome(
                "openapi_structural_consistency_and_manual_fallback",
                "PASS" if openapi_ok else "FAIL",
                f"paths={len(runtime_spec['paths'])} unique_ops={len(op_ids)} disabled=503",
            )
        )
    finally:
        socket.create_connection = orig_create_conn  # type: ignore[assignment]
        app.dependency_overrides.clear()
        app.dependency_overrides.update(orig_overrides)
        reset_shared_location_rate_limiter()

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
        print(f"{o.name:<56} {o.status}  ({o.detail})")
    print(f"Mandatory checks passed: {passed}/{len(MANDATORY_CHECKS)}")
    print(f"Mandatory checks failed: {failed}")
    print(f"Mandatory checks skipped: {skipped}")
    overall_ok = (failed == 0) and (skipped == 0) and (passed == len(MANDATORY_CHECKS))
    print(f"FINAL RESULT: {'PASS' if overall_ok else 'FAIL'}")
    return 0 if overall_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
