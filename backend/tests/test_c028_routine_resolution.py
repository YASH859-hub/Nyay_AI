"""Offline & adversarial regression tests for automated C028 routine routing resolution."""
from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest

from backend.app.core.exceptions import AuthorizationError
from backend.app.intelligence.coordination import (
    C028RoutineResolutionService,
    MockDepartmentTransferAdapter,
    RoutineGrievanceRecord,
    RoutineResolutionStatus,
    default_c028_policy_lookup,
)
from backend.app.policies.live import EffectivePolicy, InMemoryFixtureLivePolicyResolver
from backend.app.schemas.auth import AuthenticatedUserContext
from backend.app.schemas.identity import PlatformRole, PreferredLanguage


def _setup(
    taluka: str = "Hadgaon",
    orig_dept: str = "D001",
    sensitive: bool = False,
    citizen_id: str = "CIT-100",
    c028_status: str = "SUBMITTED",
    orig_status: str = "SUBMITTED",
    seed_c028: bool = True,
):
    adapter = MockDepartmentTransferAdapter()
    orig = RoutineGrievanceRecord(
        grievance_id="GRV-PHYS-001",
        citizen_id=citizen_id,
        category_id="C003",  # Water Supply -> authoritative D002
        department_id=orig_dept,
        taluka_name=taluka,
        status=orig_status,
        is_sensitive=sensitive,
        title="Water pipeline leakage",
    )
    c028 = RoutineGrievanceRecord(
        grievance_id="GRV-C028-001",
        citizen_id=citizen_id,
        category_id="C028",
        department_id="D020",
        taluka_name=taluka,
        status=c028_status,
        title="Routed to wrong department",
    )
    adapter.seed_grievance(orig)
    if seed_c028:
        adapter.seed_grievance(c028)
    service = C028RoutineResolutionService(adapter)
    return adapter, service, orig, c028


def test_c028_nanded_v2_requires_human_review() -> None:
    adapter, service, orig, c028 = _setup(taluka="Nanded", orig_dept="D001")
    outcome = service.process_routing_correction(
        c028_ticket=c028,
        original_grievance=orig,
        actor_citizen_id="CIT-100",
        active_policy_version="V2",
    )
    assert outcome.status == RoutineResolutionStatus.REQUIRES_HUMAN_REVIEW
    assert outcome.transfer_executed is False
    assert adapter.receiver.action_count == 0
    assert adapter.get_grievance(c028.grievance_id).status == "SUBMITTED"
    assert adapter.get_grievance(orig.grievance_id).department_id == "D001"


def test_c028_eligible_hadgaon_v2_transfers_verifies_and_keeps_original_open() -> None:
    adapter, service, orig, c028 = _setup(taluka="Hadgaon", orig_dept="D001")
    outcome = service.process_routing_correction(
        c028_ticket=c028,
        original_grievance=orig,
        actor_citizen_id="CIT-100",
        active_policy_version="V2",
    )
    assert outcome.status == RoutineResolutionStatus.RESOLVED_AUTOMATED
    assert outcome.transfer_executed is True
    assert outcome.duplicate_transfer_ignored is False
    assert outcome.readback_verified is True
    assert outcome.original_department_before == "D001"
    assert outcome.original_department_after == "D002"
    assert outcome.c028_status == "RESOLVED"
    assert outcome.original_grievance_status == "SUBMITTED"
    assert outcome.requires_citizen_confirmation is True
    assert outcome.can_close is False
    assert outcome.dispute_rights_preserved is True
    assert adapter.receiver.action_count == 1
    # Persisted authoritatively inside adapter
    assert adapter.get_grievance(c028.grievance_id).status == "RESOLVED"
    assert adapter.get_grievance(orig.grievance_id).department_id == "D002"
    assert adapter.get_grievance(orig.grievance_id).status == "SUBMITTED"

    # Replaying the same already-resolved C028 ticket fails closed (C028_ALREADY_CLOSED)
    replay_outcome = service.process_routing_correction(
        c028_ticket=c028,
        original_grievance=orig,
        actor_citizen_id="CIT-100",
        active_policy_version="V2",
    )
    assert replay_outcome.status == RoutineResolutionStatus.C028_ALREADY_CLOSED
    assert replay_outcome.transfer_executed is False
    assert adapter.receiver.action_count == 1

    # Direct transport replay with identical (work_order_id, event_id) is idempotent.
    assert outcome.work_order_id is not None
    evt_id = outcome.work_order_id.replace("WO-ROUTE-", "EVT-ROUTE-")
    dup_ignored = adapter.transfer_grievance(
        work_order_id=outcome.work_order_id,
        event_id=evt_id,
        grievance_id="GRV-PHYS-001",
        target_department_id="D002",
        summary="Routine routing correction to D002 under V2.",
    )
    assert dup_ignored is True
    assert adapter.receiver.action_count == 1


def test_c028_ownership_mismatch_fails_closed() -> None:
    adapter, service, orig, c028 = _setup(taluka="Hadgaon", orig_dept="D001")
    outcome = service.process_routing_correction(
        c028_ticket=c028,
        original_grievance=orig,
        actor_citizen_id="CIT-IMPOSTOR",
        active_policy_version="V2",
    )
    assert outcome.status == RoutineResolutionStatus.REJECTED_OWNERSHIP_MISMATCH
    assert outcome.transfer_executed is False
    assert adapter.receiver.action_count == 0


def test_c028_no_mismatch_does_not_transfer() -> None:
    adapter, service, orig, c028 = _setup(taluka="Hadgaon", orig_dept="D002")
    outcome = service.process_routing_correction(
        c028_ticket=c028,
        original_grievance=orig,
        actor_citizen_id="CIT-100",
        active_policy_version="V2",
    )
    assert outcome.status == RoutineResolutionStatus.NO_MISMATCH_DETECTED
    assert outcome.transfer_executed is False
    assert adapter.receiver.action_count == 0


def test_c028_readback_mismatch_and_unexpected_closure_fail_closed() -> None:
    adapter, service, orig, c028 = _setup(taluka="Hadgaon", orig_dept="D001")
    adapter.simulate_readback_mismatch = True
    outcome = service.process_routing_correction(
        c028_ticket=c028,
        original_grievance=orig,
        actor_citizen_id="CIT-100",
        active_policy_version="V2",
    )
    assert outcome.status == RoutineResolutionStatus.TRANSFER_READBACK_FAILED
    assert outcome.readback_verified is False
    assert adapter.get_grievance(c028.grievance_id).status == "SUBMITTED"

    adapter2, service2, orig2, c028_2 = _setup(taluka="Hadgaon", orig_dept="D001")
    adapter2.simulate_readback_closed = True
    outcome2 = service2.process_routing_correction(
        c028_ticket=c028_2,
        original_grievance=orig2,
        actor_citizen_id="CIT-100",
        active_policy_version="V2",
    )
    assert outcome2.status == RoutineResolutionStatus.TRANSFER_READBACK_FAILED
    assert adapter2.get_grievance(c028_2.grievance_id).status == "SUBMITTED"


def test_c028_sensitive_and_forged_caller_original_fail_closed() -> None:
    adapter, service, _orig, c028 = _setup(taluka="Hadgaon", orig_dept="D001", sensitive=True)
    forged_orig = RoutineGrievanceRecord(
        grievance_id="GRV-PHYS-001",
        citizen_id="CIT-100",
        category_id="C003",
        department_id="D001",
        taluka_name="Hadgaon",
        status="SUBMITTED",
        is_sensitive=False,
    )
    outcome = service.process_routing_correction(
        c028_ticket=c028,
        original_grievance=forged_orig,
        actor_citizen_id="CIT-100",
        active_policy_version="V2",
    )
    assert outcome.status == RoutineResolutionStatus.REQUIRES_HUMAN_REVIEW
    assert outcome.transfer_executed is False
    assert adapter.receiver.action_count == 0


def test_c028_rejects_closed_original_and_self_reference() -> None:
    adapter, service, orig, c028 = _setup(orig_status="CLOSED")
    out_closed = service.process_routing_correction(
        c028_ticket=c028,
        original_grievance=orig,
        actor_citizen_id="CIT-100",
    )
    assert out_closed.status == RoutineResolutionStatus.ORIGINAL_ALREADY_CLOSED
    assert adapter.receiver.action_count == 0

    out_self = service.process_routing_correction(
        c028_ticket=c028,
        original_grievance=c028,
        actor_citizen_id="CIT-100",
    )
    assert out_self.status == RoutineResolutionStatus.INVALID_CATEGORY


def test_c028_reads_real_master_csv_canonical_talukas_and_rejects_unknown() -> None:
    assert default_c028_policy_lookup("C009", "Hadgaon", "V2").responsible_department_id == "D005"
    assert default_c028_policy_lookup("C025", "Hadgaon", "V2").responsible_department_id == "D015"
    c030 = default_c028_policy_lookup("C030", "Hadgaon", "V2")
    assert c030 is not None and c030.sensitive is True and c030.auto_resolution_allowed is False
    assert default_c028_policy_lookup("C028", "Degloor", "V2") is not None
    assert default_c028_policy_lookup("C028", "Mahur", "V2") is not None
    assert default_c028_policy_lookup("C028", "Atlantis", "V2") is None


def test_exp5_unsupported_policy_version_and_e01_live_policy_resolver() -> None:
    # EXP-5: Unsupported policy version V999 MUST fail closed to human review
    adapter, service, orig, c028 = _setup(taluka="Hadgaon", orig_dept="D001")
    out_v999 = service.process_routing_correction(
        c028_ticket=c028,
        original_grievance=orig,
        actor_citizen_id="CIT-100",
        active_policy_version="V999",
    )
    assert out_v999.status == RoutineResolutionStatus.REQUIRES_HUMAN_REVIEW
    assert out_v999.transfer_executed is False

    # E01 LivePolicyResolverPort governs effective department & eligibility live
    now = datetime(2026, 6, 10, tzinfo=UTC)
    eff_c003 = EffectivePolicy(
        policy_version="V3",
        policy_revision="rev-v3-001",
        category_id="C003",
        category="Water Supply",
        subcategory="Pipeline Leakage",
        taluka_name="Hadgaon",
        master_department_id="D002",
        master_sla_days=5,
        sensitive=False,
        identity_hiding=False,
        master_auto_resolution_allowed=False,
        effective_department_id="D008",  # Live V3 override from D002 -> D008
        effective_department_name="Municipal Administration",
        effective_assignee="Duty Officer D008",
        mock_webhook_id="MOCK-WEBHOOK-D008",
        effective_sla_days=4,
        effective_deadline=datetime(2026, 6, 15, tzinfo=UTC),
        human_review_required=False,
        identity_protected=False,
        auto_resolution_eligible=True,
        resolved_at=now,
    )
    eff_c028 = EffectivePolicy(
        policy_version="V3",
        policy_revision="rev-v3-001",
        category_id="C028",
        category="Routing Correction",
        subcategory="Wrong Department",
        taluka_name="Hadgaon",
        master_department_id="D020",
        master_sla_days=3,
        sensitive=False,
        identity_hiding=False,
        master_auto_resolution_allowed=True,
        effective_department_id="D020",
        effective_department_name="Coordination Cell",
        effective_assignee="Duty Officer D020",
        mock_webhook_id="MOCK-WEBHOOK-D020",
        effective_sla_days=3,
        effective_deadline=datetime(2026, 6, 12, tzinfo=UTC),
        human_review_required=False,
        identity_protected=False,
        auto_resolution_eligible=True,
        resolved_at=now,
    )
    resolver = InMemoryFixtureLivePolicyResolver(
        policies={("C003", "Hadgaon"): eff_c003, ("C028", "Hadgaon"): eff_c028}
    )
    live_svc = C028RoutineResolutionService(adapter, policy_resolver=resolver)
    live_out = live_svc.process_routing_correction(
        c028_ticket=c028,
        original_grievance=orig,
        actor_citizen_id="CIT-100",
        active_policy_version="V3",
    )
    assert live_out.status == RoutineResolutionStatus.RESOLVED_AUTOMATED
    assert live_out.original_department_after == "D008"


def test_exp6_forged_c028_ownership_closed_c028_missing_c028_and_actor_context() -> None:
    # Missing authoritative C028 in store fails closed
    adapter_no_c028, svc_no_c028, orig0, c028_0 = _setup(seed_c028=False)
    out_missing = svc_no_c028.process_routing_correction(
        c028_ticket=c028_0,
        original_grievance=orig0,
        actor_citizen_id="CIT-100",
        active_policy_version="V2",
    )
    assert out_missing.status == RoutineResolutionStatus.C028_NOT_FOUND
    assert adapter_no_c028.receiver.action_count == 0

    # Authoritative C028 owned by CIT-VICTIM & CLOSED; attacker forges caller c028_ticket
    adapter = MockDepartmentTransferAdapter()
    orig = RoutineGrievanceRecord("G-ORIG", "CIT-ATTACKER", "C003", "D001", "Hadgaon", "SUBMITTED")
    auth_c028 = RoutineGrievanceRecord("G-C028", "CIT-VICTIM", "C028", "D020", "Hadgaon", "CLOSED")
    adapter.seed_grievance(orig)
    adapter.seed_grievance(auth_c028)
    forged_c028 = RoutineGrievanceRecord("G-C028", "CIT-ATTACKER", "C028", "D020", "Hadgaon", "SUBMITTED")
    out_hijack = C028RoutineResolutionService(adapter).process_routing_correction(
        c028_ticket=forged_c028,
        original_grievance=orig,
        actor_citizen_id="CIT-ATTACKER",
        active_policy_version="V2",
    )
    assert out_hijack.status == RoutineResolutionStatus.REJECTED_OWNERSHIP_MISMATCH
    assert adapter.receiver.action_count == 0

    # Already CLOSED C028 owned by same citizen still fails closed
    adapter2, svc2, orig2, c028_closed = _setup(c028_status="CLOSED")
    out_closed_c028 = svc2.process_routing_correction(
        c028_ticket=c028_closed,
        original_grievance=orig2,
        actor_citizen_id="CIT-100",
        active_policy_version="V2",
    )
    assert out_closed_c028.status == RoutineResolutionStatus.C028_ALREADY_CLOSED
    assert adapter2.receiver.action_count == 0

    # Server-verified AuthenticatedUserContext enforces active citizen role
    cid = uuid4()
    adapter3, svc3, orig3, c028_3 = _setup(citizen_id=str(cid))
    staff_actor = AuthenticatedUserContext(
        user_id=cid,
        display_name="Staff",
        platform_role=PlatformRole.STAFF,
        preferred_language=PreferredLanguage.ENGLISH,
        is_active=True,
    )
    with pytest.raises(AuthorizationError):
        svc3.process_routing_correction(
            c028_ticket=c028_3,
            original_grievance=orig3,
            actor=staff_actor,
            active_policy_version="V2",
        )
    citizen_actor = AuthenticatedUserContext(
        user_id=cid,
        display_name="Citizen",
        platform_role=PlatformRole.CITIZEN,
        preferred_language=PreferredLanguage.ENGLISH,
        is_active=True,
    )
    out_ctx = svc3.process_routing_correction(
        c028_ticket=c028_3,
        original_grievance=orig3,
        actor=citizen_actor,
        active_policy_version="V2",
    )
    assert out_ctx.status == RoutineResolutionStatus.RESOLVED_AUTOMATED


def test_exp7_non_active_original_status_rejected() -> None:
    for bad_status in ("CANCELLED", "", "UNKNOWN_STATE"):
        adapter, service, orig, c028 = _setup(orig_status=bad_status)
        out = service.process_routing_correction(
            c028_ticket=c028,
            original_grievance=orig,
            actor_citizen_id="CIT-100",
            active_policy_version="V2",
        )
        assert out.status == RoutineResolutionStatus.INVALID_ORIGINAL_STATUS
        assert out.transfer_executed is False
        assert adapter.receiver.action_count == 0


def test_c028_forged_taluka_cannot_bypass_nanded_v2_human_review() -> None:
    adapter = MockDepartmentTransferAdapter()
    orig = RoutineGrievanceRecord("GRV-PHYS-N", "CIT-100", "C003", "D001", "Nanded", "SUBMITTED")
    forged_c028 = RoutineGrievanceRecord("GRV-C028-F", "CIT-100", "C028", "D020", "Hadgaon", "SUBMITTED")
    adapter.seed_grievance(orig)
    adapter.seed_grievance(forged_c028)
    outcome = C028RoutineResolutionService(adapter).process_routing_correction(
        c028_ticket=forged_c028,
        original_grievance=orig,
        actor_citizen_id="CIT-100",
        active_policy_version="V2",
    )
    assert outcome.status == RoutineResolutionStatus.REQUIRES_HUMAN_REVIEW
    assert outcome.transfer_executed is False
    assert adapter.get_grievance(forged_c028.grievance_id).status == "SUBMITTED"
