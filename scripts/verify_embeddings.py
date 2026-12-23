from __future__ import annotations

import argparse
import io
import math
import re
from collections.abc import Sequence
from typing import TextIO

from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from backend.app.core.exceptions import DatabaseConfigurationError
from backend.app.database.connection import dispose_engine, get_engine
from backend.app.database.session import get_session_factory
from backend.app.repositories.embedding import HistoricalEmbeddingRepository
from backend.app.schemas.embedding import (
    DEFAULT_EMBEDDING_DIMENSION,
    DEFAULT_EMBEDDING_MODEL,
    DEFAULT_PREPROCESSING_VERSION,
    SUPPORTED_MODEL_DIMENSIONS,
    SUPPORTED_PREPROCESSING_VERSIONS,
    EmbeddingContract,
)
from backend.app.services.embedding import HistoricalEmbeddingService

_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]")

MANDATORY_CHECKS = frozenset({
    "database_connection",
    "database_read_only",
    "postgres_version",
    "pgvector_installed",
    "pgvector_version",
    "extension_schema",
    "embedding_table",
    "primary_key",
    "historical_foreign_key",
    "vector_data_type",
    "embedding_dimensions",
    "model_metadata",
    "preprocessing_version",
    "content_hash_constraint",
    "composite_uniqueness",
    "required_indexes",
    "row_level_security",
    "anonymous_access_restricted",
    "authenticated_access_restricted",
    "effective_column_privileges",
    "credential_redaction",
    "vector_redaction",
    "duplicate_embeddings",
    "orphan_embeddings",
    "invalid_dimensions",
    "invalid_vector_norms",
    "cosine_distance_operator",
    "deterministic_vector_smoke_test",
    "metadata_filtering",
    "repository_availability",
    "service_availability",
    "session_cleanup",
})


class VerificationResults:
    def __init__(self) -> None:
        self.checks: dict[str, bool | None] = {}
        self.metrics: dict[str, object] = {}

    def record(self, name: str, result: bool | None) -> None:
        self.checks[name] = result

    def set_metric(self, name: str, value: object) -> None:
        self.metrics[name] = value

    def complete(self) -> bool:
        return all(self.checks.get(name) is True for name in MANDATORY_CHECKS)


def redact_sensitive_text(text_value: str) -> str:
    lowered = text_value.casefold()
    canaries = (
        "password", "secret", "database_url", "postgresql://",
        "supabase_secret", "access_token", "refresh_token",
        "bearer", "authorization", "api_key", "api-key",
        "complaint_text", "resolution_text", "citizen_feedback",
        "aadhaar", "phone", "email", "@",
    )
    for canary in canaries:
        if canary in lowered:
            return "[REDACTED]"
    return text_value


def redact_vector_payload(text_value: str) -> str:
    """Ensure long numeric vector literals or arrays never leak into logs/reports."""
    if re.search(r"\[(?:\s*-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?\s*,){5,}", text_value):
        return "[VECTOR_REDACTED]"
    return text_value


def sanitized_exception_diagnostic(stage: str, exc: BaseException) -> str:
    sqlstate = None
    orig = getattr(exc, "orig", None)
    if orig is not None:
        sqlstate = getattr(orig, "pgcode", None) or getattr(orig, "sqlstate", None)
    # SQLAlchemy exception messages can contain SQL, bound values, or connection
    # details. Report only controlled classifications and a validated SQLSTATE.
    sqlstate = sqlstate if isinstance(sqlstate, str) and re.fullmatch(r"[0-9A-Z]{5}", sqlstate) else None
    reasons = {
        "42P01": "Required database relation is missing",
        "42703": "Referenced database column does not exist",
        "42883": "Required database function or operator is unavailable",
        "42501": "Database role lacks a required privilege",
        "25P02": "Transaction was aborted by an earlier database error",
        "3F000": "Required database schema is missing",
    }
    if stage == "physical_connection_acquired":
        reason = "PostgreSQL connection unavailable; check the explicit DATABASE_URL target"
    elif stage == "engine_initialization":
        reason = "Database configuration could not be initialized"
    elif stage == "contract_validation":
        reason = "Supplied embedding contract CLI options are invalid"
    else:
        reason = reasons.get(sqlstate, "Verification query or operation failed")
    parts = [f"Stage: {stage}", f"Exception: {type(exc).__name__}"]
    if sqlstate:
        parts.append(f"SQLSTATE: {sqlstate}")
    parts.append(f"Reason: {reason}")
    return "; ".join(parts)


def _validate_cli_token(value: str, field_name: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be a string.")
    if value != value.strip() or not value:
        raise ValueError(f"{field_name} must be non-empty without surrounding whitespace.")
    if _CONTROL_CHAR_RE.search(value):
        raise ValueError(f"{field_name} must not contain control characters.")
    return value


def resolve_verification_contract(
    *,
    embedding_model: str = DEFAULT_EMBEDDING_MODEL,
    model_version: str | None = None,
    preprocessing_version: str = DEFAULT_PREPROCESSING_VERSION,
) -> EmbeddingContract | None:
    """Validate verifier CLI contract parameters without inventing a default revision."""
    clean_model = _validate_cli_token(embedding_model, "embedding_model")
    if clean_model not in SUPPORTED_MODEL_DIMENSIONS:
        raise ValueError(f"Unsupported embedding_model: {clean_model!r}.")

    clean_prep = _validate_cli_token(preprocessing_version, "preprocessing_version")
    if clean_prep not in SUPPORTED_PREPROCESSING_VERSIONS:
        raise ValueError(f"Unsupported preprocessing_version: {clean_prep!r}.")

    if model_version is None:
        return None

    clean_version = _validate_cli_token(model_version, "model_version")
    try:
        return EmbeddingContract(
            embedding_model=clean_model,
            model_version=clean_version,
            preprocessing_version=clean_prep,
            embedding_dimension=SUPPORTED_MODEL_DIMENSIONS[clean_model],
        )
    except ValidationError as exc:
        raise ValueError("Invalid embedding contract arguments.") from exc


def _build_argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Verify Phase 4A.1 pgvector storage infrastructure and optional contract readiness."
    )
    parser.add_argument(
        "--embedding-model",
        default=DEFAULT_EMBEDDING_MODEL,
        help=f"Embedding model identifier (default: {DEFAULT_EMBEDDING_MODEL}).",
    )
    parser.add_argument(
        "--model-version",
        default=None,
        help="Explicit embedding model revision to evaluate coverage against.",
    )
    parser.add_argument(
        "--preprocessing-version",
        default=DEFAULT_PREPROCESSING_VERSION,
        help=f"Preprocessing contract version (default: {DEFAULT_PREPROCESSING_VERSION}).",
    )
    parser.add_argument(
        "--evaluate-freshness",
        action="store_true",
        help="Evaluate content-hash freshness for the explicitly selected contract.",
    )
    return parser


def _status(output: TextIO, label: str, result: bool | None, detail: str | None = None) -> None:
    state = "SKIPPED" if result is None else "PASS" if result else "FAIL"
    suffix = f" ({detail})" if detail else ""
    print(f"{label:<35} {state}{suffix}", file=output)


def _metric(output: TextIO, label: str, value: object) -> None:
    display = "N/A" if value is None else str(value)
    print(f"{label:<35} {display}", file=output)


def _normalize_pg_expr(expr: str | None) -> str:
    if not expr:
        return ""
    value = expr.lower().replace('"', "")
    value = re.sub(r"::\s*(text|integer|int4|double precision|float8)\b", "", value)
    value = re.sub(r"\((\d+(?:\.\d+)?)\)", r"\1", value)
    value = re.sub(r"\s+", " ", value).strip()
    while value.startswith("(") and value.endswith(")"):
        depth = 0
        wraps = True
        for idx, ch in enumerate(value):
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0 and idx != len(value) - 1:
                    wraps = False
                    break
        if not wraps:
            break
        value = value[1:-1].strip()
    return value


def _unit_vector(dim_index: int = 0, total_dims: int = DEFAULT_EMBEDDING_DIMENSION) -> list[float]:
    vec = [0.0] * total_dims
    vec[dim_index] = 1.0
    return vec


def verify_vector_environment(
    session,
    checks: dict[str, bool | None] | None = None,
    metrics: dict[str, object] | None = None,
    *,
    contract: EmbeddingContract | None = None,
    evaluate_freshness: bool = False,
) -> tuple[dict[str, bool | None], dict[str, object]]:
    # Write into the report as checks complete so a later failed query cannot
    # erase earlier verified results.
    checks = {} if checks is None else checks
    metrics = {} if metrics is None else metrics

    pg_version = session.scalar(text("SELECT current_setting('server_version')"))
    metrics["postgres_version"] = pg_version
    checks["postgres_version"] = bool(pg_version)

    ext_row = session.execute(text("""
        SELECT e.extversion,
               n.nspname AS ext_schema
        FROM pg_catalog.pg_extension e
        JOIN pg_catalog.pg_namespace n
          ON n.oid = e.extnamespace
        WHERE e.extname = 'vector'
    """)).one_or_none()

    if ext_row is None:
        checks["pgvector_installed"] = False
        checks["pgvector_version"] = False
        checks["extension_schema"] = False
        ext_schema = None
    else:
        ext_schema = str(ext_row.ext_schema)
        valid_schema = bool(_IDENTIFIER_RE.fullmatch(ext_schema))
        checks["pgvector_installed"] = True
        checks["pgvector_version"] = bool(ext_row.extversion)
        checks["extension_schema"] = valid_schema
        metrics["pgvector_version"] = str(ext_row.extversion)
        metrics["extension_schema"] = ext_schema

    table_exists = bool(session.scalar(text("""
        SELECT to_regclass('app.grievance_history_embeddings') IS NOT NULL
    """)))
    checks["embedding_table"] = table_exists

    # Reference history counts are valid even before embedding table creation.
    history_counts = session.execute(text("""
        SELECT
            COUNT(*) AS total_history,
            COUNT(*) FILTER (
                WHERE c.sensitive IS FALSE
                  AND c.identity_hiding IS FALSE
                  AND h.sensitive IS FALSE
                  AND h.identity_hiding IS FALSE
            ) AS eligible_history,
            COUNT(*) FILTER (
                WHERE NOT (
                    c.sensitive IS FALSE
                    AND c.identity_hiding IS FALSE
                    AND h.sensitive IS FALSE
                    AND h.identity_hiding IS FALSE
                )
            ) AS excluded_history
        FROM app.mock_grievance_history h
        LEFT JOIN app.grievance_category_master c
          ON c.category_id = h.category_id
    """)).one()
    total_history = int(history_counts.total_history or 0)
    eligible_history = int(history_counts.eligible_history or 0)
    excluded_history = int(history_counts.excluded_history or 0)
    if eligible_history + excluded_history != total_history:
        raise RuntimeError("Inconsistent historical eligibility counts detected.")

    metrics["total_history"] = total_history
    metrics["eligible_history"] = eligible_history
    metrics["excluded_history"] = excluded_history
    metrics["selected_contract"] = (
        f"{contract.embedding_model} @ {contract.model_version} "
        f"({contract.preprocessing_version}, {contract.embedding_dimension}d)"
        if contract is not None
        else "NONE (model revision not specified)"
    )

    if not table_exists:
        for key in (
            "primary_key",
            "historical_foreign_key",
            "vector_data_type",
            "embedding_dimensions",
            "model_metadata",
            "preprocessing_version",
            "content_hash_constraint",
            "composite_uniqueness",
            "required_indexes",
            "row_level_security",
            "anonymous_access_restricted",
            "authenticated_access_restricted",
            "effective_column_privileges",
            "duplicate_embeddings",
            "orphan_embeddings",
            "invalid_dimensions",
            "invalid_vector_norms",
            "metadata_filtering",
        ):
            checks[key] = None
        metrics["embedding_count"] = None
        metrics["selected_contract_embeddings"] = None
        metrics["embedded_eligible"] = None
        metrics["missing_eligible_embeddings"] = None
        metrics["stale_eligible"] = None
        metrics["current_eligible"] = None
        metrics["freshness"] = "NOT_EVALUATED"
        metrics["coverage_percentage"] = None
        metrics["data_readiness"] = "UNAVAILABLE"
    else:
        col_rows = session.execute(text("""
            SELECT a.attname AS column_name,
                   a.attnotnull AS not_null,
                   t.typname AS type_name,
                   tn.nspname AS type_schema,
                   pg_catalog.format_type(a.atttypid, a.atttypmod) AS formatted_type
            FROM pg_catalog.pg_attribute a
            JOIN pg_catalog.pg_type t
              ON t.oid = a.atttypid
            JOIN pg_catalog.pg_namespace tn
              ON tn.oid = t.typnamespace
            WHERE a.attrelid = 'app.grievance_history_embeddings'::regclass
              AND a.attnum > 0
              AND NOT a.attisdropped
        """)).fetchall()
        cols = {row.column_name: row for row in col_rows}

        checks["primary_key"] = bool(session.scalar(text("""
            SELECT EXISTS (
                SELECT 1
                FROM pg_catalog.pg_constraint c
                WHERE c.conrelid = 'app.grievance_history_embeddings'::regclass
                  AND c.contype = 'p'
                  AND ARRAY(
                      SELECT a.attname::text
                      FROM pg_catalog.pg_attribute a
                      WHERE a.attrelid = c.conrelid
                        AND a.attnum = ANY(c.conkey)
                      ORDER BY a.attnum
                  ) = ARRAY['id']
            )
        """)))

        checks["historical_foreign_key"] = bool(session.scalar(text("""
            SELECT EXISTS (
                SELECT 1
                FROM pg_catalog.pg_constraint c
                WHERE c.conrelid = 'app.grievance_history_embeddings'::regclass
                  AND c.contype = 'f'
                  AND c.confrelid = 'app.mock_grievance_history'::regclass
                  AND c.confdeltype = 'r'
                  AND ARRAY(
                      SELECT a.attname::text
                      FROM pg_catalog.pg_attribute a
                      WHERE a.attrelid = c.conrelid
                        AND a.attnum = ANY(c.conkey)
                      ORDER BY a.attnum
                  ) = ARRAY['grievance_id']
                  AND ARRAY(
                      SELECT a.attname::text
                      FROM pg_catalog.pg_attribute a
                      WHERE a.attrelid = c.confrelid
                        AND a.attnum = ANY(c.confkey)
                      ORDER BY a.attnum
                  ) = ARRAY['grievance_id']
            )
        """)))

        emb_col = cols.get("embedding")
        checks["vector_data_type"] = bool(
            emb_col is not None
            and emb_col.not_null is True
            and emb_col.type_name == "vector"
            and (ext_schema is None or emb_col.type_schema == ext_schema)
        )

        check_rows = session.execute(text("""
            SELECT conname,
                   convalidated,
                   pg_catalog.pg_get_expr(conbin, conrelid) AS expr
            FROM pg_catalog.pg_constraint
            WHERE conrelid = 'app.grievance_history_embeddings'::regclass
              AND contype = 'c'
        """)).fetchall()
        validated_checks = {
            row.conname: _normalize_pg_expr(row.expr)
            for row in check_rows
            if row.convalidated is True
        }

        dim_col = cols.get("embedding_dimension")
        dim_check_ok = (
            validated_checks.get("grievance_history_embeddings_dimension_check")
            == "embedding_dimension = 768"
        )
        vec_dims_expr = validated_checks.get(
            "grievance_history_embeddings_vector_dims_check", ""
        )
        vec_dims_ok = (
            "vector_dims(embedding) = embedding_dimension" in vec_dims_expr
        )
        norm_expr = validated_checks.get(
            "grievance_history_embeddings_vector_norm_check", ""
        )
        norm_ok = (
            "vector_norm(embedding) > 0" in norm_expr
            and "0.999" in norm_expr
            and "1.001" in norm_expr
        )
        checks["embedding_dimensions"] = bool(
            emb_col is not None
            and emb_col.formatted_type.endswith("vector(768)")
            and dim_col is not None
            and dim_col.not_null is True
            and dim_col.type_name == "int4"
            and dim_check_ok
            and vec_dims_ok
            and norm_ok
        )

        model_col = cols.get("embedding_model")
        version_col = cols.get("model_version")
        model_check = validated_checks.get(
            "grievance_history_embeddings_model_check", ""
        )
        version_check = validated_checks.get(
            "grievance_history_embeddings_model_version_check", ""
        )
        checks["model_metadata"] = bool(
            model_col is not None
            and model_col.not_null is True
            and model_col.type_name == "text"
            and version_col is not None
            and version_col.not_null is True
            and version_col.type_name == "text"
            and "btrim(embedding_model)" in model_check
            and "btrim(model_version)" in version_check
            and dim_check_ok
        )

        prep_col = cols.get("preprocessing_version")
        prep_check = validated_checks.get(
            "grievance_history_embeddings_preprocessing_version_check", ""
        )
        checks["preprocessing_version"] = bool(
            prep_col is not None
            and prep_col.not_null is True
            and prep_col.type_name == "text"
            and "btrim(preprocessing_version)" in prep_check
        )

        hash_col = cols.get("content_hash")
        hash_check = validated_checks.get(
            "grievance_history_embeddings_content_hash_check", ""
        )
        checks["content_hash_constraint"] = bool(
            hash_col is not None
            and hash_col.not_null is True
            and hash_col.type_name == "text"
            and "^[0-9a-f]{64}$" in hash_check
        )

        checks["composite_uniqueness"] = bool(session.scalar(text("""
            SELECT EXISTS (
                SELECT 1
                FROM pg_catalog.pg_constraint c
                WHERE c.conrelid = 'app.grievance_history_embeddings'::regclass
                  AND c.contype = 'u'
                  AND ARRAY(
                      SELECT a.attname::text
                      FROM pg_catalog.pg_attribute a
                      WHERE a.attrelid = c.conrelid
                        AND a.attnum = ANY(c.conkey)
                      ORDER BY array_position(c.conkey, a.attnum)
                  ) = ARRAY[
                      'grievance_id',
                      'embedding_model',
                      'model_version',
                      'preprocessing_version'
                  ]
            )
        """)))

        idx_rows = session.execute(text("""
            SELECT ic.relname AS index_name,
                   i.indisunique AS is_unique,
                   i.indisvalid AS is_valid,
                   i.indisready AS is_ready,
                   ARRAY(
                       SELECT a.attname::text
                       FROM unnest(i.indkey::int2[]) WITH ORDINALITY AS k(attnum, ord)
                       JOIN pg_catalog.pg_attribute a
                         ON a.attrelid = i.indrelid
                        AND a.attnum = k.attnum
                       ORDER BY k.ord
                   ) AS columns
            FROM pg_catalog.pg_index i
            JOIN pg_catalog.pg_class ic
              ON ic.oid = i.indexrelid
            WHERE i.indrelid = 'app.grievance_history_embeddings'::regclass
        """)).fetchall()

        valid_indexes = {
            row.index_name: row
            for row in idx_rows
            if row.is_valid is True and row.is_ready is True
        }
        has_pkey_idx = any(
            row.is_unique and list(row.columns) == ["id"]
            for row in valid_indexes.values()
        )
        has_unique_idx = any(
            row.is_unique
            and list(row.columns)
            == [
                "grievance_id",
                "embedding_model",
                "model_version",
                "preprocessing_version",
            ]
            for row in valid_indexes.values()
        )
        lookup_idx = valid_indexes.get(
            "grievance_history_embeddings_contract_lookup_idx"
        )
        has_lookup_idx = bool(
            lookup_idx is not None
            and list(lookup_idx.columns)
            == [
                "embedding_model",
                "model_version",
                "preprocessing_version",
                "grievance_id",
            ]
        )
        checks["required_indexes"] = bool(
            has_pkey_idx and has_unique_idx and has_lookup_idx
        )

        checks["row_level_security"] = bool(session.scalar(text("""
            SELECT relrowsecurity
            FROM pg_catalog.pg_class
            WHERE oid = 'app.grievance_history_embeddings'::regclass
        """)))

        priv_row = session.execute(text("""
            SELECT
                EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'anon') AS anon_exists,
                EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'authenticated') AS auth_exists,
                NOT (
                    pg_catalog.has_table_privilege('anon', 'app.grievance_history_embeddings', 'SELECT')
                    OR pg_catalog.has_table_privilege('anon', 'app.grievance_history_embeddings', 'INSERT')
                    OR pg_catalog.has_table_privilege('anon', 'app.grievance_history_embeddings', 'UPDATE')
                    OR pg_catalog.has_table_privilege('anon', 'app.grievance_history_embeddings', 'DELETE')
                    OR pg_catalog.has_table_privilege('anon', 'app.grievance_history_embeddings', 'TRUNCATE')
                    OR pg_catalog.has_table_privilege('anon', 'app.grievance_history_embeddings', 'REFERENCES')
                    OR pg_catalog.has_table_privilege('anon', 'app.grievance_history_embeddings', 'TRIGGER')
                ) AS anon_restricted,
                NOT (
                    pg_catalog.has_table_privilege('authenticated', 'app.grievance_history_embeddings', 'SELECT')
                    OR pg_catalog.has_table_privilege('authenticated', 'app.grievance_history_embeddings', 'INSERT')
                    OR pg_catalog.has_table_privilege('authenticated', 'app.grievance_history_embeddings', 'UPDATE')
                    OR pg_catalog.has_table_privilege('authenticated', 'app.grievance_history_embeddings', 'DELETE')
                    OR pg_catalog.has_table_privilege('authenticated', 'app.grievance_history_embeddings', 'TRUNCATE')
                    OR pg_catalog.has_table_privilege('authenticated', 'app.grievance_history_embeddings', 'REFERENCES')
                    OR pg_catalog.has_table_privilege('authenticated', 'app.grievance_history_embeddings', 'TRIGGER')
                ) AS auth_restricted,
                NOT (
                    pg_catalog.has_any_column_privilege('anon', 'app.grievance_history_embeddings', 'SELECT')
                    OR pg_catalog.has_any_column_privilege('anon', 'app.grievance_history_embeddings', 'INSERT')
                    OR pg_catalog.has_any_column_privilege('anon', 'app.grievance_history_embeddings', 'UPDATE')
                    OR pg_catalog.has_any_column_privilege('anon', 'app.grievance_history_embeddings', 'REFERENCES')
                    OR pg_catalog.has_any_column_privilege('authenticated', 'app.grievance_history_embeddings', 'SELECT')
                    OR pg_catalog.has_any_column_privilege('authenticated', 'app.grievance_history_embeddings', 'INSERT')
                    OR pg_catalog.has_any_column_privilege('authenticated', 'app.grievance_history_embeddings', 'UPDATE')
                    OR pg_catalog.has_any_column_privilege('authenticated', 'app.grievance_history_embeddings', 'REFERENCES')
                ) AS column_privs_restricted
        """)).one()
        checks["anonymous_access_restricted"] = bool(
            priv_row.anon_exists and priv_row.anon_restricted
        )
        checks["authenticated_access_restricted"] = bool(
            priv_row.auth_exists and priv_row.auth_restricted
        )
        checks["effective_column_privileges"] = bool(
            priv_row.anon_exists
            and priv_row.auth_exists
            and priv_row.column_privs_restricted
        )

        embedding_count = int(session.scalar(text(
            "SELECT COUNT(*) FROM app.grievance_history_embeddings"
        )) or 0)
        metrics["embedding_count"] = embedding_count

        if contract is None:
            if embedding_count == 0:
                metrics["selected_contract_embeddings"] = None
                metrics["embedded_eligible"] = 0
                metrics["missing_eligible_embeddings"] = eligible_history
                metrics["stale_eligible"] = None
                metrics["current_eligible"] = None
                metrics["freshness"] = "NOT_EVALUATED"
                metrics["coverage_percentage"] = (
                    "0.00%" if eligible_history > 0 else None
                )
                metrics["data_readiness"] = (
                    "EMPTY" if eligible_history > 0 else "NO_ELIGIBLE_DATA"
                )
            else:
                contract_rows = session.execute(text("""
                    SELECT e.embedding_model,
                           e.model_version,
                           e.preprocessing_version,
                           e.embedding_dimension,
                           COUNT(*) AS stored_rows,
                           COUNT(DISTINCT e.grievance_id) FILTER (
                               WHERE c.sensitive IS FALSE
                                 AND c.identity_hiding IS FALSE
                                 AND h.sensitive IS FALSE
                                 AND h.identity_hiding IS FALSE
                           ) AS eligible_covered
                    FROM app.grievance_history_embeddings e
                    JOIN app.mock_grievance_history h
                      ON h.grievance_id = e.grievance_id
                    JOIN app.grievance_category_master c
                      ON c.category_id = h.category_id
                    GROUP BY
                        e.embedding_model,
                        e.model_version,
                        e.preprocessing_version,
                        e.embedding_dimension
                    ORDER BY
                        e.embedding_model ASC,
                        e.model_version ASC,
                        e.preprocessing_version ASC
                """)).fetchall()
                metrics["contract_summaries"] = [
                    {
                        "embedding_model": r.embedding_model,
                        "model_version": r.model_version,
                        "preprocessing_version": r.preprocessing_version,
                        "embedding_dimension": int(r.embedding_dimension),
                        "stored_rows": int(r.stored_rows),
                        "eligible_covered": int(r.eligible_covered),
                    }
                    for r in contract_rows
                ]
                metrics["selected_contract_embeddings"] = None
                metrics["embedded_eligible"] = None
                metrics["missing_eligible_embeddings"] = None
                metrics["stale_eligible"] = None
                metrics["current_eligible"] = None
                metrics["freshness"] = "NOT_EVALUATED"
                metrics["coverage_percentage"] = None
                metrics["data_readiness"] = "CONTRACT_REQUIRED"
        else:
            contract_counts = session.execute(text("""
                SELECT
                    COUNT(*) AS selected_stored,
                    COUNT(DISTINCT e.grievance_id) FILTER (
                        WHERE c.sensitive IS FALSE
                          AND c.identity_hiding IS FALSE
                          AND h.sensitive IS FALSE
                          AND h.identity_hiding IS FALSE
                    ) AS embedded_eligible
                FROM app.grievance_history_embeddings e
                LEFT JOIN app.mock_grievance_history h
                  ON h.grievance_id = e.grievance_id
                LEFT JOIN app.grievance_category_master c
                  ON c.category_id = h.category_id
                WHERE e.embedding_model = :embedding_model
                  AND e.model_version = :model_version
                  AND e.preprocessing_version = :preprocessing_version
                  AND e.embedding_dimension = :embedding_dimension
            """), {
                "embedding_model": contract.embedding_model,
                "model_version": contract.model_version,
                "preprocessing_version": contract.preprocessing_version,
                "embedding_dimension": contract.embedding_dimension,
            }).one()
            selected_stored = int(contract_counts.selected_stored or 0)
            embedded_eligible = int(contract_counts.embedded_eligible or 0)
            if embedded_eligible > eligible_history:
                raise RuntimeError(
                    "Inconsistent contract coverage: embedded_eligible exceeds eligible_history."
                )
            missing_eligible = eligible_history - embedded_eligible
            metrics["selected_contract_embeddings"] = selected_stored
            metrics["embedded_eligible"] = embedded_eligible
            metrics["missing_eligible_embeddings"] = missing_eligible

            if eligible_history == 0:
                metrics["coverage_percentage"] = None
                metrics["stale_eligible"] = 0 if evaluate_freshness else None
                metrics["current_eligible"] = 0 if evaluate_freshness else None
                metrics["freshness"] = (
                    "NO_ELIGIBLE_DATA" if evaluate_freshness else "NOT_EVALUATED"
                )
                metrics["data_readiness"] = "NO_ELIGIBLE_DATA"
            elif evaluate_freshness:
                stale_eligible = HistoricalEmbeddingRepository(
                    session
                )._count_stale_eligible_embeddings(contract)
                if stale_eligible > embedded_eligible:
                    raise RuntimeError(
                        "Inconsistent freshness count: stale_eligible exceeds embedded_eligible."
                    )
                current_eligible = embedded_eligible - stale_eligible
                coverage_pct = round((current_eligible * 100.0) / eligible_history, 2)
                metrics["stale_eligible"] = stale_eligible
                metrics["current_eligible"] = current_eligible
                metrics["coverage_percentage"] = f"{coverage_pct:.2f}%"
                if embedded_eligible == 0:
                    metrics["freshness"] = "EMPTY"
                    metrics["data_readiness"] = "EMPTY"
                elif missing_eligible > 0:
                    metrics["freshness"] = "STALE" if stale_eligible > 0 else "CURRENT"
                    metrics["data_readiness"] = "PARTIAL"
                elif stale_eligible > 0:
                    metrics["freshness"] = "STALE"
                    metrics["data_readiness"] = "STALE"
                else:
                    metrics["freshness"] = "CURRENT"
                    metrics["data_readiness"] = "READY"
            else:
                coverage_pct = round((embedded_eligible * 100.0) / eligible_history, 2)
                metrics["stale_eligible"] = None
                metrics["current_eligible"] = None
                metrics["coverage_percentage"] = f"{coverage_pct:.2f}%"
                metrics["freshness"] = "NOT_EVALUATED"
                if embedded_eligible == 0:
                    metrics["data_readiness"] = "EMPTY"
                elif missing_eligible > 0:
                    metrics["data_readiness"] = "PARTIAL"
                else:
                    metrics["data_readiness"] = "READY"

        dup_count = int(session.scalar(text("""
            SELECT COUNT(*)
            FROM (
                SELECT grievance_id, embedding_model, model_version, preprocessing_version
                FROM app.grievance_history_embeddings
                GROUP BY grievance_id, embedding_model, model_version, preprocessing_version
                HAVING COUNT(*) > 1
            ) d
        """)) or 0)
        orphan_count = int(session.scalar(text("""
            SELECT COUNT(*)
            FROM app.grievance_history_embeddings e
            LEFT JOIN app.mock_grievance_history h
              ON h.grievance_id = e.grievance_id
            WHERE h.grievance_id IS NULL
        """)) or 0)
        if ext_schema and _IDENTIFIER_RE.fullmatch(ext_schema):
            invalid_dim_count = int(session.scalar(text(f"""
                SELECT COUNT(*)
                FROM app.grievance_history_embeddings
                WHERE embedding_dimension <> 768
                   OR {ext_schema}.vector_dims(embedding) <> 768
            """)) or 0)
            invalid_norm_count = int(session.scalar(text(f"""
                SELECT COUNT(*)
                FROM app.grievance_history_embeddings
                WHERE {ext_schema}.vector_norm(embedding) <= 0
                   OR {ext_schema}.vector_norm(embedding) NOT BETWEEN 0.999 AND 1.001
            """)) or 0)
        else:
            invalid_dim_count = 1
            invalid_norm_count = 1

        checks["duplicate_embeddings"] = dup_count == 0
        checks["orphan_embeddings"] = orphan_count == 0
        checks["invalid_dimensions"] = invalid_dim_count == 0
        checks["invalid_vector_norms"] = invalid_norm_count == 0

    # Cosine operator and deterministic smoke test (independent of stored rows).
    if ext_schema and _IDENTIFIER_RE.fullmatch(ext_schema):
        op_exists = bool(session.scalar(text("""
            SELECT EXISTS (
                SELECT 1
                FROM pg_catalog.pg_operator o
                JOIN pg_catalog.pg_namespace n
                  ON n.oid = o.oprnamespace
                WHERE n.nspname = :ext_schema
                  AND o.oprname = '<=>'
            )
        """), {"ext_schema": ext_schema}))
        checks["cosine_distance_operator"] = op_exists
        if op_exists:
            vec_a = "[" + ",".join(["1"] + ["0"] * 767) + "]"
            vec_b = "[" + ",".join(["0.8", "0.6"] + ["0"] * 766) + "]"
            vec_c = "[" + ",".join(["0", "1"] + ["0"] * 766) + "]"
            vec_d = "[" + ",".join(["-1"] + ["0"] * 767) + "]"
            smoke = session.execute(text(f"""
                SELECT
                    1.0 - (CAST(:va AS {ext_schema}.vector(768)) OPERATOR({ext_schema}.<=>) CAST(:va AS {ext_schema}.vector(768))) AS sim_a,
                    1.0 - (CAST(:va AS {ext_schema}.vector(768)) OPERATOR({ext_schema}.<=>) CAST(:vb AS {ext_schema}.vector(768))) AS sim_b,
                    1.0 - (CAST(:va AS {ext_schema}.vector(768)) OPERATOR({ext_schema}.<=>) CAST(:vc AS {ext_schema}.vector(768))) AS sim_c,
                    1.0 - (CAST(:va AS {ext_schema}.vector(768)) OPERATOR({ext_schema}.<=>) CAST(:vd AS {ext_schema}.vector(768))) AS sim_d
            """), {"va": vec_a, "vb": vec_b, "vc": vec_c, "vd": vec_d}).one()
            checks["deterministic_vector_smoke_test"] = (
                math.isclose(float(smoke.sim_a), 1.0, abs_tol=1e-5)
                and math.isclose(float(smoke.sim_b), 0.8, abs_tol=1e-5)
                and math.isclose(float(smoke.sim_c), 0.0, abs_tol=1e-5)
                and math.isclose(float(smoke.sim_d), -1.0, abs_tol=1e-5)
            )
        else:
            checks["deterministic_vector_smoke_test"] = False
    else:
        checks["cosine_distance_operator"] = False
        checks["deterministic_vector_smoke_test"] = False

    # Repository & Service availability and read-only metadata filtering check.
    repo = HistoricalEmbeddingRepository(session)
    service = HistoricalEmbeddingService(repo)
    checks["repository_availability"] = repo is not None
    checks["service_availability"] = service is not None

    if table_exists and checks.get("cosine_distance_operator") is True:
        try:
            probe_contract = contract or EmbeddingContract(
                embedding_model=DEFAULT_EMBEDDING_MODEL,
                model_version="verification-probe",
                preprocessing_version=DEFAULT_PREPROCESSING_VERSION,
            )
            search_response = service.search_similar_cases(
                query_embedding=_unit_vector(),
                embedding_model=probe_contract.embedding_model,
                model_version=probe_contract.model_version,
                preprocessing_version=probe_contract.preprocessing_version,
                top_k=5,
                completed_only=True,
            )
            checks["metadata_filtering"] = (
                search_response.requested_top_k == 5
                and search_response.returned_count == len(search_response.items)
            )
        except Exception:
            checks["metadata_filtering"] = False

    # Redaction self-checks.
    canary_credentials = (
        "postgresql://user:password@localhost/test",
        "supabase_secret_key=canary",
        "Bearer synthetic-access-token",
        "complaint_text=synthetic",
    )
    checks["credential_redaction"] = all(
        redact_sensitive_text(item) == "[REDACTED]"
        for item in canary_credentials
    )
    checks["vector_redaction"] = (
        redact_vector_payload("[0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7]")
        == "[VECTOR_REDACTED]"
    )

    return checks, metrics


def verify_embeddings(
    *,
    contract: EmbeddingContract | None = None,
    evaluate_freshness: bool = False,
) -> int:
    output = io.StringIO()
    results = VerificationResults()
    diagnostic_message: str | None = None

    session = None
    pool = None
    stage = "configuration"
    transaction_initialized = False
    physical_connection_acquired = False

    try:
        stage = "engine_initialization"
        session_factory = get_session_factory()
        engine = get_engine()
        pool = engine.pool
        stage = "session_created"
        session = session_factory()
        stage = "physical_connection_acquired"
        connection = session.connection()
        physical_connection_acquired = True
        results.record("database_connection", True)

        stage = "read_only_transaction"
        connection.execute(text("SET TRANSACTION READ ONLY"))
        read_only = (
            connection.execute(text("SHOW transaction_read_only")).scalar_one() == "on"
        )
        connection.execute(text("SELECT 1")).scalar_one()
        transaction_initialized = read_only
        results.record("database_read_only", read_only)
        if not read_only:
            raise DatabaseConfigurationError(
                "Vector verification requires a read-only transaction."
            )

        stage = "vector_environment_inspection"
        verify_vector_environment(
            session,
            results.checks,
            results.metrics,
            contract=contract,
            evaluate_freshness=evaluate_freshness,
        )

        for name in MANDATORY_CHECKS:
            if name not in results.checks:
                results.record(name, None)
    except DatabaseConfigurationError as exc:
        if physical_connection_acquired:
            results.record("database_connection", True)
            results.record(
                "database_read_only",
                False if stage == "read_only_transaction" else None,
            )
        else:
            results.record("database_connection", False)
            results.record("database_read_only", None)
        diagnostic_message = sanitized_exception_diagnostic(stage, exc)
        for name in MANDATORY_CHECKS:
            if name not in results.checks:
                results.record(name, None)
    except SQLAlchemyError as exc:
        if physical_connection_acquired:
            results.record("database_connection", True)
            results.record(
                "database_read_only",
                True if transaction_initialized else None,
            )
        else:
            results.record("database_connection", False)
            results.record("database_read_only", None)
        diagnostic_message = sanitized_exception_diagnostic(stage, exc)
        for name in MANDATORY_CHECKS:
            if name not in results.checks:
                results.record(name, None)
    except Exception as exc:
        # Preserve already verified connection/read-only checks when an
        # unexpected later operation fails, and still emit a complete report.
        results.record("database_connection", physical_connection_acquired)
        results.record("database_read_only", True if transaction_initialized else None)
        diagnostic_message = sanitized_exception_diagnostic(stage, exc)
        for name in MANDATORY_CHECKS:
            if name not in results.checks:
                results.record(name, None)
    finally:
        if session is not None:
            if stage != "configuration":
                try:
                    session.rollback()
                except SQLAlchemyError:
                    pass
            session.close()
            if pool is not None:
                results.record("session_cleanup", pool.checkedout() == 0)
        dispose_engine()

    print("NYAY SAATHI - PHASE 4A.1 VECTOR VERIFICATION", file=output)

    print("\nDATABASE", file=output)
    _status(output, "Connection", results.checks.get("database_connection"))
    _status(output, "Read-only transaction", results.checks.get("database_read_only"))
    _status(
        output,
        "PostgreSQL version",
        results.checks.get("postgres_version"),
        str(results.metrics["postgres_version"])
        if results.metrics.get("postgres_version")
        else None,
    )
    _status(output, "pgvector installed", results.checks.get("pgvector_installed"))
    _status(
        output,
        "pgvector version",
        results.checks.get("pgvector_version"),
        str(results.metrics["pgvector_version"])
        if results.metrics.get("pgvector_version")
        else None,
    )
    _status(
        output,
        "Extension schema",
        results.checks.get("extension_schema"),
        str(results.metrics["extension_schema"])
        if results.metrics.get("extension_schema")
        else None,
    )
    _status(output, "Session cleanup", results.checks.get("session_cleanup"))

    print("\nVECTOR SCHEMA", file=output)
    _status(output, "Embedding table", results.checks.get("embedding_table"))
    _status(output, "Primary key", results.checks.get("primary_key"))
    _status(output, "Historical foreign key", results.checks.get("historical_foreign_key"))
    _status(output, "Vector data type", results.checks.get("vector_data_type"))
    _status(output, "Embedding dimensions", results.checks.get("embedding_dimensions"))
    _status(output, "Model metadata", results.checks.get("model_metadata"))
    _status(output, "Preprocessing version", results.checks.get("preprocessing_version"))
    _status(output, "Content hash constraint", results.checks.get("content_hash_constraint"))
    _status(output, "Composite uniqueness", results.checks.get("composite_uniqueness"))
    _status(output, "Required indexes", results.checks.get("required_indexes"))

    print("\nSECURITY", file=output)
    _status(output, "Row Level Security", results.checks.get("row_level_security"))
    _status(output, "Anonymous access restricted", results.checks.get("anonymous_access_restricted"))
    _status(output, "Authenticated access restricted", results.checks.get("authenticated_access_restricted"))
    _status(output, "Effective column privileges", results.checks.get("effective_column_privileges"))
    _status(output, "Credential redaction", results.checks.get("credential_redaction"))
    _status(output, "Vector redaction", results.checks.get("vector_redaction"))

    print("\nDATA INTEGRITY", file=output)
    _metric(output, "Selected contract", results.metrics.get("selected_contract"))
    _metric(output, "Historical grievance count", results.metrics.get("total_history"))
    _metric(output, "Eligible historical grievances", results.metrics.get("eligible_history"))
    _metric(output, "Excluded historical grievances", results.metrics.get("excluded_history"))
    _metric(output, "Embedding count", results.metrics.get("embedding_count"))
    _metric(
        output,
        "Selected contract embeddings",
        results.metrics.get("selected_contract_embeddings"),
    )
    _metric(
        output,
        "Embedded eligible grievances",
        results.metrics.get("embedded_eligible"),
    )
    _metric(output, "Missing eligible embeddings", results.metrics.get("missing_eligible_embeddings"))
    _metric(output, "Stale eligible embeddings", results.metrics.get("stale_eligible"))
    _metric(output, "Freshness", results.metrics.get("freshness", "NOT_EVALUATED"))
    _status(output, "Duplicate embeddings", results.checks.get("duplicate_embeddings"))
    _status(output, "Orphan embeddings", results.checks.get("orphan_embeddings"))
    _status(output, "Invalid dimensions", results.checks.get("invalid_dimensions"))
    _status(output, "Invalid vector norms", results.checks.get("invalid_vector_norms"))
    _metric(output, "Coverage percentage", results.metrics.get("coverage_percentage"))
    _metric(
        output,
        "Embedding data readiness",
        results.metrics.get("data_readiness", "UNAVAILABLE"),
    )

    contract_summaries = results.metrics.get("contract_summaries")
    if isinstance(contract_summaries, list) and contract_summaries:
        eligible = results.metrics.get("eligible_history")
        print("\nCONTRACT SUMMARIES", file=output)
        for item in contract_summaries:
            label = (
                f"{item['embedding_model']} | {item['model_version']} | "
                f"{item['preprocessing_version']} | {item['embedding_dimension']}d"
            )
            print(
                f"{label:<64} {item['eligible_covered']}/{eligible} eligible "
                f"({item['stored_rows']} stored)",
                file=output,
            )

    print("\nRETRIEVAL", file=output)
    _status(output, "Cosine distance operator", results.checks.get("cosine_distance_operator"))
    _status(
        output,
        "Deterministic vector smoke test",
        results.checks.get("deterministic_vector_smoke_test"),
    )
    _status(output, "Metadata filtering", results.checks.get("metadata_filtering"))
    _status(output, "Repository availability", results.checks.get("repository_availability"))
    _status(output, "Service availability", results.checks.get("service_availability"))

    passed = results.complete()
    passed_count = sum(1 for name in MANDATORY_CHECKS if results.checks.get(name) is True)
    failed_count = sum(1 for name in MANDATORY_CHECKS if results.checks.get(name) is False)
    skipped_count = len(MANDATORY_CHECKS) - passed_count - failed_count

    print("\nMANDATORY CHECKS", file=output)
    print(f"{'Mandatory checks passed':<35} {passed_count}/{len(MANDATORY_CHECKS)}", file=output)
    _metric(output, "Mandatory checks failed", failed_count)
    _metric(output, "Mandatory checks skipped", skipped_count)
    _status(output, "Infrastructure readiness", passed)

    if diagnostic_message is not None:
        print(f"\nDIAGNOSTIC {diagnostic_message}", file=output)

    print(
        "\nFINAL RESULT                        " + ("PASS" if passed else "FAIL"),
        file=output,
    )
    print(output.getvalue(), end="")
    return 0 if passed else 1


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_argument_parser()
    args = parser.parse_args(argv)
    try:
        contract = resolve_verification_contract(
            embedding_model=args.embedding_model,
            model_version=args.model_version,
            preprocessing_version=args.preprocessing_version,
        )
    except ValueError as exc:
        output = io.StringIO()
        print("NYAY SAATHI - PHASE 4A.1 VECTOR VERIFICATION", file=output)
        print("\nDATA INTEGRITY", file=output)
        _metric(output, "Embedding data readiness", "UNAVAILABLE")
        print("\nMANDATORY CHECKS", file=output)
        print(f"{'Mandatory checks passed':<35} 0/{len(MANDATORY_CHECKS)}", file=output)
        _status(output, "Infrastructure readiness", False)
        print(
            f"\nDIAGNOSTIC {sanitized_exception_diagnostic('contract_validation', exc)}",
            file=output,
        )
        print("\nFINAL RESULT                        FAIL", file=output)
        print(output.getvalue(), end="")
        return 1

    return verify_embeddings(
        contract=contract,
        evaluate_freshness=bool(args.evaluate_freshness),
    )


if __name__ == "__main__":
    raise SystemExit(main())
