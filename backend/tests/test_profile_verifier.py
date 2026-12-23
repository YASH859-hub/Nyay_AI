import io

import pytest

from backend.app.schemas.identity import PreferredLanguage
from backend.app.schemas.profile import CitizenProfileResponse
import scripts.verify_profiles as verify_profiles_module
from scripts.verify_profiles import (
    DOCKER_MANDATORY_CHECKS,
    HOSTED_MANDATORY_CHECKS,
    OFFLINE_MANDATORY_CHECKS,
    VerificationResults,
    verify_profiles,
)


def test_profile_verifier_rejects_missing_skipped_and_failed_checks():
    results = VerificationResults(OFFLINE_MANDATORY_CHECKS)
    for check in OFFLINE_MANDATORY_CHECKS:
        results.record(check, True)
    assert results.complete()

    results.record("profile_citizen_only_403", None)
    assert not results.complete()

    results.record("profile_citizen_only_403", False)
    assert not results.complete()


def test_profile_verifier_docker_and_hosted_require_their_own_registries():
    results = VerificationResults(DOCKER_MANDATORY_CHECKS)
    for check in OFFLINE_MANDATORY_CHECKS:
        results.record(check, True)
    assert not results.complete()

    hosted_results = VerificationResults(HOSTED_MANDATORY_CHECKS)
    hosted_results.record("hosted_opt_in_verified", True)
    assert not hosted_results.complete()


def test_verify_profiles_offline_passes():
    buf = io.StringIO()
    exit_code = verify_profiles(mode="offline", output=buf)
    text = buf.getvalue()
    assert exit_code == 0
    assert "10/10" in text
    assert "FINAL RESULT: PASS" in text


def test_fault_injection_bad_completion_or_exception_fails_verifier(monkeypatch):
    # Deliberately corrupt completion calculation -> mandatory check fails with exit 1
    monkeypatch.setattr(
        verify_profiles_module,
        "compute_missing_profile_fields",
        lambda **_k: (),
    )
    buf = io.StringIO()
    exit_code = verify_profiles(mode="offline", output=buf)
    out = buf.getvalue()
    assert exit_code == 1
    assert f"{'profile_completion_logic':<40} FAIL" in out
    assert "FINAL RESULT: FAIL" in out
    monkeypatch.undo()

    # Deliberately inject exception -> sanitized stage_error + exit 1
    def _boom(*_a, **_k):
        raise RuntimeError("CANARY_UNEXPECTED_ERROR")

    monkeypatch.setattr(verify_profiles_module, "_run_offline_checks", _boom)
    buf_err = io.StringIO()
    err_code = verify_profiles(mode="offline", output=buf_err)
    err_text = buf_err.getvalue()
    assert err_code == 1
    assert "CANARY_UNEXPECTED_ERROR" not in err_text
    assert "RuntimeError" in err_text
    assert "FINAL RESULT: FAIL" in err_text


def test_hosted_mode_preserves_prior_connection_pass_on_later_failure(monkeypatch):
    results = VerificationResults(HOSTED_MANDATORY_CHECKS)
    results.record("hosted_opt_in_verified", True)
    results.record("hosted_db_connection", True)
    results.record("hosted_read_only_transaction", False)
    assert results.checks["hosted_db_connection"] is True
    assert not results.complete()
