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


def test_notification_repository_insert_sla_claim_uses_returning_not_rowcount() -> None:
    """FIX-12: INSERT ... ON CONFLICT DO NOTHING must detect claims via RETURNING id."""
    from sqlalchemy.dialects import postgresql
    from sqlalchemy.exc import SQLAlchemyError

    from backend.app.repositories.notification import NotificationRepository

    executed_stmts: list[Any] = []
    flush_calls = 0
    commit_calls = 0

    class _FakeScalarResult:
        def __init__(self, scalar_val: uuid.UUID | None, rowcount: int) -> None:
            self._scalar = scalar_val
            self.rowcount = rowcount

        def scalar_one_or_none(self) -> uuid.UUID | None:
            return self._scalar

    class _FakeSession:
        def __init__(self, result_factory) -> None:
            self._result_factory = result_factory

        def flush(self) -> None:
            nonlocal flush_calls
            flush_calls += 1

        def commit(self) -> None:
            nonlocal commit_calls
            commit_calls += 1

        def execute(self, stmt: Any):
            executed_stmts.append(stmt)
            return self._result_factory()

    claim_id = uuid.uuid4()
    gid = uuid.uuid4()
    oid = uuid.uuid4()
    deadline = datetime(2026, 4, 25, 10, 0, tzinfo=UTC)
    now = datetime(2026, 4, 24, 18, 0, tzinfo=UTC)

    # 1. Returned UUID with unavailable/negative rowcount still reports True
    for fake_rc in (0, -1):
        repo_ok = NotificationRepository(
            _FakeSession(lambda rc=fake_rc: _FakeScalarResult(claim_id, rowcount=rc))  # type: ignore[arg-type]
        )
        assert (
            repo_ok.insert_sla_claim_if_absent(
                grievance_id=gid,
                deadline_at=deadline,
                threshold="warning",
                outbox_id=oid,
                claimed_at=now,
            )
            is True
        )

    # 2. Conflict (None returned) even with unexpected positive/zero rowcount reports False
    for fake_rc in (1, 0, -1):
        repo_dup = NotificationRepository(
            _FakeSession(lambda rc=fake_rc: _FakeScalarResult(None, rowcount=rc))  # type: ignore[arg-type]
        )
        assert (
            repo_dup.insert_sla_claim_if_absent(
                grievance_id=gid,
                deadline_at=deadline,
                threshold="warning",
                outbox_id=oid,
                claimed_at=now,
            )
            is False
        )

    # Never commits independently; always flushes parent rows cleanly
    assert commit_calls == 0
    assert flush_calls == 5

    # Verify compiled SQL includes PG ON CONFLICT + unique constraint + RETURNING id
    compiled = str(executed_stmts[0].compile(dialect=postgresql.dialect()))
    assert "ON CONFLICT ON CONSTRAINT sla_alert_claims_unique_key DO NOTHING" in compiled
    assert "RETURNING app.sla_alert_claims.id" in compiled

    # Unexpected SQLAlchemy exception propagates rather than being treated as a duplicate
    def _raise_db_err():
        raise SQLAlchemyError("db connection lost")

    repo_err = NotificationRepository(_FakeSession(_raise_db_err))  # type: ignore[arg-type]
    with pytest.raises(SQLAlchemyError):
        repo_err.insert_sla_claim_if_absent(
            grievance_id=gid,
            deadline_at=deadline,
            threshold="warning",
            outbox_id=oid,
            claimed_at=now,
        )


def test_sla_monitor_atomic_rollback_on_outbox_midflight_conflict_and_exception(monkeypatch: Any) -> None:
    """H4 offline: verify zero orphan claims/outbox on outbox failure, mid-flight failure, conflict, or DB error."""
    from sqlalchemy.exc import SQLAlchemyError

    now = datetime(2026, 4, 20, 12, 0, tzinfo=UTC)
    cand = ActiveSlaGrievanceCandidate(
        uuid.uuid4(), "D001", now - timedelta(days=3), 3, now, "SUBMITTED", False, False
    )

    for mode in ("outbox_fail", "mid_fail", "claim_db_error", "conflict_dup"):
        state = _FakeSlaState([cand])

        class _FaultRepo:
            def __init__(self, session: _FakeSlaSession) -> None:
                self._s = session

            def list_active_grievances_for_sla(self, *, limit: int = 50, after_id=None):
                return [] if after_id is not None else [cand]

            def get_outbox_by_action_key(self, ak: str):
                return state.outbox.get(ak) or self._s._staged_outbox.get(ak)

            def create_outbox_with_deliveries(self, *, outbox, deliveries):
                if mode == "outbox_fail":
                    raise RuntimeError("outbox flush failed")
                self._s._staged_outbox[outbox.action_key] = outbox
                self._s._staged_deliveries.extend(deliveries)
                if mode == "mid_fail":
                    raise RuntimeError("mid-flight crash after outbox insert")
                return outbox, list(deliveries), True

            def insert_sla_claim_if_absent(self, *, grievance_id, deadline_at, threshold, outbox_id, claimed_at):
                if mode == "claim_db_error":
                    raise SQLAlchemyError("unexpected claim failure")
                if mode == "conflict_dup":
                    return False
                key = (str(grievance_id), deadline_at.isoformat(), threshold)
                self._s._staged_claims.add(key)
                return True

        monkeypatch.setattr("backend.app.automation.sla_monitor.NotificationRepository", _FaultRepo)
        monkeypatch.setattr("backend.app.services.notification_outbox.NotificationRepository", _FaultRepo)
        mon = ScheduledSlaMonitor(lambda s=state: _FakeSlaSession(s), clock=lambda: now, enabled=True)  # type: ignore[arg-type]

        if mode == "conflict_dup":
            summary = mon.run_once()
            assert summary.claims_created == 0
            assert summary.skipped_duplicates == 1
        else:
            with pytest.raises((RuntimeError, SQLAlchemyError)):
                mon.run_once()
        assert len(state.outbox) == 0
        assert len(state.deliveries) == 0
        assert len(state.claims) == 0

    # Subsequent clean execution on unchanged state succeeds cleanly
    clean_state = _FakeSlaState([cand])
    _install_fake_sla_repos(monkeypatch, clean_state)
    ok_summary = ScheduledSlaMonitor(lambda: _FakeSlaSession(clean_state), clock=lambda: now, enabled=True).run_once()  # type: ignore[return-value]
    assert ok_summary.claims_created == 1
    assert ok_summary.outbox_enqueued == 1
    assert len(clean_state.claims) == 1
    assert len(clean_state.outbox) == 1
