"""Reusable Phase 6.6 Nanded district & taluka location resolution service and rate limiter.

Key architectural guarantees:
- Authoritative taluka validation uses the live `app.talukas` master via TalukaRepository/TalukaService.
- Deterministic normalization only (never uses an LLM, never guesses from district/city/municipality/postcode).
- Defense-in-depth sanitization of all provider-returned administrative candidates.
- Contradictory district or state evidence is detected and rejected as AMBIGUOUS (never MATCHED).
- Verified country (IN) + state (Maharashtra) + district (Nanded) context is required before MATCHED.
- Subdistrict qualifiers (`Sub-District`, `उपजिल्हा`, `Taluka`, `Taluk`, `Tehsil`, etc.) are processed
  before district-echo rejection (`Nanded District`, `नांदेड जिल्हा`).
- Side-effect free with respect to citizen profiles and grievances.
- Privacy-hardened: never logs or caches raw coordinates, raw user IDs, or provider responses.
- Supports future grievance location assistance, shared-store rate limiters, and future GIS boundary providers.
"""

from __future__ import annotations

from collections import OrderedDict, deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass
import hashlib
import math
import re
import threading
import time
from typing import Protocol, runtime_checkable

from ..core.config import Settings, get_settings
from ..integrations.geocoding import (
    GeocodingConfigurationError,
    GeocodingDisabledError,
    GeocodingUnavailableError,
    NormalizedAdministrativeCandidate,
    ReverseGeocodingProvider,
    build_geocoding_provider,
    sanitize_administrative_label,
    sanitize_candidate,
)
from ..core.coordinate_privacy import (
    contains_precise_coordinates,
)
from ..intelligence.orchestration.redaction import canonicalize_taluka
from ..repositories import PaginationRequest, TalukaRepository
from ..schemas.auth import AuthenticatedUserContext
from ..schemas.location import (
    LocationOrigin,
    LocationResolveRequest,
    LocationResolveResponse,
    ResolvedAdministrativeLocation,
)
from ..services.taluka import TalukaService
from .exceptions import (
    LocationRateLimitError,
    LocationServiceDisabledError,
    LocationServiceUnavailableError,
)

_MAHARASHTRA_ALIASES = frozenset(
    {
        "maharashtra",
        "mh",
        "in-mh",
        "महाराष्ट्र",
        "महाराष्ट्र राज्य",
    }
)
_NANDED_DISTRICT_ALIASES = frozenset(
    {
        "nanded",
        "nanded district",
        "district nanded",
        "dist nanded",
        "dist. nanded",
        "नांदेड",
        "नांदेड जिल्हा",
        "जिल्हा नांदेड",
        "नांदेड़",
        "नांदेड़ जिला",
        "जिला नांदेड़",
    }
)
# Reviewed spelling variants that complement CANONICAL_TALUKA_ALIASES;
# ONLY accepted when the target canonical name exists in the live `app.talukas` master!
_EXTRA_TALUKA_ALIASES: dict[str, str] = {
    "deglur": "Degloor",
    "naigaon (khairgaon)": "Naigaon",
    "naigaon khairgaon": "Naigaon",
    "नायगाव (खैरगाव)": "Naigaon",
    "नायगांव (खैरगांव)": "Naigaon",
    "मुदखेड़": "Mudkhed",
    "मुखेड़": "Mukhed",
    "अर्धापुर": "Ardhapur",
    "हिमायतनगर": "Himayatnagar",
}
# Subdistrict qualifiers MUST be checked and stripped BEFORE district-echo detection
# so "Hadgaon Sub-District" and "हदगाव उपजिल्हा" are recognized as subdistrict evidence.
_SUBDISTRICT_SUFFIX_RE = re.compile(
    r"(?:\bsub[\s-]?district\b|\btaluka\b|\btaluk\b|\btehsil\b|\btahsil\b|\bblock\b|"
    r"उप[\s-]?जिल्हा|तालुका|तालुक्यात|तहसील)",
    flags=re.IGNORECASE,
)
_DISTRICT_SUFFIX_RE = re.compile(
    r"(?:\bdistrict\b|\bdist\.?\b|जिल्हा|जिला)",
    flags=re.IGNORECASE,
)


def _normalize_label_key(value: str) -> str:
    return " ".join(value.strip().casefold().split())


def _is_maharashtra(state: str | None) -> bool | None:
    if state is None or not state.strip():
        return None
    return _normalize_label_key(state) in _MAHARASHTRA_ALIASES


def _is_nanded_district(district: str | None) -> bool | None:
    if district is None or not district.strip():
        return None
    return _normalize_label_key(district) in _NANDED_DISTRICT_ALIASES


def _has_subdistrict_qualifier(label: str) -> bool:
    return _SUBDISTRICT_SUFFIX_RE.search(label) is not None


def _is_district_echo(label: str) -> bool:
    """Return True if a subdistrict field carries a district qualifier (e.g. 'Nanded District')
    without being a valid subdistrict qualifier (e.g. 'Hadgaon Sub-District' or 'हदगाव उपजिल्हा')."""
    if _has_subdistrict_qualifier(label):
        return False
    return _DISTRICT_SUFFIX_RE.search(label) is not None


def _resolve_single_taluka_candidate(
    raw_candidate: str,
    supported_talukas: Sequence[str],
) -> str | None:
    """Resolve one subdistrict label strictly against the authoritative supported_talukas list."""
    cleaned = " ".join(raw_candidate.strip().split())
    if not cleaned:
        return None

    # 1. Strip reviewed subdistrict qualifiers FIRST (handles Sub-District, उपजिल्हा, Taluk, etc.)
    stripped = _SUBDISTRICT_SUFFIX_RE.sub("", cleaned).strip(" ,-")

    # 2. Reuse existing canonical EN/HI/MR taluka normalization
    canonical, _ = canonicalize_taluka(cleaned, supported_talukas)
    if canonical is not None:
        return canonical

    if stripped:
        canonical_stripped, _ = canonicalize_taluka(stripped, supported_talukas)
        if canonical_stripped is not None:
            return canonical_stripped

        master_by_fold = {name.casefold(): name for name in supported_talukas}
        extra = _EXTRA_TALUKA_ALIASES.get(stripped.casefold()) or _EXTRA_TALUKA_ALIASES.get(stripped)
        if extra is not None and extra.casefold() in master_by_fold:
            return master_by_fold[extra.casefold()]

    return None


def _hash_user_key(user_id: str) -> str:
    """One-way opaque key so raw user IDs are never stored in rate-limiter state or logs."""
    return hashlib.sha256(f"loc-rl:{user_id}".encode("utf-8")).hexdigest()[:24]


@runtime_checkable
class LocationRateLimiterProtocol(Protocol):
    """Provider-independent rate-limiter contract enabling future shared-store (e.g. Redis) backends."""

    def check_and_consume(self, *, user_id: str, consume_provider_slot: bool = True) -> None: ...

    def reset(self) -> None: ...


class InMemoryLocationRateLimiter:
    """Thread-safe per-user sliding-window + provider-wide throttle for location resolution.

    Deployment note: In-memory throttling applies per backend worker/process only.
    It does NOT provide global enforcement across multiple workers or replicas.
    For multi-worker/multi-replica deployments, combine with API gateway/reverse-proxy
    throttling or implement `LocationRateLimiterProtocol` backed by a shared store (e.g. Redis).
    """

    def __init__(
        self,
        *,
        per_user_per_minute: int = 10,
        provider_requests_per_second: float = 1.0,
        clock: Callable[[], float] = time.monotonic,
        max_tracked_users: int = 2048,
    ) -> None:
        self._per_user_limit = max(1, int(per_user_per_minute))
        self._window_seconds = 60.0
        self._provider_min_interval = (
            1.0 / float(provider_requests_per_second)
            if provider_requests_per_second > 0
            else 0.0
        )
        self._clock = clock
        self._max_tracked_users = max(16, int(max_tracked_users))
        self._lock = threading.Lock()
        self._user_hits: OrderedDict[str, deque[float]] = OrderedDict()
        self._last_provider_hit: float | None = None

    def _cleanup_stale_locked(self, cutoff: float) -> None:
        """Remove expired buckets and enforce a hard memory bound inside the lock."""
        stale_keys = [
            k for k, q in self._user_hits.items() if not q or q[-1] <= cutoff
        ]
        for k in stale_keys:
            self._user_hits.pop(k, None)
        # Hard LRU bound even when many distinct users are active simultaneously
        while len(self._user_hits) > self._max_tracked_users:
            self._user_hits.popitem(last=False)

    def check_and_consume(self, *, user_id: str, consume_provider_slot: bool = True) -> None:
        """Enforce per-user and optional provider-wide rate limits or raise LocationRateLimitError."""
        user_key = _hash_user_key(user_id)

        with self._lock:
            # Read monotonic clock inside the lock so concurrent checks see consistent ordering
            now = float(self._clock())
            cutoff = now - self._window_seconds

            # Always keep memory bounded, including under repeated provider-throttle rejections
            if len(self._user_hits) >= self._max_tracked_users:
                self._cleanup_stale_locked(cutoff)

            # 1. Per-user sliding 60s window (logically independent of provider-wide throttle)
            hits = self._user_hits.get(user_key)
            if hits is not None:
                while hits and hits[0] <= cutoff:
                    hits.popleft()
                if not hits:
                    self._user_hits.pop(user_key, None)
                    hits = None
            if hits is not None and len(hits) >= self._per_user_limit:
                retry_after = max(1, int(math.ceil(hits[0] + self._window_seconds - now)))
                raise LocationRateLimitError(
                    "Too many location resolution requests. Please enter your taluka manually or retry shortly.",
                    retry_after_seconds=retry_after,
                )

            # 2. Provider-wide throttle (protects external provider usage policy across all users)
            if (
                consume_provider_slot
                and self._provider_min_interval > 0.0
                and self._last_provider_hit is not None
            ):
                elapsed = now - self._last_provider_hit
                if elapsed < self._provider_min_interval:
                    retry_after = max(
                        1, int(math.ceil(self._provider_min_interval - elapsed))
                    )
                    raise LocationRateLimitError(
                        "Location service is busy. Please enter your taluka manually or retry shortly.",
                        retry_after_seconds=retry_after,
                    )

            if hits is None:
                hits = deque()
                self._user_hits[user_key] = hits
            else:
                self._user_hits.move_to_end(user_key)
            hits.append(now)

            if consume_provider_slot:
                self._last_provider_hit = now

            if len(self._user_hits) > self._max_tracked_users:
                self._cleanup_stale_locked(cutoff)

    @property
    def tracked_user_count(self) -> int:
        with self._lock:
            return len(self._user_hits)

    def reset(self) -> None:
        with self._lock:
            self._user_hits.clear()
            self._last_provider_hit = None


_LIMITER_LOCK = threading.Lock()
_SHARED_LIMITER: InMemoryLocationRateLimiter | None = None
_SHARED_LIMITER_CFG: tuple[int, float] | None = None


def get_shared_location_rate_limiter(
    settings: Settings | None = None,
) -> InMemoryLocationRateLimiter:
    global _SHARED_LIMITER, _SHARED_LIMITER_CFG
    cfg = settings or get_settings()
    key = (
        int(cfg.location_rate_limit_per_minute),
        float(cfg.location_provider_rate_limit_per_second),
    )
    with _LIMITER_LOCK:
        if _SHARED_LIMITER is None or _SHARED_LIMITER_CFG != key:
            _SHARED_LIMITER = InMemoryLocationRateLimiter(
                per_user_per_minute=key[0],
                provider_requests_per_second=key[1],
            )
            _SHARED_LIMITER_CFG = key
        return _SHARED_LIMITER


def reset_shared_location_rate_limiter() -> None:
    global _SHARED_LIMITER, _SHARED_LIMITER_CFG
    with _LIMITER_LOCK:
        if _SHARED_LIMITER is not None:
            _SHARED_LIMITER.reset()
        _SHARED_LIMITER = None
        _SHARED_LIMITER_CFG = None


def load_supported_talukas_from_repository(
    taluka_repository: TalukaRepository,
) -> tuple[str, ...]:
    """Load all canonical supported taluka names from authoritative `app.talukas` via TalukaService."""
    service = TalukaService(taluka_repository)
    page = service.list_talukas(PaginationRequest(page=1, page_size=100))
    names = [item.name for item in page.items]
    while page.has_next:
        page = service.list_talukas(PaginationRequest(page=page.page + 1, page_size=100))
        names.extend(item.name for item in page.items)
    return tuple(names)


def classify_administrative_candidate(
    candidate: NormalizedAdministrativeCandidate,
    *,
    supported_talukas: Sequence[str],
) -> LocationResolveResponse:
    """Deterministically validate a provider-normalized location against Nanded district & app.talukas.

    Strict geographic rules:
    - Sanitizes every provider field defensively (even if constructed outside Nominatim adapter).
    - Contradictory state or district candidates return AMBIGUOUS (never MATCHED).
    - Verified country=IN AND state=Maharashtra AND district=Nanded are ALL required for MATCHED.
    - Missing country, state, or district returns PARTIAL/UNRESOLVED with supported_district=None.
    - Verified non-IN, non-Maharashtra, or non-Nanded district returns OUTSIDE_SERVICE_AREA.
    - Never guesses a taluka from district name, municipality, city, village, or postal code.
    """
    safe = sanitize_candidate(candidate)
    if not safe.resolved:
        return LocationResolveResponse(
            resolution_status="UNRESOLVED",
            location=ResolvedAdministrativeLocation(),
            supported_district=None,
            taluka_valid=False,
            requires_confirmation=True,
            manual_entry_allowed=True,
            reason_code="ADMINISTRATIVE_AREA_UNVERIFIED",
        )

    base_location = ResolvedAdministrativeLocation(
        country_code=safe.country_code,
        state=safe.state,
        district=safe.district,
        taluka_name=None,
        locality=safe.locality,
        postal_code=safe.postal_code,
    )

    # 1. Country check: verified non-IN -> OUTSIDE_SERVICE_AREA; missing country -> cannot verify MATCHED
    if safe.country_code is not None and safe.country_code.upper() != "IN":
        return LocationResolveResponse(
            resolution_status="OUTSIDE_SERVICE_AREA",
            location=base_location,
            supported_district=False,
            taluka_valid=False,
            requires_confirmation=True,
            manual_entry_allowed=True,
            reason_code="OUTSIDE_NANDED_DISTRICT",
        )

    # 2. Evaluate ALL state candidates to detect conflicting state evidence
    all_states = safe.state_candidates or ((safe.state,) if safe.state else ())
    mh_flags = [_is_maharashtra(st) for st in all_states]
    has_mh_true = any(flag is True for flag in mh_flags)
    has_mh_false = any(flag is False for flag in mh_flags)
    if has_mh_true and has_mh_false:
        return LocationResolveResponse(
            resolution_status="AMBIGUOUS",
            location=base_location.model_copy(update={"state": None, "district": None}),
            supported_district=None,
            taluka_valid=False,
            requires_confirmation=True,
            manual_entry_allowed=True,
            reason_code="ADMINISTRATIVE_AREA_UNVERIFIED",
        )
    if has_mh_false and not has_mh_true:
        return LocationResolveResponse(
            resolution_status="OUTSIDE_SERVICE_AREA",
            location=base_location,
            supported_district=False,
            taluka_valid=False,
            requires_confirmation=True,
            manual_entry_allowed=True,
            reason_code="OUTSIDE_NANDED_DISTRICT",
        )

    # 3. Evaluate ALL district candidates to detect contradictory districts (e.g. Nanded + Pune)
    all_districts = safe.district_candidates or ((safe.district,) if safe.district else ())
    nanded_flags = [_is_nanded_district(dist) for dist in all_districts]
    has_nanded_true = any(flag is True for flag in nanded_flags)
    has_nanded_false = any(flag is False for flag in nanded_flags)
    if has_nanded_true and has_nanded_false:
        return LocationResolveResponse(
            resolution_status="AMBIGUOUS",
            location=base_location.model_copy(update={"district": None}),
            supported_district=None,
            taluka_valid=False,
            requires_confirmation=True,
            manual_entry_allowed=True,
            reason_code="ADMINISTRATIVE_AREA_UNVERIFIED",
        )
    if has_nanded_false and not has_nanded_true:
        return LocationResolveResponse(
            resolution_status="OUTSIDE_SERVICE_AREA",
            location=base_location,
            supported_district=False,
            taluka_valid=False,
            requires_confirmation=True,
            manual_entry_allowed=True,
            reason_code="OUTSIDE_NANDED_DISTRICT",
        )

    # 4. Require verified country (IN), state (Maharashtra), AND district (Nanded) before MATCHED
    if safe.country_code is None or not has_mh_true or not has_nanded_true:
        return LocationResolveResponse(
            resolution_status="PARTIAL",
            location=base_location,
            supported_district=None,
            taluka_valid=False,
            requires_confirmation=True,
            manual_entry_allowed=True,
            reason_code="ADMINISTRATIVE_AREA_UNVERIFIED",
        )

    # Country=IN, State=Maharashtra, District=Nanded are all independently verified
    nanded_location_base = base_location.model_copy(
        update={
            "country_code": "IN",
            "state": "Maharashtra",
            "district": "Nanded",
        }
    )

    # 5. Evaluate subdistrict/taluka-level candidates against authoritative `app.talukas`.
    #    Valid subdistrict qualifiers (Sub-District, उपजिल्हा, Taluka, Taluk, Tehsil) are
    #    processed BEFORE district-echo exclusion (Nanded District, नांदेड जिल्हा).
    matched_talukas: list[str] = []
    unmatched_subdistricts: list[str] = []
    for raw_sub in safe.subdistrict_candidates:
        cleaned = " ".join(raw_sub.strip().split())
        if not cleaned or _is_district_echo(cleaned):
            continue
        canonical = _resolve_single_taluka_candidate(cleaned, supported_talukas)
        if canonical is not None:
            if canonical not in matched_talukas:
                matched_talukas.append(canonical)
        else:
            unmatched_subdistricts.append(cleaned)

    if len(matched_talukas) > 1 or (len(matched_talukas) == 1 and len(unmatched_subdistricts) > 0):
        return LocationResolveResponse(
            resolution_status="AMBIGUOUS",
            location=nanded_location_base,
            supported_district=True,
            taluka_valid=False,
            requires_confirmation=True,
            manual_entry_allowed=True,
            reason_code="AMBIGUOUS_TALUKA",
        )

    if len(matched_talukas) == 1:
        matched_name = matched_talukas[0]
        return LocationResolveResponse(
            resolution_status="MATCHED",
            location=nanded_location_base.model_copy(update={"taluka_name": matched_name}),
            supported_district=True,
            taluka_valid=True,
            requires_confirmation=True,
            manual_entry_allowed=True,
            reason_code=None,
        )

    if unmatched_subdistricts:
        return LocationResolveResponse(
            resolution_status="PARTIAL",
            location=nanded_location_base,
            supported_district=True,
            taluka_valid=False,
            requires_confirmation=True,
            manual_entry_allowed=True,
            reason_code="TALUKA_NOT_SUPPORTED",
        )

    return LocationResolveResponse(
        resolution_status="PARTIAL",
        location=nanded_location_base,
        supported_district=True,
        taluka_valid=False,
        requires_confirmation=True,
        manual_entry_allowed=True,
        reason_code="TALUKA_NOT_IDENTIFIED",
    )


class LocationResolutionService:
    """Reusable orchestrator combining accuracy check, rate limiting, geocoding, and Nanded validation."""

    def __init__(
        self,
        *,
        provider: ReverseGeocodingProvider,
        supported_talukas: Sequence[str],
        max_accuracy_meters: float = 1000.0,
        rate_limiter: LocationRateLimiterProtocol | None = None,
        enabled: bool = True,
    ) -> None:
        self._provider = provider
        self._supported_talukas = tuple(supported_talukas)
        self._max_accuracy_meters = float(max_accuracy_meters)
        self._rate_limiter = rate_limiter
        self._enabled = bool(enabled)

    def resolve(
        self,
        current_user: AuthenticatedUserContext,
        payload: LocationResolveRequest,
    ) -> LocationResolveResponse:
        if not self._enabled or self._provider.provider_name == "disabled":
            raise LocationServiceDisabledError(
                "Location resolution is currently disabled. Please select your taluka manually."
            )

        is_low_accuracy = (
            payload.accuracy_meters is not None
            and payload.accuracy_meters > self._max_accuracy_meters
        )

        # Enforce rate limit AFTER authentication; avoid consuming provider throttle slot on low-accuracy shortcut
        if self._rate_limiter is not None:
            self._rate_limiter.check_and_consume(
                user_id=str(current_user.user_id),
                consume_provider_slot=not is_low_accuracy,
            )

        if is_low_accuracy:
            return LocationResolveResponse(
                resolution_status="LOW_ACCURACY",
                location=ResolvedAdministrativeLocation(),
                supported_district=None,
                taluka_valid=False,
                requires_confirmation=True,
                manual_entry_allowed=True,
                reason_code="LOCATION_ACCURACY_LOW",
            )

        effective_locale = (
            payload.locale.value
            if payload.locale is not None
            else current_user.preferred_language.value
        )

        try:
            candidate = self._provider.reverse_geocode(
                latitude=payload.latitude,
                longitude=payload.longitude,
                locale=effective_locale,
            )
        except GeocodingDisabledError:
            raise LocationServiceDisabledError(
                "Location resolution is currently disabled. Please select your taluka manually."
            ) from None
        except (GeocodingConfigurationError, GeocodingUnavailableError):
            raise LocationServiceUnavailableError(
                "Location resolution is temporarily unavailable. Please select your taluka manually."
            ) from None

        return classify_administrative_candidate(
            candidate,
            supported_talukas=self._supported_talukas,
        )


def build_location_service_from_settings(
    *,
    supported_talukas: Sequence[str],
    settings: Settings | None = None,
    provider: ReverseGeocodingProvider | None = None,
    rate_limiter: LocationRateLimiterProtocol | None = None,
) -> LocationResolutionService:
    """Build LocationResolutionService using configured provider & rate limiter (zero network on build)."""
    cfg = settings or get_settings()
    if provider is None:
        try:
            resolved_provider = build_geocoding_provider(cfg)
        except GeocodingConfigurationError:
            raise LocationServiceUnavailableError(
                "Location resolution provider is not properly configured."
            ) from None
    else:
        resolved_provider = provider

    active_limiter = (
        rate_limiter
        if rate_limiter is not None
        else get_shared_location_rate_limiter(cfg)
    )
    return LocationResolutionService(
        provider=resolved_provider,
        supported_talukas=supported_talukas,
        max_accuracy_meters=cfg.location_max_accuracy_meters,
        rate_limiter=active_limiter,
        enabled=cfg.location_enabled and resolved_provider.provider_name != "disabled",
    )


@dataclass(frozen=True)
class IncidentLocationDecision:
    """Explicit separation between saved residential profile, ephemeral device suggestion,
    and confirmed grievance incident location.

    Invariants:
    - Never mutates or automatically overwrites the citizen's saved residential profile.
    - Never automatically overwrites an explicitly provided valid grievance incident location.
    - Explicitly provided INVALID or AMBIGUOUS incident location requires clarification and
      is NEVER silently replaced with device GPS or saved residential profile.
    - Always preserves manual selection of supported Nanded talukas, even when outside Nanded.
    """

    saved_residential_taluka: str | None
    current_device_taluka: str | None
    suggested_incident_taluka: str | None
    effective_origin: LocationOrigin | None
    requires_confirmation: bool
    manual_entry_allowed: bool = True
    profile_overwrite_blocked: bool = True
    explicit_incident_preserved: bool = False
    explicit_incident_invalid: bool = False
    clarification_required: bool = False


def resolve_incident_location_suggestion(
    *,
    saved_residential_taluka: str | None,
    device_resolution: LocationResolveResponse | None = None,
    explicit_incident_taluka: str | None = None,
    supported_talukas: Sequence[str],
    device_suggested_taluka: str | None = None,
) -> IncidentLocationDecision:
    """Determine an editable incident taluka suggestion without overwriting profile or explicit input.

    Strict precedence rules:
    A. Explicit valid incident taluka -> PRESERVE IT (`CONFIRMED_INCIDENT_LOCATION`).
    B. Explicit non-empty INVALID or ambiguous incident taluka -> REQUIRE CLARIFICATION
       (`explicit_incident_invalid=True`, `clarification_required=True`); NEVER silently
       replace with device GPS or saved residential profile!
    C. Missing (None or whitespace-only) incident taluka with valid canonical device
       suggestion -> return editable `CURRENT_DEVICE_SUGGESTION` (`requires_confirmation=True`).
    D. Missing incident taluka with denied permission or outside Nanded -> return None with
       `manual_entry_allowed=True`, keeping `saved_residential_taluka` untouched for reference only.
    """
    canonical_saved = (
        _resolve_single_taluka_candidate(saved_residential_taluka, supported_talukas)
        if saved_residential_taluka and saved_residential_taluka.strip()
        else None
    )

    canonical_device: str | None = None
    if (
        device_resolution is not None
        and device_resolution.resolution_status == "MATCHED"
        and device_resolution.taluka_valid is True
        and device_resolution.location.taluka_name
    ):
        canonical_device = _resolve_single_taluka_candidate(
            device_resolution.location.taluka_name,
            supported_talukas,
        )
    elif (
        device_suggested_taluka
        and device_suggested_taluka.strip()
        and not contains_precise_coordinates(device_suggested_taluka)
        and sanitize_administrative_label(device_suggested_taluka) is not None
    ):
        canonical_device = _resolve_single_taluka_candidate(
            device_suggested_taluka,
            supported_talukas,
        )

    explicit_supplied = (
        isinstance(explicit_incident_taluka, str) and bool(explicit_incident_taluka.strip())
    )
    if explicit_supplied:
        assert explicit_incident_taluka is not None
        canonical_explicit: str | None = None
        if not contains_precise_coordinates(explicit_incident_taluka):
            canonical_explicit = _resolve_single_taluka_candidate(
                explicit_incident_taluka,
                supported_talukas,
            )
        if canonical_explicit is not None:
            # Rule A: Valid explicit incident taluka is ALWAYS preserved
            return IncidentLocationDecision(
                saved_residential_taluka=canonical_saved,
                current_device_taluka=canonical_device,
                suggested_incident_taluka=canonical_explicit,
                effective_origin="CONFIRMED_INCIDENT_LOCATION",
                requires_confirmation=False,
                manual_entry_allowed=True,
                profile_overwrite_blocked=True,
                explicit_incident_preserved=True,
                explicit_incident_invalid=False,
                clarification_required=False,
            )
        # Rule B: Explicit non-empty unrecognized/invalid incident taluka -> clarify, NEVER replace with GPS!
        return IncidentLocationDecision(
            saved_residential_taluka=canonical_saved,
            current_device_taluka=canonical_device,
            suggested_incident_taluka=None,
            effective_origin=None,
            requires_confirmation=True,
            manual_entry_allowed=True,
            profile_overwrite_blocked=True,
            explicit_incident_preserved=False,
            explicit_incident_invalid=True,
            clarification_required=True,
        )

    # Rule C: Missing incident location + valid device suggestion -> editable suggestion requiring confirmation
    if canonical_device is not None:
        return IncidentLocationDecision(
            saved_residential_taluka=canonical_saved,
            current_device_taluka=canonical_device,
            suggested_incident_taluka=canonical_device,
            effective_origin="CURRENT_DEVICE_SUGGESTION",
            requires_confirmation=True,
            manual_entry_allowed=True,
            profile_overwrite_blocked=True,
            explicit_incident_preserved=False,
            explicit_incident_invalid=False,
            clarification_required=False,
        )

    # Rule D/E: Missing incident location + denied permission or outside Nanded -> manual selection preserved
    return IncidentLocationDecision(
        saved_residential_taluka=canonical_saved,
        current_device_taluka=None,
        suggested_incident_taluka=None,
        effective_origin=None,
        requires_confirmation=True,
        manual_entry_allowed=True,
        profile_overwrite_blocked=True,
        explicit_incident_preserved=False,
        explicit_incident_invalid=False,
        clarification_required=False,
    )
