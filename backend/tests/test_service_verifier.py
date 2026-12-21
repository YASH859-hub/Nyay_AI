from scripts.verify_services import (
    MANDATORY_CHECKS,
    VerificationResults,
    _read_only_statements,
    _report_excludes,
    _safe_report,
)


def test_service_verifier_skipped_or_failed_checks_cannot_pass():
    results = VerificationResults()
    for check in MANDATORY_CHECKS:
        results.record(check, True)
    assert results.complete()
    results.record("database_read_only", None)
    assert not results.complete()
    results.record("database_read_only", False)
    assert not results.complete()


def test_service_verifier_statement_guard_and_redaction():
    assert _read_only_statements(["SELECT 1", "SET TRANSACTION READ ONLY", "SHOW transaction_read_only"])
    assert not _read_only_statements(["UPDATE app.talukas SET name = 'x'"])
    forbidden = ("postgresql://CANARY:CANARY_PASSWORD@db.invalid/nyay", "CANARY_PASSWORD")
    safe = _safe_report("credential=postgresql://CANARY:CANARY_PASSWORD@db.invalid/nyay", forbidden)
    assert _report_excludes(safe, forbidden)
