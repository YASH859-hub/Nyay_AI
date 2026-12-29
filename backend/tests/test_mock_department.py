"""Offline CI-safe unit tests for D16 / D24 mock department receiver (T28 / T43)."""
from __future__ import annotations

import pytest

from backend.app.services.mock_department import MockDepartmentReceiver, WorkOrderEvent


def test_d16_t28_replay_executes_exactly_once():
    receiver = MockDepartmentReceiver()
    event = WorkOrderEvent(
        work_order_id="WO-001",
        event_id="EVT-101",
        department_id="D015",
        event_type="IN_PROGRESS",
        member_grievance_ids=("GRV-1",),
        status_summary="Field inspection started.",
    )

    first = receiver.receive_event(event)
    replay = receiver.receive_event(event)

    assert first.duplicate_ignored is False
    assert first.notifications_created == 1
    assert replay.duplicate_ignored is True
    assert replay.notifications_created == 0
    assert receiver.action_count == 1
    assert len(receiver.notifications) == 1


def test_conflicting_replay_raises_value_error():
    receiver = MockDepartmentReceiver()
    event = WorkOrderEvent(
        work_order_id="WO-002",
        event_id="EVT-202",
        department_id="D015",
        event_type="IN_PROGRESS",
        member_grievance_ids=("GRV-1",),
        status_summary="Started.",
    )
    receiver.receive_event(event)

    conflicting = WorkOrderEvent(
        work_order_id="WO-002",
        event_id="EVT-202",
        department_id="D015",
        event_type="RESOLVED",
        member_grievance_ids=("GRV-1",),
        status_summary="Tampered replay.",
    )
    with pytest.raises(ValueError, match="Conflicting payload"):
        receiver.receive_event(conflicting)


def test_d24_t43_group_fanout_and_individual_dispute_isolation():
    receiver = MockDepartmentReceiver()
    event = WorkOrderEvent(
        work_order_id="WO-GRP-1",
        event_id="EVT-301",
        department_id="D015",
        event_type="RESOLVED",
        member_grievance_ids=("GRV-A", "GRV-B", "GRV-C"),
        status_summary="Ration shop restocked.",
    )
    receipt = receiver.receive_event(event)
    assert receipt.notifications_created == 3
    for gid in ("GRV-A", "GRV-B", "GRV-C"):
        assert receiver.get_grievance_status(gid) == "RESOLVED"
        assert len(receiver.get_notifications_for(gid)) == 1

    # Citizen B disputes their resolution; A and C stay RESOLVED.
    receiver.dispute_child("GRV-B")
    assert receiver.get_grievance_status("GRV-B") == "REOPENED"
    assert receiver.is_disputed("GRV-B") is True
    assert receiver.get_grievance_status("GRV-A") == "RESOLVED"
    assert receiver.get_grievance_status("GRV-C") == "RESOLVED"
    assert receiver.is_disputed("GRV-A") is False
    assert receiver.is_disputed("GRV-C") is False

    # A later stale group RESOLVED event must NOT notify or overwrite disputed child GRV-B.
    stale_evt = WorkOrderEvent(
        work_order_id="WO-GRP-1",
        event_id="EVT-302",
        department_id="D015",
        event_type="RESOLVED",
        member_grievance_ids=("GRV-A", "GRV-B", "GRV-C"),
        status_summary="Delayed duplicate resolution notice.",
    )
    stale_receipt = receiver.receive_event(stale_evt)
    assert stale_receipt.notifications_created == 2
    assert stale_receipt.skipped_disputed_grievances == ("GRV-B",)
    assert receiver.get_grievance_status("GRV-B") == "REOPENED"
    assert len(receiver.get_notifications_for("GRV-B")) == 1
    assert len(receiver.get_notifications_for("GRV-A")) == 2
