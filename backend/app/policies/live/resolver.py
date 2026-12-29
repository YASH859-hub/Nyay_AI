"""Single authoritative deterministic policy resolver for V1-V4 snapshots.

Used identically by live application services, open-case reassessment, and the
official 24,000-row HackFusion evaluation script.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from .contracts import DynamicFieldDefinition, EffectivePolicy
from .loader import PolicySnapshot
from .validator import validate_dynamic_answers

ASIA_KOLKATA = ZoneInfo("Asia/Kolkata")


def compute_effective_deadline(
    original_submitted_at: datetime,
    effective_sla_days: int,
) -> datetime:
    """Compute effective deadline using Asia/Kolkata calendar-day semantics as UTC timestamptz."""
    if original_submitted_at.tzinfo is None or original_submitted_at.utcoffset() is None:
        raise ValueError("original_submitted_at must be timezone-aware.")
    if effective_sla_days <= 0:
        raise ValueError("effective_sla_days must be positive.")
    ist_submitted = original_submitted_at.astimezone(ASIA_KOLKATA)
    ist_due = ist_submitted + timedelta(days=effective_sla_days)
    return ist_due.astimezone(UTC)


def compute_effective_due_date(
    submitted_on: date,
    effective_sla_days: int,
) -> date:
    """Compute calendar due date for date-granularity evaluation cases."""
    if effective_sla_days <= 0:
        raise ValueError("effective_sla_days must be positive.")
    return submitted_on + timedelta(days=effective_sla_days)


def resolve_effective_policy(
    snapshot: PolicySnapshot,
    *,
    category_id: str,
    taluka_name: str,
    policy_revision: str | None = None,
    submitted_at: datetime | None = None,
    original_deadline: datetime | None = None,
    answers: Mapping[str, Any] | str | None = None,
    resolved_at: datetime | None = None,
    reject_unknown_fields: bool = False,
) -> EffectivePolicy:
    """Resolve the authoritative ``EffectivePolicy`` for a single snapshot & input.

    Resolution order (Section E):
    1. Resolve master category.
    2. Resolve exact (category_id, taluka_name) local override.
    3. Select effective department and SLA.
    4. Resolve duty officer & mock webhook for effective department.
    5. Preserve original submission timestamp.
    6. Calculate effective deadline from original submission timestamp + effective SLA days.
    7. Determine mandatory policy review & identity protection (local False never weakens master).
    8. Validate dynamic answers against active field definitions.
    9. Determine evidence requirement mode.
    10. Determine escalation windows (V1-V3 default 24|12; V4 parsed from category).
    """
    cat = snapshot.categories.get(category_id)
    if cat is None:
        raise KeyError(f"Category {category_id!r} not found in snapshot {snapshot.policy_version}.")

    local_rule = snapshot.local_rules.get((category_id, taluka_name))
    local_rule_applied = local_rule is not None

    eff_dept_id = local_rule.department_id if local_rule is not None else cat.responsible_department_id
    eff_sla_days = local_rule.sla_days if local_rule is not None else cat.sla_days

    eff_dept = snapshot.departments.get(eff_dept_id)
    if eff_dept is None:
        raise KeyError(f"Department {eff_dept_id!r} not found in snapshot {snapshot.policy_version}.")

    if local_rule_applied and eff_dept_id != cat.responsible_department_id:
        eff_assignee = snapshot.department_assignees.get(
            eff_dept_id,
            f"{eff_dept.department_name} - Duty Officer (Demo)",
        )
    else:
        eff_assignee = cat.default_assignee

    now_utc = resolved_at if resolved_at is not None else datetime.now(UTC)
    if now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=UTC)

    eff_deadline = (
        compute_effective_deadline(submitted_at, eff_sla_days)
        if submitted_at is not None
        else None
    )
    computed_orig_deadline = (
        original_deadline
        if original_deadline is not None
        else (
            compute_effective_deadline(submitted_at, cat.sla_days)
            if submitted_at is not None
            else None
        )
    )

    identity_protected = bool(cat.sensitive or cat.identity_hiding)
    review_reasons: list[str] = []
    if cat.sensitive:
        review_reasons.append("SENSITIVE_CATEGORY")
    if cat.identity_hiding:
        review_reasons.append("IDENTITY_HIDING_CATEGORY")
    if not cat.auto_resolution_allowed:
        review_reasons.append("AUTO_RESOLUTION_DISABLED")
    if local_rule is not None and local_rule.require_review:
        review_reasons.append("LOCAL_RULE_REQUIRE_REVIEW")

    human_review_required = bool(review_reasons)
    auto_resolution_eligible = (not human_review_required) and (not identity_protected)

    required_defs: tuple[DynamicFieldDefinition, ...] = tuple(
        snapshot.fields[fid] for fid in cat.required_field_ids
    )
    validation = validate_dynamic_answers(
        required_defs,
        answers,
        reject_unknown_fields=reject_unknown_fields,
    )

    return EffectivePolicy(
        policy_version=snapshot.policy_version,
        policy_revision=policy_revision or f"{snapshot.policy_version.lower()}-{snapshot.snapshot_fingerprint[:12]}",
        category_id=cat.category_id,
        category=cat.category,
        subcategory=cat.subcategory,
        taluka_name=taluka_name,
        master_department_id=cat.responsible_department_id,
        effective_department_id=eff_dept_id,
        effective_department_name=eff_dept.department_name,
        effective_assignee=eff_assignee,
        mock_webhook_id=eff_dept.mock_webhook_id,
        master_sla_days=cat.sla_days,
        effective_sla_days=eff_sla_days,
        original_submitted_at=submitted_at,
        original_deadline=computed_orig_deadline,
        effective_deadline=eff_deadline,
        local_rule_applied=local_rule_applied,
        sensitive=cat.sensitive,
        identity_hiding=cat.identity_hiding,
        identity_protected=identity_protected,
        master_auto_resolution_allowed=cat.auto_resolution_allowed,
        human_review_required=human_review_required,
        auto_resolution_eligible=auto_resolution_eligible,
        review_reasons=tuple(review_reasons),
        required_fields=required_defs,
        missing_fields=validation.missing_fields,
        invalid_fields=validation.invalid_fields,
        requires_follow_up=validation.requires_follow_up,
        evidence_mode=cat.evidence_mode,
        supervisor_hours=cat.supervisor_hours,
        senior_officer_hours=cat.senior_officer_hours,
        resolved_at=now_utc,
    )
