from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
import uuid

import pytest

from backend.app.automation.sla_monitor import ScheduledSlaMonitor
from backend.app.models.notification import NotificationDelivery, NotificationOutbox
from backend.app.repositories.notification import ActiveSlaGrievanceCandidate


class _FakeSlaState:
    def __init__(self, candidates: list[ActiveSlaGrievanceCandidate], *, fail_claim: bool = False) -> None:
        self.candidates = candidates
        self.claims: set[tuple[str, str, str]] = set()
        self.outbox: dict[str, NotificationOutbox] = {}
        self.deliveries: list[NotificationDelivery] = []
        self.fail_claim = fail_claim


class _FakeSlaSession:
    def __init__(self, state: _FakeSlaState) -> None:
        self._state = state
        self._staged_outbox: dict[str, NotificationOutbox] = {}
        self._staged_deliveries: list[NotificationDelivery] = []
        self._staged_claims: set[tuple[str, str, str]] = set()
        self._savepoints: list[tuple[dict[str, NotificationOutbox], list[NotificationDelivery], set[tuple[str, str, str]]]] = []

    def begin_nested(self):
        session = self
        session._savepoints.append(
            (dict(session._staged_outbox), list(session._staged_deliveries), set(session._staged_claims))
        )

        class _Sp:
            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                if exc_type is not None:
                    self.rollback()

            def rollback(self):
                ob, dlvs, cls = session._savepoints.pop()
                session._staged_outbox = ob
                session._staged_deliveries = dlvs
                session._staged_claims = cls

            def commit(self):
                session._savepoints.pop()

        return _Sp()

    def commit(self) -> None:
        self._state.outbox.update(self._staged_outbox)
        self._state.deliveries.extend(self._staged_deliveries)
        self._state.claims.update(self._staged_claims)

    def rollback(self) -> None:
        self._staged_outbox.clear()
        self._staged_deliveries.clear()
        self._staged_claims.clear()

    def close(self) -> None:
        return None


def _install_fake_sla_repos(monkeypatch: Any, state: _FakeSlaState) -> None:
    class _FakeRepo:
        def __init__(self, session: _FakeSlaSession) -> None:
            self._s = session
            self._listed = False

        def list_active_grievances_for_sla(self, *, limit: int = 50, after_id=None):
            if after_id is not None:
                return []
            return list(state.candidates)

        def get_outbox_by_action_key(self, ak: str):
            return state.outbox.get(ak) or self._s._staged_outbox.get(ak)

        def create_outbox_with_deliveries(self, *, outbox, deliveries):
            ak = outbox.action_key
            existing = self.get_outbox_by_action_key(ak)
            if existing is not None:
                return existing, [], False
            self._s._staged_outbox[ak] = outbox
            self._s._staged_deliveries.extend(deliveries)
            return outbox, list(deliveries), True

        def insert_sla_claim_if_absent(self, *, grievance_id, deadline_at, threshold, outbox_id, claimed_at):
            if state.fail_claim:
                raise RuntimeError("claim DB constraint error")
            key = (str(grievance_id), deadline_at.isoformat(), threshold)
            if key in state.claims or key in self._s._staged_claims:
                return False
            self._s._staged_claims.add(key)
            return True

    monkeypatch.setattr("backend.app.automation.sla_monitor.NotificationRepository", _FakeRepo)
    monkeypatch.setattr("backend.app.services.notification_outbox.NotificationRepository", _FakeRepo)


def test_sla_monitor_thresholds_exclusions_dedup_reopen_and_atomic_rollback(monkeypatch: Any) -> None:
    now = datetime(2026, 4, 20, 12, 0, tzinfo=UTC)

    g_safe = uuid.uuid4()
    g_warn = uuid.uuid4()
    g_over = uuid.uuid4()
    g_closed = uuid.uuid4()
    g_reopened = uuid.uuid4()

    candidates = [
        # On track (>24h remaining) -> Alert.NONE
        ActiveSlaGrievanceCandidate(g_safe, "D001", now - timedelta(hours=10), 5, now + timedelta(days=4), "SUBMITTED", False, False),
        # Within 24h warning window -> Alert.WARNING
        ActiveSlaGrievanceCandidate(g_warn, "D001", now - timedelta(days=2, hours=10), 3, now + timedelta(hours=14), "ASSIGNED", False, False),
        # Past deadline -> Alert.OVERDUE
        ActiveSlaGrievanceCandidate(g_over, "D002", now - timedelta(days=4), 3, now - timedelta(days=1), "IN_PROGRESS", True, True),
        # Closed -> excluded
        ActiveSlaGrievanceCandidate(g_closed, "D001", now - timedelta(days=5), 3, now - timedelta(days=2), "CLOSED", False, False),
        # Reopened still approaching/past deadline -> evaluated cleanly
        ActiveSlaGrievanceCandidate(g_reopened, "D003", now - timedelta(days=3, hours=2), 3, now - timedelta(hours=2), "REOPENED", False, False),
    ]
    state = _FakeSlaState(candidates)
    _install_fake_sla_repos(monkeypatch, state)

    monitor = ScheduledSlaMonitor(
        lambda: _FakeSlaSession(state),  # type: ignore[return-value]
        clock=lambda: now,
        enabled=True,
    )

    s1 = monitor.run_once()
    assert s1.scanned == 5
    assert s1.skipped_ineligible == 1  # g_closed
    assert s1.claims_created == 3  # g_warn (warning), g_over (overdue), g_reopened (overdue)
    assert s1.outbox_enqueued == 3
    assert len(state.outbox) == 3
    assert all(o.recipient_alias == "supervisor-demo" and o.template == "sla_warning" for o in state.outbox.values())

    # Second run / second worker at same threshold -> zero duplicate claims or outbox rows
    s2 = monitor.run_once()
    assert s2.claims_created == 0
    assert s2.skipped_duplicates == 3
    assert len(state.outbox) == 3

    # Atomic rollback test: failing claim leaves ZERO orphaned outbox/deliveries
    state_err = _FakeSlaState(
        [ActiveSlaGrievanceCandidate(uuid.uuid4(), "D001", now - timedelta(days=3), 3, now, "SUBMITTED", False, False)],
        fail_claim=True,
    )
    _install_fake_sla_repos(monkeypatch, state_err)
    mon_err = ScheduledSlaMonitor(lambda: _FakeSlaSession(state_err), clock=lambda: now, enabled=True)  # type: ignore[return-value]
    with pytest.raises(RuntimeError):
        mon_err.run_once()
    assert len(state_err.outbox) == 0
    assert len(state_err.deliveries) == 0
    assert len(state_err.claims) == 0
