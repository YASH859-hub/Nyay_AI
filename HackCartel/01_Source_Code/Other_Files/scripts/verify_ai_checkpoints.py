"""Offline and PostgreSQL 17 verifier for Phase 6 LangGraph PostgresSaver checkpoints."""

from __future__ import annotations

import argparse
from datetime import UTC, datetime
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace
from typing import Any
import uuid

from langgraph.checkpoint.postgres import PostgresSaver
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine, make_url

from backend.app.core.config import Settings
from backend.app.core.exceptions import DatabaseNotConfiguredError
from backend.app.database.catalog import load_catalog
from backend.app.intelligence.orchestration import (
    CatalogPolicyMasterAdapter,
)
import backend.app.intelligence.orchestration.checkpointer as checkpointer_mod
from backend.app.services.ai_orchestration import AIOrchestrationService
from backend.app.intelligence.orchestration.checkpointer import (
    close_postgres_checkpointer,
    get_postgres_checkpointer,
    verify_checkpoint_schema,
)
from backend.app.intelligence.orchestration.redaction import redact_text
from backend.app.services.exceptions import ServiceUnavailableError

_REPO_ROOT = Path(__file__).resolve().parents[1]
MIGRATION_009_PATH = _REPO_ROOT / "scripts" / "sql" / "migrations" / "009_ai_checkpoints.sql"
ROLLBACK_009_PATH = _REPO_ROOT / "scripts" / "sql" / "rollback" / "009_ai_checkpoints.sql"
VERIFICATION_6_SQL_PATH = (
    _REPO_ROOT / "scripts" / "sql" / "verification" / "phase_6_ai_checkpoints.sql"
)

EXPECTED_COLUMNS: dict[str, dict[str, tuple[str, bool]]] = {
    "checkpoint_migrations": {
        "v": ("integer", True),
    },
    "checkpoints": {
        "thread_id": ("text", True),
        "checkpoint_ns": ("text", True),
        "checkpoint_id": ("text", True),
        "parent_checkpoint_id": ("text", False),
        "type": ("text", False),
        "checkpoint": ("jsonb", True),
        "metadata": ("jsonb", True),
    },
    "checkpoint_blobs": {
        "thread_id": ("text", True),
        "checkpoint_ns": ("text", True),
        "channel": ("text", True),
        "version": ("text", True),
        "type": ("text", True),
        "blob": ("bytea", False),
    },
    "checkpoint_writes": {
        "thread_id": ("text", True),
        "checkpoint_ns": ("text", True),
        "checkpoint_id": ("text", True),
        "task_id": ("text", True),
        "idx": ("integer", True),
        "channel": ("text", True),
        "type": ("text", False),
        "blob": ("bytea", True),
        "task_path": ("text", True),
    },
}

EXPECTED_INDEXES = (
    "checkpoints_thread_id_idx",
    "checkpoint_blobs_thread_id_idx",
    "checkpoint_writes_thread_id_idx",
)

EXPECTED_COLUMN_DEFAULTS: dict[tuple[str, str], str] = {
    ("checkpoints", "checkpoint_ns"): "''::text",
    ("checkpoints", "metadata"): "'{}'::jsonb",
    ("checkpoint_blobs", "checkpoint_ns"): "''::text",
    ("checkpoint_writes", "checkpoint_ns"): "''::text",
    ("checkpoint_writes", "task_path"): "''::text",
}

OFFLINE_MANDATORY_CHECKS = frozenset(
    {
        "migration_009_sql_contract",
        "rollback_009_guard_contract",
        "verification_sql_read_only_contract",
        "checkpointer_fail_closed_unconfigured",
        "no_silent_memory_fallback_in_production",
        "secret_and_pii_redaction",
    }
)

DOCKER_MANDATORY_CHECKS = OFFLINE_MANDATORY_CHECKS | frozenset(
    {
        "pg_disposable_db_validated",
        "pg_migration_009_tables_in_app_only",
        "pg_columns_match_postgres_saver",
        "pg_primary_keys_and_indexes",
        "pg_migration_version_metadata",
        "pg_rls_and_client_privileges_restricted",
        "pg_least_privileged_runtime_operations",
        "pg_checkpointer_pool_roundtrip_and_isolation",
        "pg_shared_data_preserved",
    }
)

HOSTED_MANDATORY_CHECKS = frozenset(
    {
        "hosted_opt_in_verified",
        "hosted_db_connection",
        "hosted_read_only_transaction",
        "hosted_tables_and_columns",
        "hosted_primary_keys_and_indexes",
        "hosted_migration_version_metadata",
        "hosted_rls_and_client_privileges",
    }
)


def _sanitized_error(exc: BaseException) -> str:
    return f"{type(exc).__name__}"


def _verify_offline_contracts() -> dict[str, str]:
    results: dict[str, str] = {}

    # 1. Migration 009 SQL matches installed PostgresSaver.MIGRATIONS (0..9) + security controls.
    try:
        mig_sql = MIGRATION_009_PATH.read_text(encoding="utf-8")
        expected_max = len(PostgresSaver.MIGRATIONS) - 1
        assert expected_max == 9, f"Unexpected PostgresSaver migration count {expected_max + 1}"
        assert "CONCURRENTLY" not in mig_sql.upper()
        for tbl, cols in EXPECTED_COLUMNS.items():
            qual = f"app.{tbl}"
            assert qual in mig_sql
            assert f"ALTER TABLE {qual} ENABLE ROW LEVEL SECURITY" in mig_sql
            assert f"REVOKE ALL ON TABLE {qual} FROM PUBLIC" in mig_sql
            assert f"REVOKE ALL ON TABLE {qual} FROM anon" in mig_sql
            assert f"REVOKE ALL ON TABLE {qual} FROM authenticated" in mig_sql
            for col in cols:
                assert col in mig_sql
        for idx in EXPECTED_INDEXES:
            assert idx in mig_sql
        assert "VALUES (0), (1), (2), (3), (4), (5), (6), (7), (8), (9)" in mig_sql
        results["migration_009_sql_contract"] = "PASS"
    except Exception:
        results["migration_009_sql_contract"] = "FAIL"

    # 2. Rollback 009 guard.
    try:
        rb_sql = ROLLBACK_009_PATH.read_text(encoding="utf-8")
        assert "app.allow_ai_checkpoint_rollback" in rb_sql
        assert "Rollback blocked" in rb_sql
        assert "DROP TABLE IF EXISTS app.checkpoint_writes;" in rb_sql
        results["rollback_009_guard_contract"] = "PASS"
    except Exception:
        results["rollback_009_guard_contract"] = "FAIL"

    # 3. Verification SQL strictly read-only.
    try:
        ver_sql = VERIFICATION_6_SQL_PATH.read_text(encoding="utf-8")
        assert ver_sql.lstrip().startswith("--")
        assert "BEGIN TRANSACTION READ ONLY;" in ver_sql
        for tbl in EXPECTED_COLUMNS:
            assert tbl in ver_sql
        results["verification_sql_read_only_contract"] = "PASS"
    except Exception:
        results["verification_sql_read_only_contract"] = "FAIL"

    # 4. Fail-closed unconfigured / unmigrated checkpointer.
    close_postgres_checkpointer()
    try:
        failed_unconfigured = False
        try:
            get_postgres_checkpointer(Settings(_env_file=None, database_url=None))
        except DatabaseNotConfiguredError:
            failed_unconfigured = True

        class _BadCursor:
            def __enter__(self):
                return self

            def __exit__(self, *_a):
                return False

            def execute(self, _sql):
                return None

            def fetchone(self):
                return {"search_path_ok": False, "tbl_cnt": 0}

        failed_unmigrated = False
        try:
            verify_checkpoint_schema(SimpleNamespace(_cursor=lambda: _BadCursor()))  # type: ignore[arg-type]
        except ServiceUnavailableError:
            failed_unmigrated = True

        results["checkpointer_fail_closed_unconfigured"] = (
            "PASS" if (failed_unconfigured and failed_unmigrated) else "FAIL"
        )
    except Exception:
        results["checkpointer_fail_closed_unconfigured"] = "FAIL"
    finally:
        close_postgres_checkpointer()

    # 5. Production AIOrchestrationService never falls back to MemorySaver when DB is missing.
    close_postgres_checkpointer()
    orig_get_settings = checkpointer_mod.get_settings
    try:
        checkpointer_mod.get_settings = lambda: Settings(_env_file=None, database_url=None)
        failed_closed = False
        try:
            AIOrchestrationService(master_port=CatalogPolicyMasterAdapter(load_catalog()))
        except (DatabaseNotConfiguredError, ServiceUnavailableError):
            failed_closed = True
        results["no_silent_memory_fallback_in_production"] = (
            "PASS" if failed_closed else "FAIL"
        )
    except Exception:
        results["no_silent_memory_fallback_in_production"] = "FAIL"
    finally:
        checkpointer_mod.get_settings = orig_get_settings
        close_postgres_checkpointer()

    # 6. Secret & PII canary redaction before persistence.
    try:
        canary = (
            "bearer eyJhbGciOiJFUzI1NiJ9.payload.sig "
            "postgresql://user:supersecret@db.internal:5432/nyay "
            "sk-testcanarysecret1234567890 "
            "password=CanaryPassword99 "
            "citizen@example.com +91 9876543210 1234-5678-9012"
        )
        redacted = redact_text(canary)
        forbidden = (
            "eyJhbGciOiJFUzI1NiJ9",
            "supersecret",
            "postgresql://",
            "sk-testcanarysecret1234567890",
            "CanaryPassword99",
            "citizen@example.com",
            "9876543210",
            "1234-5678-9012",
        )
        assert all(tok not in redacted for tok in forbidden)
        results["secret_and_pii_redaction"] = "PASS"
    except Exception:
        results["secret_and_pii_redaction"] = "FAIL"

    return results


def verify_checkpoint_db_contract(
    engine: Engine,
    *,
    prefix: str = "pg_",
) -> dict[str, str]:
    """Verify schema, columns vs PostgresSaver, PK/indexes, versions, RLS & grants on PG17."""
    out: dict[str, str] = {}
    tbl_key = f"{prefix}migration_009_tables_in_app_only" if prefix == "pg_" else f"{prefix}tables_and_columns"
    expected_max_ver = len(PostgresSaver.MIGRATIONS) - 1

    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))

        app_tables = set(
            conn.execute(
                text(
                    "SELECT c.relname "
                    "FROM pg_catalog.pg_class AS c "
                    "JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace "
                    "WHERE n.nspname = 'app' "
                    "  AND c.relkind IN ('r', 'p') "
                    "  AND c.relname IN ('checkpoint_migrations', 'checkpoints', 'checkpoint_blobs', 'checkpoint_writes')"
                )
            ).scalars().all()
        )
        public_tables = set(
            conn.execute(
                text(
                    "SELECT c.relname "
                    "FROM pg_catalog.pg_class AS c "
                    "JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace "
                    "WHERE n.nspname = 'public' "
                    "  AND c.relname IN ('checkpoint_migrations', 'checkpoints', 'checkpoint_blobs', 'checkpoint_writes')"
                )
            ).scalars().all()
        )
        tables_ok = app_tables == set(EXPECTED_COLUMNS.keys()) and not public_tables
        if prefix == "pg_":
            out["pg_migration_009_tables_in_app_only"] = "PASS" if tables_ok else "FAIL"

        # Columns match exact types, nullability, and server defaults of PostgresSaver v0..9
        col_rows = conn.execute(
            text(
                "SELECT c.relname, a.attname, pg_catalog.format_type(a.atttypid, a.atttypmod), "
                "a.attnotnull, pg_catalog.pg_get_expr(ad.adbin, ad.adrelid) AS def_expr "
                "FROM pg_catalog.pg_attribute AS a "
                "JOIN pg_catalog.pg_class AS c ON c.oid = a.attrelid "
                "JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace "
                "LEFT JOIN pg_catalog.pg_attrdef AS ad ON ad.adrelid = a.attrelid AND ad.adnum = a.attnum "
                "WHERE n.nspname = 'app' "
                "  AND c.relname IN ('checkpoint_migrations', 'checkpoints', 'checkpoint_blobs', 'checkpoint_writes') "
                "  AND a.attnum > 0 AND NOT a.attisdropped"
            )
        ).all()
        actual_cols: dict[str, dict[str, tuple[str, bool]]] = {}
        actual_defaults: dict[tuple[str, str], str] = {}
        for r_tbl, r_col, r_typ, r_nn, r_def in col_rows:
            tbl_s = str(r_tbl)
            col_s = str(r_col)
            actual_cols.setdefault(tbl_s, {})[col_s] = (str(r_typ), bool(r_nn))
            if (tbl_s, col_s) in EXPECTED_COLUMN_DEFAULTS and r_def is not None:
                actual_defaults[(tbl_s, col_s)] = str(r_def).strip()

        cols_ok = actual_cols == EXPECTED_COLUMNS and actual_defaults == EXPECTED_COLUMN_DEFAULTS
        if prefix == "pg_":
            out["pg_columns_match_postgres_saver"] = "PASS" if cols_ok else "FAIL"
        else:
            out[tbl_key] = "PASS" if (tables_ok and cols_ok) else "FAIL"

        # Primary keys (exact ordered columns) and indexes (exact parent table & column)
        pk_rows = conn.execute(
            text(
                "SELECT c.relname, ARRAY_AGG(a.attname ORDER BY ord.n)::text[] AS cols "
                "FROM pg_catalog.pg_constraint AS con "
                "JOIN pg_catalog.pg_class AS c ON c.oid = con.conrelid "
                "JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace "
                "JOIN LATERAL pg_catalog.unnest(con.conkey) WITH ORDINALITY AS ord(attnum, n) ON TRUE "
                "JOIN pg_catalog.pg_attribute AS a "
                "  ON a.attrelid = con.conrelid AND a.attnum = ord.attnum "
                "WHERE n.nspname = 'app' "
                "  AND con.contype = 'p' AND con.convalidated "
                "  AND c.relname IN ('checkpoint_migrations', 'checkpoints', 'checkpoint_blobs', 'checkpoint_writes') "
                "GROUP BY c.relname"
            )
        ).all()
        actual_pks = {str(tbl): list(cols) for tbl, cols in pk_rows}
        expected_pks = {
            "checkpoint_migrations": ["v"],
            "checkpoints": ["thread_id", "checkpoint_ns", "checkpoint_id"],
            "checkpoint_blobs": ["thread_id", "checkpoint_ns", "channel", "version"],
            "checkpoint_writes": ["thread_id", "checkpoint_ns", "checkpoint_id", "task_id", "idx"],
        }
        idx_rows = conn.execute(
            text(
                "SELECT idx.relname, c.relname AS parent_tbl, ARRAY_AGG(a.attname ORDER BY ord.n)::text[] AS cols "
                "FROM pg_catalog.pg_index AS i "
                "JOIN pg_catalog.pg_class AS idx ON idx.oid = i.indexrelid "
                "JOIN pg_catalog.pg_namespace AS n ON n.oid = idx.relnamespace "
                "JOIN pg_catalog.pg_class AS c ON c.oid = i.indrelid "
                "JOIN LATERAL pg_catalog.unnest(i.indkey) WITH ORDINALITY AS ord(attnum, n) ON TRUE "
                "JOIN pg_catalog.pg_attribute AS a "
                "  ON a.attrelid = i.indrelid AND a.attnum = ord.attnum "
                "WHERE n.nspname = 'app' "
                "  AND i.indisvalid AND i.indisready "
                "  AND idx.relname IN ('checkpoints_thread_id_idx', 'checkpoint_blobs_thread_id_idx', 'checkpoint_writes_thread_id_idx') "
                "GROUP BY idx.relname, c.relname"
            )
        ).all()
        actual_indexes = {str(idx): (str(parent), list(cols)) for idx, parent, cols in idx_rows}
        expected_index_defs = {
            "checkpoints_thread_id_idx": ("checkpoints", ["thread_id"]),
            "checkpoint_blobs_thread_id_idx": ("checkpoint_blobs", ["thread_id"]),
            "checkpoint_writes_thread_id_idx": ("checkpoint_writes", ["thread_id"]),
        }
        pk_idx_ok = actual_pks == expected_pks and actual_indexes == expected_index_defs
        out[f"{prefix}primary_keys_and_indexes"] = "PASS" if pk_idx_ok else "FAIL"

        # Migration version metadata
        mig_ok = False
        if "checkpoint_migrations" in app_tables:
            versions = list(
                conn.execute(text("SELECT v FROM app.checkpoint_migrations ORDER BY v"))
                .scalars()
                .all()
            )
            mig_ok = versions == list(range(expected_max_ver + 1))
        out[f"{prefix}migration_version_metadata"] = "PASS" if mig_ok else "FAIL"

        # RLS enabled + zero policies + zero PUBLIC/anon/authenticated table or column privileges
        rls_rows = conn.execute(
            text(
                "SELECT c.relname, c.relrowsecurity "
                "FROM pg_catalog.pg_class AS c "
                "JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace "
                "WHERE n.nspname = 'app' "
                "  AND c.relname IN ('checkpoint_migrations', 'checkpoints', 'checkpoint_blobs', 'checkpoint_writes')"
            )
        ).all()
        rls_ok = len(rls_rows) == 4 and all(bool(r[1]) for r in rls_rows)

        policy_cnt = int(
            conn.execute(
                text(
                    "SELECT COUNT(*) FROM pg_catalog.pg_policies "
                    "WHERE schemaname = 'app' "
                    "  AND tablename IN ('checkpoint_migrations', 'checkpoints', 'checkpoint_blobs', 'checkpoint_writes')"
                )
            ).scalar_one()
        )

        exposed_tbl = int(
            conn.execute(
                text(
                    "SELECT COUNT(*) FROM information_schema.role_table_grants "
                    "WHERE table_schema = 'app' "
                    "  AND table_name IN ('checkpoint_migrations', 'checkpoints', 'checkpoint_blobs', 'checkpoint_writes') "
                    "  AND grantee IN ('PUBLIC', 'anon', 'authenticated')"
                )
            ).scalar_one()
        )
        exposed_col = int(
            conn.execute(
                text(
                    "SELECT COUNT(*) FROM information_schema.role_column_grants "
                    "WHERE table_schema = 'app' "
                    "  AND table_name IN ('checkpoint_migrations', 'checkpoints', 'checkpoint_blobs', 'checkpoint_writes') "
                    "  AND grantee IN ('PUBLIC', 'anon', 'authenticated')"
                )
            ).scalar_one()
        )
        eff_role_exposed = int(
            conn.execute(
                text(
                    "SELECT COUNT(*) "
                    "FROM pg_catalog.pg_class AS c "
                    "JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace "
                    "CROSS JOIN pg_catalog.pg_roles AS r "
                    "WHERE n.nspname = 'app' "
                    "  AND c.relkind IN ('r', 'p') "
                    "  AND c.relname IN ('checkpoint_migrations', 'checkpoints', 'checkpoint_blobs', 'checkpoint_writes') "
                    "  AND r.rolname IN ('anon', 'authenticated') "
                    "  AND ("
                    "    pg_catalog.has_table_privilege(r.rolname, c.oid, 'SELECT') "
                    "    OR pg_catalog.has_table_privilege(r.rolname, c.oid, 'INSERT') "
                    "    OR pg_catalog.has_table_privilege(r.rolname, c.oid, 'UPDATE') "
                    "    OR pg_catalog.has_table_privilege(r.rolname, c.oid, 'DELETE') "
                    "    OR pg_catalog.has_any_column_privilege(r.rolname, c.oid, 'SELECT') "
                    "    OR pg_catalog.has_any_column_privilege(r.rolname, c.oid, 'INSERT') "
                    "    OR pg_catalog.has_any_column_privilege(r.rolname, c.oid, 'UPDATE') "
                    "  )"
                )
            ).scalar_one()
        )
        sec_ok = rls_ok and policy_cnt == 0 and exposed_tbl == 0 and exposed_col == 0 and eff_role_exposed == 0
        sec_key = (
            "pg_rls_and_client_privileges_restricted"
            if prefix == "pg_"
            else f"{prefix}rls_and_client_privileges"
        )
        out[sec_key] = "PASS" if sec_ok else "FAIL"
        conn.rollback()

    return out


def _run_docker_checks() -> dict[str, str]:
    results = _verify_offline_contracts()
    from backend.tests.ai_checkpoint_db_support import (
        LEAST_PRIVILEGED_RUNTIME_PASSWORD,
        LEAST_PRIVILEGED_RUNTIME_ROLE,
        build_role_database_url,
        collect_phase6_table_fingerprints,
        ensure_least_privileged_runtime_role,
        validate_disposable_grievance_bootstrap,
    )

    try:
        bootstrap = validate_disposable_grievance_bootstrap()
        results["pg_disposable_db_validated"] = "PASS"
    except Exception:
        results["pg_disposable_db_validated"] = "FAIL"
        for k in DOCKER_MANDATORY_CHECKS - set(results):
            results[k] = "SKIPPED"
        return results

    try:
        with bootstrap.engine.connect() as conn:
            conn.execute(text("SET TRANSACTION READ ONLY"))
            before_counts, before_digests = collect_phase6_table_fingerprints(conn)
            conn.rollback()

        results.update(verify_checkpoint_db_contract(bootstrap.engine, prefix="pg_"))

        # Ensure least-privileged runtime role exists and can run PostgresSaver WITHOUT DDL/migration privileges.
        ensure_least_privileged_runtime_role(bootstrap.engine)
        runtime_url = build_role_database_url(
            bootstrap.url,
            username=LEAST_PRIVILEGED_RUNTIME_ROLE,
            password=LEAST_PRIVILEGED_RUNTIME_PASSWORD,
        )
        runtime_settings = Settings(_env_file=None, database_url=runtime_url)
        close_postgres_checkpointer()
        lp_ok = False
        roundtrip_ok = False
        sentinel_thread = f"verify-ai-cp-{uuid.uuid4().hex[:12]}"
        try:
            saver = get_postgres_checkpointer(runtime_settings)
            # Runtime must NOT have schema/table DDL or checkpoint_migrations mutation privileges.
            ddl_blocked = False
            mig_write_blocked = False
            with saver._cursor() as cur:
                try:
                    cur.execute("CREATE TABLE app.verify_runtime_ddl_probe (id integer)")
                except Exception:
                    ddl_blocked = True
                try:
                    cur.execute("INSERT INTO app.checkpoint_migrations (v) VALUES (99)")
                except Exception:
                    mig_write_blocked = True

            # Verify least-privileged write/read/isolation using PostgresSaver directly on temp thread.
            cfg = {"configurable": {"thread_id": sentinel_thread, "checkpoint_ns": "verify"}}
            cp_id = f"cp-{uuid.uuid4().hex[:8]}"
            checkpoint_payload = {
                "v": 4,
                "id": cp_id,
                "ts": datetime.now(UTC).isoformat(),
                "channel_values": {"status": "VERIFIED", "note": "मराठी तपासणी", "blob_meta": {"ok": True}},
                "channel_versions": {"status": "1", "note": "1", "blob_meta": "1"},
                "versions_seen": {},
                "updated_channels": ["status", "note", "blob_meta"],
            }
            next_cfg = saver.put(cfg, checkpoint_payload, {"source": "loop", "step": 0, "writes": {}}, {"status": "1", "note": "1", "blob_meta": "1"})
            fetched = saver.get_tuple(next_cfg)
            wrong_ns = saver.get_tuple({"configurable": {"thread_id": sentinel_thread, "checkpoint_ns": "other"}})

            close_postgres_checkpointer()
            saver_reopened = get_postgres_checkpointer(runtime_settings)
            fetched_after_reopen = saver_reopened.get_tuple(next_cfg)

            lp_ok = ddl_blocked and mig_write_blocked and fetched is not None and fetched_after_reopen is not None
            roundtrip_ok = (
                fetched is not None
                and fetched.checkpoint["channel_values"]["note"] == "मराठी तपासणी"
                and fetched.checkpoint["channel_values"]["blob_meta"] == {"ok": True}
                and wrong_ns is None
                and fetched_after_reopen is not None
                and fetched_after_reopen.checkpoint["id"] == cp_id
            )
        finally:
            close_postgres_checkpointer()
            # Clean ONLY our own synthetic verification thread.
            with bootstrap.engine.begin() as conn:
                conn.execute(
                    text("DELETE FROM app.checkpoint_writes WHERE thread_id = :tid"),
                    {"tid": sentinel_thread},
                )
                conn.execute(
                    text("DELETE FROM app.checkpoint_blobs WHERE thread_id = :tid"),
                    {"tid": sentinel_thread},
                )
                conn.execute(
                    text("DELETE FROM app.checkpoints WHERE thread_id = :tid"),
                    {"tid": sentinel_thread},
                )

        results["pg_least_privileged_runtime_operations"] = "PASS" if lp_ok else "FAIL"
        results["pg_checkpointer_pool_roundtrip_and_isolation"] = "PASS" if roundtrip_ok else "FAIL"

        with bootstrap.engine.connect() as conn:
            conn.execute(text("SET TRANSACTION READ ONLY"))
            after_counts, after_digests = collect_phase6_table_fingerprints(conn)
            conn.rollback()
        results["pg_shared_data_preserved"] = (
            "PASS"
            if (before_counts == after_counts and before_digests == after_digests)
            else "FAIL"
        )
    except Exception:
        for k in DOCKER_MANDATORY_CHECKS - set(results):
            results[k] = "FAIL"
    finally:
        bootstrap.engine.dispose()

    return results


def _run_hosted_read_only_checks() -> dict[str, str]:
    results: dict[str, str] = {}
    if os.getenv("HOSTED_VERIFY_OPT_IN", "").lower() != "true":
        for k in HOSTED_MANDATORY_CHECKS:
            results[k] = "FAIL" if k == "hosted_opt_in_verified" else "SKIPPED"
        return results
    raw_url = os.getenv("DATABASE_URL", "").strip()
    if not raw_url:
        results["hosted_opt_in_verified"] = "PASS"
        results["hosted_db_connection"] = "FAIL"
        for k in HOSTED_MANDATORY_CHECKS - set(results):
            results[k] = "SKIPPED"
        return results
    results["hosted_opt_in_verified"] = "PASS"
    parsed = make_url(raw_url).set(drivername="postgresql+psycopg")
    engine = create_engine(parsed.render_as_string(hide_password=False))
    try:
        with engine.connect() as conn:
            conn.execute(text("SET TRANSACTION READ ONLY"))
            ro_val = conn.execute(text("SHOW transaction_read_only")).scalar_one()
            results["hosted_db_connection"] = "PASS"
            results["hosted_read_only_transaction"] = "PASS" if str(ro_val).lower() == "on" else "FAIL"
            conn.rollback()
        results.update(verify_checkpoint_db_contract(engine, prefix="hosted_"))
    except Exception as exc:
        results["hosted_db_connection"] = f"FAIL ({_sanitized_error(exc)})"
    finally:
        engine.dispose()
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify Phase 6 LangGraph PostgresSaver checkpoints.")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--offline", action="store_true", help="Run offline contract & redaction verification.")
    group.add_argument("--docker", action="store_true", help="Run offline + disposable PostgreSQL 17 verification.")
    group.add_argument(
        "--hosted-read-only",
        action="store_true",
        help="Run explicitly opted-in read-only hosted Supabase verification.",
    )
    args = parser.parse_args(argv)

    if args.docker:
        mode = "DOCKER"
        mandatory = DOCKER_MANDATORY_CHECKS
        results = _run_docker_checks()
    elif args.hosted_read_only:
        mode = "HOSTED READ-ONLY"
        mandatory = HOSTED_MANDATORY_CHECKS
        results = _run_hosted_read_only_checks()
    else:
        mode = "OFFLINE"
        mandatory = OFFLINE_MANDATORY_CHECKS
        results = _verify_offline_contracts()

    print(f"PHASE 6 AI CHECKPOINTS VERIFICATION ({mode})")
    passed = 0
    for name in sorted(mandatory):
        status = results.get(name, "SKIPPED")
        if status == "PASS":
            passed += 1
        print(f"{name:<48} {status}")

    overall = passed == len(mandatory)
    print(f"Mandatory checks passed: {passed}/{len(mandatory)}")
    print(f"FINAL RESULT: {'PASS' if overall else 'FAIL'}")
    return 0 if overall else 1


if __name__ == "__main__":
    raise SystemExit(main())
