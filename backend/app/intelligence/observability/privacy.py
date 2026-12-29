"""Centralized allowlisted privacy projections for AI_SYSTEM audit & Langfuse telemetry.

Two strict, independently enforced allowlists:
1. Database audit metadata projection (`app.ai_execution_runs`, `app.ai_execution_events`):
   Bounded identifiers, enums, counts, timings, model metadata, and safe code tokens only.
   Never accepts raw complaint text, citizen PII, prompts, model outputs, credentials,
   URLs, coordinates, or raw exception strings.
2. Langfuse observability projection (strictly narrower than DB audit):
   Excludes real user IDs, real grievance IDs, individual evidence references, internal DB IDs,
   prompts, model outputs, PII, coordinates, URLs, secrets, and non-ASCII free text.
"""

from __future__ import annotations

import hashlib
import math
import re
from typing import Any, Literal

from ...core.coordinate_privacy import contains_precise_coordinates

ORCHESTRATION_VERSION = "nyay-langgraph-v9.6.5"
POLICY_VERSION = "nyay-master-policy-v9"

AI_AUDIT_ACTOR_TYPE: Literal["AI_SYSTEM"] = "AI_SYSTEM"

ALLOWED_INITIATING_ROLES = frozenset(
    {"CITIZEN", "OFFICER", "SUPERVISOR", "ADMIN", "AI_SYSTEM"}
)
ALLOWED_WORKFLOW_TRACKS = frozenset(
    {
        "INTAKE_DRAFT",
        "OFFICER_COPILOT",
        "RESOLUTION_REVIEW",
        "FULL_LIFECYCLE",
        "INTAKE_CONFIRMATION",
        "AUTHORIZATION_DENIAL",
    }
)
ALLOWED_AGENT_IDS = frozenset({"A01", "A02", "A03", "A04", "A05", "A06"})
ALLOWED_EVENT_TYPES = frozenset(
    {
        "RUN_STARTED",
        "AGENT_COMPLETED",
        "AGENT_FAILED",
        "POLICY_EVALUATED",
        "AUTHORIZATION_DENIED",
        "CLARIFICATION_REQUIRED",
        "CONFIRMATION_REQUIRED",
        "CITIZEN_CONFIRMED",
        "CITIZEN_DECLINED",
        "HUMAN_REVIEW_REQUIRED",
        "MODEL_FALLBACK",
        "RUN_PAUSED",
        "RUN_RESUMED",
        "RUN_COMPLETED",
        "RUN_FAILED",
    }
)
ALLOWED_OUTCOMES = frozenset(
    {
        "OK",
        "STARTED",
        "PAUSED",
        "RESUMED",
        "COMPLETED",
        "FAILED",
        "FALLBACK",
        "ABSTAINED",
        "VETOED",
        "DENIED",
        "CLARIFICATION_REQUIRED",
        "CONFIRMATION_REQUIRED",
        "CONFIRMED",
        "DECLINED",
        "HUMAN_REVIEW",
    }
)

_TRACE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{7,95}$")
_LOGICAL_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{7,127}$")
_EVENT_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{2,127}$")
_ACTION_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{1,63}$")
_CODE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$")
_REASON_CODE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{1,95}$")
_MODEL_TOKEN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,95}$")
_UUID_RE = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)

# Defense-in-depth detectors for forbidden telemetry values
_FORBIDDEN_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"),  # email
    re.compile(r"(?:\+91[\s-]?)?[6-9]\d{9}\b"),  # Indian mobile
    re.compile(r"\b\d{4}[\s-]?\d{4}[\s-]?\d{4}\b"),  # Aadhaar 12-digit
    re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"),  # JWT
    re.compile(r"\bBearer\s+[A-Za-z0-9._~+/=-]{8,}", re.IGNORECASE),  # Bearer token
    re.compile(r"\b(?:https?|postgres(?:ql)?|ftp)://\S+", re.IGNORECASE),  # URLs / DSNs
    re.compile(r"\b(?:sk-lf-|pk-lf-|sb_secret_|sb_publishable_|eyJhbGci)\S*", re.IGNORECASE),  # secrets
    re.compile(r"-?\d{1,2}\.\d{3,}\s*[,;/]\s*-?\d{1,3}\.\d{3,}"),  # GPS coordinates
    re.compile(r"\b(?:lat(?:itude)?|lon(?:gitude)?|lng)\s*[:=]\s*-?\d{1,3}(?:\.\d+)", re.IGNORECASE),  # labeled coords
    re.compile(r"\bgeo:\s*-?\d{1,2}(?:\.\d+)?\s*,\s*-?\d{1,3}(?:\.\d+)?", re.IGNORECASE),  # geo: URI
    re.compile(r"[^\x20-\x7E]"),  # non-ASCII (e.g. Devanagari Marathi/Hindi free text)
)

ALLOWED_LANGFUSE_METADATA_KEYS = frozenset(
    {
        "trace_id",
        "logical_run_ref",
        "case_ref_hash",
        "actor_type",
        "initiating_role",
        "workflow_track",
        "orchestration_version",
        "policy_version",
        "environment",
        "agent_id",
        "event_type",
        "action",
        "outcome",
        "reason_code",
        "policy_rule_codes",
        "evidence_count",
        "evidence_summary_codes",
        "confidence",
        "fallback_used",
        "human_review_required",
        "abstained",
        "duration_ms",
        "model_name",
        "model_version",
        "input_token_count",
        "output_token_count",
        "submission_ready",
        "requires_clarification",
        "requires_confirmation",
        "is_sensitive_flag",
        "status",
    }
)


def contains_forbidden_telemetry_pattern(value: str) -> bool:
    """Return True if a string matches any forbidden PII, secret, URL, JWT, coord, or non-ASCII pattern."""
    if contains_precise_coordinates(value):
        return True
    return any(pattern.search(value) is not None for pattern in _FORBIDDEN_PATTERNS)


def opaque_correlation_id(raw_value: str | None, *, namespace: str = "corr") -> str | None:
    """Derive a one-way opaque correlation token so real user/grievance IDs never leave the app."""
    if not raw_value or not str(raw_value).strip():
        return None
    digest = hashlib.sha256(f"{namespace}:{str(raw_value).strip()}".encode("utf-8")).hexdigest()[:16]
    return f"{namespace}-{digest}"


def sanitize_trace_id(raw_value: str | None) -> str:
    """Normalize or deterministically hash a trace ID to match DB constraints."""
    cleaned = (raw_value or "").strip()
    if cleaned and _TRACE_ID_RE.fullmatch(cleaned) and not contains_forbidden_telemetry_pattern(cleaned):
        return cleaned
    seed = cleaned or "trace-fallback"
    digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:16]
    return f"trace-{digest}"


def sanitize_logical_run_key(raw_value: str | None) -> str | None:
    """Normalize an opaque thread/workflow correlation key."""
    if raw_value is None:
        return None
    cleaned = str(raw_value).strip()
    if not cleaned:
        return None
    if _LOGICAL_KEY_RE.fullmatch(cleaned) and not contains_forbidden_telemetry_pattern(cleaned):
        return cleaned
    digest = hashlib.sha256(cleaned.encode("utf-8")).hexdigest()[:24]
    return f"run-{digest}"


def sanitize_event_key(raw_value: str) -> str:
    """Ensure deterministic replay-protection event_key matches DB constraint."""
    cleaned = re.sub(r"[^A-Za-z0-9._:/-]+", "_", str(raw_value or "").strip()).strip("_")
    if cleaned and _EVENT_KEY_RE.fullmatch(cleaned):
        return cleaned
    digest = hashlib.sha256(str(raw_value or "evt").encode("utf-8")).hexdigest()[:24]
    return f"evt:{digest}"


def sanitize_action(raw_value: str | None) -> str:
    """Normalize an action name into lowercase safe identifier form."""
    cleaned = re.sub(r"[^a-z0-9_.-]+", "_", str(raw_value or "").strip().lower()).strip("_.-")
    if cleaned and _ACTION_RE.fullmatch(cleaned):
        return cleaned[:64]
    return "ai_step"


def sanitize_reason_code(raw_value: str | None) -> str | None:
    """Project an optional reason code into a bounded safe identifier without raw text."""
    if raw_value is None:
        return None
    raw_str = str(raw_value).strip()
    if not raw_str or contains_forbidden_telemetry_pattern(raw_str):
        return "REDACTED_REASON"
    if _UUID_RE.search(raw_str):
        return "REDACTED_REASON"
    cleaned = re.sub(r"[^A-Za-z0-9_.:-]+", "_", raw_str).strip("_.:-")
    if not cleaned or len(cleaned) < 2:
        return "REDACTED_REASON"
    return cleaned[:96] if _REASON_CODE_RE.fullmatch(cleaned[:96]) else "REDACTED_REASON"


def sanitize_code_list(
    values: Any,
    *,
    max_items: int = 32,
    forbid_uuids: bool = False,
) -> tuple[str, ...]:
    """Project an iterable of rule or summary codes into bounded deduplicated safe tokens."""
    if not values:
        return ()
    out: list[str] = []
    seen: set[str] = set()
    for item in values:
        if len(out) >= max_items:
            break
        raw = str(item or "").strip()
        if not raw or contains_forbidden_telemetry_pattern(raw):
            continue
        if forbid_uuids and _UUID_RE.search(raw):
            continue
        cleaned = re.sub(r"[^A-Za-z0-9_.:-]+", "_", raw).strip("_.:-")[:64]
        if cleaned and _CODE_RE.fullmatch(cleaned) and cleaned not in seen:
            seen.add(cleaned)
            out.append(cleaned)
    return tuple(out)


def project_evidence_summary_codes(
    evidence_refs: Any = None,
    *,
    abstained: bool = False,
    extra_codes: tuple[str, ...] = (),
    for_langfuse: bool = False,
) -> tuple[int, tuple[str, ...]]:
    """Produce (evidence_count, safe_summary_codes) without exposing raw evidence IDs or URLs.

    - Database audit stores bounded redacted summary codes (e.g. `EVIDENCE_PRESENT`,
      `ABSTAINED`, or opaque hashed buckets) and exact count.
    - Langfuse telemetry NEVER includes individual evidence references or per-item hashes;
      it emits only count and coarse status codes (`EVIDENCE_PRESENT` / `EVIDENCE_ABSENT` / `ABSTAINED`).
    """
    refs_list = [r for r in (evidence_refs or ()) if r is not None and str(r).strip()]
    count = min(len(refs_list), 1000)
    codes: list[str] = []
    if abstained:
        codes.append("ABSTAINED")
    if count > 0:
        codes.append("EVIDENCE_PRESENT")
        if not for_langfuse:
            codes.append(f"EVIDENCE_REFS_{count}")
    else:
        codes.append("EVIDENCE_ABSENT")
    for extra in sanitize_code_list(extra_codes, max_items=16, forbid_uuids=True):
        if extra not in codes:
            codes.append(extra)
    return count, tuple(codes[:32])


def sanitize_model_token(raw_value: str | None) -> str | None:
    """Validate optional model name or version token."""
    if raw_value is None:
        return None
    cleaned = str(raw_value).strip()
    if not cleaned or contains_forbidden_telemetry_pattern(cleaned):
        return None
    if _MODEL_TOKEN_RE.fullmatch(cleaned):
        return cleaned
    return None


def sanitize_confidence(value: Any) -> float | None:
    """Return finite confidence in [0.0, 1.0] or None when unavailable."""
    if value is None or isinstance(value, bool):
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(num) or num < 0.0 or num > 1.0:
        return None
    return num


def sanitize_non_negative_int(value: Any) -> int | None:
    """Return genuine non-negative int or None (never invent zero when unknown)."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    try:
        num = int(value)
    except (TypeError, ValueError):
        return None
    return num if num >= 0 else None


def normalize_initiating_role(role: str | None) -> str:
    cleaned = str(role or "AI_SYSTEM").strip().upper()
    return cleaned if cleaned in ALLOWED_INITIATING_ROLES else "AI_SYSTEM"


def normalize_workflow_track(track: str | None) -> str:
    cleaned = str(track or "INTAKE_DRAFT").strip().upper()
    return cleaned if cleaned in ALLOWED_WORKFLOW_TRACKS else "INTAKE_DRAFT"


def normalize_agent_id(agent_id: str | None) -> str | None:
    if agent_id is None:
        return None
    cleaned = str(agent_id).strip().upper()
    return cleaned if cleaned in ALLOWED_AGENT_IDS else None


def normalize_event_type(event_type: str | None) -> str:
    cleaned = str(event_type or "AGENT_COMPLETED").strip().upper()
    return cleaned if cleaned in ALLOWED_EVENT_TYPES else "AGENT_COMPLETED"


def normalize_outcome(outcome: str | None) -> str:
    cleaned = str(outcome or "OK").strip().upper()
    return cleaned if cleaned in ALLOWED_OUTCOMES else "OK"


def project_langfuse_metadata(raw_metadata: dict[str, Any]) -> dict[str, Any]:
    """Strictly allowlist and sanitize telemetry metadata before passing to Langfuse SDK.

    Drops any non-allowlisted keys, forbids real user_id/grievance_id/raw evidence refs,
    and scrubs any value matching PII, secret, URL, JWT, coordinate, UUID, or non-ASCII patterns.
    """
    projected: dict[str, Any] = {}
    for key, value in raw_metadata.items():
        if key not in ALLOWED_LANGFUSE_METADATA_KEYS or value is None:
            continue
        if isinstance(value, bool):
            projected[key] = value
        elif isinstance(value, int):
            if value >= 0:
                projected[key] = value
        elif isinstance(value, float):
            if math.isfinite(value):
                projected[key] = round(value, 6)
        elif isinstance(value, str):
            text_val = value.strip()
            if not text_val:
                continue
            if contains_forbidden_telemetry_pattern(text_val) or _UUID_RE.search(text_val):
                continue
            projected[key] = text_val[:128]
        elif isinstance(value, (list, tuple)):
            safe_items = [
                str(item).strip()[:64]
                for item in value[:32]
                if isinstance(item, str)
                and item.strip()
                and not contains_forbidden_telemetry_pattern(item.strip())
                and not _UUID_RE.search(item.strip())
                and _CODE_RE.fullmatch(item.strip()[:64])
            ]
            projected[key] = safe_items
    return projected
