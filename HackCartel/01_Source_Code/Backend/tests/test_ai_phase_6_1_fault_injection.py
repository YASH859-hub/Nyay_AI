"""Isolated PostgreSQL 17 fault-injection tests for Phase 6.1 FIX-08 hardening."""

from __future__ import annotations

import os
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url

import backend.app.intelligence.orchestration.checkpointer as checkpointer_mod
from backend.app.core.config import Settings
from backend.app.core.exceptions import DatabaseNotConfiguredError
from backend.app.intelligence.orchestration import (
    close_postgres_checkpointer,
    get_postgres_checkpointer,
)
from backend.app.services.exceptions import ServiceUnavailableError
from backend.tests.ai_checkpoint_db_support import (
    LEAST_PRIVILEGED_RUNTIME_PASSWORD,
    LEAST_PRIVILEGED_RUNTIME_ROLE,
    build_role_database_url,
    cleanup_isolated_grievance_database,
    ensure_least_privileged_runtime_role,
    provision_isolated_phase6_database,
    validate_disposable_grievance_bootstrap,
)
from scripts.verify_ai_checkpoints import verify_checkpoint_db_contract

pytestmark = pytest.mark.integration


def _open_isolated_db():
    if os.getenv("RUN_DB_INTEGRATION_TESTS", "").lower() != "true":
        pytest.skip("Set RUN_DB_INTEGRATION_TESTS=true to run PostgreSQL fault-injection tests.")
    bootstrap = validate_disposable_grievance_bootstrap()
    try:
        isolated = provision_isolated_phase6_database(
            bootstrap,
            apply_migration_005_flag=False,
            apply_migration_009_flag=True,
            create_runtime_role=True,
        )
    except BaseException:
        bootstrap.engine.dispose()
        raise
    return bootstrap, isolated


def _runtime_settings(isolated, *, role: str = LEAST_PRIVILEGED_RUNTIME_ROLE, pwd: str = LEAST_PRIVILEGED_RUNTIME_PASSWORD) -> Settings:
    return Settings(
        _env_file=None,
        database_url=build_role_database_url(
            isolated.url,
            username=role,
            password=pwd,
        ),
    )


def test_fault_wrong_pk_order_wrong_index_target_and_corrupted_defaults_rejected() -> None:
    bootstrap, isolated = _open_isolated_db()
    try:
        # Healthy baseline must pass
        baseline = verify_checkpoint_db_contract(isolated.engine)
        assert baseline["pg_primary_keys_and_indexes"] == "PASS"
        assert baseline["pg_columns_match_postgres_saver"] == "PASS"

        # 1. Wrong PK column order: (checkpoint_id, thread_id, checkpoint_ns)
        with isolated.engine.begin() as conn:
            conn.execute(text("ALTER TABLE app.checkpoints DROP CONSTRAINT checkpoints_pkey"))
            conn.execute(
                text(
                    "ALTER TABLE app.checkpoints ADD CONSTRAINT checkpoints_pkey "
                    "PRIMARY KEY (checkpoint_id, thread_id, checkpoint_ns)"
                )
            )
        close_postgres_checkpointer()
        with pytest.raises(ServiceUnavailableError):
            get_postgres_checkpointer(_runtime_settings(isolated))
        assert verify_checkpoint_db_contract(isolated.engine)["pg_primary_keys_and_indexes"] == "FAIL"

        # Restore PK order & confirm healthy
        with isolated.engine.begin() as conn:
            conn.execute(text("ALTER TABLE app.checkpoints DROP CONSTRAINT checkpoints_pkey"))
            conn.execute(
                text(
                    "ALTER TABLE app.checkpoints ADD CONSTRAINT checkpoints_pkey "
                    "PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id)"
                )
            )
        assert verify_checkpoint_db_contract(isolated.engine)["pg_primary_keys_and_indexes"] == "PASS"

        # 2. Correctly named index with wrong target column
        with isolated.engine.begin() as conn:
            conn.execute(text("DROP INDEX app.checkpoints_thread_id_idx"))
            conn.execute(
                text("CREATE INDEX checkpoints_thread_id_idx ON app.checkpoints (checkpoint_id)")
            )
        close_postgres_checkpointer()
        with pytest.raises(ServiceUnavailableError):
            get_postgres_checkpointer(_runtime_settings(isolated))
        assert verify_checkpoint_db_contract(isolated.engine)["pg_primary_keys_and_indexes"] == "FAIL"

        # Restore index & confirm healthy
        with isolated.engine.begin() as conn:
            conn.execute(text("DROP INDEX app.checkpoints_thread_id_idx"))
            conn.execute(text("CREATE INDEX checkpoints_thread_id_idx ON app.checkpoints (thread_id)"))
        assert verify_checkpoint_db_contract(isolated.engine)["pg_primary_keys_and_indexes"] == "PASS"

        # 3. Removed default on checkpoints.checkpoint_ns
        with isolated.engine.begin() as conn:
            conn.execute(text("ALTER TABLE app.checkpoints ALTER COLUMN checkpoint_ns DROP DEFAULT"))
        close_postgres_checkpointer()
        with pytest.raises(ServiceUnavailableError):
            get_postgres_checkpointer(_runtime_settings(isolated))
        assert verify_checkpoint_db_contract(isolated.engine)["pg_columns_match_postgres_saver"] == "FAIL"

        # Restore checkpoint_ns default & confirm healthy
        with isolated.engine.begin() as conn:
            conn.execute(text("ALTER TABLE app.checkpoints ALTER COLUMN checkpoint_ns SET DEFAULT ''"))
        assert verify_checkpoint_db_contract(isolated.engine)["pg_columns_match_postgres_saver"] == "PASS"

        # 4. Incorrect default on checkpoints.metadata
        with isolated.engine.begin() as conn:
            conn.exec_driver_sql(
                "ALTER TABLE app.checkpoints ALTER COLUMN metadata SET DEFAULT '{\"wrong\":1}'::jsonb"
            )
        close_postgres_checkpointer()
        with pytest.raises(ServiceUnavailableError):
            get_postgres_checkpointer(_runtime_settings(isolated))
        assert verify_checkpoint_db_contract(isolated.engine)["pg_columns_match_postgres_saver"] == "FAIL"

        # Restore metadata default & confirm healthy
        with isolated.engine.begin() as conn:
            conn.exec_driver_sql(
                "ALTER TABLE app.checkpoints ALTER COLUMN metadata SET DEFAULT '{}'::jsonb"
            )
        assert verify_checkpoint_db_contract(isolated.engine)["pg_columns_match_postgres_saver"] == "PASS"

        # 5. Wrong column type on checkpoints.metadata
        with isolated.engine.begin() as conn:
            conn.execute(text("ALTER TABLE app.checkpoints ALTER COLUMN metadata DROP DEFAULT"))
            conn.execute(text("ALTER TABLE app.checkpoints ALTER COLUMN metadata TYPE text USING metadata::text"))
        close_postgres_checkpointer()
        with pytest.raises(ServiceUnavailableError):
            get_postgres_checkpointer(_runtime_settings(isolated))
        assert verify_checkpoint_db_contract(isolated.engine)["pg_columns_match_postgres_saver"] == "FAIL"

        # Restore metadata type & default & confirm healthy
        with isolated.engine.begin() as conn:
            conn.execute(text("ALTER TABLE app.checkpoints ALTER COLUMN metadata TYPE jsonb USING metadata::jsonb"))
            conn.exec_driver_sql(
                "ALTER TABLE app.checkpoints ALTER COLUMN metadata SET DEFAULT '{}'::jsonb"
            )
        assert verify_checkpoint_db_contract(isolated.engine)["pg_columns_match_postgres_saver"] == "PASS"

        # 6. Wrong nullability on checkpoint_blobs.blob
        with isolated.engine.begin() as conn:
            conn.execute(text("ALTER TABLE app.checkpoint_blobs ALTER COLUMN blob SET NOT NULL"))
        close_postgres_checkpointer()
        with pytest.raises(ServiceUnavailableError):
            get_postgres_checkpointer(_runtime_settings(isolated))
        assert verify_checkpoint_db_contract(isolated.engine)["pg_columns_match_postgres_saver"] == "FAIL"

        with isolated.engine.begin() as conn:
            conn.execute(text("ALTER TABLE app.checkpoint_blobs ALTER COLUMN blob DROP NOT NULL"))
        assert verify_checkpoint_db_contract(isolated.engine)["pg_columns_match_postgres_saver"] == "PASS"
    finally:
        try:
            close_postgres_checkpointer()
        finally:
            try:
                cleanup_isolated_grievance_database(bootstrap, isolated)
            finally:
                bootstrap.engine.dispose()


def test_fault_unexpected_migration_version_and_restricted_nobypassrls_role_rejected() -> None:
    bootstrap, isolated = _open_isolated_db()
    tmp_role = f"nyay_tmp_norls_{uuid.uuid4().hex[:8]}"
    tmp_pwd = "nyay_tmp_norls_pwd"
    try:
        # 1. Extra unexpected migration row (v=10)
        with isolated.engine.begin() as conn:
            conn.execute(text("INSERT INTO app.checkpoint_migrations (v) VALUES (10)"))
        close_postgres_checkpointer()
        with pytest.raises(ServiceUnavailableError):
            get_postgres_checkpointer(_runtime_settings(isolated))
        assert verify_checkpoint_db_contract(isolated.engine)["pg_migration_version_metadata"] == "FAIL"

        with isolated.engine.begin() as conn:
            conn.execute(text("DELETE FROM app.checkpoint_migrations WHERE v = 10"))

        # 2. NOBYPASSRLS runtime role with table grants must fail closed without RLS visibility
        ensure_least_privileged_runtime_role(
            isolated.engine,
            role_name=tmp_role,
            password=tmp_pwd,
            grant_bypassrls=False,
        )
        close_postgres_checkpointer()
        with pytest.raises(ServiceUnavailableError):
            get_postgres_checkpointer(_runtime_settings(isolated, role=tmp_role, pwd=tmp_pwd))
    finally:
        try:
            close_postgres_checkpointer()
        finally:
            try:
                cleanup_isolated_grievance_database(bootstrap, isolated)
            finally:
                try:
                    with bootstrap.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
                        conn.exec_driver_sql(f'DROP ROLE IF EXISTS "{tmp_role}"')
                finally:
                    bootstrap.engine.dispose()


def test_fault_transaction_pooler_port_rejected_before_connect(monkeypatch) -> None:
    bootstrap, isolated = _open_isolated_db()
    primary_exc: BaseException | None = None
    try:
        pooler_url = (
            make_url(
                build_role_database_url(
                    isolated.url,
                    username=LEAST_PRIVILEGED_RUNTIME_ROLE,
                    password=LEAST_PRIVILEGED_RUNTIME_PASSWORD,
                )
            )
            .set(port=6543)
            .render_as_string(hide_password=False)
        )
        pool_calls = 0

        def _forbid_pool(*_args, **_kwargs):
            nonlocal pool_calls
            pool_calls += 1
            raise AssertionError("ConnectionPool must not be opened for transaction pooler port 6543")

        monkeypatch.setattr(checkpointer_mod, "ConnectionPool", _forbid_pool)
        close_postgres_checkpointer()
        with pytest.raises(DatabaseNotConfiguredError) as exc_info:
            get_postgres_checkpointer(Settings(_env_file=None, database_url=pooler_url))
        assert pool_calls == 0
        assert checkpointer_mod._CHECKPOINT_POOL is None
        assert LEAST_PRIVILEGED_RUNTIME_PASSWORD not in str(exc_info.value)
        assert "6543" in str(exc_info.value)
    except BaseException as exc:
        primary_exc = exc
        raise
    finally:
        try:
            close_postgres_checkpointer()
        except BaseException:
            if primary_exc is None:
                raise
        finally:
            try:
                cleanup_isolated_grievance_database(bootstrap, isolated)
            except BaseException:
                if primary_exc is None:
                    raise
            finally:
                bootstrap.engine.dispose()


def test_fault_unexpected_client_column_grant_rejected() -> None:
    bootstrap, isolated = _open_isolated_db()
    primary_exc: BaseException | None = None
    try:
        assert (
            verify_checkpoint_db_contract(isolated.engine)["pg_rls_and_client_privileges_restricted"]
            == "PASS"
        )

        # 1. Unauthorized anon column privilege triggers FAIL (restored cleanly afterward)
        with isolated.engine.begin() as conn:
            conn.execute(text("GRANT USAGE ON SCHEMA app TO anon"))
            conn.execute(text("GRANT INSERT (thread_id) ON TABLE app.checkpoints TO anon"))
        try:
            assert (
                verify_checkpoint_db_contract(isolated.engine)[
                    "pg_rls_and_client_privileges_restricted"
                ]
                == "FAIL"
            )
        finally:
            with isolated.engine.begin() as conn:
                conn.execute(text("REVOKE ALL ON TABLE app.checkpoints FROM anon"))
                conn.execute(text("REVOKE USAGE ON SCHEMA app FROM anon"))
        assert (
            verify_checkpoint_db_contract(isolated.engine)["pg_rls_and_client_privileges_restricted"]
            == "PASS"
        )

        # 2. Unauthorized authenticated column privilege triggers FAIL (restored cleanly afterward)
        with isolated.engine.begin() as conn:
            conn.execute(text("GRANT USAGE ON SCHEMA app TO authenticated"))
            conn.execute(text("GRANT SELECT (thread_id) ON TABLE app.checkpoints TO authenticated"))
        try:
            assert (
                verify_checkpoint_db_contract(isolated.engine)[
                    "pg_rls_and_client_privileges_restricted"
                ]
                == "FAIL"
            )
        finally:
            with isolated.engine.begin() as conn:
                conn.execute(text("REVOKE ALL ON TABLE app.checkpoints FROM authenticated"))
                conn.execute(text("REVOKE USAGE ON SCHEMA app FROM authenticated"))
        assert (
            verify_checkpoint_db_contract(isolated.engine)["pg_rls_and_client_privileges_restricted"]
            == "PASS"
        )
    except BaseException as exc:
        primary_exc = exc
        raise
    finally:
        try:
            close_postgres_checkpointer()
        except BaseException:
            if primary_exc is None:
                raise
        finally:
            try:
                cleanup_isolated_grievance_database(bootstrap, isolated)
            except BaseException:
                if primary_exc is None:
                    raise
            finally:
                bootstrap.engine.dispose()
