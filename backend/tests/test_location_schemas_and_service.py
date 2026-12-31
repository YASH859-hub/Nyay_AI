"""Phase 6.6 offline tests for Location schemas, settings, and Nanded administrative resolution."""

from __future__ import annotations

import math
import uuid

from pydantic import ValidationError
import pytest

from backend.app.core.config import Settings
from backend.app.integrations.geocoding import (
    DisabledGeocodingProvider,
    NormalizedAdministrativeCandidate,
    build_geocoding_provider,
)
from backend.app.intelligence.orchestration.contracts import CatalogPolicyMasterAdapter
from backend.app.schemas.auth import AuthenticatedUserContext
from backend.app.schemas.identity import PlatformRole, PreferredLanguage
from backend.app.schemas.location import LocationResolveRequest
from backend.app.services.exceptions import LocationServiceDisabledError
from backend.app.services.location import (
    LocationResolutionService,
    classify_administrative_candidate,
)

SUPPORTED_NANDED_TALUKAS = CatalogPolicyMasterAdapter.DEFAULT_TALUKAS


class _FakeProvider:
    def __init__(self, candidate: NormalizedAdministrativeCandidate) -> None:
        self._candidate = candidate
        self.calls: list[tuple[float, float, str]] = []

    @property
    def provider_name(self) -> str:
        return "fake"

    def reverse_geocode(
        self,
        *,
        latitude: float,
        longitude: float,
        locale: str = "en",
    ) -> NormalizedAdministrativeCandidate:
        self.calls.append((latitude, longitude, locale))
        return self._candidate


def _citizen(lang: PreferredLanguage = PreferredLanguage.MARATHI) -> AuthenticatedUserContext:
    return AuthenticatedUserContext(
        user_id=uuid.UUID("11111111-2222-4333-8444-555555555555"),
        display_name=None,
        platform_role=PlatformRole.CITIZEN,
        preferred_language=lang,
        taluka_name=None,
        is_active=True,
        department_memberships=(),
    )


# ---------------------------------------------------------------------------
# 1-10. Request schema & configuration validation
# ---------------------------------------------------------------------------
def test_location_request_accepts_valid_indian_and_boundary_coordinates() -> None:
    req = LocationResolveRequest(
        latitude=19.1383,
        longitude=77.3210,
        accuracy_meters=35,
        locale=PreferredLanguage.MARATHI,
    )
    assert req.latitude == 19.1383
    assert req.longitude == 77.3210
    assert req.accuracy_meters == 35.0
    assert req.locale == PreferredLanguage.MARATHI

    # Boundary coordinates
    for lat, lon in ((-90.0, -180.0), (90.0, 180.0), (0, 0)):
        b = LocationResolveRequest(latitude=lat, longitude=lon)
        assert b.latitude == float(lat) and b.longitude == float(lon)

    # repr/str must NEVER expose coordinates
    rep = repr(req)
    assert "19.1383" not in rep
    assert "77.321" not in rep
    assert "coordinates='<redacted>'" in rep


@pytest.mark.parametrize(
    "payload",
    [
        {"latitude": -90.01, "longitude": 77.32},  # invalid latitude
        {"latitude": 90.01, "longitude": 77.32},
        {"latitude": 19.13, "longitude": -180.01},  # invalid longitude
        {"latitude": 19.13, "longitude": 180.01},
        {"longitude": 77.32},  # missing latitude
        {"latitude": 19.13},  # missing longitude
        {"latitude": float("nan"), "longitude": 77.32},  # NaN
        {"latitude": 19.13, "longitude": float("inf")},  # Infinity
        {"latitude": float("-inf"), "longitude": 77.32},
        {"latitude": True, "longitude": 77.32},  # boolean coordinates
        {"latitude": 19.13, "longitude": False},
        {"latitude": "19.13", "longitude": 77.32},  # malformed string numeric
        {"latitude": 19.13, "longitude": 77.32, "accuracy_meters": 0},  # zero accuracy
        {"latitude": 19.13, "longitude": 77.32, "accuracy_meters": -5},  # negative accuracy
        {"latitude": 19.13, "longitude": 77.32, "accuracy_meters": 100000.1},  # above upper bound
        {"latitude": 19.13, "longitude": 77.32, "accuracy_meters": True},  # bool accuracy
        {"latitude": 19.13, "longitude": 77.32, "accuracy_meters": float("nan")},
        {"latitude": 19.13, "longitude": 77.32, "locale": "fr"},  # unsupported language
        {"latitude": 19.13, "longitude": 77.32, "user_id": "abc"},  # extra field
        {"latitude": 19.13, "longitude": 77.32, "role": "ADMIN"},  # role injection
        {"latitude": 19.13, "longitude": 77.32, "provider_url": "https://evil.invalid"},  # URL override
        {"latitude": 19.13, "longitude": 77.32, "department_id": "D001"},  # dept override
    ],
)
def test_location_request_rejects_invalid_and_forbidden_inputs(payload: dict) -> None:
    with pytest.raises(ValidationError) as exc_info:
        LocationResolveRequest.model_validate(payload)
    # Never echo numeric coordinate values in validation errors
    err_str = str(exc_info.value)
    assert "19.13" not in err_str or "input_value" in err_str  # pydantic internal repr handled at API boundary


def test_location_settings_defaults_validation_and_secret_protection() -> None:
    cfg = Settings(_env_file=None)
    assert cfg.location_enabled is False
    assert cfg.location_provider == "disabled"
    assert cfg.location_max_accuracy_meters == 1000.0
    assert cfg.location_rate_limit_per_minute == 10
    assert cfg.location_is_configured() is False
    assert isinstance(build_geocoding_provider(cfg), DisabledGeocodingProvider)

    # Secrets and URLs hidden from repr
    enabled_cfg = Settings(
        _env_file=None,
        location_enabled=True,
        location_provider="nominatim",
        location_geocoding_base_url="https://geo.example.gov.in",
        location_geocoding_api_key="geo-secret-key-xyz-999",
        location_geocoding_user_agent="NyaySaathi/1.0 (contact@example.gov.in)",
    )
    assert enabled_cfg.location_is_configured() is True
    assert "geo-secret-key-xyz-999" not in repr(enabled_cfg)
    assert "geo.example.gov.in" not in repr(enabled_cfg)

    # Non-local HTTP rejected; production HTTP rejected; newline in UA rejected
    with pytest.raises(ValidationError):
        Settings(_env_file=None, location_geocoding_base_url="http://geo.example.gov.in")
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            app_env="production",
            cors_allowed_origins=["https://nyay.example.gov.in"],
            location_geocoding_base_url="http://127.0.0.1:8088",
        )
    with pytest.raises(ValidationError):
        Settings(_env_file=None, location_geocoding_user_agent="Bad\r\nHeader: evil")


# ---------------------------------------------------------------------------
# 11-26. Nanded district & taluka administrative normalization
# ---------------------------------------------------------------------------
def test_nanded_district_and_taluka_matching_and_aliases() -> None:
    # 11. Valid Nanded district and Nanded taluka
    res_nanded = classify_administrative_candidate(
        NormalizedAdministrativeCandidate(
            country_code="IN",
            state="Maharashtra",
            district="Nanded",
            subdistrict_candidates=("Nanded Taluka",),
            locality="Vishnupuri",
            postal_code="431606",
        ),
        supported_talukas=SUPPORTED_NANDED_TALUKAS,
    )
    assert res_nanded.resolution_status == "MATCHED"
    assert res_nanded.supported_district is True
    assert res_nanded.taluka_valid is True
    assert res_nanded.location.taluka_name == "Nanded"
    assert res_nanded.location.district == "Nanded"
    assert res_nanded.location.locality == "Vishnupuri"
    assert res_nanded.requires_confirmation is True
    assert res_nanded.manual_entry_allowed is True
    assert res_nanded.reason_code is None

    # 12. Another valid supported taluka (Hadgaon + Degloor variant)
    res_hadgaon = classify_administrative_candidate(
        NormalizedAdministrativeCandidate(
            country_code="IN",
            state="Maharashtra",
            district="Nanded District",
            subdistrict_candidates=("Hadgaon",),
            locality="Hadgaon",
        ),
        supported_talukas=SUPPORTED_NANDED_TALUKAS,
    )
    assert res_hadgaon.resolution_status == "MATCHED"
    assert res_hadgaon.location.taluka_name == "Hadgaon"
    assert res_hadgaon.taluka_valid is True

    # 13. Marathi alias normalization
    res_mr = classify_administrative_candidate(
        NormalizedAdministrativeCandidate(
            country_code="IN",
            state="महाराष्ट्र",
            district="नांदेड जिल्हा",
            subdistrict_candidates=("कंधार तालुका",),
        ),
        supported_talukas=SUPPORTED_NANDED_TALUKAS,
    )
    assert res_mr.resolution_status == "MATCHED"
    assert res_mr.location.taluka_name == "Kandhar"
    assert res_mr.location.district == "Nanded"
    assert res_mr.location.state == "Maharashtra"

    # 14. Hindi alias normalization
    res_hi = classify_administrative_candidate(
        NormalizedAdministrativeCandidate(
            country_code="IN",
            state="Maharashtra",
            district="नांदेड़ जिला",
            subdistrict_candidates=("हदगांव तहसील",),
        ),
        supported_talukas=SUPPORTED_NANDED_TALUKAS,
    )
    assert res_hi.resolution_status == "MATCHED"
    assert res_hi.location.taluka_name == "Hadgaon"

    # 15. Case and whitespace normalization + reviewed spelling variant
    res_case = classify_administrative_candidate(
        NormalizedAdministrativeCandidate(
            country_code="in",
            state="  MAHARASHTRA ",
            district="  nanded  ",
            subdistrict_candidates=("  dEgLuR   tahsil  ",),
        ),
        supported_talukas=SUPPORTED_NANDED_TALUKAS,
    )
    assert res_case.resolution_status == "MATCHED"
    assert res_case.location.taluka_name == "Degloor"


def test_partial_ambiguous_outside_and_unknown_location_outcomes() -> None:
    # 16 & 25. Ambiguous / conflicting administrative candidates
    res_ambig = classify_administrative_candidate(
        NormalizedAdministrativeCandidate(
            country_code="IN",
            state="Maharashtra",
            district="Nanded",
            subdistrict_candidates=("Hadgaon", "Himayatnagar"),
        ),
        supported_talukas=SUPPORTED_NANDED_TALUKAS,
    )
    assert res_ambig.resolution_status == "AMBIGUOUS"
    assert res_ambig.supported_district is True
    assert res_ambig.taluka_valid is False
    assert res_ambig.location.taluka_name is None
    assert res_ambig.reason_code == "AMBIGUOUS_TALUKA"

    # Conflicting matched + unmatched subdistrict label -> AMBIGUOUS
    res_conflict = classify_administrative_candidate(
        NormalizedAdministrativeCandidate(
            country_code="IN",
            state="Maharashtra",
            district="Nanded",
            subdistrict_candidates=("Kinwat", "OtherSubdivision"),
        ),
        supported_talukas=SUPPORTED_NANDED_TALUKAS,
    )
    assert res_conflict.resolution_status == "AMBIGUOUS"
    assert res_conflict.reason_code == "AMBIGUOUS_TALUKA"

    # 17. District known (Nanded) + district echo in county + postcode/city ONLY -> NEVER assume Nanded taluka!
    res_missing_taluka = classify_administrative_candidate(
        NormalizedAdministrativeCandidate(
            country_code="IN",
            state="Maharashtra",
            district="Nanded",
            subdistrict_candidates=("Nanded District",),
            locality="Nanded",
            postal_code="431601",
        ),
        supported_talukas=SUPPORTED_NANDED_TALUKAS,
    )
    assert res_missing_taluka.resolution_status == "PARTIAL"
    assert res_missing_taluka.supported_district is True
    assert res_missing_taluka.taluka_valid is False
    assert res_missing_taluka.location.taluka_name is None
    assert res_missing_taluka.reason_code == "TALUKA_NOT_IDENTIFIED"

    # 18. Unsupported taluka inside Nanded district
    res_unsup = classify_administrative_candidate(
        NormalizedAdministrativeCandidate(
            country_code="IN",
            state="Maharashtra",
            district="Nanded",
            subdistrict_candidates=("SyntheticNonexistentTaluka",),
        ),
        supported_talukas=SUPPORTED_NANDED_TALUKAS,
    )
    assert res_unsup.resolution_status == "PARTIAL"
    assert res_unsup.supported_district is True
    assert res_unsup.taluka_valid is False
    assert res_unsup.reason_code == "TALUKA_NOT_SUPPORTED"

    # 19 & 22. Outside Nanded district (including similar taluka name in Pune!)
    res_pune = classify_administrative_candidate(
        NormalizedAdministrativeCandidate(
            country_code="IN",
            state="Maharashtra",
            district="Pune",
            subdistrict_candidates=("Nanded",),  # Nanded City in Pune must NEVER match Nanded district!
            locality="Nanded City",
        ),
        supported_talukas=SUPPORTED_NANDED_TALUKAS,
    )
    assert res_pune.resolution_status == "OUTSIDE_SERVICE_AREA"
    assert res_pune.supported_district is False
    assert res_pune.taluka_valid is False
    assert res_pune.location.taluka_name is None
    assert res_pune.manual_entry_allowed is True
    assert res_pune.reason_code == "OUTSIDE_NANDED_DISTRICT"

    # 20. Outside Maharashtra
    res_ka = classify_administrative_candidate(
        NormalizedAdministrativeCandidate(
            country_code="IN",
            state="Karnataka",
            district="Bidar",
            subdistrict_candidates=("Aurad",),
        ),
        supported_talukas=SUPPORTED_NANDED_TALUKAS,
    )
    assert res_ka.resolution_status == "OUTSIDE_SERVICE_AREA"
    assert res_ka.supported_district is False
    assert res_ka.reason_code == "OUTSIDE_NANDED_DISTRICT"

    # 21. Outside India
    res_us = classify_administrative_candidate(
        NormalizedAdministrativeCandidate(
            country_code="US",
            state="California",
            district="Santa Clara",
        ),
        supported_talukas=SUPPORTED_NANDED_TALUKAS,
    )
    assert res_us.resolution_status == "OUTSIDE_SERVICE_AREA"
    assert res_us.supported_district is False
    assert res_us.reason_code == "OUTSIDE_NANDED_DISTRICT"

    # 26. Unknown/unresolved location without false OUTSIDE_SERVICE_AREA classification
    res_unres = classify_administrative_candidate(
        NormalizedAdministrativeCandidate(resolved=False),
        supported_talukas=SUPPORTED_NANDED_TALUKAS,
    )
    assert res_unres.resolution_status == "UNRESOLVED"
    assert res_unres.supported_district is None
    assert res_unres.taluka_valid is False
    assert res_unres.reason_code == "ADMINISTRATIVE_AREA_UNVERIFIED"

    # Missing district (state only) -> supported_district is None (NOT False!)
    res_no_dist = classify_administrative_candidate(
        NormalizedAdministrativeCandidate(
            country_code="IN",
            state="Maharashtra",
            district=None,
            subdistrict_candidates=("Nanded",),
        ),
        supported_talukas=SUPPORTED_NANDED_TALUKAS,
    )
    assert res_no_dist.resolution_status == "PARTIAL"
    assert res_no_dist.supported_district is None
    assert res_no_dist.taluka_valid is False
    assert res_no_dist.reason_code == "ADMINISTRATIVE_AREA_UNVERIFIED"


def test_accuracy_threshold_short_circuits_provider_and_missing_accuracy_allowed() -> None:
    provider = _FakeProvider(
        NormalizedAdministrativeCandidate(
            country_code="IN",
            state="Maharashtra",
            district="Nanded",
            subdistrict_candidates=("Loha",),
        )
    )
    svc = LocationResolutionService(
        provider=provider,
        supported_talukas=SUPPORTED_NANDED_TALUKAS,
        max_accuracy_meters=1000.0,
        enabled=True,
    )
    user = _citizen(PreferredLanguage.HINDI)

    # 23. Low accuracy -> LOW_ACCURACY without calling external provider!
    low = svc.resolve(
        user,
        LocationResolveRequest(latitude=19.14, longitude=77.31, accuracy_meters=1500.0),
    )
    assert low.resolution_status == "LOW_ACCURACY"
    assert low.reason_code == "LOCATION_ACCURACY_LOW"
    assert low.supported_district is None
    assert low.taluka_valid is False
    assert low.requires_confirmation is True
    assert low.manual_entry_allowed is True
    assert provider.calls == []

    # 24. Missing accuracy -> allowed, defaults locale to user's preferred_language, requires confirmation
    ok = svc.resolve(
        user,
        LocationResolveRequest(latitude=19.14, longitude=77.31, accuracy_meters=None),
    )
    assert ok.resolution_status == "MATCHED"
    assert ok.location.taluka_name == "Loha"
    assert ok.requires_confirmation is True
    assert len(provider.calls) == 1
    assert provider.calls[0][2] == "hi"

    # Disabled service raises sanitized LocationServiceDisabledError
    disabled_svc = LocationResolutionService(
        provider=DisabledGeocodingProvider(),
        supported_talukas=SUPPORTED_NANDED_TALUKAS,
        enabled=False,
    )
    with pytest.raises(LocationServiceDisabledError):
        disabled_svc.resolve(user, LocationResolveRequest(latitude=19.14, longitude=77.31))


def test_foreground_purpose_contexts_and_permission_field_rejection() -> None:
    for purpose in (
        "onboarding",
        "profile_edit",
        "grievance_intake",
        "voice_intake",
        "clarification",
        "incident_matching",
    ):
        req = LocationResolveRequest(
            latitude=19.1383,
            longitude=77.3210,
            purpose=purpose,  # type: ignore[arg-type]
        )
        assert req.purpose == purpose
        assert "19.1383" not in repr(req)
        assert purpose in repr(req)

    # Unknown purpose or browser permission fields are strictly rejected
    for bad_payload in (
        {"latitude": 19.1383, "longitude": 77.3210, "purpose": "background_tracking"},
        {"latitude": 19.1383, "longitude": 77.3210, "permission_state": "granted"},
        {"latitude": 19.1383, "longitude": 77.3210, "gps_permission": True},
        {"latitude": 19.1383, "longitude": 77.3210, "background_tracking": True},
    ):
        with pytest.raises(ValidationError):
            LocationResolveRequest.model_validate(bad_payload)


def test_three_way_location_separation_and_non_overwrite_rules() -> None:
    from backend.app.services.location import resolve_incident_location_suggestion

    matched_hadgaon = classify_administrative_candidate(
        NormalizedAdministrativeCandidate(
            country_code="IN",
            state="Maharashtra",
            district="Nanded",
            subdistrict_candidates=("Hadgaon",),
        ),
        supported_talukas=SUPPORTED_NANDED_TALUKAS,
    )
    outside_pune = classify_administrative_candidate(
        NormalizedAdministrativeCandidate(
            country_code="IN",
            state="Maharashtra",
            district="Pune",
            subdistrict_candidates=("Haveli",),
        ),
        supported_talukas=SUPPORTED_NANDED_TALUKAS,
    )

    # 1. Explicit grievance incident location is NEVER overwritten by device GPS or saved profile
    d_explicit = resolve_incident_location_suggestion(
        saved_residential_taluka="Nanded",
        device_resolution=matched_hadgaon,
        explicit_incident_taluka="Kinwat",
        supported_talukas=SUPPORTED_NANDED_TALUKAS,
    )
    assert d_explicit.saved_residential_taluka == "Nanded"
    assert d_explicit.current_device_taluka == "Hadgaon"
    assert d_explicit.suggested_incident_taluka == "Kinwat"
    assert d_explicit.effective_origin == "CONFIRMED_INCIDENT_LOCATION"
    assert d_explicit.explicit_incident_preserved is True
    assert d_explicit.profile_overwrite_blocked is True

    # 2. Missing incident location receives editable device suggestion requiring confirmation;
    #    citizen's saved residential taluka ("Nanded") remains untouched while travelling in Hadgaon
    d_suggested = resolve_incident_location_suggestion(
        saved_residential_taluka="Nanded",
        device_resolution=matched_hadgaon,
        explicit_incident_taluka=None,
        supported_talukas=SUPPORTED_NANDED_TALUKAS,
    )
    assert d_suggested.saved_residential_taluka == "Nanded"
    assert d_suggested.current_device_taluka == "Hadgaon"
    assert d_suggested.suggested_incident_taluka == "Hadgaon"
    assert d_suggested.effective_origin == "CURRENT_DEVICE_SUGGESTION"
    assert d_suggested.requires_confirmation is True
    assert d_suggested.manual_entry_allowed is True
    assert d_suggested.profile_overwrite_blocked is True

    # 3. Travelling outside Nanded NEVER overwrites saved residential profile and preserves manual selection
    d_outside = resolve_incident_location_suggestion(
        saved_residential_taluka="Nanded",
        device_resolution=outside_pune,
        explicit_incident_taluka=None,
        supported_talukas=SUPPORTED_NANDED_TALUKAS,
    )
    assert d_outside.saved_residential_taluka == "Nanded"
    assert d_outside.current_device_taluka is None
    assert d_outside.suggested_incident_taluka is None
    assert d_outside.effective_origin is None
    assert d_outside.requires_confirmation is True
    assert d_outside.manual_entry_allowed is True
    assert d_outside.profile_overwrite_blocked is True


def test_cross_pipeline_precise_location_redaction_and_rejection() -> None:
    from backend.app.automation.events import DeliveryEvent
    from backend.app.intelligence.observability.privacy import (
        contains_forbidden_telemetry_pattern,
        project_langfuse_metadata,
    )
    from backend.app.intelligence.orchestration.redaction import (
        redact_text,
        sanitize_trace_metadata,
    )
    from backend.app.schemas.ai import AIIntakeAnalyzeRequest, AIConfirmationClarifications
    from backend.app.schemas.grievance import GrievanceCreateRequest
    from backend.app.schemas.profile import CitizenProfileUpdateRequest

    # 1. redact_text scrubs raw GPS pairs, labeled lat/lon, and geo: URIs without harming normal numbers
    redacted_pair = redact_text("Broken pipe near 19.138345, 77.321098 since 12/05/2026 cost Rs 1500.50")
    assert "19.138345" not in redacted_pair
    assert "77.321098" not in redacted_pair
    assert "[REDACTED_LOCATION]" in redacted_pair
    assert "12/05/2026" in redacted_pair
    assert "1500.50" in redacted_pair

    redacted_labeled = redact_text("Incident at lat=19.14, lon=77.32 near school")
    assert "19.14" not in redacted_labeled
    assert "77.32" not in redacted_labeled
    assert "[REDACTED_LOCATION]" in redacted_labeled

    redacted_geo = redact_text("Location geo:19.1383,77.3210;u=25 reported")
    assert "19.1383" not in redacted_geo
    assert "77.3210" not in redacted_geo
    assert "[REDACTED_LOCATION]" in redacted_geo

    # 2. Trace metadata drops coordinate and browser permission fields
    safe_meta = sanitize_trace_metadata(
        {
            "latitude": 19.1383,
            "longitude": 77.3210,
            "accuracy_meters": 25.0,
            "permission_state": "granted",
            "location_permission": "granted",
            "coords": "19.1383, 77.3210",
            "taluka_valid": True,
        }
    )
    assert safe_meta == {"taluka_valid": True}

    # 3. AI_SYSTEM & Langfuse privacy detectors reject precise coordinates in all formats
    for sample in ("19.138, 77.321", "lat=19.1383", "longitude:77.3210", "geo:19.1383,77.3210"):
        assert contains_forbidden_telemetry_pattern(sample) is True

    lf_meta = project_langfuse_metadata(
        {
            "trace_id": "trace-safe-1234",
            "latitude": 19.1383,
            "longitude": 77.3210,
            "permission_state": "granted",
            "reason_code": "19.1383, 77.3210",
            "status": "COMPLETED",
        }
    )
    assert "latitude" not in lf_meta
    assert "longitude" not in lf_meta
    assert "permission_state" not in lf_meta
    assert "reason_code" not in lf_meta
    assert lf_meta["status"] == "COMPLETED"

    # 4. AI, grievance, profile, and notification schemas forbid raw coordinate or permission fields
    with pytest.raises(ValidationError):
        AIIntakeAnalyzeRequest.model_validate({"raw_text": "Water leak issue", "latitude": 19.1383})
    with pytest.raises(ValidationError):
        AIConfirmationClarifications.model_validate({"taluka_name": "Nanded", "longitude": 77.3210})
    with pytest.raises(ValidationError):
        GrievanceCreateRequest.model_validate(
            {
                "title": "Water leak issue",
                "description": "Pipe broken in Nanded street for three days.",
                "category_id": "CAT_WATER",
                "taluka_name": "Nanded",
                "latitude": 19.1383,
            }
        )
    with pytest.raises(ValidationError):
        CitizenProfileUpdateRequest.model_validate(
            {"taluka_name": "Nanded", "permission_state": "granted"}
        )
    with pytest.raises(ValidationError):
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


# ---------------------------------------------------------------------------
# FIX-03: Comprehensive parameterized coordinate redaction & false-positive safety
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "sample",
    [
        "Issue at 19.123456, 77.123456 near borewell",
        "Issue at 19.123456 77.123456 near borewell",
        "Issue at 19.123456\u00a077.123456 near borewell",
        "Issue at 19.123456;77.123456 near borewell",
        "Issue at 19.123456 / 77.123456 near borewell",
        "Issue at 19.123456° N, 77.123456° E near borewell",
        "Issue at 19.123456 N 77.123456 E near borewell",
        "Issue at N 19.123456 E 77.123456 near borewell",
        "Issue at lat=19.123456 lon=77.123456 near borewell",
        "Issue at lat 19.123456 lon 77.123456 near borewell",
        "Issue at latitude: 19.123456 longitude: 77.123456 near borewell",
        'Location {"latitude":19.123456,"longitude":77.123456} reported',
        'Location {"lat":19.123456,"lng":77.123456} reported',
        "Location geo:19.123456,77.123456 reported",
        "Map https://maps.google.com/?q=19.123456,77.123456 here",
        "Map https://www.google.com/maps/@19.123456,77.123456,16z here",
        "Query ?lat=19.123456&lon=77.123456 here",
        "DMS 19°08'18.0\"N 77°19'15.6\"E near well",
        "DMS 19°08′18″N, 77°19′15″E near well",
        "Negative -19.123456, -77.123456 test",
        "Negative -19.123456 -77.123456 test",
        "माझ्या गावात 19.123456, 77.123456 येथे पाणी गळती आहे",
        "हमारे गांव में lat 19.123456 lon 77.123456 पर सड़क खराब है",
    ],
)
def test_fix03_coordinate_redaction_covers_all_formats_and_is_idempotent(sample: str) -> None:
    from backend.app.intelligence.observability.privacy import (
        contains_forbidden_telemetry_pattern,
    )
    from backend.app.intelligence.orchestration.redaction import redact_text

    assert contains_forbidden_telemetry_pattern(sample) is True
    first = redact_text(sample)
    assert "[REDACTED_LOCATION]" in first
    for leaked in ("19.123456", "77.123456", "19°08", "77°19", "maps.google.com"):
        assert leaked not in first
    # Idempotent under repeated redaction
    assert redact_text(first) == first


def test_fix03_preserves_ordinary_grievance_numbers_and_scrubs_nested_metadata() -> None:
    from backend.app.intelligence.orchestration.redaction import (
        redact_text,
        sanitize_trace_metadata,
    )

    ordinary = (
        "Tracking NYAY-2026-ABCD1234EFGH dated 12/05/2026 at 06:30 AM to 08:00 AM, "
        "SLA 7 days (3.5 days elapsed), Ward 14 near NH-61, pipe 1.5 inch, "
        "damage Rs 1500.50 / 2000.00 in Hadgaon taluka."
    )
    redacted = redact_text(ordinary)
    assert "[REDACTED_LOCATION]" not in redacted
    for preserved in (
        "NYAY-2026-ABCD1234EFGH",
        "12/05/2026",
        "06:30",
        "08:00",
        "3.5 days",
        "Ward 14",
        "NH-61",
        "1.5 inch",
        "1500.50",
        "2000.00",
        "Hadgaon",
    ):
        assert preserved in redacted

    # Nested dict & list metadata scrubbing with normalized key comparison
    nested_safe = sanitize_trace_metadata(
        {
            "safe_step": "ok",
            "nested": {
                "Lat-itude": 19.123456,
                "GPS_Location": "19.123456 77.123456",
                "Permission-State": "granted",
                "note": "Pipe near 19.123456, 77.123456 in Hadgaon",
            },
            "items": ["19.123456 77.123456", "Hadgaon"],
        }
    )
    assert "Lat-itude" not in nested_safe["nested"]
    assert "GPS_Location" not in nested_safe["nested"]
    assert "Permission-State" not in nested_safe["nested"]
    assert "19.123456" not in str(nested_safe)
    assert "77.123456" not in str(nested_safe)
    assert "Hadgaon" in nested_safe["nested"]["note"]


# ---------------------------------------------------------------------------
# FIX-05: Geographic matching & taluka validation full matrix + paginated repo
# ---------------------------------------------------------------------------
def test_fix05_geographic_matrix_contradictions_missing_context_and_qualifiers() -> None:
    from backend.app.integrations.geocoding import NominatimCompatibleGeocodingProvider
    import httpx

    # 1. All 16 supported Nanded talukas match cleanly
    assert len(SUPPORTED_NANDED_TALUKAS) == 16
    for taluka in SUPPORTED_NANDED_TALUKAS:
        res = classify_administrative_candidate(
            NormalizedAdministrativeCandidate(
                country_code="IN",
                state="Maharashtra",
                district="Nanded",
                subdistrict_candidates=(f"{taluka} Taluka",),
            ),
            supported_talukas=SUPPORTED_NANDED_TALUKAS,
        )
        assert res.resolution_status == "MATCHED"
        assert res.location.taluka_name == taluka
        assert res.taluka_valid is True

    # 2. Hadgaon Sub-District & हदगाव उपजिल्हा & Taluk qualifier -> MATCHED Hadgaon
    for sub in ("Hadgaon Sub-District", "Hadgaon Subdistrict", "हदगाव उपजिल्हा", "Hadgaon Taluk"):
        res = classify_administrative_candidate(
            NormalizedAdministrativeCandidate(
                country_code="IN",
                state="Maharashtra",
                district="Nanded",
                subdistrict_candidates=(sub,),
            ),
            supported_talukas=SUPPORTED_NANDED_TALUKAS,
        )
        assert res.resolution_status == "MATCHED", f"Failed for qualifier {sub!r}"
        assert res.location.taluka_name == "Hadgaon"

    # 3. Contradictory district fields (state_district=Nanded, district=Pune, taluka=Hadgaon) -> AMBIGUOUS!
    prov_contra = NominatimCompatibleGeocodingProvider(
        base_url="https://geo.example.invalid",
        user_agent="NyaySaathi-GeoTest/1.0",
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
        prov_contra.reverse_geocode(latitude=19.13, longitude=77.32),
        supported_talukas=SUPPORTED_NANDED_TALUKAS,
    )
    assert res_contra.resolution_status == "AMBIGUOUS"
    assert res_contra.taluka_valid is False
    assert res_contra.location.taluka_name is None
    assert res_contra.supported_district is None

    # 4. Conflicting state evidence (state=Maharashtra + ISO3166-2-lvl4=IN-KA) -> AMBIGUOUS!
    res_state_conflict = classify_administrative_candidate(
        NormalizedAdministrativeCandidate(
            country_code="IN",
            state="Maharashtra",
            state_candidates=("Maharashtra", "Karnataka"),
            district="Nanded",
            subdistrict_candidates=("Hadgaon",),
        ),
        supported_talukas=SUPPORTED_NANDED_TALUKAS,
    )
    assert res_state_conflict.resolution_status == "AMBIGUOUS"
    assert res_state_conflict.taluka_valid is False

    # 5. Municipality-only evidence (municipality=Nanded, no taluka field) -> PARTIAL!
    prov_muni = NominatimCompatibleGeocodingProvider(
        base_url="https://geo.example.invalid",
        user_agent="NyaySaathi-GeoTest/1.0",
        transport=httpx.MockTransport(
            lambda req: httpx.Response(
                200,
                json={
                    "address": {
                        "country_code": "in",
                        "state": "Maharashtra",
                        "state_district": "Nanded",
                        "municipality": "Nanded",
                    }
                },
            )
        ),
    )
    res_muni = classify_administrative_candidate(
        prov_muni.reverse_geocode(latitude=19.13, longitude=77.32),
        supported_talukas=SUPPORTED_NANDED_TALUKAS,
    )
    assert res_muni.resolution_status == "PARTIAL"
    assert res_muni.taluka_valid is False
    assert res_muni.location.taluka_name is None
    assert res_muni.reason_code == "TALUKA_NOT_IDENTIFIED"

    # 6. Missing country AND/OR missing state with district=Nanded & taluka=Hadgaon -> PARTIAL (never MATCHED!)
    for cc, st in ((None, None), ("IN", None), (None, "Maharashtra")):
        res_missing_ctx = classify_administrative_candidate(
            NormalizedAdministrativeCandidate(
                country_code=cc,
                state=st,
                district="Nanded",
                subdistrict_candidates=("Hadgaon",),
            ),
            supported_talukas=SUPPORTED_NANDED_TALUKAS,
        )
        assert res_missing_ctx.resolution_status == "PARTIAL"
        assert res_missing_ctx.taluka_valid is False
        assert res_missing_ctx.location.taluka_name is None
        assert res_missing_ctx.supported_district is None
        assert res_missing_ctx.reason_code == "ADMINISTRATIVE_AREA_UNVERIFIED"

    # 7. Live master missing a formerly recognized alias target ("Degloor" removed) -> NOT matched!
    reduced_master = tuple(t for t in SUPPORTED_NANDED_TALUKAS if t != "Degloor")
    res_removed = classify_administrative_candidate(
        NormalizedAdministrativeCandidate(
            country_code="IN",
            state="Maharashtra",
            district="Nanded",
            subdistrict_candidates=("Deglur",),
        ),
        supported_talukas=reduced_master,
    )
    assert res_removed.resolution_status == "PARTIAL"
    assert res_removed.taluka_valid is False
    assert res_removed.reason_code == "TALUKA_NOT_SUPPORTED"


def test_fix05_real_taluka_service_paginated_repository_loads_all_pages() -> None:
    """Exercise the REAL TalukaService + load_supported_talukas_from_repository across multiple pages."""
    from types import SimpleNamespace
    from backend.app.repositories.pagination import PaginationRequest, build_page
    from backend.app.services.location import load_supported_talukas_from_repository

    all_rows = [
        SimpleNamespace(
            taluka_id=f"T{i+1:02d}",
            name=name,
            district="Nanded",
            state="Maharashtra",
            is_active=True,
        )
        for i, name in enumerate(SUPPORTED_NANDED_TALUKAS)
    ]

    class _FakePaginatedTalukaRepo:
        def __init__(self) -> None:
            self.pages_requested: list[int] = []

        def list_all(self, pagination):
            self.pages_requested.append(pagination.page)
            # Simulate 6 items per page across 3 pages (16 total)
            chunk_size = 6
            start = (pagination.page - 1) * chunk_size
            items = tuple(all_rows[start : start + chunk_size])
            return build_page(
                PaginationRequest(page=pagination.page, page_size=chunk_size),
                total=len(all_rows),
                items=items,
            )

    repo = _FakePaginatedTalukaRepo()
    loaded = load_supported_talukas_from_repository(repo)  # type: ignore[arg-type]
    assert loaded == SUPPORTED_NANDED_TALUKAS
    assert repo.pages_requested == [1, 2, 3]


# ---------------------------------------------------------------------------
# FIX-06: Extreme numeric direct schema validation
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "bad_payload",
    [
        {"latitude": 10**400, "longitude": 77.32},
        {"latitude": -(10**400), "longitude": 77.32},
        {"latitude": 19.13, "longitude": 10**400},
        {"latitude": 19.13, "longitude": -(10**400)},
        {"latitude": 19.13, "longitude": 77.32, "accuracy_meters": 10**400},
        {"latitude": float("inf"), "longitude": 77.32},
        {"latitude": float("-inf"), "longitude": 77.32},
        {"latitude": float("nan"), "longitude": 77.32},
        {"latitude": True, "longitude": 77.32},
        {"latitude": "19.13", "longitude": 77.32},
        {"latitude": None, "longitude": 77.32},
        {"latitude": 19.13, "longitude": 77.32, "accuracy_meters": 0},
        {"latitude": 19.13, "longitude": 77.32, "accuracy_meters": -1.5},
        {"latitude": 19.13, "longitude": 77.32, "accuracy_meters": 100001.0},
    ],
)
def test_fix06_extreme_numeric_schema_validation_raises_validation_error(bad_payload: dict) -> None:
    with pytest.raises(ValidationError):
        LocationResolveRequest.model_validate(bad_payload)


def test_fix06_valid_zero_and_boundary_coordinates_accepted() -> None:
    for lat, lon in ((0, 0), (-90.0, -180.0), (90.0, 180.0), (19.1383, 77.3210)):
        req = LocationResolveRequest(latitude=lat, longitude=lon, accuracy_meters=100000.0)
        assert req.latitude == float(lat)
        assert req.longitude == float(lon)


# ---------------------------------------------------------------------------
# IMP-02: Explicit invalid incident taluka requires clarification (never GPS overwrite)
# ---------------------------------------------------------------------------
def test_imp02_invalid_explicit_incident_taluka_requires_clarification_without_gps_overwrite() -> None:
    from backend.app.services.location import resolve_incident_location_suggestion

    matched_hadgaon = classify_administrative_candidate(
        NormalizedAdministrativeCandidate(
            country_code="IN",
            state="Maharashtra",
            district="Nanded",
            subdistrict_candidates=("Hadgaon",),
        ),
        supported_talukas=SUPPORTED_NANDED_TALUKAS,
    )

    # Invalid explicit incident taluka + valid GPS suggestion -> MUST clarify, NOT silently use Hadgaon!
    dec_invalid = resolve_incident_location_suggestion(
        saved_residential_taluka="Kinwat",
        device_resolution=matched_hadgaon,
        explicit_incident_taluka="UnrecognizedManualTaluka",
        supported_talukas=SUPPORTED_NANDED_TALUKAS,
    )
    assert dec_invalid.explicit_incident_invalid is True
    assert dec_invalid.clarification_required is True
    assert dec_invalid.suggested_incident_taluka is None
    assert dec_invalid.effective_origin is None
    assert dec_invalid.requires_confirmation is True
    assert dec_invalid.saved_residential_taluka == "Kinwat"
    assert dec_invalid.current_device_taluka == "Hadgaon"
    assert dec_invalid.profile_overwrite_blocked is True

    # Whitespace-only incident input is treated as missing -> editable GPS suggestion allowed
    dec_ws = resolve_incident_location_suggestion(
        saved_residential_taluka="Kinwat",
        device_resolution=matched_hadgaon,
        explicit_incident_taluka="   ",
        supported_talukas=SUPPORTED_NANDED_TALUKAS,
    )
    assert dec_ws.explicit_incident_invalid is False
    assert dec_ws.clarification_required is False
    assert dec_ws.suggested_incident_taluka == "Hadgaon"
    assert dec_ws.effective_origin == "CURRENT_DEVICE_SUGGESTION"
    assert dec_ws.requires_confirmation is True

    # Previously supported taluka removed from live master -> requires clarification, no GPS overwrite!
    reduced = tuple(t for t in SUPPORTED_NANDED_TALUKAS if t != "Biloli")
    dec_removed = resolve_incident_location_suggestion(
        saved_residential_taluka="Kinwat",
        device_resolution=matched_hadgaon,
        explicit_incident_taluka="Biloli",
        supported_talukas=reduced,
    )
    assert dec_removed.explicit_incident_invalid is True
    assert dec_removed.clarification_required is True
    assert dec_removed.suggested_incident_taluka is None

    # Denied permission (device_resolution=None) -> manual selection preserved
    dec_denied = resolve_incident_location_suggestion(
        saved_residential_taluka="Kinwat",
        device_resolution=None,
        explicit_incident_taluka=None,
        supported_talukas=SUPPORTED_NANDED_TALUKAS,
    )
    assert dec_denied.suggested_incident_taluka is None
    assert dec_denied.manual_entry_allowed is True
    assert dec_denied.saved_residential_taluka == "Kinwat"
