"""Automated routine resolution for C028 routing correction.

Implements strict safety gates before executing any idempotent mock transfer:
1. Validate C028 category and prevent self-reference.
2. Read authoritative state of BOTH the C028 ticket and the original physical
   grievance from the transfer store BEFORE authorization or mutation.
3. Validate ownership against authoritative citizen_id (and server-verified
   AuthenticatedUserContext when provided).
4. Enforce strict Phase 5C active status allowlist on BOTH the C028 ticket
   and the original physical complaint (rejecting RESOLVED, CLOSED, CANCELLED,
   empty, or malformed statuses).
5. Enforce fail-closed privacy/sensitivity checks against authoritative records,
   E01 LivePolicyResolverPort (when injected), and the V9 master CSV.
6. Reject unsupported policy versions (only V1-V4 supported in offline mode)
   and enforce active local rules (C028 in Nanded under V2 requires human review).
7. Execute a thread-safe idempotent mock transfer via MockDepartmentReceiver.
8. Verify transfer completion AND active physical status via authoritative readback.
9. Persist RESOLVED status on ONLY the C028 ticket via the transfer port, keeping
   the original physical complaint OPEN and preserving citizen confirmation/dispute rights.
"""
from __future__ import annotations

import csv
import datetime
import hashlib
import threading
from dataclasses import dataclass, field, replace
from enum import StrEnum
from functools import lru_cache
from pathlib import Path
from typing import Protocol

from backend.app.intelligence.orchestration.redaction import redact_text
from backend.app.policies.live import LivePolicyResolverPort
from backend.app.schemas.auth import AuthenticatedUserContext
from backend.app.services.authorization import AuthorizationService
from backend.app.services.mock_department import MockDepartmentReceiver, WorkOrderEvent

_ACTIVE_STATUSES = frozenset({"SUBMITTED", "ASSIGNED", "IN_PROGRESS", "REOPENED"})
_CLOSED_STATUSES = frozenset({"RESOLVED", "CLOSED"})
_SUPPORTED_POLICY_VERSIONS = frozenset({"V1", "V2", "V3", "V4"})
_MASTER_CSV_PATH = (
    Path(__file__).resolve().parents[4] / "data" / "raw" / "grievance_category_master.csv"
)
_NANDED_DISTRICT_TALUKAS = frozenset(
    {
        "Ardhapur",
        "Bhokar",
        "Biloli",
        "Degloor",
        "Dharmabad",
        "Hadgaon",
        "Himayatnagar",
        "Kandhar",
        "Kinwat",
        "Loha",
        "Mahur",
        "Mudkhed",
        "Mukhed",
        "Naigaon",
        "Nanded",
        "Umri",
    }
)


class RoutineResolutionStatus(StrEnum):
    RESOLVED_AUTOMATED = "RESOLVED_AUTOMATED"
    REQUIRES_HUMAN_REVIEW = "REQUIRES_HUMAN_REVIEW"
    REJECTED_OWNERSHIP_MISMATCH = "REJECTED_OWNERSHIP_MISMATCH"
    ORIGINAL_NOT_FOUND = "ORIGINAL_NOT_FOUND"
    C028_NOT_FOUND = "C028_NOT_FOUND"
    ORIGINAL_ALREADY_CLOSED = "ORIGINAL_ALREADY_CLOSED"
    C028_ALREADY_CLOSED = "C028_ALREADY_CLOSED"
    INVALID_ORIGINAL_STATUS = "INVALID_ORIGINAL_STATUS"
    NO_MISMATCH_DETECTED = "NO_MISMATCH_DETECTED"
    INVALID_CATEGORY = "INVALID_CATEGORY"
    TRANSFER_READBACK_FAILED = "TRANSFER_READBACK_FAILED"


@dataclass(frozen=True)
class PolicyRule:
    """Deterministic active policy rule for a category/taluka/policy version."""

    category_id: str
    taluka_name: str
    policy_version: str
    responsible_department_id: str
    auto_resolution_allowed: bool
    sensitive: bool = False
    identity_hiding: bool = False
    note: str = ""


@dataclass(frozen=True)
class RoutineGrievanceRecord:
    """Immutable grievance projection used by the C028 routine resolution workflow."""

    grievance_id: str
    citizen_id: str
    category_id: str
    department_id: str
    taluka_name: str
    status: str
    is_sensitive: bool = False
    identity_hiding: bool = False
    title: str = ""
    policy_version: str = "V2"


@dataclass(frozen=True)
class RoutineAuditEntry:
    """Redacted AI_SYSTEM audit entry for automated routing decisions."""

    event_id: str
    c028_grievance_id: str
    original_grievance_id: str
    event_type: str
    actor_type: str
    summary_redacted: str
    occurred_at_utc: str


@dataclass(frozen=True)
class RoutineResolutionOutcome:
    """Final auditable outcome preserving citizen confirmation and dispute rights."""

    status: RoutineResolutionStatus
    c028_grievance_id: str
    original_grievance_id: str
    c028_status: str
    original_grievance_status: str
    original_department_before: str
    original_department_after: str
    expected_department_id: str | None
    policy_version: str
    transfer_executed: bool
    duplicate_transfer_ignored: bool
    readback_verified: bool
    work_order_id: str | None
    requires_citizen_confirmation: bool
    can_close: bool
    dispute_rights_preserved: bool
    reason: str
    audit_entries: tuple[RoutineAuditEntry, ...] = field(default_factory=tuple)


class DepartmentTransferPort(Protocol):
    """Port abstracting idempotent department transfers and authoritative readback."""

    def transfer_grievance(
        self,
        *,
        work_order_id: str,
        event_id: str,
        grievance_id: str,
        target_department_id: str,
        summary: str,
    ) -> bool:
        """Execute transfer idempotently. Returns True if duplicate replay ignored."""
        ...

    def get_grievance(self, grievance_id: str) -> RoutineGrievanceRecord | None:
        """Read authoritative current state of a grievance."""
        ...

    def resolve_c028_ticket(
        self,
        grievance_id: str,
        *,
        resolution_summary: str,
    ) -> RoutineGrievanceRecord:
        """Persist RESOLVED status on the C028 routing-correction ticket only."""
        ...


class MockDepartmentTransferAdapter:
    """Thread-safe in-memory mock transfer adapter backed by MockDepartmentReceiver."""

    def __init__(self, receiver: MockDepartmentReceiver | None = None) -> None:
        self._lock = threading.RLock()
        self._receiver = receiver or MockDepartmentReceiver()
        self._store: dict[str, RoutineGrievanceRecord] = {}
        self.simulate_readback_mismatch: bool = False
        self.simulate_readback_closed: bool = False
        self.simulate_transfer_failure: bool = False

    @property
    def receiver(self) -> MockDepartmentReceiver:
        return self._receiver

    def seed_grievance(self, record: RoutineGrievanceRecord) -> None:
        with self._lock:
            self._store[record.grievance_id] = replace(
                record,
                title=redact_text(record.title),
            )

    def transfer_grievance(
        self,
        *,
        work_order_id: str,
        event_id: str,
        grievance_id: str,
        target_department_id: str,
        summary: str,
    ) -> bool:
        with self._lock:
            if self.simulate_transfer_failure:
                raise RuntimeError("Simulated mock transfer backend failure.")
            if grievance_id not in self._store:
                raise KeyError(f"Unknown grievance_id: {grievance_id!r}")

            receipt = self._receiver.receive_event(
                WorkOrderEvent(
                    work_order_id=work_order_id,
                    event_id=event_id,
                    department_id=target_department_id,
                    event_type="ROUTING_CORRECTED",
                    member_grievance_ids=(grievance_id,),
                    status_summary=redact_text(summary),
                )
            )
            current = self._store[grievance_id]
            new_dept = (
                current.department_id
                if self.simulate_readback_mismatch
                else target_department_id
            )
            new_status = "CLOSED" if self.simulate_readback_closed else current.status
            self._store[grievance_id] = replace(
                current,
                department_id=new_dept,
                status=new_status,
            )
            return receipt.duplicate_ignored

    def get_grievance(self, grievance_id: str) -> RoutineGrievanceRecord | None:
        with self._lock:
            return self._store.get(grievance_id)

    def resolve_c028_ticket(
        self,
        grievance_id: str,
        *,
        resolution_summary: str,
    ) -> RoutineGrievanceRecord:
        del resolution_summary
        with self._lock:
            if grievance_id not in self._store:
                raise KeyError(f"Unknown C028 grievance_id: {grievance_id!r}")
            updated = replace(self._store[grievance_id], status="RESOLVED")
            self._store[grievance_id] = updated
            return updated


def _utc_now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def _audit(
    c028_id: str,
    orig_id: str,
    event_type: str,
    summary: str,
    seq: int,
) -> RoutineAuditEntry:
    digest = hashlib.sha256(f"{c028_id}|{orig_id}|{event_type}|{seq}".encode("utf-8")).hexdigest()[:10]
    return RoutineAuditEntry(
        event_id=f"C028-AUD-{digest.upper()}",
        c028_grievance_id=c028_id,
        original_grievance_id=orig_id,
        event_type=event_type,
        actor_type="AI_SYSTEM",
        summary_redacted=redact_text(summary)[:240],
        occurred_at_utc=_utc_now_iso(),
    )


def _parse_bool(value: str | None) -> bool:
    return str(value or "").strip().lower() == "true"


@lru_cache(maxsize=1)
def _load_master_categories() -> dict[str, dict[str, str]]:
    """Read authoritative V9 category master from data/raw/grievance_category_master.csv."""
    if not _MASTER_CSV_PATH.exists():
        return {}
    rows: dict[str, dict[str, str]] = {}
    with _MASTER_CSV_PATH.open("r", encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            cid = str(row.get("category_id") or "").strip().upper()
            if cid:
                rows[cid] = row
    return rows


def default_c028_policy_lookup(
    category_id: str,
    taluka_name: str,
    policy_version: str,
) -> PolicyRule | None:
    """Deterministic policy lookup backed by the live V9 category master CSV.

    Explicitly enforces:
    - Unknown or unsupported policy versions fail closed (return None -> human review).
    - Unknown talukas fail closed (return None -> human review).
    - C028 in Nanded under V2 requires human review (`auto_resolution_allowed=False`).
    - All sensitivity and identity_hiding flags come directly from the master CSV.
    """
    ver = policy_version.strip().upper()
    taluka = taluka_name.strip().title()
    cat = category_id.strip().upper()

    if ver not in _SUPPORTED_POLICY_VERSIONS:
        return None
    if taluka not in _NANDED_DISTRICT_TALUKAS:
        return None

    master_row = _load_master_categories().get(cat)
    if master_row is None:
        return None

    sensitive = _parse_bool(master_row.get("sensitive"))
    identity_hiding = _parse_bool(master_row.get("identity_hiding"))
    auto_allowed = (
        _parse_bool(master_row.get("auto_resolution_allowed"))
        and not sensitive
        and not identity_hiding
    )
    note = str(master_row.get("policy_note") or "")

    if cat == "C028" and taluka == "Nanded" and ver == "V2":
        auto_allowed = False
        note = "C028 in Nanded under V2 requires human review."

    return PolicyRule(
        category_id=cat,
        taluka_name=taluka,
        policy_version=ver,
        responsible_department_id=str(master_row.get("responsible_department_id") or "").strip(),
        auto_resolution_allowed=auto_allowed,
        sensitive=sensitive,
        identity_hiding=identity_hiding,
        note=note,
    )


def _policy_from_live_resolver(
    resolver: LivePolicyResolverPort,
    category_id: str,
    taluka_name: str,
    expected_version: str | None,
) -> PolicyRule | None:
    """Resolve authoritative E01 live policy into a C028 PolicyRule."""
    try:
        eff = resolver.resolve_policy(category_id=category_id, taluka_name=taluka_name)
    except Exception:
        return None
    if expected_version and eff.policy_version.strip().upper() != expected_version.strip().upper():
        return None
    master_row = _load_master_categories().get(category_id.strip().upper(), {})
    sensitive = bool(
        getattr(eff, "sensitive", False) or _parse_bool(master_row.get("sensitive"))
    )
    identity_hiding = bool(
        eff.identity_protected or _parse_bool(master_row.get("identity_hiding"))
    )
    auto_allowed = (
        bool(eff.auto_resolution_eligible)
        and not eff.human_review_required
        and not sensitive
        and not identity_hiding
    )
    return PolicyRule(
        category_id=eff.category_id,
        taluka_name=eff.taluka_name,
        policy_version=eff.policy_version,
        responsible_department_id=eff.effective_department_id,
        auto_resolution_allowed=auto_allowed,
        sensitive=sensitive,
        identity_hiding=identity_hiding,
        note=f"Resolved via E01 LivePolicyResolverPort ({eff.policy_revision}).",
    )


class C028RoutineResolutionService:
    """Safely executes eligible C028 routing corrections with authoritative readback."""

    def __init__(
        self,
        transfer_port: DepartmentTransferPort,
        *,
        policy_resolver: LivePolicyResolverPort | None = None,
    ) -> None:
        self._port = transfer_port
        self._policy_resolver = policy_resolver

    def _outcome(
        self,
        *,
        status: RoutineResolutionStatus,
        c028_id: str,
        orig_id: str,
        c028_status: str,
        orig_status: str,
        dept_before: str,
        dept_after: str,
        expected_dept: str | None,
        policy_version: str,
        transfer_executed: bool = False,
        duplicate_ignored: bool = False,
        readback_verified: bool = False,
        work_order_id: str | None = None,
        reason: str,
        audits: list[RoutineAuditEntry],
    ) -> RoutineResolutionOutcome:
        return RoutineResolutionOutcome(
            status=status,
            c028_grievance_id=c028_id,
            original_grievance_id=orig_id,
            c028_status=c028_status,
            original_grievance_status=orig_status,
            original_department_before=dept_before,
            original_department_after=dept_after,
            expected_department_id=expected_dept,
            policy_version=policy_version,
            transfer_executed=transfer_executed,
            duplicate_transfer_ignored=duplicate_ignored,
            readback_verified=readback_verified,
            work_order_id=work_order_id,
            requires_citizen_confirmation=True,
            can_close=False,
            dispute_rights_preserved=True,
            reason=reason,
            audit_entries=tuple(audits),
        )

    def _lookup_policy(
        self,
        category_id: str,
        taluka_name: str,
        active_policy_version: str,
        policy_lookup,
    ) -> PolicyRule | None:
        if self._policy_resolver is not None:
            return _policy_from_live_resolver(
                self._policy_resolver,
                category_id,
                taluka_name,
                active_policy_version,
            )
        return policy_lookup(category_id, taluka_name, active_policy_version)

    def process_routing_correction(
        self,
        *,
        c028_ticket: RoutineGrievanceRecord,
        original_grievance: RoutineGrievanceRecord,
        actor_citizen_id: str | None = None,
        actor: AuthenticatedUserContext | None = None,
        policy_lookup=default_c028_policy_lookup,
        active_policy_version: str = "V2",
    ) -> RoutineResolutionOutcome:
        audits: list[RoutineAuditEntry] = []
        c028_id = c028_ticket.grievance_id.strip()
        orig_id = original_grievance.grievance_id.strip()

        if actor is not None:
            verified_actor = AuthorizationService.require_citizen(actor)
            effective_citizen_id = str(verified_actor.user_id)
        else:
            effective_citizen_id = (actor_citizen_id or "").strip()

        # 1. Self-reference & non-empty ID checks
        if not c028_id or not orig_id or c028_id == orig_id:
            audits.append(
                _audit(
                    c028_id,
                    orig_id,
                    "C028_INVALID_CATEGORY",
                    "Invalid C028 routing correction reference.",
                    1,
                )
            )
            return self._outcome(
                status=RoutineResolutionStatus.INVALID_CATEGORY,
                c028_id=c028_id,
                orig_id=orig_id,
                c028_status=c028_ticket.status,
                orig_status=original_grievance.status,
                dept_before=original_grievance.department_id,
                dept_after=original_grievance.department_id,
                expected_dept=None,
                policy_version=active_policy_version,
                reason="Only distinct C028 routing-correction grievances referencing another ticket are eligible.",
                audits=audits,
            )

        # 2. Read authoritative state of BOTH C028 ticket and original physical grievance BEFORE auth/mutation.
        auth_c028 = self._port.get_grievance(c028_id)
        if auth_c028 is None:
            audits.append(
                _audit(
                    c028_id,
                    orig_id,
                    "C028_TICKET_NOT_FOUND",
                    "Authoritative C028 routing-correction ticket not found.",
                    1,
                )
            )
            return self._outcome(
                status=RoutineResolutionStatus.C028_NOT_FOUND,
                c028_id=c028_id,
                orig_id=orig_id,
                c028_status="UNKNOWN",
                orig_status=original_grievance.status,
                dept_before=original_grievance.department_id,
                dept_after=original_grievance.department_id,
                expected_dept=None,
                policy_version=active_policy_version,
                reason="Authoritative C028 ticket could not be verified in store.",
                audits=audits,
            )

        if auth_c028.category_id.strip().upper() != "C028":
            audits.append(
                _audit(
                    c028_id,
                    orig_id,
                    "C028_INVALID_CATEGORY",
                    "Authoritative ticket is not category C028.",
                    1,
                )
            )
            return self._outcome(
                status=RoutineResolutionStatus.INVALID_CATEGORY,
                c028_id=c028_id,
                orig_id=orig_id,
                c028_status=auth_c028.status,
                orig_status=original_grievance.status,
                dept_before=original_grievance.department_id,
                dept_after=original_grievance.department_id,
                expected_dept=None,
                policy_version=active_policy_version,
                reason="Only authoritative category C028 tickets may execute routing corrections.",
                audits=audits,
            )

        auth_orig = self._port.get_grievance(orig_id)
        if auth_orig is None:
            audits.append(
                _audit(
                    c028_id,
                    orig_id,
                    "C028_ORIGINAL_NOT_FOUND",
                    "Authoritative original grievance not found.",
                    1,
                )
            )
            return self._outcome(
                status=RoutineResolutionStatus.ORIGINAL_NOT_FOUND,
                c028_id=c028_id,
                orig_id=orig_id,
                c028_status=auth_c028.status,
                orig_status="UNKNOWN",
                dept_before="",
                dept_after="",
                expected_dept=None,
                policy_version=active_policy_version,
                reason="Authoritative original grievance could not be verified.",
                audits=audits,
            )

        orig_dept_before = auth_orig.department_id

        # 3. Ownership validation strictly against authoritative records (NEVER caller-supplied citizen_id)
        if (
            not effective_citizen_id
            or effective_citizen_id != auth_c028.citizen_id
            or effective_citizen_id != auth_orig.citizen_id
        ):
            audits.append(
                _audit(
                    c028_id,
                    orig_id,
                    "C028_OWNERSHIP_REJECTED",
                    "Ownership verification failed; no transfer executed.",
                    1,
                )
            )
            return self._outcome(
                status=RoutineResolutionStatus.REJECTED_OWNERSHIP_MISMATCH,
                c028_id=c028_id,
                orig_id=orig_id,
                c028_status=auth_c028.status,
                orig_status=auth_orig.status,
                dept_before=orig_dept_before,
                dept_after=orig_dept_before,
                expected_dept=None,
                policy_version=active_policy_version,
                reason="Citizen ownership validation failed against authoritative grievance state.",
                audits=audits,
            )

        # 4. Strict active-status allowlist on BOTH authoritative C028 ticket and original complaint
        auth_c028_status = auth_c028.status.strip().upper()
        if auth_c028_status not in _ACTIVE_STATUSES:
            audits.append(
                _audit(
                    c028_id,
                    orig_id,
                    "C028_TICKET_INACTIVE",
                    f"C028 ticket is not active (status={auth_c028_status or 'EMPTY'}); no transfer executed.",
                    1,
                )
            )
            return self._outcome(
                status=RoutineResolutionStatus.C028_ALREADY_CLOSED,
                c028_id=c028_id,
                orig_id=orig_id,
                c028_status=auth_c028.status,
                orig_status=auth_orig.status,
                dept_before=orig_dept_before,
                dept_after=orig_dept_before,
                expected_dept=None,
                policy_version=active_policy_version,
                reason="C028 routing-correction ticket is already closed or not in an active status.",
                audits=audits,
            )

        auth_orig_status = auth_orig.status.strip().upper()
        if auth_orig_status in _CLOSED_STATUSES:
            audits.append(
                _audit(
                    c028_id,
                    orig_id,
                    "C028_ORIGINAL_CLOSED",
                    "Original physical complaint is already closed/resolved.",
                    1,
                )
            )
            return self._outcome(
                status=RoutineResolutionStatus.ORIGINAL_ALREADY_CLOSED,
                c028_id=c028_id,
                orig_id=orig_id,
                c028_status=auth_c028.status,
                orig_status=auth_orig.status,
                dept_before=orig_dept_before,
                dept_after=orig_dept_before,
                expected_dept=None,
                policy_version=active_policy_version,
                reason="Cannot reroute an already resolved or closed physical grievance automatically.",
                audits=audits,
            )
        if auth_orig_status not in _ACTIVE_STATUSES:
            audits.append(
                _audit(
                    c028_id,
                    orig_id,
                    "C028_ORIGINAL_INVALID_STATUS",
                    f"Original grievance has unsupported non-active status ({auth_orig_status or 'EMPTY'}).",
                    1,
                )
            )
            return self._outcome(
                status=RoutineResolutionStatus.INVALID_ORIGINAL_STATUS,
                c028_id=c028_id,
                orig_id=orig_id,
                c028_status=auth_c028.status,
                orig_status=auth_orig.status,
                dept_before=orig_dept_before,
                dept_after=orig_dept_before,
                expected_dept=None,
                policy_version=active_policy_version,
                reason="Original grievance must be in an active Phase 5C status to reroute.",
                audits=audits,
            )

        # 5. Authoritative policy evaluation (supports E01 LivePolicyResolverPort + master CSV fallback)
        # Guard against taluka spoofing: check BOTH authoritative C028 taluka and original taluka.
        orig_policy = self._lookup_policy(
            auth_orig.category_id,
            auth_orig.taluka_name,
            active_policy_version,
            policy_lookup,
        )
        c028_policy_ticket = self._lookup_policy(
            "C028",
            auth_c028.taluka_name,
            active_policy_version,
            policy_lookup,
        )
        c028_policy_orig_taluka = self._lookup_policy(
            "C028",
            auth_orig.taluka_name,
            active_policy_version,
            policy_lookup,
        )
        c028_policy = (
            c028_policy_orig_taluka
            if (
                c028_policy_orig_taluka is not None
                and not c028_policy_orig_taluka.auto_resolution_allowed
            )
            else c028_policy_ticket
        )

        # 6. Fail-closed privacy/sensitivity check across authoritative records, caller, and active policy
        if (
            c028_ticket.is_sensitive
            or c028_ticket.identity_hiding
            or auth_c028.is_sensitive
            or auth_c028.identity_hiding
            or auth_orig.is_sensitive
            or auth_orig.identity_hiding
            or original_grievance.is_sensitive
            or original_grievance.identity_hiding
            or (orig_policy and (orig_policy.sensitive or orig_policy.identity_hiding))
            or (
                c028_policy_ticket
                and (c028_policy_ticket.sensitive or c028_policy_ticket.identity_hiding)
            )
            or (
                c028_policy_orig_taluka
                and (
                    c028_policy_orig_taluka.sensitive
                    or c028_policy_orig_taluka.identity_hiding
                )
            )
        ):
            audits.append(
                _audit(
                    c028_id,
                    orig_id,
                    "C028_HUMAN_REVIEW_SENSITIVE",
                    "Sensitive or identity-protected case escalated to human review.",
                    1,
                )
            )
            return self._outcome(
                status=RoutineResolutionStatus.REQUIRES_HUMAN_REVIEW,
                c028_id=c028_id,
                orig_id=orig_id,
                c028_status=auth_c028.status,
                orig_status=auth_orig.status,
                dept_before=orig_dept_before,
                dept_after=orig_dept_before,
                expected_dept=orig_policy.responsible_department_id if orig_policy else None,
                policy_version=active_policy_version,
                reason="Sensitive or identity-hidden cases always require human review.",
                audits=audits,
            )

        # 7. Missing or unsupported policy version -> fail closed to human review
        if (
            orig_policy is None
            or c028_policy_ticket is None
            or c028_policy_orig_taluka is None
            or c028_policy is None
        ):
            audits.append(
                _audit(
                    c028_id,
                    orig_id,
                    "C028_POLICY_MISSING",
                    "Authoritative policy unavailable or unsupported version; escalated to human review.",
                    1,
                )
            )
            return self._outcome(
                status=RoutineResolutionStatus.REQUIRES_HUMAN_REVIEW,
                c028_id=c028_id,
                orig_id=orig_id,
                c028_status=auth_c028.status,
                orig_status=auth_orig.status,
                dept_before=orig_dept_before,
                dept_after=orig_dept_before,
                expected_dept=None,
                policy_version=active_policy_version,
                reason="Active policy rule not found or policy version unsupported.",
                audits=audits,
            )

        expected_dept = orig_policy.responsible_department_id

        # 8. Genuine department mismatch check against authoritative record
        if auth_orig.department_id == expected_dept:
            audits.append(
                _audit(
                    c028_id,
                    orig_id,
                    "C028_NO_MISMATCH",
                    f"Original grievance already routed to authoritative department {expected_dept}.",
                    1,
                )
            )
            return self._outcome(
                status=RoutineResolutionStatus.NO_MISMATCH_DETECTED,
                c028_id=c028_id,
                orig_id=orig_id,
                c028_status=auth_c028.status,
                orig_status=auth_orig.status,
                dept_before=orig_dept_before,
                dept_after=orig_dept_before,
                expected_dept=expected_dept,
                policy_version=active_policy_version,
                reason=f"Original grievance is already assigned to {expected_dept}.",
                audits=audits,
            )

        # 9. Active policy eligibility check (e.g., Nanded V2 requires human review!)
        if not c028_policy.auto_resolution_allowed:
            audits.append(
                _audit(
                    c028_id,
                    orig_id,
                    "C028_HUMAN_REVIEW_POLICY",
                    f"Policy {active_policy_version} in {c028_policy.taluka_name} does not permit automated resolution.",
                    1,
                )
            )
            return self._outcome(
                status=RoutineResolutionStatus.REQUIRES_HUMAN_REVIEW,
                c028_id=c028_id,
                orig_id=orig_id,
                c028_status=auth_c028.status,
                orig_status=auth_orig.status,
                dept_before=orig_dept_before,
                dept_after=orig_dept_before,
                expected_dept=expected_dept,
                policy_version=active_policy_version,
                reason=f"C028 in {c028_policy.taluka_name} under {active_policy_version} requires human review.",
                audits=audits,
            )

        # 10. Deterministic idempotent mock transfer
        key_digest = hashlib.sha256(
            f"{c028_id}|{orig_id}|{expected_dept}|{active_policy_version}".encode("utf-8")
        ).hexdigest()[:10].upper()
        work_order_id = f"WO-ROUTE-{key_digest}"
        event_id = f"EVT-ROUTE-{key_digest}"

        try:
            duplicate_ignored = self._port.transfer_grievance(
                work_order_id=work_order_id,
                event_id=event_id,
                grievance_id=orig_id,
                target_department_id=expected_dept,
                summary=f"Routine routing correction to {expected_dept} under {active_policy_version}.",
            )
        except Exception as exc:
            audits.append(
                _audit(
                    c028_id,
                    orig_id,
                    "C028_TRANSFER_FAILED",
                    f"Transfer execution failed ({type(exc).__name__}); C028 left open.",
                    1,
                )
            )
            return self._outcome(
                status=RoutineResolutionStatus.TRANSFER_READBACK_FAILED,
                c028_id=c028_id,
                orig_id=orig_id,
                c028_status=auth_c028.status,
                orig_status=auth_orig.status,
                dept_before=orig_dept_before,
                dept_after=orig_dept_before,
                expected_dept=expected_dept,
                policy_version=active_policy_version,
                work_order_id=work_order_id,
                reason="Mock transfer failed; C028 routing correction remains open.",
                audits=audits,
            )

        # 11. Authoritative readback verification (must confirm target dept AND active status!)
        readback = self._port.get_grievance(orig_id)
        if (
            readback is None
            or readback.department_id != expected_dept
            or readback.status.strip().upper() not in _ACTIVE_STATUSES
        ):
            actual_dept = readback.department_id if readback else orig_dept_before
            actual_status = readback.status if readback else auth_orig.status
            audits.append(
                _audit(
                    c028_id,
                    orig_id,
                    "C028_READBACK_MISMATCH",
                    f"Authoritative readback failed (dept={actual_dept}, status={actual_status}); aborting resolution.",
                    len(audits) + 1,
                )
            )
            return self._outcome(
                status=RoutineResolutionStatus.TRANSFER_READBACK_FAILED,
                c028_id=c028_id,
                orig_id=orig_id,
                c028_status=auth_c028.status,
                orig_status=actual_status,
                dept_before=orig_dept_before,
                dept_after=actual_dept,
                expected_dept=expected_dept,
                policy_version=active_policy_version,
                transfer_executed=True,
                duplicate_ignored=duplicate_ignored,
                readback_verified=False,
                work_order_id=work_order_id,
                reason="Transfer readback failed target department or active-status verification; C028 left open.",
                audits=audits,
            )

        # 12. Persist RESOLVED status on ONLY C028; keep original physical complaint OPEN!
        resolved_c028 = self._port.resolve_c028_ticket(
            c028_id,
            resolution_summary=(
                f"Routing corrected {orig_dept_before} -> {expected_dept} via {work_order_id}; "
                "physical grievance remains open."
            ),
        )
        audits.append(
            _audit(
                c028_id,
                orig_id,
                "C028_RESOLVED_AUTOMATED",
                (
                    f"Verified transfer {orig_dept_before} -> {expected_dept} via {work_order_id}; "
                    f"resolved C028 only while keeping physical complaint open."
                ),
                len(audits) + 1,
            )
        )
        return self._outcome(
            status=RoutineResolutionStatus.RESOLVED_AUTOMATED,
            c028_id=c028_id,
            orig_id=orig_id,
            c028_status=resolved_c028.status,
            orig_status=readback.status,
            dept_before=orig_dept_before,
            dept_after=readback.department_id,
            expected_dept=expected_dept,
            policy_version=active_policy_version,
            transfer_executed=True,
            duplicate_ignored=duplicate_ignored,
            readback_verified=True,
            work_order_id=work_order_id,
            reason=(
                f"Routing corrected from {orig_dept_before} to {expected_dept} "
                f"and verified by readback; original complaint remains OPEN pending action. "
                f"Citizen confirmation and dispute rights are preserved."
            ),
            audits=audits,
        )
