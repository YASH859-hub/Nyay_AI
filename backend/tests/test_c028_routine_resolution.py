"""Offline regression tests for automated C028 routine routing resolution."""
from __future__ import annotations

from backend.app.intelligence.coordination import (
    C028RoutineResolutionService,
    MockDepartmentTransferAdapter,
    RoutineGrievanceRecord,
    RoutineResolutionStatus,
)


def _setup(taluka: str = "Hadgaon", orig_dept: str = "D001", sensitive: bool = False):
    adapter = MockDepartmentTransferAdapter()
    orig = RoutineGrievanceRecord(
        grievance_id="GRV-PHYS-001",
        citizen_id="CIT-100",
        category_id="C003",  # Water Supply -> authoritative D002
        department_id=orig_dept,
        taluka_name=taluka,
        status="SUBMITTED",
        is_sensitive=sensitive,
        title="Water pipeline leakage",
    )
    c028 = RoutineGrievanceRecord(
        grievance_id="GRV-C028-001",
        citizen_id="CIT-100",
        category_id="C028",
        department_id="D020",
        taluka_name=taluka,
        status="SUBMITTED",
        title="Routed to wrong department",
    )
    adapter.seed_grievance(orig)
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
    assert c028.status == "SUBMITTED"
    assert orig.department_id == "D001"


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

    # Replay with stale caller object reads authoritative D002 -> no duplicate transfer!
    c028_replay = RoutineGrievanceRecord(
        grievance_id="GRV-C028-001",
        citizen_id="CIT-100",
        category_id="C028",
        department_id="D020",
        taluka_name="Hadgaon",
        status="SUBMITTED",
    )
    orig_replay = RoutineGrievanceRecord(
        grievance_id="GRV-PHYS-001",
        citizen_id="CIT-100",
        category_id="C003",
        department_id="D001",
        taluka_name="Hadgaon",
        status="SUBMITTED",
    )
    replay_outcome = service.process_routing_correction(
        c028_ticket=c028_replay,
        original_grievance=orig_replay,
        actor_citizen_id="CIT-100",
        active_policy_version="V2",
    )
    assert replay_outcome.status == RoutineResolutionStatus.NO_MISMATCH_DETECTED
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


def test_c028_readback_mismatch_fails_closed_and_keeps_c028_open() -> None:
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
    assert c028.status == "SUBMITTED"
    assert outcome.c028_status == "SUBMITTED"


def test_c028_sensitive_case_escalates_to_human_review() -> None:
    adapter, service, orig, c028 = _setup(taluka="Hadgaon", orig_dept="D001", sensitive=True)
    outcome = service.process_routing_correction(
        c028_ticket=c028,
        original_grievance=orig,
        actor_citizen_id="CIT-100",
        active_policy_version="V2",
    )
    assert outcome.status == RoutineResolutionStatus.REQUIRES_HUMAN_REVIEW
    assert outcome.transfer_executed is False
    assert adapter.receiver.action_count == 0


def test_c028_forged_caller_original_cannot_bypass_authoritative_check() -> None:
    # Authoritative store has sensitive=True and citizen_id=CIT-REAL
    adapter, service, _orig, c028 = _setup(taluka="Hadgaon", orig_dept="D001", sensitive=True)
    forged_orig = RoutineGrievanceRecord(
        grievance_id="GRV-PHYS-001",
        citizen_id="CIT-100",
        category_id="C003",
        department_id="D001",
        taluka_name="Hadgaon",
        status="SUBMITTED",
        is_sensitive=False,  # Forged non-sensitive!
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
    adapter = MockDepartmentTransferAdapter()
    closed_orig = RoutineGrievanceRecord(
        grievance_id="GRV-CLOSED",
        citizen_id="CIT-100",
        category_id="C003",
        department_id="D001",
        taluka_name="Hadgaon",
        status="CLOSED",
    )
    c028 = RoutineGrievanceRecord(
        grievance_id="GRV-C028-CL",
        citizen_id="CIT-100",
        category_id="C028",
        department_id="D020",
        taluka_name="Hadgaon",
        status="SUBMITTED",
    )
    adapter.seed_grievance(closed_orig)
    service = C028RoutineResolutionService(adapter)

    out_closed = service.process_routing_correction(
        c028_ticket=c028,
        original_grievance=closed_orig,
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


def test_c028_reads_real_master_csv_and_rejects_unknown_taluka() -> None:
    from backend.app.intelligence.coordination import default_c028_policy_lookup

    c009 = default_c028_policy_lookup("C009", "Hadgaon", "V2")
    assert c009 is not None and c009.responsible_department_id == "D005"

    c025 = default_c028_policy_lookup("C025", "Hadgaon", "V2")
    assert c025 is not None and c025.responsible_department_id == "D015"

    c030 = default_c028_policy_lookup("C030", "Hadgaon", "V2")
    assert c030 is not None and c030.sensitive is True and c030.auto_resolution_allowed is False

    unknown_taluka = default_c028_policy_lookup("C028", "Atlantis", "V2")
    assert unknown_taluka is None


def test_c028_readback_unexpectedly_closed_fails_closed() -> None:
    adapter, service, orig, c028 = _setup(taluka="Hadgaon", orig_dept="D001")
    adapter.simulate_readback_closed = True
    outcome = service.process_routing_correction(
        c028_ticket=c028,
        original_grievance=orig,
        actor_citizen_id="CIT-100",
        active_policy_version="V2",
    )
    assert outcome.status == RoutineResolutionStatus.TRANSFER_READBACK_FAILED
    assert outcome.readback_verified is False
    assert c028.status == "SUBMITTED"



def test_c028_forged_taluka_cannot_bypass_nanded_v2_human_review_and_canonical_talukas() -> None:
    from backend.app.intelligence.coordination import default_c028_policy_lookup

    # Canonical V9 spellings Degloor & Mahur must resolve
    assert default_c028_policy_lookup("C028", "Degloor", "V2") is not None
    assert default_c028_policy_lookup("C028", "Mahur", "V2") is not None

    # Original grievance is in Nanded (V2 requires human review), attacker forges Hadgaon on C028 ticket
    adapter, service, orig, _ = _setup(taluka="Nanded", orig_dept="D001")
    forged_c028 = RoutineGrievanceRecord(
        grievance_id="GRV-C028-FORGED",
        citizen_id="CIT-100",
        category_id="C028",
        department_id="D020",
        taluka_name="Hadgaon",
        status="SUBMITTED",
        title="Forged taluka bypass attempt",
    )
    outcome = service.process_routing_correction(
        c028_ticket=forged_c028,
        original_grievance=orig,
        actor_citizen_id="CIT-100",
        active_policy_version="V2",
    )
    assert outcome.status == RoutineResolutionStatus.REQUIRES_HUMAN_REVIEW
    assert outcome.transfer_executed is False
    assert forged_c028.status == "SUBMITTED"
