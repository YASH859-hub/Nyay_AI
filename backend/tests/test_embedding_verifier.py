from __future__ import annotations

from contextlib import nullcontext
from types import SimpleNamespace

import pytest

import scripts.verify_embeddings as verifier
from backend.app.schemas.embedding import (
    DEFAULT_EMBEDDING_MODEL,
    DEFAULT_PREPROCESSING_VERSION,
    EmbeddingContract,
)
from backend.tests.vector_db_support import (
    vector_verifier_output_failed_check,
    vector_verifier_output_is_healthy,
)
from scripts.verify_embeddings import (
    MANDATORY_CHECKS,
    VerificationResults,
    redact_sensitive_text,
    redact_vector_payload,
    resolve_verification_contract,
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
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            RuntimeError("synthetic private schema detail")
        ),
    )

    assert verifier.verify_embeddings() == 1
    output = capsys.readouterr().out
    assert "Connection                          " + ("FAIL" if connection_fails else "PASS") in output
    assert "Read-only transaction               " + ("SKIPPED" if connection_fails else "PASS") in output
    assert "Mandatory checks passed             " + ("1/32" if connection_fails else "3/32") in output
    assert "Embedding data readiness            UNAVAILABLE" in output
    assert "synthetic private" not in output
    assert "Stage: " + ("physical_connection_acquired" if connection_fails else "vector_environment_inspection") in output
    assert session.closed and session.rolled_back


def test_resolve_verification_contract_validates_inputs():
    assert resolve_verification_contract() is None

    contract = resolve_verification_contract(
        embedding_model=DEFAULT_EMBEDDING_MODEL,
        model_version="e5-rev-2026-01",
        preprocessing_version=DEFAULT_PREPROCESSING_VERSION,
    )
    assert contract == EmbeddingContract(
        embedding_model=DEFAULT_EMBEDDING_MODEL,
        model_version="e5-rev-2026-01",
        preprocessing_version=DEFAULT_PREPROCESSING_VERSION,
        embedding_dimension=768,
    )

    for kwargs in (
        {"model_version": ""},
        {"model_version": "   "},
        {"model_version": " rev-1"},
        {"model_version": "rev-1 "},
        {"model_version": "rev\n1"},
        {"embedding_model": "unsupported/model", "model_version": "rev-1"},
        {"preprocessing_version": "v99", "model_version": "rev-1"},
        {"embedding_model": " intfloat/multilingual-e5-base"},
    ):
        with pytest.raises(ValueError):
            resolve_verification_contract(**kwargs)


def test_cli_rejects_invalid_contract_parameters_without_db_connection(monkeypatch, capsys):
    def _must_not_connect():
        raise AssertionError("Database connection should not be attempted for invalid CLI args.")

    monkeypatch.setattr(verifier, "get_session_factory", _must_not_connect)
    exit_code = verifier.main(["--model-version", "  bad-rev  "])
    assert exit_code != 0
    out = capsys.readouterr().out
    assert "FINAL RESULT                        FAIL" in out
    assert "Embedding data readiness            UNAVAILABLE" in out
    assert "Stage: contract_validation" in out


def _make_fake_verifier_session(
    *,
    total_history: int = 800,
    eligible_history: int = 540,
    embedding_count: int = 0,
    selected_stored: int = 0,
    embedded_eligible: int = 0,
    contract_rows: list | None = None,
):
    """Fake session answering verify_vector_environment SQL calls in order."""
    excluded_history = total_history - eligible_history

    def _scalar(stmt, _params=None):
        sql = str(stmt)
        if "server_version" in sql:
            return "17.12"
        if "to_regclass('app.grievance_history_embeddings')" in sql:
            return True
        if "contype = 'p'" in sql:
            return True
        if "contype = 'f'" in sql:
            return True
        if "contype = 'u'" in sql:
            return True
        if "relrowsecurity" in sql:
            return True
        if "SELECT COUNT(*) FROM app.grievance_history_embeddings" in sql:
            return embedding_count
        if "GROUP BY grievance_id" in sql:
            return 0
        if "WHERE h.grievance_id IS NULL" in sql:
            return 0
        if "vector_dims" in sql:
            return 0
        if "vector_norm" in sql:
            return 0
        if "pg_catalog.pg_operator" in sql:
            return True
        raise AssertionError(f"Unexpected scalar SQL: {sql}")

    def _execute(stmt, _params=None):
        sql = str(stmt)
        if "pg_catalog.pg_extension" in sql:
            return SimpleNamespace(one_or_none=lambda: SimpleNamespace(extversion="1.0.0", ext_schema="extensions"))
        if "AS total_history" in sql:
            return SimpleNamespace(
                one=lambda: SimpleNamespace(
                    total_history=total_history,
                    eligible_history=eligible_history,
                    excluded_history=excluded_history,
                )
            )
        if "pg_catalog.pg_index" in sql:
            return SimpleNamespace(
                fetchall=lambda: [
                    SimpleNamespace(index_name="grievance_history_embeddings_pkey", is_unique=True, is_valid=True, is_ready=True, columns=["id"]),
                    SimpleNamespace(index_name="grievance_history_embeddings_contract_key", is_unique=True, is_valid=True, is_ready=True, columns=["grievance_id", "embedding_model", "model_version", "preprocessing_version"]),
                    SimpleNamespace(index_name="grievance_history_embeddings_contract_lookup_idx", is_unique=False, is_valid=True, is_ready=True, columns=["embedding_model", "model_version", "preprocessing_version", "grievance_id"]),
                ]
            )
        if "pg_catalog.pg_attribute" in sql:
            return SimpleNamespace(
                fetchall=lambda: [
                    SimpleNamespace(column_name="embedding", not_null=True, type_name="vector", type_schema="extensions", formatted_type="extensions.vector(768)"),
                    SimpleNamespace(column_name="embedding_dimension", not_null=True, type_name="int4", type_schema="pg_catalog", formatted_type="integer"),
                    SimpleNamespace(column_name="embedding_model", not_null=True, type_name="text", type_schema="pg_catalog", formatted_type="text"),
                    SimpleNamespace(column_name="model_version", not_null=True, type_name="text", type_schema="pg_catalog", formatted_type="text"),
                    SimpleNamespace(column_name="preprocessing_version", not_null=True, type_name="text", type_schema="pg_catalog", formatted_type="text"),
                    SimpleNamespace(column_name="content_hash", not_null=True, type_name="text", type_schema="pg_catalog", formatted_type="text"),
                ]
            )
        if "contype = 'c'" in sql:
            return SimpleNamespace(
                fetchall=lambda: [
                    SimpleNamespace(conname="grievance_history_embeddings_dimension_check", convalidated=True, expr="(embedding_dimension = 768)"),
                    SimpleNamespace(conname="grievance_history_embeddings_vector_dims_check", convalidated=True, expr="(extensions.vector_dims(embedding) = embedding_dimension)"),
                    SimpleNamespace(conname="grievance_history_embeddings_vector_norm_check", convalidated=True, expr="(extensions.vector_norm(embedding) > 0 AND extensions.vector_norm(embedding) >= 0.999 AND extensions.vector_norm(embedding) <= 1.001)"),
                    SimpleNamespace(conname="grievance_history_embeddings_model_check", convalidated=True, expr="(btrim(embedding_model) <> '')"),
                    SimpleNamespace(conname="grievance_history_embeddings_model_version_check", convalidated=True, expr="(btrim(model_version) <> '')"),
                    SimpleNamespace(conname="grievance_history_embeddings_preprocessing_version_check", convalidated=True, expr="(btrim(preprocessing_version) <> '')"),
                    SimpleNamespace(conname="grievance_history_embeddings_content_hash_check", convalidated=True, expr="(content_hash ~ '^[0-9a-f]{64}$')"),
                ]
            )
        if "has_table_privilege" in sql:
            return SimpleNamespace(
                one=lambda: SimpleNamespace(
                    anon_exists=True,
                    auth_exists=True,
                    anon_restricted=True,
                    auth_restricted=True,
                    column_privs_restricted=True,
                )
            )
        if "AS stored_rows" in sql:
            return SimpleNamespace(fetchall=lambda: list(contract_rows or []))
        if "AS selected_stored" in sql:
            return SimpleNamespace(
                one=lambda: SimpleNamespace(
                    selected_stored=selected_stored,
                    embedded_eligible=embedded_eligible,
                )
            )
        if "AS sim_a" in sql:
            return SimpleNamespace(
                one=lambda: SimpleNamespace(sim_a=1.0, sim_b=0.8, sim_c=0.0, sim_d=-1.0)
            )
        if "ORDER BY" in sql.upper() and "LIMIT" in sql.upper():
            return SimpleNamespace(all=lambda: [])
        raise AssertionError(f"Unexpected execute SQL: {sql}")

    return SimpleNamespace(
        scalar=_scalar,
        execute=_execute,
        no_autoflush=nullcontext(),
    )


def test_coverage_readiness_scenarios(monkeypatch):
    # COV-01: Empty table without model selection -> EMPTY, 0.00%.
    s_empty = _make_fake_verifier_session(embedding_count=0)
    checks, metrics = verifier.verify_vector_environment(s_empty)
    assert all(checks[name] is True for name in MANDATORY_CHECKS - {"database_connection", "database_read_only", "session_cleanup"})
    assert metrics["data_readiness"] == "EMPTY"
    assert metrics["coverage_percentage"] == "0.00%"
    assert metrics["freshness"] == "NOT_EVALUATED"

    # COV-13: Populated table without --model-version -> CONTRACT_REQUIRED, never READY.
    s_unselected = _make_fake_verifier_session(
        embedding_count=540,
        contract_rows=[
            SimpleNamespace(
                embedding_model=DEFAULT_EMBEDDING_MODEL,
                model_version="rev-a",
                preprocessing_version="v1",
                embedding_dimension=768,
                stored_rows=540,
                eligible_covered=540,
            )
        ],
    )
    _, m_unselected = verifier.verify_vector_environment(s_unselected)
    assert m_unselected["data_readiness"] == "CONTRACT_REQUIRED"
    assert m_unselected["coverage_percentage"] is None

    # COV-04 / COV-05: Selecting newer partial or unseeded revision ignores older complete revision.
    contract_b = EmbeddingContract(model_version="rev-b")
    s_partial = _make_fake_verifier_session(
        embedding_count=740,
        selected_stored=200,
        embedded_eligible=200,
    )
    _, m_partial = verifier.verify_vector_environment(s_partial, contract=contract_b)
    assert m_partial["data_readiness"] == "PARTIAL"
    assert m_partial["embedded_eligible"] == 200
    assert m_partial["missing_eligible_embeddings"] == 340
    assert m_partial["coverage_percentage"] == "37.04%"

    # COV-10: Zero eligible records handled safely without division by zero.
    s_no_eligible = _make_fake_verifier_session(
        total_history=20,
        eligible_history=0,
        embedding_count=0,
        selected_stored=0,
        embedded_eligible=0,
    )
    _, m_zero = verifier.verify_vector_environment(s_no_eligible, contract=contract_b)
    assert m_zero["data_readiness"] == "NO_ELIGIBLE_DATA"
    assert m_zero["coverage_percentage"] is None

    # COV-11: Stale embeddings prevent READY when --evaluate-freshness is set.
    s_stale = _make_fake_verifier_session(
        embedding_count=540,
        selected_stored=540,
        embedded_eligible=540,
    )
    monkeypatch.setattr(
        verifier.HistoricalEmbeddingRepository,
        "_count_stale_eligible_embeddings",
        lambda _self, _c: 40,
    )
    _, m_stale = verifier.verify_vector_environment(
        s_stale, contract=contract_b, evaluate_freshness=True
    )
    assert m_stale["stale_eligible"] == 40
    assert m_stale["current_eligible"] == 500
    assert m_stale["freshness"] == "STALE"
    assert m_stale["data_readiness"] == "STALE"
    assert m_stale["coverage_percentage"] == "92.59%"

    # COV-02 / Scenario D: 100% current coverage -> READY.
    monkeypatch.setattr(
        verifier.HistoricalEmbeddingRepository,
        "_count_stale_eligible_embeddings",
        lambda _self, _c: 0,
    )
    _, m_ready = verifier.verify_vector_environment(
        s_stale, contract=contract_b, evaluate_freshness=True
    )
    assert m_ready["freshness"] == "CURRENT"
    assert m_ready["data_readiness"] == "READY"
    assert m_ready["coverage_percentage"] == "100.00%"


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
