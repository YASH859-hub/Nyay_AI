"""Centralized, ReDoS-safe GPS coordinate detection, redaction, and metadata sanitization.

Zero-dependency leaf module in `backend/app/core/` reused across:
- AI prompt & checkpoint redaction (`backend/app/intelligence/orchestration/redaction.py`)
- AI_SYSTEM audit & Langfuse telemetry guards (`backend/app/intelligence/observability/privacy.py`)
- Untrusted geocoding provider output sanitization (`backend/app/integrations/geocoding/base.py`)
- Incident location precedence (`backend/app/services/location.py`)

Design guarantees:
- Linear-time compiled regular expressions (no nested quantifiers or catastrophic backtracking).
- Preserves ordinary grievance text: tracking numbers, dates/timestamps, SLA values,
  timings, durations, financial amounts (2 decimals), road/ward numbers, and coarse talukas.
- Idempotent under repeated invocation.
"""

from __future__ import annotations

from collections.abc import Mapping
import re
from typing import Any

REDACTED_LOCATION_MARKER = "[REDACTED_LOCATION]"

# Supported Unicode horizontal whitespace (spaces, NBSP, thin space, etc.)
_HWS = r"[ \t\u00a0\u1680\u2000-\u200a\u202f\u205f\u3000]"
# Coordinate-pair separator (comma, semicolon, slash, fullwidth comma, URL-encoded %2C)
_PAIR_SEP = rf"(?:{_HWS}*(?:[,;/\uff0c]|%2[cC]){_HWS}*)"

# Valid latitude (-90..90) and longitude (-180..180) decimal fragments
_LAT_3P = r"-?(?:[0-8]?\d\.\d{3,}|90\.0{3,})"
_LON_3P = r"-?(?:1[0-7]\d\.\d{3,}|[0-9]?\d\.\d{3,}|180\.0{3,})"
_LAT_4P = r"-?(?:[0-8]?\d\.\d{4,}|90\.0{4,})"
_LON_4P = r"-?(?:1[0-7]\d\.\d{4,}|[0-9]?\d\.\d{4,}|180\.0{4,})"
_LAT_ANY = r"-?(?:[0-8]?\d(?:\.\d+)?|90(?:\.0+)?)"
_LON_ANY = r"-?(?:1[0-7]\d(?:\.\d+)?|[0-9]?\d(?:\.\d+)?|180(?:\.0+)?)"

# 1. RFC 5870 geo: URI (e.g., geo:19.123456,77.123456;u=25)
_GEO_URI_RE = re.compile(
    rf"\bgeo:{_HWS}*{_LAT_ANY}{_HWS}*(?:,|%2[cC]){_HWS}*{_LON_ANY}(?:[;?,][^\s'\"<>]*)?",
    re.IGNORECASE,
)

# 2. Map links / coordinate-bearing URLs or query-string coordinate fragments
_MAP_URL_OR_QUERY_RE = re.compile(
    r"(?:"
    r"(?:https?://)?(?:www\.|maps\.)?(?:google\.[a-z.]{2,6}/maps|maps\.google\.[a-z.]{2,6}|"
    r"maps\.app\.goo\.gl|goo\.gl/maps|openstreetmap\.org|osm\.org|maps\.apple\.com|"
    r"bing\.com/maps|mappls\.com)[^\s'\"<>]*"
    r"|"
    r"(?:https?://[^\s'\"<>?]*)?[?&](?:lat|latitude|lon|lng|longitude|ll|q|query|center|sll|daddr|saddr)="
    rf"{_LAT_ANY}(?:(?:,|%2[cC]){_LON_ANY}|&(?:lat|latitude|lon|lng|longitude)={_LON_ANY})[^\s'\"<>]*"
    r")",
    re.IGNORECASE,
)

# 3. JSON / structured key-value coordinate objects or pairs
_JSON_COORD_OBJ_RE = re.compile(
    r"\{\s*['\"]?(?:lat(?:itude)?|lon(?:gitude)?|lng)['\"]?\s*:\s*-?\d{1,3}(?:\.\d+)?\s*"
    r"(?:,\s*['\"]?(?:lat(?:itude)?|lon(?:gitude)?|lng|accuracy(?:_meters)?|alt(?:itude)?)['\"]?\s*:\s*-?\d{1,6}(?:\.\d+)?\s*){1,4}\}",
    re.IGNORECASE,
)

# 4. Labeled coordinates (with =, :, or space separator)
_LABELED_SINGLE = (
    rf"(?:['\"]?\b(?:lat(?:itude)?|lon(?:gitude)?|lng)\b['\"]?"
    rf"(?:{_HWS}*[:=]{_HWS}*|{_HWS}+){_LON_ANY})"
)
_LABELED_COORD_RE = re.compile(
    rf"{_LABELED_SINGLE}(?:(?:{_HWS}*[,;/&\uff0c]{_HWS}*|{_HWS}+){_LABELED_SINGLE})?",
    re.IGNORECASE,
)

# 5. Degrees-Minutes-Seconds (DMS) coordinates
_DMS_SINGLE = (
    rf"\b(?:1[0-7]\d|[0-9]?\d|180){_HWS}*[°º]{_HWS}*"
    rf"[0-5]?\d{_HWS}*['′’](?:{_HWS}*[0-5]?\d(?:\.\d+)?{_HWS}*[\"″”])?{_HWS}*[NSEW]\b"
)
_DMS_COORD_RE = re.compile(
    rf"{_DMS_SINGLE}(?:(?:{_HWS}*[,;/\uff0c]{_HWS}*|{_HWS}+){_DMS_SINGLE})?",
    re.IGNORECASE,
)

# 6. Cardinal decimal degrees (suffix or prefix)
_CARDINAL_SUFFIX_PAIR_RE = re.compile(
    rf"(?<![\d.]){_LAT_ANY}{_HWS}*[°º]?{_HWS}*[NS]\b"
    rf"(?:{_PAIR_SEP}|{_HWS}+)"
    rf"{_LON_ANY}{_HWS}*[°º]?{_HWS}*[EW]\b",
    re.IGNORECASE,
)
_CARDINAL_PREFIX_PAIR_RE = re.compile(
    rf"\b[NS]{_HWS}*[:.]?{_HWS}*{_LAT_ANY}{_HWS}*[°º]?"
    rf"(?:{_PAIR_SEP}|{_HWS}+)"
    rf"\b[EW]{_HWS}*[:.]?{_HWS}*{_LON_ANY}{_HWS}*[°º]?",
    re.IGNORECASE,
)

# 7. Punctuation-separated decimal degree pairs (3+ decimal places on both)
_DECIMAL_PUNCT_PAIR_RE = re.compile(
    rf"(?<![\d.]){_LAT_3P}{_PAIR_SEP}{_LON_3P}(?!\d)"
)

# 8. Whitespace-separated decimal degree pairs (4+ decimal places on both)
_DECIMAL_SPACE_PAIR_RE = re.compile(
    rf"(?<![\d.]){_LAT_4P}{_HWS}+{_LON_4P}(?!\d)"
)

COORDINATE_PATTERNS: tuple[re.Pattern[str], ...] = (
    _GEO_URI_RE,
    _MAP_URL_OR_QUERY_RE,
    _JSON_COORD_OBJ_RE,
    _LABELED_COORD_RE,
    _DMS_COORD_RE,
    _CARDINAL_SUFFIX_PAIR_RE,
    _CARDINAL_PREFIX_PAIR_RE,
    _DECIMAL_PUNCT_PAIR_RE,
    _DECIMAL_SPACE_PAIR_RE,
)

FORBIDDEN_COORDINATE_KEYS: frozenset[str] = frozenset(
    {
        "latitude",
        "longitude",
        "lat",
        "lon",
        "lng",
        "coords",
        "coord",
        "coordinates",
        "coordinate",
        "accuracymeters",
        "accuracy",
        "gps",
        "gpscoords",
        "gpscoordinates",
        "gpslocation",
        "geolocation",
        "permissionstate",
        "locationpermission",
        "gpspermission",
        "browserpermission",
        "devicelocation",
        "currentlocation",
        "rawcoordinates",
        "geouri",
        "geopoint",
        "point",
    }
)


def normalize_metadata_key(key: str) -> str:
    """Normalize a metadata key for case/punctuation-insensitive forbidden checks."""
    return re.sub(r"[^a-z0-9]+", "", str(key).casefold())


def is_forbidden_coordinate_key(key: str) -> bool:
    """Return True if a metadata key represents precise coordinates or browser permission state."""
    return normalize_metadata_key(key) in FORBIDDEN_COORDINATE_KEYS


def contains_precise_coordinates(value: str | None) -> bool:
    """Return True if text contains any supported GPS coordinate or map-coordinate format."""
    if not value or not isinstance(value, str):
        return False
    return any(pattern.search(value) is not None for pattern in COORDINATE_PATTERNS)


def redact_precise_coordinates(
    value: str | None,
    *,
    marker: str = REDACTED_LOCATION_MARKER,
) -> str:
    """Replace all detected GPS coordinate formats with the standard redaction marker."""
    if not value:
        return ""
    cleaned = value
    for pattern in COORDINATE_PATTERNS:
        cleaned = pattern.sub(marker, cleaned)
    escaped = re.escape(marker)
    cleaned = re.sub(rf"(?:{escaped}(?:{_HWS}*[,;/]?{_HWS}*)){{2,}}", f"{marker} ", cleaned)
    return cleaned.strip()


def sanitize_nested_coordinate_metadata(
    value: Any,
    *,
    text_sanitizer: Any,
    forbidden_normalized_keys: frozenset[str],
    max_depth: int = 4,
    max_items: int = 15,
    max_str_len: int = 160,
) -> Any:
    """Recursively strip forbidden keys and redact coordinate strings inside nested metadata."""
    if max_depth <= 0:
        return None
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, str):
        return text_sanitizer(value)[:max_str_len]
    if isinstance(value, Mapping):
        clean_map: dict[str, Any] = {}
        for k, v in value.items():
            if len(clean_map) >= max_items:
                break
            key_str = str(k)
            norm_key = normalize_metadata_key(key_str)
            if norm_key in forbidden_normalized_keys or norm_key in FORBIDDEN_COORDINATE_KEYS:
                continue
            nested = sanitize_nested_coordinate_metadata(
                v,
                text_sanitizer=text_sanitizer,
                forbidden_normalized_keys=forbidden_normalized_keys,
                max_depth=max_depth - 1,
                max_items=max_items,
                max_str_len=max_str_len,
            )
            if nested is not None:
                clean_map[key_str[:64]] = nested
        return clean_map
    if isinstance(value, (list, tuple)):
        clean_list: list[Any] = []
        for item in value[:max_items]:
            nested = sanitize_nested_coordinate_metadata(
                item,
                text_sanitizer=text_sanitizer,
                forbidden_normalized_keys=forbidden_normalized_keys,
                max_depth=max_depth - 1,
                max_items=max_items,
                max_str_len=min(max_str_len, 80),
            )
            if nested is not None:
                clean_list.append(nested)
        return clean_list
    return None
