from scripts.verify_identity import (
    MANDATORY_CHECKS,
    VerificationResults,
    aggregate_check_status,
    redact_sensitive_text,
    sanitized_exception_diagnostic,
)

from backend.tests.identity_db_support import (
    verifier_output_failed_check,
    verifier_output_is_healthy,
)


def test_missing_mandatory_checks_cannot_pass():
    results = VerificationResults()
    for name in MANDATORY_CHECKS:
        results.record(name, True)
    assert results.complete()
    results.record("profiles_table", None)
    assert not results.complete()


def test_failed_mandatory_checks_cannot_pass():
    results = VerificationResults()
    for name in MANDATORY_CHECKS:
        results.record(name, True)
    results.record("profiles_rls", False)
    assert not results.complete()


def test_identity_verifier_exports_central_registry():
    assert "profiles_table" in MANDATORY_CHECKS
    assert "memberships_table" in MANDATORY_CHECKS
    assert "profile_provisioning_trigger" in MANDATORY_CHECKS
    assert "restricted_client_privileges" in MANDATORY_CHECKS


def test_grouped_check_aggregation_distinguishes_skip_from_fail():
    assert aggregate_check_status([True, True]) is True
    assert aggregate_check_status([True, None]) is None
    assert aggregate_check_status([True, False]) is False


def test_sanitized_diagnostics_include_stage_and_sqlstate():
    class Orig:
        pgcode = "42703"

    class ProgrammingError(Exception):
        orig = Orig()

    diagnostic = sanitized_exception_diagnostic(
        "server_default_inspection",
        ProgrammingError(),
    )
    assert "server_default_inspection" in diagnostic
    assert "ProgrammingError" in diagnostic
    assert "42703" in diagnostic
    assert "postgresql://" not in diagnostic


def test_connection_success_survives_later_catalog_failure():
    results = VerificationResults()
    results.record("database_connection", True)
    results.record("database_read_only", True)
    results.record("profiles_table", False)
    assert results.checks["database_connection"] is True
    assert results.checks["database_read_only"] is True
    assert not results.complete()


def test_credentials_and_identity_canaries_are_redacted():
    assert redact_sensitive_text("postgresql://user:password@example") == "[REDACTED]"
    assert redact_sensitive_text("aadhaar=1234") == "[REDACTED]"
    assert redact_sensitive_text("display_name=Citizen") == "display_name=Citizen"


def test_negative_output_parser_requires_exact_failed_label():
    output = """
Profile timestamp trigger           PASS
FINAL RESULT                        FAIL
"""
    assert not verifier_output_failed_check(
        output,
        "Profile timestamp trigger",
    )


def test_healthy_output_parser_requires_all_pass():
    output = """
Profile timestamp trigger           PASS
FINAL RESULT                        PASS
"""
    assert verifier_output_is_healthy(output)
    assert not verifier_output_is_healthy(output.replace(
        "Profile timestamp trigger           PASS",
        "Profile timestamp trigger           SKIPPED",
    ))
