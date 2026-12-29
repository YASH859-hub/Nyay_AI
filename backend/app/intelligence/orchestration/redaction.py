"""PII and credential redaction helpers for V9 AI_SYSTEM traces and prompts."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import re
from typing import TYPE_CHECKING, Any

from ...core.coordinate_privacy import (
    REDACTED_LOCATION_MARKER,
    contains_precise_coordinates,
    is_forbidden_coordinate_key,
    normalize_metadata_key,
    redact_precise_coordinates,
    sanitize_nested_coordinate_metadata,
)

if TYPE_CHECKING:
    from .contracts import PolicyMasterPort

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
        "rawtext",
        "description",
        "title",
        "confirmationcomment",
        "disputereason",
        "resolutionnotes",
        "locationdescription",
        "email",
        "phone",
        "password",
        "jwt",
        "token",
        "authorization",
        "databaseurl",
        "secret",
        "callerid",
        "userid",
        "citizenid",
        "displayname",
    }
)


def redact_text(value: str | None) -> str:
    """Redact emails, IDs, phone numbers, JWTs, GPS coordinates, and database URLs from text."""
    if not value:
        return ""
    cleaned = _DB_URL_RE.sub("[REDACTED_SECRET]", value)
    cleaned = _BEARER_OR_JWT_RE.sub("[REDACTED_SECRET]", cleaned)
    cleaned = _API_KEY_RE.sub("[REDACTED_SECRET]", cleaned)
    cleaned = _KV_SECRET_RE.sub("[REDACTED_SECRET]", cleaned)
    cleaned = redact_precise_coordinates(cleaned, marker=REDACTED_LOCATION_MARKER)
    cleaned = _EMAIL_RE.sub("[REDACTED_EMAIL]", cleaned)
    cleaned = _AADHAAR_RE.sub("[REDACTED_ID]", cleaned)
    cleaned = _PAN_RE.sub("[REDACTED_ID]", cleaned)
    cleaned = _LONG_NUMBER_RE.sub("[REDACTED_NUMBER]", cleaned)
    return " ".join(cleaned.split())


def sanitize_trace_metadata(raw: Mapping[str, Any] | None) -> dict[str, Any]:
    """Return a non-PII, coordinate-free dictionary suitable for AI_SYSTEM audit logs.

    Recursively strips forbidden coordinate, permission, and PII keys (normalized
    for case and punctuation) and redacts nested strings and lists.
    """
    if not raw:
        return {}
    sanitized = sanitize_nested_coordinate_metadata(
        raw,
        text_sanitizer=redact_text,
        forbidden_normalized_keys=_FORBIDDEN_TRACE_FIELDS,
        max_depth=4,
        max_items=15,
        max_str_len=160,
    )
    return sanitized if isinstance(sanitized, dict) else {}


CANONICAL_TALUKA_ALIASES: dict[str, str] = {
    "ardhapur": "Ardhapur",
    "अर्धापूर": "Ardhapur",
    "अर्धापुर": "Ardhapur",
    "bhokar": "Bhokar",
    "भोकर": "Bhokar",
    "biloli": "Biloli",
    "बिलोली": "Biloli",
    "degloor": "Degloor",
    "देगलूर": "Degloor",
    "देगलुर": "Degloor",
    "dharmabad": "Dharmabad",
    "धर्माबाद": "Dharmabad",
    "hadgaon": "Hadgaon",
    "हदगाव": "Hadgaon",
    "हदगांव": "Hadgaon",
    "himayatnagar": "Himayatnagar",
    "हिमायतनगर": "Himayatnagar",
    "kandhar": "Kandhar",
    "कंधार": "Kandhar",
    "kinwat": "Kinwat",
    "किनवट": "Kinwat",
    "loha": "Loha",
    "लोहा": "Loha",
    "mahur": "Mahur",
    "माहूर": "Mahur",
    "माहुर": "Mahur",
    "mudkhed": "Mudkhed",
    "मुदखेड": "Mudkhed",
    "mukhed": "Mukhed",
    "मुखेड": "Mukhed",
    "naigaon": "Naigaon",
    "नायगाव": "Naigaon",
    "नायगांव": "Naigaon",
    "nanded": "Nanded",
    "नांदेड": "Nanded",
    "नांदेड़": "Nanded",
    "umri": "Umri",
    "उमरी": "Umri",
}

_TALUKA_SUFFIX_RE = re.compile(
    r"(?:\btaluka\b|\btehsil\b|\btahsil\b|तालुका|तालुक्यात|तहसील)",
    flags=re.IGNORECASE,
)
_SUPPORTED_LOCALES: dict[str, str] = {
    "en": "en",
    "en-in": "en",
    "hi": "hi",
    "hi-in": "hi",
    "mr": "mr",
    "mr-in": "mr",
}


def canonicalize_locale(raw_locale: str | None) -> str | None:
    """Return canonical language code (en/hi/mr) or None if invalid/unspecified."""
    if not isinstance(raw_locale, str):
        return None
    return _SUPPORTED_LOCALES.get(raw_locale.strip().casefold())


def canonicalize_category_id(
    candidate: str | None,
    master_port: "PolicyMasterPort",
) -> tuple[str | None, bool]:
    """Resolve category against master_port; return (canonical_id, explicitly_invalid)."""
    if candidate is None:
        return None, False
    if not isinstance(candidate, str):
        return None, True
    stripped = candidate.strip()
    if not stripped:
        return None, True
    policy = master_port.get_category(stripped)
    if policy is None:
        return None, True
    return policy.category_id, False


def canonicalize_taluka(
    candidate: str | None,
    valid_talukas: Sequence[str],
) -> tuple[str | None, bool]:
    """Resolve taluka against master names + EN/HI/MR aliases; never return invalid text."""
    if candidate is None:
        return None, False
    if not isinstance(candidate, str):
        return None, True
    stripped = candidate.strip()
    if not stripped:
        return None, True

    master_by_fold = {name.casefold(): name for name in valid_talukas}
    direct = master_by_fold.get(stripped.casefold())
    if direct is not None:
        return direct, False

    cleaned = _TALUKA_SUFFIX_RE.sub("", stripped).strip()
    direct_cleaned = master_by_fold.get(cleaned.casefold())
    if direct_cleaned is not None:
        return direct_cleaned, False

    alias_canonical = CANONICAL_TALUKA_ALIASES.get(cleaned.casefold()) or CANONICAL_TALUKA_ALIASES.get(cleaned)
    if alias_canonical is not None:
        resolved = master_by_fold.get(alias_canonical.casefold())
        if resolved is not None:
            return resolved, False

    return None, True


def sanitize_verified_case_for_checkpoint(
    verified_case: Mapping[str, Any] | None,
    *,
    master_port: "PolicyMasterPort",
) -> dict[str, Any] | None:
    """Redact free-text fields and canonicalize structured fields on verified DB case dicts."""
    if verified_case is None:
        return None
    vc = dict(verified_case)
    sensitive = bool(vc.get("is_sensitive", False) or vc.get("identity_hiding", False))
    for text_field in ("title", "description_redacted", "location_description_redacted", "public_resolution_summary"):
        val = vc.get(text_field)
        if isinstance(val, str):
            if sensitive and text_field in {"title", "description_redacted", "location_description_redacted"}:
                vc[text_field] = "Protected sensitive grievance content redacted."
            else:
                vc[text_field] = redact_text(val) or None
    if vc.get("category_id") is not None:
        cat_id, _ = canonicalize_category_id(str(vc["category_id"]), master_port)
        vc["category_id"] = cat_id
    if vc.get("taluka_name") is not None:
        taluka, _ = canonicalize_taluka(str(vc["taluka_name"]), master_port.list_taluka_names())
        vc["taluka_name"] = taluka
    return vc


def prepare_resume_clarifications(
    clarifications: Mapping[str, Any] | None,
    *,
    master_port: "PolicyMasterPort",
) -> dict[str, Any] | None:
    """Sanitize and canonicalize resume clarification payloads prior to LangGraph persistence."""
    if clarifications is None:
        return None
    sanitized: dict[str, Any] = {}
    if isinstance(clarifications.get("title"), str):
        sanitized["title"] = redact_text(clarifications["title"])
    if isinstance(clarifications.get("description"), str):
        sanitized["description"] = redact_text(clarifications["description"])
    if isinstance(clarifications.get("location_description"), str):
        sanitized["location_description"] = redact_text(clarifications["location_description"])
    if clarifications.get("survival_risk") is not None:
        sanitized["survival_risk"] = bool(clarifications["survival_risk"])
    if "locale" in clarifications and clarifications.get("locale") is not None:
        norm_locale = canonicalize_locale(str(clarifications.get("locale")))
        if norm_locale is not None:
            sanitized["locale"] = norm_locale

    if "category_id" in clarifications and clarifications.get("category_id") is not None:
        cat_id, cat_invalid = canonicalize_category_id(
            str(clarifications.get("category_id")), master_port
        )
        sanitized["category_id"] = cat_id
        sanitized["category_hint_invalid"] = cat_invalid

    if "taluka_name" in clarifications and clarifications.get("taluka_name") is not None:
        taluka, taluka_invalid = canonicalize_taluka(
            str(clarifications.get("taluka_name")), master_port.list_taluka_names()
        )
        sanitized["taluka_name"] = taluka
        sanitized["taluka_hint_invalid"] = taluka_invalid

    return sanitized


def prepare_initial_checkpoint_state(
    *,
    trace_id: str,
    track_value: str,
    caller_scope_dump: dict[str, Any],
    master_port: "PolicyMasterPort",
    raw_text: str = "",
    locale: str | None = None,
    title: str | None = None,
    category_id_hint: str | None = None,
    taluka_hint: str | None = None,
    location_description: str | None = None,
    survival_risk_hint: bool | None = None,
    verified_case: Mapping[str, Any] | None = None,
    existing_grievance_id: str | None = None,
    existing_status: str | None = None,
    submitted_at: Any = None,
    sla_due_at: Any = None,
    proposed_resolution_summary: str | None = None,
    prediction_cohort: list[dict[str, Any]] | None = None,
    top_k: int = 3,
    days_window: int = 14,
    citizen_confirmed: bool | None = None,
    requires_confirmation: bool = True,
    audit_run_id: str | None = None,
    logical_trace_id: str | None = None,
) -> dict[str, Any]:
    """Build sanitized, master-canonicalized LangGraph initial state prior to checkpointing."""
    vc = sanitize_verified_case_for_checkpoint(verified_case, master_port=master_port)
    raw_cat = vc.get("category_id") if vc else category_id_hint
    raw_taluka = vc.get("taluka_name") if vc else taluka_hint
    canonical_cat, cat_invalid = canonicalize_category_id(raw_cat, master_port)
    canonical_taluka, taluka_invalid = canonicalize_taluka(
        raw_taluka, master_port.list_taluka_names()
    )

    safe_raw = redact_text(raw_text) if raw_text else ""
    safe_title = redact_text(title) or None if title else None
    safe_loc = redact_text(location_description) or None if location_description else None
    safe_proposal = (
        redact_text(proposed_resolution_summary) or None
        if proposed_resolution_summary
        else None
    )
    safe_locale = canonicalize_locale(locale)

    return {
        "trace_id": logical_trace_id or trace_id,
        "logical_trace_id": logical_trace_id or trace_id,
        "audit_run_id": audit_run_id,
        "track": track_value,
        "caller_scope": caller_scope_dump,
        "a01_already_extracted": False,
        "a01_preextracted_llm_metrics": None,
        "raw_text": safe_raw,
        "locale": safe_locale,
        "title": safe_title,
        "category_id_hint": canonical_cat,
        "taluka_hint": canonical_taluka,
        "category_hint_invalid": cat_invalid,
        "taluka_hint_invalid": taluka_invalid,
        "location_description": safe_loc,
        "survival_risk_hint": survival_risk_hint,
        "existing_grievance_id": vc.get("grievance_id") if vc else existing_grievance_id,
        "existing_status": vc.get("status") if vc else existing_status,
        "submitted_at": vc.get("submitted_at") if vc else submitted_at,
        "sla_due_at": vc.get("sla_due_at") if vc else sla_due_at,
        "proposed_resolution_summary": safe_proposal,
        "verified_case": vc,
        "prediction_cohort": prediction_cohort,
        "top_k": top_k,
        "days_window": days_window,
        "citizen_confirmed": citizen_confirmed,
        "requires_confirmation": requires_confirmation,
        "risk_conflict_detected": False,
        "survival_risk_detected": bool(survival_risk_hint is True),
        "allow_risk_downgrade": False,
        "trace": [],
    }
