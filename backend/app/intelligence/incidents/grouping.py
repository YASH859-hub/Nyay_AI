"""Candidate incident group proposal preserving individual references & disputes (D15 / T40 / T43).

Supports Phase 5C ``id`` / ``grievance_id`` and ``(citizen_id, idempotency_key)`` retry
deduplication so duplicate submission retries never inflate ``submission_count``.
Never auto-merges, never destroys individual ticket references/priorities, and
never equates raw submission count with affected population.
"""
from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from backend.app.intelligence.incidents.similarity import extract_grievance_id
from backend.app.intelligence.retrieval.scope import _normalize_status


@dataclass(frozen=True)
class MemberRecord:
    """Individual grievance snapshot retained inside a candidate incident group."""

    grievance_id: str
    status: str
    priority: str
    reopened: bool = False
    disputed: bool = False


@dataclass(frozen=True)
class IncidentGroupProposal:
    """Officer-reviewable candidate group preserving every child reference independently."""

    candidate_incident_id: str
    members: tuple[MemberRecord, ...]
    submission_count: int
    duplicate_retry_count: int
    excluded_retry_ids: tuple[str, ...]
    estimated_population: int | None  # Always None unless independently verified (T40).
    requires_human_review: bool
    auto_merged: bool
    preserves_individual_disputes: bool


def _stable_group_id(member_ids: Sequence[str]) -> str:
    canonical = "|".join(sorted(member_ids)).encode("utf-8")
    digest = hashlib.sha256(canonical).hexdigest()[:10].upper()
    return f"INC-CAND-{digest}"


def _retry_dedup_key(item: Mapping[str, Any]) -> tuple[str, str] | None:
    idem = item.get("idempotency_key")
    if not idem:
        return None
    citizen = item.get("citizen_id")
    return (str(citizen) if citizen is not None else "", str(idem))


def build_incident_group_proposal(
    members: Sequence[Mapping[str, Any]],
    *,
    verified_population: int | None = None,
) -> IncidentGroupProposal:
    """Create a deterministic candidate group proposal for authorized human review.

    - Duplicate retries (matching ``(citizen_id, idempotency_key)``) are excluded
      from ``members`` and ``submission_count`` and tracked in ``excluded_retry_ids``.
    - ``estimated_population`` stays ``None`` unless ``verified_population`` is explicitly
      provided from an authorized assessment (T40).
    """
    dedup: dict[str, MemberRecord] = {}
    seen_retry_keys: dict[tuple[str, str], str] = {}
    excluded_retries: list[str] = []

    for item in members:
        gid = extract_grievance_id(item)
        if not gid or gid in dedup:
            continue

        retry_key = _retry_dedup_key(item)
        if retry_key is not None:
            if retry_key in seen_retry_keys:
                excluded_retries.append(gid)
                continue
            seen_retry_keys[retry_key] = gid

        norm_status = _normalize_status(item.get("status", "SUBMITTED")) or "SUBMITTED"
        dedup[gid] = MemberRecord(
            grievance_id=gid,
            status=norm_status,
            priority=str(item.get("priority", "MEDIUM")),
            reopened=bool(item.get("reopened", False)) or norm_status == "REOPENED",
            disputed=bool(item.get("disputed", False)),
        )

    ordered = tuple(dedup[k] for k in sorted(dedup))
    excluded_sorted = tuple(sorted(set(excluded_retries)))
    return IncidentGroupProposal(
        candidate_incident_id=_stable_group_id(list(dedup)),
        members=ordered,
        submission_count=len(ordered),
        duplicate_retry_count=len(excluded_sorted),
        excluded_retry_ids=excluded_sorted,
        estimated_population=verified_population,
        requires_human_review=True,
        auto_merged=False,
        preserves_individual_disputes=True,
    )


def apply_individual_dispute(
    group: IncidentGroupProposal,
    *,
    disputed_grievance_id: str,
    reopened_status: str = "REOPENED",
    escalated_priority: str | None = None,
) -> IncidentGroupProposal:
    """Reopen only the disputed child grievance while leaving siblings untouched (T43)."""
    updated_members: list[MemberRecord] = []
    for member in group.members:
        if member.grievance_id == disputed_grievance_id:
            updated_members.append(
                MemberRecord(
                    grievance_id=member.grievance_id,
                    status=reopened_status,
                    priority=escalated_priority or member.priority,
                    reopened=True,
                    disputed=True,
                )
            )
        else:
            updated_members.append(member)

    return IncidentGroupProposal(
        candidate_incident_id=group.candidate_incident_id,
        members=tuple(updated_members),
        submission_count=group.submission_count,
        duplicate_retry_count=group.duplicate_retry_count,
        excluded_retry_ids=group.excluded_retry_ids,
        estimated_population=group.estimated_population,
        requires_human_review=True,
        auto_merged=False,
        preserves_individual_disputes=True,
    )
