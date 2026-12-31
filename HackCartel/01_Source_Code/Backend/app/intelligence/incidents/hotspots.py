"""Recurring hotspots and possible root-cause analysis (Extension 06).

Distinguishes:
- Multiple reports of ONE active incident (same locality, single episode).
- Recurring HOTSPOT (repeated separate episodes over time, especially after prior repairs).
- Separate incidents across unrelated localities.

Enforces fail-closed privacy against BOTH record flags and the current category
master (or E01 LivePolicyResolverPort) BEFORE grouping, forbids sensitive-case
aggregation, deduplicates (citizen_id, idempotency_key) retries, canonicalizes
taluka/department/locality labels with PII redaction, surfaces cross-category
civic links, frames root causes with explicit uncertainty, and proposes
preventive inspections strictly for officer review (never auto-dispatched).
"""
from __future__ import annotations

import csv
import datetime
import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from backend.app.intelligence.incidents.similarity import (
    extract_grievance_id,
    extract_submission_date,
    extract_taluka,
    normalize_identifier,
    parse_submission_date,
)
from backend.app.intelligence.orchestration.redaction import redact_text
from backend.app.intelligence.retrieval.scope import _normalize_status, is_privacy_safe_record
from backend.app.policies.live import LivePolicyResolverPort
from backend.app.schemas.auth import AuthenticatedUserContext
from backend.app.schemas.identity import PlatformRole
from backend.app.services.authorization import AuthorizationService

RESOLVED_STATUSES = frozenset({"RESOLVED", "CLOSED"})
_MASTER_CSV_PATH = (
    Path(__file__).resolve().parents[4] / "data" / "raw" / "grievance_category_master.csv"
)

CROSS_CATEGORY_FAMILIES: dict[str, frozenset[str]] = {
    "WATER_ROAD_DRAINAGE": frozenset({"C001", "C002", "C003", "C004", "C005", "C008"}),
    "ELECTRICITY_STORM": frozenset({"C009", "C010", "C027"}),
    "SANITATION_HEALTH": frozenset({"C006", "C007", "C008", "C012"}),
}

FAMILY_ROOT_CAUSE_HINTS: dict[str, str] = {
    "WATER_ROAD_DRAINAGE": (
        "Repeated water, drainage, or road-surface issues in the same locality may indicate "
        "an aging or damaged underground pipeline, joint failure, or subsurface seepage."
    ),
    "ELECTRICITY_STORM": (
        "Repeated streetlight, wiring, or storm-damage complaints in the same locality may "
        "indicate vulnerable overhead lines or feeder insulation fatigue."
    ),
    "SANITATION_HEALTH": (
        "Repeated waste, drainage, or sanitation issues in the same locality may indicate "
        "a recurring collection bottleneck or chronic drain obstruction."
    ),
}

FAMILY_DEPARTMENTS: dict[str, tuple[str, ...]] = {
    "WATER_ROAD_DRAINAGE": ("D002", "D001", "D003"),
    "ELECTRICITY_STORM": ("D005", "D019"),
    "SANITATION_HEALTH": ("D003", "D004"),
}


@dataclass(frozen=True)
class GrievanceReference:
    """Minimal cited reference preserved for officer auditability."""

    grievance_id: str
    category_id: str
    department_id: str
    taluka: str
    locality: str
    submitted_at: str | None
    status: str
    resolved_at: str | None


@dataclass(frozen=True)
class IncidentEpisode:
    """Temporally grouped episode within one (taluka, locality, issue_family)."""

    episode_id: str
    taluka: str
    locality: str
    issue_family: str
    start_date: str | None
    end_date: str | None
    report_count: int
    grievance_ids: tuple[str, ...]
    category_ids: tuple[str, ...]
    was_repaired: bool
    repaired_at: str | None


@dataclass(frozen=True)
class CrossCategoryLink:
    """Observed co-occurrence across related categories in the same locality."""

    taluka: str
    locality: str
    category_ids: tuple[str, ...]
    issue_family: str
    explanation: str
    supporting_grievance_ids: tuple[str, ...]


@dataclass(frozen=True)
class RootCauseHypothesis:
    """Non-authoritative possible root cause framed explicitly with uncertainty."""

    hypothesis: str
    supporting_grievance_ids: tuple[str, ...]
    cross_category_supported: bool
    confidence_level: str  # "LOW" | "MODERATE"
    uncertainty_note: str


@dataclass(frozen=True)
class PreventiveInspectionRecommendation:
    """Officer-reviewable preventive inspection proposal (never auto-dispatched)."""

    taluka: str
    locality: str
    recommended_departments: tuple[str, ...]
    inspection_scope: str
    rationale: str
    requires_officer_review: bool = True
    auto_dispatched: bool = False


@dataclass(frozen=True)
class HotspotAnalysisResult:
    """Complete explainable Extension 06 classification and recommendations."""

    classification: str  # "SINGLE_INCIDENT_MULTIPLE_REPORTS" | "RECURRING_HOTSPOT" | "SEPARATE_INCIDENTS" | "INSUFFICIENT_DATA"
    episodes: tuple[IncidentEpisode, ...]
    hotspot_localities: tuple[str, ...]
    cross_category_links: tuple[CrossCategoryLink, ...]
    possible_root_causes: tuple[RootCauseHypothesis, ...]
    uncertainty_explanation: str
    preventive_inspections: tuple[PreventiveInspectionRecommendation, ...]
    supporting_references: tuple[GrievanceReference, ...]
    excluded_retry_ids: tuple[str, ...]
    privacy_excluded_count: int
    requires_human_review: bool = True


@lru_cache(maxsize=1)
def _load_master_sensitive_categories() -> frozenset[str]:
    """Read authoritative sensitive/identity-hidden category IDs from V9 master CSV."""
    if not _MASTER_CSV_PATH.exists():
        return frozenset()
    restricted: set[str] = set()
    with _MASTER_CSV_PATH.open("r", encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            cid = str(row.get("category_id") or "").strip().upper()
            sens = str(row.get("sensitive") or "").strip().lower() == "true"
            hid = str(row.get("identity_hiding") or "").strip().lower() == "true"
            if cid and (sens or hid):
                restricted.add(cid)
    return frozenset(restricted)


def _validate_positive_int(value: int, *, name: str, minimum: int = 1) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ValueError(f"{name} must be an integer >= {minimum}, got {value!r}.")
    return value


def _resolve_issue_family(category_id: str) -> str:
    cat = category_id.strip().upper()
    for family, members in CROSS_CATEGORY_FAMILIES.items():
        if cat in members:
            return family
    return f"CAT_{cat or 'UNKNOWN'}"


def _extract_locality(record: Mapping[str, Any]) -> str | None:
    raw = (
        record.get("locality")
        or record.get("broad_location_locality")
        or record.get("location_description")
        or record.get("facility_name")
        or record.get("facility_id")
    )
    if not isinstance(raw, str):
        return None
    redacted = redact_text(raw)
    return normalize_identifier(redacted)


def _extract_resolution_date(record: Mapping[str, Any]) -> datetime.date | None:
    raw = (
        record.get("resolved_at")
        if record.get("resolved_at") is not None
        else record.get("resolution_date")
    )
    return parse_submission_date(raw)


def _retry_key(record: Mapping[str, Any]) -> tuple[str, str] | None:
    idem = record.get("idempotency_key")
    clean_idem = str(idem).strip() if idem is not None else ""
    if not clean_idem:
        return None
    citizen = record.get("citizen_id")
    return (str(citizen).strip() if citizen is not None else "", clean_idem)


def _episode_id(taluka: str, locality: str, family: str, index: int, gids: Sequence[str]) -> str:
    digest = hashlib.sha256(
        f"{taluka}|{locality}|{family}|{index}|{','.join(sorted(gids))}".encode("utf-8")
    ).hexdigest()[:10].upper()
    return f"EPI-{digest}"


def _is_master_category_restricted(
    category_id: str,
    taluka_display: str,
    *,
    restricted_categories: frozenset[str],
    policy_resolver: LivePolicyResolverPort | None,
) -> bool:
    if not category_id:
        return False
    if category_id in restricted_categories:
        return True
    if policy_resolver is not None and taluka_display:
        try:
            eff = policy_resolver.resolve_policy(
                category_id=category_id,
                taluka_name=taluka_display,
            )
            if eff.identity_protected or getattr(eff, "sensitive", False):
                return True
        except Exception:
            # Fail closed if authoritative policy lookup fails for a known category.
            return True
    return False


def analyze_recurring_hotspots(
    records: Sequence[Mapping[str, Any]],
    *,
    episode_window_days: int = 14,
    recurrence_gap_days: int = 15,
    open_episode_window_days: int | None = None,
    min_hotspot_episodes: int = 2,
    require_prior_repair: bool = True,
    allowed_departments: frozenset[str] | None = None,
    allowed_talukas: frozenset[str] | None = None,
    include_sensitive: bool = False,
    caller: AuthenticatedUserContext | None = None,
    policy_resolver: LivePolicyResolverPort | None = None,
    restricted_categories: frozenset[str] | None = None,
) -> HotspotAnalysisResult:
    """Analyze grievance records to distinguish single incidents, hotspots, and separate cases."""
    _validate_positive_int(episode_window_days, name="episode_window_days", minimum=1)
    _validate_positive_int(recurrence_gap_days, name="recurrence_gap_days", minimum=1)
    _validate_positive_int(min_hotspot_episodes, name="min_hotspot_episodes", minimum=2)
    if open_episode_window_days is not None:
        _validate_positive_int(
            open_episode_window_days, name="open_episode_window_days", minimum=1
        )
    if include_sensitive:
        raise ValueError(
            "Sensitive and identity-hidden grievances cannot be included in hotspot aggregation."
        )

    effective_allowed_depts: frozenset[str] | None = (
        frozenset(d.strip().upper() for d in allowed_departments if d.strip())
        if allowed_departments is not None
        else None
    )
    effective_allowed_talukas: frozenset[str] | None = (
        frozenset(
            norm
            for t in allowed_talukas
            if (norm := normalize_identifier(t)) is not None
        )
        if allowed_talukas is not None
        else None
    )

    if caller is not None:
        active_caller = AuthorizationService.require_active(caller)
        AuthorizationService.require_staff(active_caller, allow_admin=True)
        if active_caller.platform_role != PlatformRole.ADMIN:
            caller_depts = frozenset(d.strip().upper() for d in active_caller.department_ids())
            effective_allowed_depts = (
                caller_depts
                if effective_allowed_depts is None
                else (effective_allowed_depts & caller_depts)
            )

    master_restricted = (
        frozenset(c.strip().upper() for c in restricted_categories if c.strip())
        if restricted_categories is not None
        else _load_master_sensitive_categories()
    )

    effective_open_window = (
        open_episode_window_days
        if open_episode_window_days is not None
        else max(episode_window_days, 30)
    )
    privacy_excluded = 0
    seen_ids: set[str] = set()
    seen_retries: set[tuple[str, str]] = set()
    excluded_retries: list[str] = []
    restricted_cache: dict[tuple[str, str], bool] = {}
    eligible: list[
        tuple[dict[str, Any], str, str, str | None, str, datetime.date | None, datetime.date | None]
    ] = []

    for rec in records:
        if not is_privacy_safe_record(rec, include_sensitive=False):
            privacy_excluded += 1
            continue
        cat_id = str(rec.get("category_id", "")).strip().upper()
        dept_id = str(rec.get("department_id", "")).strip().upper()
        raw_taluka = extract_taluka(rec)
        taluka_key = normalize_identifier(raw_taluka) or ""
        taluka_display = taluka_key.title() if taluka_key else ""

        cache_key = (cat_id, taluka_key)
        if cache_key not in restricted_cache:
            restricted_cache[cache_key] = _is_master_category_restricted(
                cat_id,
                taluka_display,
                restricted_categories=master_restricted,
                policy_resolver=policy_resolver,
            )
        if restricted_cache[cache_key]:
            privacy_excluded += 1
            continue

        if effective_allowed_depts is not None and dept_id not in effective_allowed_depts:
            privacy_excluded += 1
            continue
        if effective_allowed_talukas is not None and taluka_key not in effective_allowed_talukas:
            privacy_excluded += 1
            continue

        gid = extract_grievance_id(rec)
        if not gid or gid in seen_ids:
            continue
        rkey = _retry_key(rec)
        if rkey is not None:
            if rkey in seen_retries:
                excluded_retries.append(gid)
                continue
            seen_retries.add(rkey)
        seen_ids.add(gid)

        locality = _extract_locality(rec)
        sub_date = extract_submission_date(rec)
        res_date = _extract_resolution_date(rec)
        norm_status = _normalize_status(rec.get("status", "SUBMITTED")) or "SUBMITTED"
        eligible.append(
            (
                {
                    "grievance_id": gid,
                    "category_id": cat_id,
                    "department_id": dept_id,
                    "status": norm_status,
                },
                taluka_key,
                taluka_display,
                locality,
                _resolve_issue_family(cat_id),
                sub_date,
                res_date,
            )
        )

    if not eligible:
        return HotspotAnalysisResult(
            classification="INSUFFICIENT_DATA",
            episodes=(),
            hotspot_localities=(),
            cross_category_links=(),
            possible_root_causes=(),
            uncertainty_explanation=(
                "No eligible non-sensitive records were available after privacy and scope filtering."
            ),
            preventive_inspections=(),
            supporting_references=(),
            excluded_retry_ids=tuple(sorted(excluded_retries)),
            privacy_excluded_count=privacy_excluded,
            requires_human_review=True,
        )

    # Bucket strictly by canonical (taluka_key, locality_key, issue_family).
    # Records with missing locality stay isolated in unique per-record buckets so they
    # can never be merged into a false recurring hotspot.
    buckets: dict[
        tuple[str, str, str],
        list[tuple[dict[str, Any], str, datetime.date | None, datetime.date | None]],
    ] = {}
    supporting_refs: list[GrievanceReference] = []
    for info, taluka_key, taluka_display, locality, family, sub_date, res_date in eligible:
        locality_key = locality if locality is not None else f"__unknown__:{info['grievance_id']}"
        buckets.setdefault((taluka_key, locality_key, family), []).append(
            (info, taluka_display, sub_date, res_date)
        )
        supporting_refs.append(
            GrievanceReference(
                grievance_id=info["grievance_id"],
                category_id=info["category_id"],
                department_id=info["department_id"],
                taluka=taluka_display,
                locality=locality or "",
                submitted_at=sub_date.isoformat() if sub_date else None,
                status=info["status"],
                resolved_at=res_date.isoformat() if res_date else None,
            )
        )

    episodes: list[IncidentEpisode] = []
    hotspot_localities: list[str] = []
    cross_category_links: list[CrossCategoryLink] = []
    root_causes: list[RootCauseHypothesis] = []
    inspections: list[PreventiveInspectionRecommendation] = []

    for (taluka_key, locality_key, family), items in sorted(buckets.items()):
        known_locality = not locality_key.startswith("__unknown__:")
        display_locality = locality_key if known_locality else "unknown"
        taluka_display = items[0][1]

        # Sort chronologically using submitted_at, falling back to resolved_at for legacy records
        # so an undated historical repair precedes later complaints rather than sorting last.
        items.sort(key=lambda x: (x[2] or x[3] or datetime.date.max, x[0]["grievance_id"]))

        raw_episodes: list[
            list[tuple[dict[str, Any], str, datetime.date | None, datetime.date | None]]
        ] = []
        for item in items:
            info, _tdisp, sub_date, res_date = item
            effective_date = sub_date or res_date
            if not raw_episodes:
                raw_episodes.append([item])
                continue

            current_ep = raw_episodes[-1]
            last_eff = next(
                (sd or rd for _, _, sd, rd in reversed(current_ep) if (sd or rd) is not None),
                None,
            )
            # Only explicit repair timestamps establish that a prior repair occurred
            # before a subsequent complaint; never treat an unknown repair date or
            # submission-date gap alone as proof of post-repair recurrence.
            known_repair_dates = [
                r_date
                for i, _, _s_date, r_date in current_ep
                if i["status"] in RESOLVED_STATUSES and r_date is not None
            ]
            latest_known_repair = max(known_repair_dates) if known_repair_dates else None

            start_new = False
            if latest_known_repair is not None:
                # Strictly after the known repair date; complaints before or on the
                # same date as the repair belong to the same ongoing incident episode.
                if effective_date is not None and effective_date > latest_known_repair:
                    start_new = True
            elif effective_date is not None and last_eff is not None:
                days_gap = (effective_date - last_eff).days
                if days_gap > effective_open_window:
                    start_new = True

            if start_new:
                raw_episodes.append([item])
            else:
                current_ep.append(item)

        bucket_episodes: list[IncidentEpisode] = []
        for idx, ep_items in enumerate(raw_episodes, start=1):
            gids = tuple(sorted(i["grievance_id"] for i, _, _, _ in ep_items))
            cats = tuple(sorted({i["category_id"] for i, _, _, _ in ep_items if i["category_id"]}))
            dates = [sd or rd for _, _, sd, rd in ep_items if (sd or rd) is not None]
            rep_dates = [
                r_date
                for i, _, _s_date, r_date in ep_items
                if i["status"] in RESOLVED_STATUSES and r_date is not None
            ]
            was_repaired = any(i["status"] in RESOLVED_STATUSES for i, _, _, _ in ep_items)
            ep = IncidentEpisode(
                episode_id=_episode_id(taluka_display, display_locality, family, idx, gids),
                taluka=taluka_display,
                locality=display_locality,
                issue_family=family,
                start_date=min(dates).isoformat() if dates else None,
                end_date=max(dates).isoformat() if dates else None,
                report_count=len(ep_items),
                grievance_ids=gids,
                category_ids=cats,
                was_repaired=was_repaired,
                repaired_at=max(rep_dates).isoformat() if rep_dates else None,
            )
            bucket_episodes.append(ep)
            episodes.append(ep)

        if not known_locality:
            continue

        all_bucket_cats = tuple(
            sorted({i["category_id"] for i, _, _, _ in items if i["category_id"]})
        )
        all_bucket_gids = tuple(sorted(i["grievance_id"] for i, _, _, _ in items))
        all_bucket_depts = tuple(
            sorted({i["department_id"] for i, _, _, _ in items if i["department_id"]})
        )

        is_cross_category = len(all_bucket_cats) > 1
        if is_cross_category:
            cross_category_links.append(
                CrossCategoryLink(
                    taluka=taluka_display,
                    locality=display_locality,
                    category_ids=all_bucket_cats,
                    issue_family=family,
                    explanation=(
                        f"Related categories {', '.join(all_bucket_cats)} co-occurred in "
                        f"{display_locality} ({taluka_display}), suggesting a possible shared underlying cause."
                    ),
                    supporting_grievance_ids=all_bucket_gids,
                )
            )

        repaired_prior = False
        if len(bucket_episodes) >= 2:
            for ep_idx, ep_prev in enumerate(bucket_episodes[:-1]):
                if not (ep_prev.was_repaired and ep_prev.repaired_at is not None):
                    continue
                if any(
                    ep_next.start_date is not None and ep_next.start_date > ep_prev.repaired_at
                    for ep_next in bucket_episodes[ep_idx + 1 :]
                ):
                    repaired_prior = True
                    break
        is_hotspot = len(bucket_episodes) >= min_hotspot_episodes and (
            repaired_prior if require_prior_repair else True
        )
        if is_hotspot:
            loc_label = f"{taluka_display} / {display_locality}" if taluka_display else display_locality
            hotspot_localities.append(loc_label)
            hint = FAMILY_ROOT_CAUSE_HINTS.get(
                family,
                "Repeated complaints in the same locality after prior resolution may indicate an unresolved systemic defect.",
            )
            root_causes.append(
                RootCauseHypothesis(
                    hypothesis=hint,
                    supporting_grievance_ids=all_bucket_gids,
                    cross_category_supported=is_cross_category,
                    confidence_level="MODERATE" if repaired_prior else "LOW",
                    uncertainty_note=(
                        "Correlation across historical reports does not prove physical root cause "
                        "or assign liability. Field inspection is required to confirm."
                    ),
                )
            )
            recommended_depts = tuple(
                sorted(set(all_bucket_depts) | set(FAMILY_DEPARTMENTS.get(family, ())))
            )
            inspections.append(
                PreventiveInspectionRecommendation(
                    taluka=taluka_display,
                    locality=display_locality,
                    recommended_departments=recommended_depts,
                    inspection_scope=(
                        f"Preventive joint asset inspection in {display_locality} ({taluka_display}) "
                        f"covering {', '.join(all_bucket_cats)}."
                    ),
                    rationale=(
                        f"{len(bucket_episodes)} temporally separated episodes detected"
                        + (
                            " following prior repair(s)."
                            if repaired_prior
                            else " (no prior repair recorded)."
                        )
                    ),
                    requires_officer_review=True,
                    auto_dispatched=False,
                )
            )

    unique_localities = {(taluka_key, locality) for taluka_key, locality, _ in buckets}
    if hotspot_localities:
        classification = "RECURRING_HOTSPOT"
        uncertainty = (
            "Hotspot flags indicate repeated separate episodes in the same locality over time, "
            "not verified causation or contractor fault. Officer review and field verification are mandatory."
        )
    elif len(unique_localities) > 1 and all(ep.report_count == 1 for ep in episodes):
        classification = "SEPARATE_INCIDENTS"
        uncertainty = (
            "Complaints occurred in distinct localities without recurring episode concentration; "
            "they are treated separately rather than merged."
        )
    elif len(unique_localities) == 1 and len(episodes) == 1 and episodes[0].report_count >= 2:
        classification = "SINGLE_INCIDENT_MULTIPLE_REPORTS"
        uncertainty = (
            "All reports fall within one locality and one active episode window; "
            "multiple submissions reflect one likely incident, not a recurring historical defect."
        )
    elif len(eligible) == 1:
        classification = "INSUFFICIENT_DATA"
        uncertainty = (
            "Only one eligible grievance record was supplied; insufficient data for pattern classification."
        )
    else:
        classification = "SEPARATE_INCIDENTS"
        uncertainty = (
            "No locality met the recurring hotspot criteria after temporal separation and locality checks."
        )

    return HotspotAnalysisResult(
        classification=classification,
        episodes=tuple(episodes),
        hotspot_localities=tuple(sorted(set(hotspot_localities))),
        cross_category_links=tuple(cross_category_links),
        possible_root_causes=tuple(root_causes),
        uncertainty_explanation=uncertainty,
        preventive_inspections=tuple(inspections),
        supporting_references=tuple(sorted(supporting_refs, key=lambda r: r.grievance_id)),
        excluded_retry_ids=tuple(sorted(set(excluded_retries))),
        privacy_excluded_count=privacy_excluded,
        requires_human_review=True,
    )
