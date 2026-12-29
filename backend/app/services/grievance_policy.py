from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import hashlib
import json
import secrets
from zoneinfo import ZoneInfo

from ..repositories.grievance import GrievanceProjectionRow
from ..schemas.category import CategoryPolicyContext, CategoryRoutingContext
from ..schemas.grievance import (
    GrievanceCreateRequest,
    GrievancePriority,
    GrievanceStatus,
)

ASIA_KOLKATA = ZoneInfo("Asia/Kolkata")
_TRACKING_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
_TRACKING_RANDOM_LEN = 12
_TERMINAL_SLA_STATUSES = frozenset(
    {GrievanceStatus.RESOLVED.value, GrievanceStatus.CLOSED.value}
)

# Documented Phase 5B/5C forward transition matrix; Phase 5A emits SUBMITTED only.
ALLOWED_STATUS_TRANSITIONS: dict[GrievanceStatus, frozenset[GrievanceStatus]] = {
    GrievanceStatus.SUBMITTED: frozenset({GrievanceStatus.ASSIGNED}),
    GrievanceStatus.ASSIGNED: frozenset({GrievanceStatus.IN_PROGRESS}),
    GrievanceStatus.IN_PROGRESS: frozenset({GrievanceStatus.RESOLVED}),
    GrievanceStatus.RESOLVED: frozenset(
        {GrievanceStatus.CLOSED, GrievanceStatus.REOPENED}
    ),
    GrievanceStatus.CLOSED: frozenset({GrievanceStatus.REOPENED}),
    GrievanceStatus.REOPENED: frozenset(
        {GrievanceStatus.ASSIGNED, GrievanceStatus.IN_PROGRESS}
    ),
}

Clock = Callable[[], datetime]


def utc_now() -> datetime:
    return datetime.now(UTC)


def ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def generate_tracking_number(submitted_at: datetime) -> str:
    """Generate a non-identifying server tracking number in NYAY-YYYY-XXXXXXXXXXXX format."""
    year_ist = ensure_utc(submitted_at).astimezone(ASIA_KOLKATA).year
    suffix = "".join(
        secrets.choice(_TRACKING_ALPHABET)
        for _ in range(_TRACKING_RANDOM_LEN)
    )
    return f"NYAY-{year_ist:04d}-{suffix}"


def compute_request_fingerprint(payload: GrievanceCreateRequest) -> str:
    """Compute a stable SHA-256 hex digest of normalized submission inputs."""
    canonical_payload: dict[str, object] = {
        "category_id": payload.category_id,
        "description": payload.description,
        "location_description": payload.location_description,
        "original_language": payload.original_language.value,
        "taluka_name": payload.taluka_name.strip().casefold(),
        "title": payload.title,
    }
    if payload.answers is not None:
        canonical_payload["answers"] = payload.answers
    encoded = json.dumps(
        canonical_payload,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def compute_sla_due_at(submitted_at: datetime, sla_days: int) -> datetime:
    if type(sla_days) is not int or sla_days <= 0:
        raise ValueError("sla_days must be a positive integer.")
    # Fixed elapsed-day policy: exact sla_days * 24 elapsed UTC hours (timezone-independent).
    return ensure_utc(submitted_at) + timedelta(hours=24 * sla_days)


def compute_sla_metrics(
    *,
    status: str,
    sla_due_at: datetime,
    now: datetime,
) -> tuple[bool, int]:
    """Return (is_overdue, remaining_seconds). Exact deadline (now == due) is NOT overdue."""
    if status in _TERMINAL_SLA_STATUSES:
        return False, 0
    due_utc = ensure_utc(sla_due_at)
    now_utc = ensure_utc(now)
    is_overdue = now_utc > due_utc
    remaining = max(0, int((due_utc - now_utc).total_seconds()))
    return is_overdue, remaining


@dataclass(frozen=True, slots=True)
class DerivedGrievancePolicy:
    category_id: str
    category_name: str
    subcategory_name: str
    department_id: str
    department_name: str
    priority: GrievancePriority
    sla_days: int
    is_sensitive: bool
    identity_hiding: bool
    auto_resolution_allowed: bool


def derive_submission_policy(
    *,
    category_name: str,
    subcategory_name: str,
    policy_context: CategoryPolicyContext,
    routing_context: CategoryRoutingContext,
) -> DerivedGrievancePolicy:
    if policy_context.responsible_department_id != routing_context.responsible_department_id:
        raise ValueError("Category policy and routing department mismatch.")
    priority = GrievancePriority(policy_context.default_priority)
    is_sensitive = bool(policy_context.sensitive)
    identity_hiding = bool(policy_context.identity_hiding)
    auto_resolution_allowed = bool(
        policy_context.auto_resolution_allowed
        and not is_sensitive
        and not identity_hiding
    )
    return DerivedGrievancePolicy(
        category_id=policy_context.category_id,
        category_name=category_name,
        subcategory_name=subcategory_name,
        department_id=routing_context.department.department_id,
        department_name=routing_context.department.department_name,
        priority=priority,
        sla_days=policy_context.sla_days,
        is_sensitive=is_sensitive,
        identity_hiding=identity_hiding,
        auto_resolution_allowed=auto_resolution_allowed,
    )


def resolved_sla_days(row: GrievanceProjectionRow) -> int:
    """Return effective live-policy SLA days when available, else stored snapshot SLA days."""
    eff = getattr(row, "effective_sla_days", None)
    if eff is not None:
        return int(eff)
    return int(getattr(row, "resolved_sla_days", row.sla_days))


def resolved_sla_due_at(row: GrievanceProjectionRow) -> datetime:
    """Return effective live-policy deadline when available, else stored snapshot deadline."""
    eff = getattr(row, "effective_sla_due_at", None)
    if eff is not None:
        return eff
    return getattr(row, "resolved_sla_due_at", row.sla_due_at)


def effective_privacy_flags(row: GrievanceProjectionRow) -> tuple[bool, bool, bool]:
    """Never relax stored privacy flags; apply stricter current category & live policy rules."""
    eff_identity_protected = getattr(row, "effective_identity_protected", None)
    is_sensitive = bool(
        row.is_sensitive
        or row.current_category_sensitive
        or eff_identity_protected is True
    )
    identity_hiding = bool(row.identity_hiding or row.current_category_identity_hiding)
    eff_auto_eligible = getattr(row, "effective_auto_resolution_eligible", None)
    live_allows = eff_auto_eligible if eff_auto_eligible is not None else True
    live_requires_review = bool(getattr(row, "effective_human_review_required", None) is True)
    auto_resolution_allowed = bool(
        row.auto_resolution_allowed
        and not is_sensitive
        and not identity_hiding
        and row.current_category_auto_resolution_allowed
        and live_allows
        and not live_requires_review
    )
    return is_sensitive, identity_hiding, auto_resolution_allowed
