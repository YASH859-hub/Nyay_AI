"""Provider-independent reverse geocoding interfaces, normalized candidates, and sanitization.

Designed so future authoritative GIS / boundary point-in-polygon providers can
implement `ReverseGeocodingProvider` without modifying the API or frontend contract.
Every provider-returned administrative string is treated as untrusted input and
validated BEFORE truncation so precise addresses, coordinates, secrets, markup,
and serialized payloads can never reach API responses, logs, or downstream services.
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any, Protocol, runtime_checkable
import unicodedata

from ...core.coordinate_privacy import (
    contains_precise_coordinates,
)

_MAX_RAW_LABEL_CHARS = 160
_MAX_CLEAN_LABEL_CHARS = 120
_POSTCODE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 -]{1,18}[A-Za-z0-9]$")
_COUNTRY_CODE_RE = re.compile(r"^[A-Za-z]{2,3}$")

# Sensitive / untrusted patterns forbidden in any administrative label
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
_PHONE_OR_LONG_NUM_RE = re.compile(r"(?:\+91[\s\-]?)?\b\d{10,12}\b")
_AADHAAR_RE = re.compile(r"\b\d{4}[\s\-]?\d{4}[\s\-]?\d{4}\b")
_PAN_RE = re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b", re.IGNORECASE)
_URL_RE = re.compile(r"(?:https?|ftp|postgres(?:ql)?|javascript|data):|www\.", re.IGNORECASE)
_SECRET_RE = re.compile(
    r"(?:\b(?:sk-|pk-|sb_secret_|sb_publishable_|sbp_|AIza|eyJ[A-Za-z0-9_-]+\.)\S*|"
    r"\b(?:api[_\-]?key|password|passwd|secret|token|bearer|authorization)\b\s*[:=]?)",
    re.IGNORECASE,
)
_MARKUP_OR_SERIALIZED_RE = re.compile(
    r"[<>{}\[\]]|\"(?:osm_id|place_id|display_name|lat|lon|address)\"\s*:",
    re.IGNORECASE,
)
# Precise residential address & street patterns (never allowed in coarse administrative fields)
_RESIDENTIAL_PREFIX_RE = re.compile(
    r"\b(?:house|h\.?\s*no\.?|flat|apt|apartment|plot|door|room|floor|bldg|building|"
    r"bungalow|villa|shop|chawl|block)\s*(?:no\.?|#|:|-)?\s*\d+[A-Za-z]?\b|"
    r"(?:^|[\s,])#\s*\d+\b",
    re.IGNORECASE,
)
_STREET_ADDRESS_RE = re.compile(
    r"\b(?:street|st\.|lane|ln\.|avenue|ave\.|boulevard|blvd\.|drive|dr\.|"
    r"road|rd\.|highway|marg|galli|gali|cross\s+road|main\s+road)\b",
    re.IGNORECASE,
)
_ALLOWED_PUNCT = frozenset({" ", "-", "(", ")", ".", ",", "'", "/", "&"})


def _has_disallowed_characters(text: str) -> bool:
    for ch in text:
        cat = unicodedata.category(ch)
        # Reject control chars (Cc), format/surrogate/private-use (Cf, Cs, Co)
        if cat in {"Cc", "Cs", "Co"}:
            return True
        # Allow letters (L*), combining marks for Devanagari matras (Mn, Mc), digits (Nd), and reviewed punctuation
        if cat[0] == "L" or cat in {"Mn", "Mc", "Nd"}:
            continue
        if ch in _ALLOWED_PUNCT:
            continue
        return True
    return False


def sanitize_administrative_label(
    raw: Any,
    *,
    max_len: int = _MAX_CLEAN_LABEL_CHARS,
    reject_street_terms: bool = True,
) -> str | None:
    """Validate and sanitize a single untrusted provider administrative label BEFORE truncation.

    Returns None for non-strings, oversized payloads, coordinates, URLs, emails,
    phone numbers, secrets, HTML/JSON markup, control characters, or precise street/house
    addresses. Preserves legitimate English, Marathi, and Hindi administrative names.
    """
    if not isinstance(raw, str):
        return None
    # Reject control chars (including CR/LF/NUL) before whitespace collapsing
    if any(unicodedata.category(ch) in {"Cc", "Cs", "Co"} for ch in raw):
        return None
    # Reject excessively long untrusted payloads BEFORE truncation so sensitive tail data cannot hide
    if len(raw) > _MAX_RAW_LABEL_CHARS:
        return None
    cleaned = " ".join(raw.strip().split())
    if not cleaned or len(cleaned) > max_len:
        return None

    # Validate sensitive patterns BEFORE any further processing
    if contains_precise_coordinates(cleaned):
        return None
    if _MARKUP_OR_SERIALIZED_RE.search(cleaned):
        return None
    if _URL_RE.search(cleaned):
        return None
    if _EMAIL_RE.search(cleaned):
        return None
    if _AADHAAR_RE.search(cleaned) or _PAN_RE.search(cleaned):
        return None
    if _PHONE_OR_LONG_NUM_RE.search(cleaned):
        return None
    if _SECRET_RE.search(cleaned):
        return None
    if _RESIDENTIAL_PREFIX_RE.search(cleaned):
        return None
    if reject_street_terms and _STREET_ADDRESS_RE.search(cleaned):
        return None
    if _has_disallowed_characters(cleaned):
        return None

    return cleaned


def sanitize_country_code(raw: Any) -> str | None:
    """Validate an ISO-style country code (2-3 ASCII letters only)."""
    if not isinstance(raw, str):
        return None
    if any(unicodedata.category(ch) in {"Cc", "Cs", "Co"} for ch in raw) or len(raw) > 16:
        return None
    cleaned = raw.strip()
    if not _COUNTRY_CODE_RE.fullmatch(cleaned):
        return None
    upper = cleaned.upper()
    return "IN" if upper == "IND" else upper


def sanitize_postal_code(raw: Any) -> str | None:
    """Validate a postal code without permitting coordinates, phone numbers, or markup."""
    if not isinstance(raw, str):
        return None
    if any(unicodedata.category(ch) in {"Cc", "Cs", "Co"} for ch in raw) or len(raw) > 24:
        return None
    cleaned = " ".join(raw.strip().split())
    if not cleaned or len(cleaned) > 20:
        return None
    if contains_precise_coordinates(cleaned) or _PHONE_OR_LONG_NUM_RE.search(cleaned):
        return None
    if not _POSTCODE_RE.fullmatch(cleaned):
        return None
    return cleaned


@dataclass(frozen=True)
class NormalizedAdministrativeCandidate:
    """Provider-agnostic administrative fields extracted from reverse geocoding.

    Explicitly separates subdistrict/taluka-level fields from district, state,
    and locality fields and preserves multi-field candidates so contradictory
    provider responses are detected rather than silently discarded.
    """

    resolved: bool = True
    country_code: str | None = None
    state: str | None = None
    district: str | None = None
    subdistrict_candidates: tuple[str, ...] = ()
    locality: str | None = None
    postal_code: str | None = None
    district_candidates: tuple[str, ...] = ()
    state_candidates: tuple[str, ...] = ()

    def __repr__(self) -> str:
        """Privacy-safe repr avoiding raw untrusted administrative label dumps in logs."""
        return (
            "NormalizedAdministrativeCandidate("
            f"resolved={self.resolved!r}, "
            f"has_country={self.country_code is not None!r}, "
            f"has_state={self.state is not None or bool(self.state_candidates)!r}, "
            f"district_candidates_count={len(self.district_candidates) or (1 if self.district else 0)!r}, "
            f"subdistrict_candidates_count={len(self.subdistrict_candidates)!r}, "
            f"has_locality={self.locality is not None!r}, "
            f"has_postal_code={self.postal_code is not None!r})"
        )

    __str__ = __repr__


def sanitize_candidate(
    candidate: NormalizedAdministrativeCandidate,
) -> NormalizedAdministrativeCandidate:
    """Apply defense-in-depth sanitization to any provider-produced candidate."""
    if not candidate.resolved:
        return NormalizedAdministrativeCandidate(resolved=False)

    country_code = sanitize_country_code(candidate.country_code)

    clean_states: list[str] = []
    for raw_state in (candidate.state, *candidate.state_candidates):
        val = sanitize_administrative_label(raw_state)
        if val is not None and val not in clean_states:
            clean_states.append(val)
    state = clean_states[0] if clean_states else None

    clean_districts: list[str] = []
    for raw_dist in (candidate.district, *candidate.district_candidates):
        val = sanitize_administrative_label(raw_dist)
        if val is not None and val not in clean_districts:
            clean_districts.append(val)
    district = clean_districts[0] if clean_districts else None

    clean_subdistricts: list[str] = []
    for raw_sub in candidate.subdistrict_candidates:
        val = sanitize_administrative_label(raw_sub)
        if val is not None and val not in clean_subdistricts:
            clean_subdistricts.append(val)

    locality = sanitize_administrative_label(candidate.locality)
    postal_code = sanitize_postal_code(candidate.postal_code)

    has_any = any(
        (
            country_code,
            state,
            clean_states,
            district,
            clean_districts,
            clean_subdistricts,
            locality,
            postal_code,
        )
    )
    return NormalizedAdministrativeCandidate(
        resolved=has_any,
        country_code=country_code,
        state=state,
        district=district,
        subdistrict_candidates=tuple(clean_subdistricts),
        locality=locality,
        postal_code=postal_code,
        district_candidates=tuple(clean_districts),
        state_candidates=tuple(clean_states),
    )


@runtime_checkable
class ReverseGeocodingProvider(Protocol):
    """Contract implemented by all reverse geocoding backends (disabled, Nominatim, future GIS)."""

    @property
    def provider_name(self) -> str: ...

    def reverse_geocode(
        self,
        *,
        latitude: float,
        longitude: float,
        locale: str = "en",
    ) -> NormalizedAdministrativeCandidate: ...
