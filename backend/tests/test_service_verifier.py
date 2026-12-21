from scripts.verify_services import (
    MANDATORY_CHECKS,
    VerificationResults,
    _read_only_statements,
    _report_excludes,
    _safe_report,
    _independent_metrics_match,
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


def test_independent_metrics_reject_zero_and_incorrect_results():
    expected = {
        "total": 800,
        "completed": 496,
        "incomplete": 304,
        "average_duration": 14,
        "median_duration": 12,
        "minimum_duration": 1,
        "maximum_duration": 50,
    }
    from types import SimpleNamespace
    incorrect = SimpleNamespace(
        total_cases=800,
        completed_cases=496,
        incomplete_cases=304,
        average_resolution_days=14,
        median_resolution_days=12,
        minimum_resolution_days=1,
        maximum_resolution_days=50,
    )
    assert _independent_metrics_match(incorrect, expected)
    incorrect.average_resolution_days = 0
    assert not _independent_metrics_match(incorrect, expected)
