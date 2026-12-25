"""Candidate incident group proposal preserving individual references & disputes (D15 / T40 / T43).

Never auto-merges, never destroys individual ticket references/priorities, and
never equates raw submission count with affected population.
"""
from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any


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
    estimated_population: int | None  # Always None unless independently verified (T40).
    requires_human_review: bool
    auto_merged: bool
    preserves_individual_disputes: bool


def _stable_group_id(member_ids: Sequence[str]) -> str:
    canonical = "|".join(sorted(member_ids)).encode("utf-8")
    digest = hashlib.sha256(canonical).hexdigest()[:10].upper()
    return f"INC-CAND-{digest}"


def build_incident_group_proposal(
    members: Sequence[Mapping[str, Any]],
    *,
    verified_population: int | None = None,
) -> IncidentGroupProposal:
    """Create a deterministic candidate group proposal for authorized human review.

    ``estimated_population`` stays ``None`` unless ``verified_population`` is explicitly
    provided from an authorized assessment — raw ``submission_count`` is never substituted
    for affected population (T40).
    """
    dedup: dict[str, MemberRecord] = {}
    for item in members:
        gid = str(item.get("grievance_id", "")).strip()
        if not gid:
            continue
        dedup[gid] = MemberRecord(
            grievance_id=gid,
            status=str(item.get("status", "Submitted")),
            priority=str(item.get("priority", "MEDIUM")),
            reopened=bool(item.get("reopened", False)),
            disputed=bool(item.get("disputed", False)),
        )

    ordered = tuple(dedup[k] for k in sorted(dedup))
    return IncidentGroupProposal(
        candidate_incident_id=_stable_group_id(list(dedup)),
        members=ordered,
        submission_count=len(ordered),
        estimated_population=verified_population,
        requires_human_review=True,
        auto_merged=False,
        preserves_individual_disputes=True,
    )


def apply_individual_dispute(
    group: IncidentGroupProposal,
    *,
    disputed_grievance_id: str,
    reopened_status: str = "Reopened",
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
        estimated_population=group.estimated_population,
        requires_human_review=True,
        auto_merged=False,
        preserves_individual_disputes=True,
    )
