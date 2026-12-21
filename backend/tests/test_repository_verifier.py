from scripts.verify_repositories import (
    MANDATORY_CHECKS,
    VerificationResults,
    _read_only_statements,
    _report_excludes,
    _safe_report,
)


def test_missing_or_skipped_mandatory_check_cannot_pass():
    results = VerificationResults()
    for check in MANDATORY_CHECKS:
        results.record(check, True)

    assert results.complete()
    results.record("database_read_only", None)
    assert not results.complete()
    results.record("database_read_only", False)
    assert not results.complete()


def test_report_redacts_synthetic_credentials_and_sensitive_canaries():
    credential = "postgresql://CANARY_USER:CANARY_PASSWORD@db.invalid/nyay"
    sensitive_text = "CANARY_COMPLAINT_TEXT"
    report = f"connection={credential}; evidence={sensitive_text}"
    safe = _safe_report(report, (credential, "CANARY_USER", "CANARY_PASSWORD", sensitive_text))

    assert _report_excludes(
        safe,
        (credential, "CANARY_USER", "CANARY_PASSWORD", sensitive_text),
    )
    assert "[REDACTED]" in safe


def test_verification_statement_guard_rejects_mutations_and_ddl():
    assert _read_only_statements(["SELECT 1", "SET TRANSACTION READ ONLY", "SHOW transaction_read_only"])
    assert not _read_only_statements(["SELECT 1", "UPDATE app.department_directory SET is_real_contact = true"])
    assert not _read_only_statements(["CREATE INDEX unsafe_index ON app.talukas (name)"])
    assert not _read_only_statements(
        ["WITH changed AS (DELETE FROM app.talukas RETURNING name) SELECT name FROM changed"]
    )
    assert not _read_only_statements(["SELECT 1; UPDATE app.talukas SET name = 'x'"])

