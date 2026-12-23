from __future__ import annotations

import pytest
from types import SimpleNamespace

import scripts.verify_embeddings as verifier

from backend.tests.vector_db_support import (
    vector_verifier_output_failed_check,
    vector_verifier_output_is_healthy,
)
from scripts.verify_embeddings import (
    MANDATORY_CHECKS,
    VerificationResults,
    redact_sensitive_text,
    redact_vector_payload,
    sanitized_exception_diagnostic,
)


def _all_passing_results() -> VerificationResults:
    results = VerificationResults()
    for name in MANDATORY_CHECKS:
        results.record(name, True)
    return results


@pytest.mark.parametrize(
    "fault_check",
    [
        "pgvector_installed",
        "embedding_dimensions",
        "content_hash_constraint",
        "composite_uniqueness",
        "row_level_security",
        "anonymous_access_restricted",
        "authenticated_access_restricted",
        "effective_column_privileges",
        "required_indexes",
    ],
)
def test_failing_mandatory_check_prevents_pass(fault_check):
    results = _all_passing_results()
    assert results.complete() is True
    results.record(fault_check, False)
    assert results.complete() is False


@pytest.mark.parametrize("skipped_check", sorted(MANDATORY_CHECKS))
def test_missing_or_skipped_mandatory_check_cannot_pass(skipped_check):
    results = _all_passing_results()
    results.record(skipped_check, None)
    assert results.complete() is False


def test_connection_success_is_preserved_after_later_check_failure():
    results = VerificationResults()
    results.record("database_connection", True)
    results.record("database_read_only", True)
    results.record("embedding_table", False)
    assert results.checks["database_connection"] is True
    assert results.checks["database_read_only"] is True
    assert results.complete() is False


def test_sanitized_exception_diagnostic_excludes_credentials_and_vectors():
    class Orig:
        pgcode = "42P01"

    class ProgrammingError(Exception):
        orig = Orig()

    diag = sanitized_exception_diagnostic(
        "vector_environment_inspection",
        ProgrammingError("postgresql://secret@host [1.0, 2.0, 3.0]"),
    )
    assert "vector_environment_inspection" in diag
    assert "ProgrammingError" in diag
    assert "42P01" in diag
    assert "postgresql://" not in diag
    assert "secret" not in diag
    assert "[1.0" not in diag
    assert "Required database relation is missing" in diag


def test_diagnostic_rejects_untrusted_sqlstate():
    class UnsafeOrigin:
        sqlstate = "42P01;secret"

    class UnsafeError(Exception):
        orig = UnsafeOrigin()

    diagnostic = sanitized_exception_diagnostic("vector_environment_inspection", UnsafeError())
    assert "secret" not in diagnostic
    assert "SQLSTATE" not in diagnostic


@pytest.mark.parametrize("connection_fails", [True, False])
def test_verifier_preserves_connection_result_and_closes_session(
    monkeypatch, capsys, connection_fails
):
    class FakeConnection:
        def execute(self, statement):
            value = "on" if str(statement) == "SHOW transaction_read_only" else 1
            return SimpleNamespace(scalar_one=lambda: value)

    class FakeSession:
        closed = False
        rolled_back = False

        def connection(self):
            if connection_fails:
                raise RuntimeError("synthetic private connection detail")
            return FakeConnection()

        def rollback(self):
            self.rolled_back = True

        def close(self):
            self.closed = True

    session = FakeSession()
    monkeypatch.setattr(verifier, "get_session_factory", lambda: lambda: session)
    monkeypatch.setattr(
        verifier, "get_engine", lambda: SimpleNamespace(pool=SimpleNamespace(checkedout=lambda: 0))
    )
    monkeypatch.setattr(verifier, "dispose_engine", lambda: None)
    monkeypatch.setattr(
        verifier,
        "verify_vector_environment",
        lambda *_args: (_ for _ in ()).throw(RuntimeError("synthetic private schema detail")),
    )

    assert verifier.verify_embeddings() == 1
    output = capsys.readouterr().out
    assert "Connection                          " + ("FAIL" if connection_fails else "PASS") in output
    assert "Read-only transaction               " + ("SKIPPED" if connection_fails else "PASS") in output
    assert "Mandatory checks passed             " + ("1/32" if connection_fails else "3/32") in output
    assert "synthetic private" not in output
    assert "Stage: " + ("physical_connection_acquired" if connection_fails else "vector_environment_inspection") in output
    assert session.closed and session.rolled_back


def test_verifier_output_parsers():
    healthy = """
Embedding table                     PASS
Infrastructure readiness            PASS
FINAL RESULT                        PASS
"""
    assert vector_verifier_output_is_healthy(healthy)

    skipped = healthy.replace("Embedding table                     PASS", "Embedding table                     SKIPPED")
    assert not vector_verifier_output_is_healthy(skipped)

    failed = """
Row Level Security                  FAIL
Infrastructure readiness            FAIL
FINAL RESULT                        FAIL
"""
    assert vector_verifier_output_failed_check(failed, "Row Level Security")
    assert not vector_verifier_output_failed_check(failed, "Embedding table")


def test_redaction_helpers():
    assert redact_sensitive_text("Bearer tok_123") == "[REDACTED]"
    assert redact_vector_payload("[1.0, 0.0, 0.0, 0.0, 0.0, 0.0]") == "[VECTOR_REDACTED]"
