"""Runnable synthetic demonstration for HackFusion 4.0 Extensions E03, E06, and C028.

Uses 100% synthetic data and offline in-memory adapters. Never connects to Supabase
or contacts external department placeholders.
"""
from __future__ import annotations

import sys
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app.intelligence.coordination import (
    C028RoutineResolutionService,
    DepartmentTaskCoordinator,
    HandoffLoopDetector,
    MockDepartmentTransferAdapter,
    RoutineGrievanceRecord,
    build_burst_pipeline_demo,
)
from backend.app.intelligence.incidents.hotspots import analyze_recurring_hotspots
from backend.app.schemas.auth import AuthenticatedUserContext, DepartmentMembershipSummary
from backend.app.schemas.identity import DepartmentRole, PlatformRole, PreferredLanguage


def _demo_actor(
    *,
    platform_role: PlatformRole = PlatformRole.STAFF,
    memberships: tuple[tuple[str, DepartmentRole], ...] = (),
) -> AuthenticatedUserContext:
    return AuthenticatedUserContext(
        user_id=uuid4(),
        display_name="Synthetic Demo Actor",
        platform_role=platform_role,
        preferred_language=PreferredLanguage.ENGLISH,
        taluka_name="Nanded",
        is_active=True,
        department_memberships=tuple(
            DepartmentMembershipSummary(department_id=d, department_role=r)
            for d, r in memberships
        ),
    )


def demo_e03_burst_pipeline_and_loop() -> None:
    print("=== EXTENSION 03: BURST PIPELINE DEPENDENCY DAG ===")
    coord = DepartmentTaskCoordinator()
    admin = _demo_actor(platform_role=PlatformRole.ADMIN)
    water_off = _demo_actor(memberships=(("D002", DepartmentRole.OFFICER),))
    elec_off = _demo_actor(memberships=(("D005", DepartmentRole.OFFICER),))
    road_off = _demo_actor(memberships=(("D001", DepartmentRole.OFFICER),))

    gid = "GRV-BURST-DEMO"
    board = build_burst_pipeline_demo(coord, actor=admin, grievance_id=gid)
    print("Initial READY   :", [t.task_id for t in board.ready_tasks])
    print("Initial BLOCKED :", [t.task_id for t in board.blocked_tasks])
    print("Can close?      :", board.closure_gate.can_close, "|", board.closure_gate.reason)

    unblocked = coord.complete_task(
        f"{gid}-WATER", "Burst pipe repaired.", actor=water_off
    )
    print("After Water done, newly READY:", list(unblocked))
    coord.complete_task(f"{gid}-ELEC", "Streetlight inspected.", actor=elec_off)
    coord.complete_task(f"{gid}-ROAD", "Road surface repaired.", actor=road_off)
    final_gate = coord.can_close_grievance(gid)
    print("Final closure gate:", final_gate.can_close, "|", final_gate.reason)

    print("\n=== EXTENSION 03: A -> B -> A TRANSFER LOOP DETECTION ===")
    loop_coord = DepartmentTaskCoordinator()
    detector = HandoffLoopDetector(loop_coord)
    loop_coord.create_task(
        task_id="TSK-LOOP-001",
        grievance_id="GRV-LOOP-DEMO",
        title="Unresolved drain responsibility",
        department_id="D001",
        owner_id="OFF-D001",
        deadline_utc="2026-06-10T18:00:00+00:00",
        actor=admin,
    )
    detector.transfer_task(
        task_id="TSK-LOOP-001",
        to_department_id="D002",
        actor=road_off,
        reason="Suspected water line leak.",
    )
    blocked = detector.transfer_task(
        task_id="TSK-LOOP-001",
        to_department_id="D001",
        actor=water_off,
        reason="Returned unchanged without inspection.",
        meaningful_progress_recorded=False,
    )
    print("Loop detected   :", blocked.loop_detected, "| Blocked:", blocked.transfer_blocked)
    assert blocked.intervention_alert is not None
    print("Loop path       :", " -> ".join(blocked.intervention_alert.loop_path))
    print("Responsible owner:", blocked.responsible_owner_id, f"({blocked.responsible_department_id})")


def demo_e06_hotspots() -> None:
    print("\n=== EXTENSION 06: RECURRING HOTSPOTS & ROOT CAUSES ===")
    single = [
        {"grievance_id": f"G-SAME-{i}", "category_id": "C003", "department_id": "D002", "taluka_name": "Nanded", "locality": "Shivaji Nagar", "submitted_at": "2026-06-01", "status": "SUBMITTED", "is_sensitive": False, "identity_hiding": False}
        for i in range(1, 6)
    ]
    hotspot = [
        {"grievance_id": "G-H1", "category_id": "C003", "department_id": "D002", "taluka_name": "Nanded", "locality": "Shivaji Nagar", "submitted_at": "2026-01-10", "status": "RESOLVED", "resolved_at": "2026-01-13", "is_sensitive": False, "identity_hiding": False},
        {"grievance_id": "G-H2", "category_id": "C001", "department_id": "D001", "taluka_name": "Nanded", "locality": "Shivaji Nagar", "submitted_at": "2026-03-08", "status": "CLOSED", "resolved_at": "2026-03-11", "is_sensitive": False, "identity_hiding": False},
        {"grievance_id": "G-H3", "category_id": "C003", "department_id": "D002", "taluka_name": "Nanded", "locality": "Shivaji Nagar", "submitted_at": "2026-05-14", "status": "SUBMITTED", "is_sensitive": False, "identity_hiding": False},
    ]
    separate = [
        {"grievance_id": "G-S1", "category_id": "C003", "department_id": "D002", "taluka_name": "Nanded", "locality": "Shivaji Nagar", "submitted_at": "2026-06-01", "status": "SUBMITTED", "is_sensitive": False, "identity_hiding": False},
        {"grievance_id": "G-S2", "category_id": "C003", "department_id": "D002", "taluka_name": "Nanded", "locality": "Vazirabad", "submitted_at": "2026-06-02", "status": "SUBMITTED", "is_sensitive": False, "identity_hiding": False},
        {"grievance_id": "G-S3", "category_id": "C003", "department_id": "D002", "taluka_name": "Nanded", "locality": "Cidco", "submitted_at": "2026-06-03", "status": "SUBMITTED", "is_sensitive": False, "identity_hiding": False},
    ]
    for label, dataset in [
        ("5 reports, same leak", single),
        ("3 separate leaks + road repair", hotspot),
        ("3 unrelated localities", separate),
    ]:
        res = analyze_recurring_hotspots(dataset)
        print(f"- {label}: {res.classification} (episodes={len(res.episodes)}, cross_cat={len(res.cross_category_links)}, inspections={len(res.preventive_inspections)})")


def demo_c028_routine_resolution() -> None:
    print("\n=== C028 AUTOMATED ROUTINE RESOLUTION ===")
    for taluka in ("Nanded", "Hadgaon"):
        adapter = MockDepartmentTransferAdapter()
        orig = RoutineGrievanceRecord(
            grievance_id=f"GRV-PHYS-{taluka.upper()}",
            citizen_id="CIT-DEMO",
            category_id="C003",
            department_id="D001",
            taluka_name=taluka,
            status="SUBMITTED",
            title="Water pipeline leak",
        )
        c028 = RoutineGrievanceRecord(
            grievance_id=f"GRV-C028-{taluka.upper()}",
            citizen_id="CIT-DEMO",
            category_id="C028",
            department_id="D020",
            taluka_name=taluka,
            status="SUBMITTED",
            title="Wrong department routing",
        )
        adapter.seed_grievance(orig)
        adapter.seed_grievance(c028)
        service = C028RoutineResolutionService(adapter)
        out = service.process_routing_correction(
            c028_ticket=c028,
            original_grievance=orig,
            actor_citizen_id="CIT-DEMO",
            active_policy_version="V2",
        )
        print(
            f"- {taluka} (V2): {out.status.value} | transfer={out.transfer_executed} | "
            f"readback={out.readback_verified} | c028={out.c028_status} | "
            f"orig={out.original_grievance_status} ({out.original_department_before}->{out.original_department_after})"
        )


def main() -> None:
    demo_e03_burst_pipeline_and_loop()
    demo_e06_hotspots()
    demo_c028_routine_resolution()


if __name__ == "__main__":
    main()
