"""Centralized privacy eligibility and response sanitization helpers for MCP (FIX-04)."""
from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_PHONE_RE = re.compile(r"(?<!\d)(?:\+?91[\s-]?)?[6-9]\d{9}(?!\d)")
_AADHAAR_RE = re.compile(r"(?<!\d)\d{4}[\s-]?\d{4}[\s-]?\d{4}(?!\d)")
_PAN_RE = re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b")
_BEARER_RE = re.compile(r"Bearer\s+[A-Za-z0-9._\-]+", flags=re.IGNORECASE)
_SECRET_RE = re.compile(r"(?:sk_|sb_secret_|eyJ)[A-Za-z0-9._\-]{8,}")
_COORD_RE = re.compile(r"-?\d{1,3}\.\d{4,}\s*,\s*-?\d{1,3}\.\d{4,}")
_PATH_RE = re.compile(r"(?:s3://|gs://|supabase://|/storage/|evidence/)[A-Za-z0-9._\-/]+", flags=re.IGNORECASE)
_WS_RE = re.compile(r"\s+")

# Strict allowlist of citizen-safe metadata keys on Phase 5C timeline events.
ALLOWED_TIMELINE_METADATA_KEYS = frozenset({
    "channel",
    "resolution_cycle",
    "priority",
    "sla_days",
    "category_id",
    "department_id",
    "taluka_name",
    "reopened",
    "within_sla",
})


def redact_sensitive_text(value: Any) -> str:
    """Redact personal identifiers, coordinates, storage paths, and credential patterns."""
    if not isinstance(value, str):
        return ""
    cleaned = _BEARER_RE.sub("[REDACTED_TOKEN]", value)
    cleaned = _SECRET_RE.sub("[REDACTED_SECRET]", cleaned)
    cleaned = _EMAIL_RE.sub("[REDACTED_EMAIL]", cleaned)
    cleaned = _AADHAAR_RE.sub("[REDACTED_ID]", cleaned)
    cleaned = _PAN_RE.sub("[REDACTED_ID]", cleaned)
    cleaned = _PHONE_RE.sub("[REDACTED_PHONE]", cleaned)
    cleaned = _COORD_RE.sub("[REDACTED_COORDS]", cleaned)
    cleaned = _PATH_RE.sub("[REDACTED_PATH]", cleaned)
    return _WS_RE.sub(" ", cleaned).strip()


def has_known_privacy_flags(record: Mapping[str, Any]) -> bool:
    """Return True iff all required live A04 privacy flags exist as strict booleans."""
    if type(record.get("current_category_sensitive")) is not bool:
        return False
    if type(record.get("current_category_identity_hiding")) is not bool:
        return False
    if type(record.get("identity_hiding")) is not bool:
        return False
    has_is_sens = "is_sensitive" in record
    has_sens = "sensitive" in record
    if not has_is_sens and not has_sens:
        return False
    if has_is_sens and type(record.get("is_sensitive")) is not bool:
        return False
    if has_sens and type(record.get("sensitive")) is not bool:
        return False
    return True


def is_record_sensitive_or_hidden(record: Mapping[str, Any]) -> bool:
    """Fail-closed check: True if ANY privacy flag is True, missing, null, or malformed."""
    if record.get("content_redacted") is True:
        return True
    if record.get("current_category_sensitive") is not False:
        return True
    if record.get("current_category_identity_hiding") is not False:
        return True
    if record.get("identity_hiding") is not False:
        return True
    has_is_sens = "is_sensitive" in record
    has_sens = "sensitive" in record
    if not has_is_sens and not has_sens:
        return True
    if has_is_sens and record.get("is_sensitive") is not False:
        return True
    if has_sens and record.get("sensitive") is not False:
        return True
    return False


def is_live_record_privacy_safe(
    record: Mapping[str, Any],
    *,
    include_sensitive: bool = False,
) -> bool:
    """Strict privacy eligibility check for live operational records (FIX-04).

    Missing, null, or malformed privacy flags ALWAYS fail closed — even when
    ``include_sensitive=True``.
    """
    if not has_known_privacy_flags(record):
        return False
    if record.get("content_redacted") is True:
        return False
    if include_sensitive is True:
        return True
    return not is_record_sensitive_or_hidden(record)


def sanitize_timeline_metadata(raw_metadata: Any) -> dict[str, Any]:
    """Allowlist-only projection for Phase 5C citizen timeline event metadata (FIX-04).

    Excludes unknown keys, case-insensitive variants, nested objects/lists, private notes,
    citizen/officer IDs, coordinates, storage paths, emails, phones, and credentials.
    """
    if not isinstance(raw_metadata, Mapping):
        return {}
    safe: dict[str, Any] = {}
    for key, val in raw_metadata.items():
        if not isinstance(key, str):
            continue
        norm_key = key.strip().lower()
        if norm_key not in ALLOWED_TIMELINE_METADATA_KEYS:
            continue
        # Never allow nested dicts/lists to smuggle forbidden keys.
        if isinstance(val, bool) or isinstance(val, (int, float)):
            safe[norm_key] = val
        elif isinstance(val, str):
            safe[norm_key] = redact_sensitive_text(val)
    return safe
