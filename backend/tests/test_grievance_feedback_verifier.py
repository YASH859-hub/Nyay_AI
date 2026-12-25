from __future__ import annotations

import io
import os
import pytest

from scripts.verify_grievance_feedback import (
    DOCKER_MANDATORY_CHECKS,
    HOSTED_MANDATORY_CHECKS,
    OFFLINE_MANDATORY_CHECKS,
    VerificationResults,
    _probe_feedback_immutability_trigger,
    verify_grievance_feedback,
)


def test_feedback_verifier_offline_passes_14_of_14():
    buf = io.StringIO()
    code = verify_grievance_feedback(mode="offline", output=buf)
    text = buf.getvalue()
    assert code == 0, text
    assert "Mandatory checks passed: 14/14" in text
    assert "Mandatory checks failed: 0" in text
    assert "Mandatory checks skipped: 0" in text
    assert "FINAL RESULT: PASS" in text


def test_feedback_verifier_registries_and_fail_closed_gates(monkeypatch):
    assert len(OFFLINE_MANDATORY_CHECKS) == 14
    assert len(DOCKER_MANDATORY_CHECKS) == 25
    assert len(HOSTED_MANDATORY_CHECKS) == 8

    res = VerificationResults(OFFLINE_MANDATORY_CHECKS)
    assert not res.all_passed  # skipped != pass
    for name in OFFLINE_MANDATORY_CHECKS:
        res.record(name, True)
    assert res.all_passed
    res.record("feedback_idempotency_and_replay", False)
    assert not res.all_passed

    monkeypatch.delenv("RUN_HOSTED_FEEDBACK_VERIFICATION", raising=False)
    buf = io.StringIO()
    assert verify_grievance_feedback(mode="hosted", output=buf) == 1
    assert "FINAL RESULT: FAIL" in buf.getvalue()

    with pytest.raises(ValueError):
        verify_grievance_feedback(mode="invalid-mode")


def test_probe_feedback_immutability_trigger_rejects_false_positives():
    import uuid
    from types import SimpleNamespace
    from sqlalchemy.exc import DBAPIError

    fb_id = uuid.uuid4()

    class _FakeRes:
        def __init__(self, val):
            self._val = val

        def scalar_one_or_none(self):
            return self._val

    class _FakeTx:
        def __init__(self):
            self.rolled_back = False

        def rollback(self):
            self.rolled_back = True

    class _FakeConn:
        def __init__(self, mode: str, tx: _FakeTx):
            self._mode = mode
            self._tx = tx

        def begin(self):
            return self._tx

        def execute(self, stmt, _params=None):
            sql = str(stmt)
            if "SELECT id FROM app.grievance_feedback" in sql:
                return _FakeRes(None if self._mode == "missing_row" else fb_id)
            if self._mode == "no_exception":
                return _FakeRes(1)
            if self._mode == "check_violation":
                orig = SimpleNamespace(sqlstate="23514", diag=SimpleNamespace(message_primary="violates check constraint"))
                raise DBAPIError("UPDATE", {}, orig)
            if self._mode == "wrong_msg":
                orig = SimpleNamespace(sqlstate="P0001", diag=SimpleNamespace(message_primary="unrelated trigger"))
                raise DBAPIError("UPDATE", {}, orig)
            if self._mode == "ok":
                orig = SimpleNamespace(
                    sqlstate="P0001",
                    diag=SimpleNamespace(message_primary="Feedback history table app.grievance_feedback is immutable for UPDATE"),
                )
                raise DBAPIError("UPDATE", {}, orig)
            raise RuntimeError("boom")

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    class _FakeEngine:
        def __init__(self, mode: str):
            self.mode = mode
            self.tx = _FakeTx()

        def connect(self):
            return _FakeConn(self.mode, self.tx)

    eng_ok = _FakeEngine("ok")
    ok, diag = _probe_feedback_immutability_trigger(eng_ok, fb_id)
    assert ok is True and diag is None and eng_ok.tx.rolled_back is True

    for mode, expected_diag in (
        ("missing_row", "target_feedback_row_missing"),
        ("no_exception", "immutability_trigger_did_not_block_update"),
        ("check_violation", "unexpected_trigger_sqlstate:23514"),
        ("wrong_msg", "unexpected_trigger_message"),
        ("boom", "trigger_probe_error"),
    ):
        eng = _FakeEngine(mode)
        bad_ok, bad_diag = _probe_feedback_immutability_trigger(eng, fb_id)
        assert bad_ok is False
        assert bad_diag is not None and expected_diag in bad_diag
        assert eng.tx.rolled_back is True
