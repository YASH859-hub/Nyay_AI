from __future__ import annotations

import io
import os
import pytest

from scripts.verify_grievance_feedback import (
    DOCKER_MANDATORY_CHECKS,
    HOSTED_MANDATORY_CHECKS,
    OFFLINE_MANDATORY_CHECKS,
    VerificationResults,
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
