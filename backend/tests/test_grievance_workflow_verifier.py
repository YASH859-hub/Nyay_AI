from __future__ import annotations

import io
import pytest

from scripts.verify_grievance_workflow import (
    DOCKER_MANDATORY_CHECKS,
    HOSTED_MANDATORY_CHECKS,
    OFFLINE_MANDATORY_CHECKS,
    VerificationResults,
    run_verification,
)


def test_workflow_verifier_offline_mode_passes_14_of_14():
    buf = io.StringIO()
    exit_code = run_verification(mode="offline", output=buf)
    rendered = buf.getvalue()
    assert exit_code == 0, rendered
    assert f"Mandatory checks passed: {len(OFFLINE_MANDATORY_CHECKS)}/{len(OFFLINE_MANDATORY_CHECKS)}" in rendered
    assert "Mandatory checks failed: 0" in rendered
    assert "Mandatory checks skipped: 0" in rendered
    assert "FINAL RESULT: PASS" in rendered


def test_workflow_verifier_registries_and_fail_closed_gates(monkeypatch):
    assert OFFLINE_MANDATORY_CHECKS.issubset(DOCKER_MANDATORY_CHECKS)
    assert len(OFFLINE_MANDATORY_CHECKS) == 14
    assert len(DOCKER_MANDATORY_CHECKS) == 25
    assert len(HOSTED_MANDATORY_CHECKS) == 8

    # Any skipped or failed check fails closed
    res = VerificationResults(OFFLINE_MANDATORY_CHECKS)
    for idx, name in enumerate(sorted(OFFLINE_MANDATORY_CHECKS)):
        if idx > 0:
            res.record(name, True)
    passed, failed, skipped = res.summary_counts()
    assert passed == 13
    assert failed == 0
    assert skipped == 1

    # Hosted mode fails without explicit RUN_HOSTED_WORKFLOW_VERIFICATION=true
    monkeypatch.delenv("RUN_HOSTED_WORKFLOW_VERIFICATION", raising=False)
    buf = io.StringIO()
    assert run_verification(mode="hosted", output=buf) == 1

    # Docker mode fails without TEST_DISPOSABLE_MUTATION=true
    monkeypatch.delenv("TEST_DISPOSABLE_MUTATION", raising=False)
    buf_docker = io.StringIO()
    assert run_verification(mode="docker", output=buf_docker) == 1
