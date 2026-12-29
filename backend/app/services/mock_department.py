"""Internal idempotent mock department receiver (D16 / D24 / T28 / T43).

Keyed strictly by ``(work_order_id, event_id)``. Never resolves or contacts any
external URL, email, or webhook from ``department_directory.csv``.
Preserves independent child grievance statuses, notification fan-out, and
dispute isolation.
"""
from __future__ import annotations

import datetime
import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class WorkOrderEvent:
    """Incoming simulated department callback/event."""

    work_order_id: str
    event_id: str
    department_id: str
    event_type: str
    member_grievance_ids: tuple[str, ...]
    status_summary: str
    occurred_at_utc: str = field(
        default_factory=lambda: datetime.datetime.now(datetime.timezone.utc).isoformat()
    )

    def canonical_fingerprint(self) -> str:
        payload = json.dumps(
            {
                "work_order_id": self.work_order_id,
                "event_id": self.event_id,
                "department_id": self.department_id,
                "event_type": self.event_type,
                "member_grievance_ids": sorted(set(self.member_grievance_ids)),
                "status_summary": self.status_summary,
            },
            sort_keys=True,
        ).encode("utf-8")
        return hashlib.sha256(payload).hexdigest()


@dataclass(frozen=True)
class NotificationRecord:
    """Individual simulated notification generated for one child grievance."""

    notification_id: str
    work_order_id: str
    event_id: str
    grievance_id: str
    event_type: str
    status_summary: str
    created_at_utc: str


@dataclass(frozen=True)
class EventReceipt:
    """Deterministic acknowledgement returned for both first delivery and replays."""

    work_order_id: str
    event_id: str
    duplicate_ignored: bool
    action_count: int
    notifications_created: int
    member_grievance_ids: tuple[str, ...]
    skipped_disputed_grievances: tuple[str, ...] = ()


class MockDepartmentReceiver:
    """In-memory idempotent internal receiver for local demos and replay testing."""

    def __init__(self) -> None:
        self._event_fingerprints: dict[tuple[str, str], str] = {}
        self._actions: list[dict[str, Any]] = []
        self._notifications: list[NotificationRecord] = []
        self._grievance_statuses: dict[str, str] = {}
        self._disputed_grievances: set[str] = set()

    @property
    def action_count(self) -> int:
        return len(self._actions)

    @property
    def notifications(self) -> tuple[NotificationRecord, ...]:
        return tuple(self._notifications)

    def get_grievance_status(self, grievance_id: str) -> str | None:
        return self._grievance_statuses.get(grievance_id)

    def is_disputed(self, grievance_id: str) -> bool:
        return grievance_id in self._disputed_grievances

    def receive_event(self, event: WorkOrderEvent) -> EventReceipt:
        """Process a work-order event exactly once per ``(work_order_id, event_id)``."""
        if not event.work_order_id.strip() or not event.event_id.strip():
            raise ValueError("work_order_id and event_id must be non-empty.")
        if not event.member_grievance_ids:
            raise ValueError("member_grievance_ids must contain at least one grievance ID.")

        key = (event.work_order_id.strip(), event.event_id.strip())
        fingerprint = event.canonical_fingerprint()
        unique_members = tuple(sorted(set(event.member_grievance_ids)))

        existing_fp = self._event_fingerprints.get(key)
        if existing_fp is not None:
            if existing_fp != fingerprint:
                raise ValueError(
                    f"Conflicting payload replayed for work_order_id={key[0]!r}, event_id={key[1]!r}."
                )
            return EventReceipt(
                work_order_id=key[0],
                event_id=key[1],
                duplicate_ignored=True,
                action_count=len(self._actions),
                notifications_created=0,
                member_grievance_ids=unique_members,
            )

        self._event_fingerprints[key] = fingerprint
        self._actions.append(
            {
                "work_order_id": key[0],
                "event_id": key[1],
                "department_id": event.department_id,
                "event_type": event.event_type,
                "member_grievance_ids": list(unique_members),
                "status_summary": event.status_summary,
                "occurred_at_utc": event.occurred_at_utc,
            }
        )

        created = 0
        skipped_disputed: list[str] = []
        is_group_resolution = event.event_type.strip().upper() == "RESOLVED"
        for gid in unique_members:
            # Never overwrite or send a stale group RESOLVED notice to a disputed/reopened child.
            if gid in self._disputed_grievances:
                if is_group_resolution:
                    skipped_disputed.append(gid)
                    continue
            else:
                self._grievance_statuses[gid] = event.event_type
            notif_id = hashlib.sha256(f"{key[0]}|{key[1]}|{gid}".encode("utf-8")).hexdigest()[:12]
            self._notifications.append(
                NotificationRecord(
                    notification_id=f"NTF-{notif_id.upper()}",
                    work_order_id=key[0],
                    event_id=key[1],
                    grievance_id=gid,
                    event_type=event.event_type,
                    status_summary=event.status_summary,
                    created_at_utc=event.occurred_at_utc,
                )
            )
            created += 1

        return EventReceipt(
            work_order_id=key[0],
            event_id=key[1],
            duplicate_ignored=False,
            action_count=len(self._actions),
            notifications_created=created,
            member_grievance_ids=unique_members,
            skipped_disputed_grievances=tuple(skipped_disputed),
        )

    def dispute_child(self, grievance_id: str, *, reopened_status: str = "REOPENED") -> None:
        """Reopen one child grievance without altering any sibling's status (T43)."""
        if grievance_id not in self._grievance_statuses:
            raise KeyError(f"Unknown grievance_id: {grievance_id!r}")
        self._disputed_grievances.add(grievance_id)
        self._grievance_statuses[grievance_id] = reopened_status

    def get_notifications_for(self, grievance_id: str) -> list[NotificationRecord]:
        return [n for n in self._notifications if n.grievance_id == grievance_id]

    def reset_for_tests(self) -> None:
        self._event_fingerprints.clear()
        self._actions.clear()
        self._notifications.clear()
        self._grievance_statuses.clear()
        self._disputed_grievances.clear()
