"""PII and credential redaction helpers for V9 AI_SYSTEM traces and prompts."""

from __future__ import annotations

import re
from typing import Any
from collections.abc import Mapping

_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
_AADHAAR_RE = re.compile(r"\b\d{4}[\s\-]?\d{4}[\s\-]?\d{4}\b")
_PAN_RE = re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b", re.IGNORECASE)
_LONG_NUMBER_RE = re.compile(r"(?:\+91[\s\-]?)?\b\d{10,12}\b")
_BEARER_OR_JWT_RE = re.compile(
    r"(?:Bearer\s+[A-Za-z0-9\-_=]+\.[A-Za-z0-9\-_=]+\.[A-Za-z0-9\-_=]+|"
    r"Bearer\s+[A-Za-z0-9\-_=]{16,}|"
    r"eyJ[A-Za-z0-9\-_]+\.[A-Za-z0-9\-_]+\.[A-Za-z0-9\-_]+)"
)
_DB_URL_RE = re.compile(r"postgres(?:ql)?(?:\+[a-z0-9_]+)?://[^\s'\"]+", re.IGNORECASE)
_API_KEY_RE = re.compile(
    r"\b(?:sk-[A-Za-z0-9_\-]{12,}|AIza[0-9A-Za-z_\-]{20,}|"
    r"sb_secret_[A-Za-z0-9_\-]{12,}|sbp_[A-Za-z0-9_\-]{12,})\b"
)
_KV_SECRET_RE = re.compile(
    r"\b(?:password|passwd|pwd|secret|api[_\-]?key|service[_\-]?role[_\-]?key|"
    r"access[_\-]?token|refresh[_\-]?token)\s*[:=]\s*[^\s,;'\"]+",
    re.IGNORECASE,
)

_FORBIDDEN_TRACE_FIELDS = frozenset(
    {
        "raw_text",
        "description",
        "title",
        "confirmation_comment",
        "dispute_reason",
        "resolution_notes",
        "location_description",
        "email",
        "phone",
        "password",
        "jwt",
        "token",
        "authorization",
        "database_url",
        "secret",
        "caller_id",
        "user_id",
        "citizen_id",
        "display_name",
    }
)


def redact_text(value: str | None) -> str:
    """Redact emails, IDs, phone numbers, JWTs, and database URLs from text."""
    if not value:
        return ""
    cleaned = _DB_URL_RE.sub("[REDACTED_SECRET]", value)
    cleaned = _BEARER_OR_JWT_RE.sub("[REDACTED_SECRET]", cleaned)
    cleaned = _API_KEY_RE.sub("[REDACTED_SECRET]", cleaned)
    cleaned = _KV_SECRET_RE.sub("[REDACTED_SECRET]", cleaned)
    cleaned = _EMAIL_RE.sub("[REDACTED_EMAIL]", cleaned)
    cleaned = _AADHAAR_RE.sub("[REDACTED_ID]", cleaned)
    cleaned = _PAN_RE.sub("[REDACTED_ID]", cleaned)
    cleaned = _LONG_NUMBER_RE.sub("[REDACTED_NUMBER]", cleaned)
    return " ".join(cleaned.split())


def sanitize_trace_metadata(raw: Mapping[str, Any] | None) -> dict[str, Any]:
    """Return a non-PII, shallow dictionary suitable for AI_SYSTEM audit logs."""
    if not raw:
        return {}
    safe: dict[str, Any] = {}
    for key, value in raw.items():
        if key.casefold() in _FORBIDDEN_TRACE_FIELDS:
            continue
        if isinstance(value, str):
            safe[key] = redact_text(value)[:160]
        elif isinstance(value, (bool, int, float)) or value is None:
            safe[key] = value
        elif isinstance(value, (list, tuple)):
            safe[key] = [
                redact_text(item)[:80] if isinstance(item, str) else item
                for item in value[:15]
                if isinstance(item, (str, int, float, bool))
            ]
    return safe
