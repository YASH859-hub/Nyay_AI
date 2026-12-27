"""Isolated disposable PostgreSQL 17 fault-injection suite for Phase 6 checkpoints."""

from __future__ import annotations

import os
import uuid

import pytest
from sqlalchemy import text

from backend.app.core.config import Settings
from backend.app.core.exceptions import AuthorizationError, DatabaseNotConfiguredError
from backend.app.database.catalog import load_catalog
from backend.app.intelligence.orchestration import (
    CatalogPolicyMasterAdapter,
    NyaySaathiOrchestrator,
    WorkflowTrack,
    close_postgres_checkpointer,
    get_postgres_checkpointer,
    verify_checkpoint_schema,
)
from backend.app.intelligence.orchestration.contracts import AgentId, CallerScope
from backend.app.services.exceptions import ServiceUnavailableError, ServiceValidationError
from backend.tests.ai_checkpoint_db_support import (
    LEAST_PRIVILEGED_RUNTIME_PASSWORD,
    LEAST_PRIVILEGED_RUNTIME_ROLE,
    build_role_database_url,
    cleanup_isolated_grievance_database,
    collect_phase6_table_fingerprints,
    provision_isolated_phase6_database,
    validate_disposable_grievance_bootstrap,
)
from scripts.verify_ai_checkpoints import verify_checkpoint_db_contract

pytestmark = pytest.mark.integration


def _open_isolated_db(*, apply_009: bool = True):
    if os.getenv("RUN_DB_INTEGRATION_TESTS", "").lower() != "true":
        pytest.skip("Set RUN_DB_INTEGRATION_TESTS=true to run PostgreSQL fault-injection tests.")
    bootstrap = validate_disposable_grievance_bootstrap()
    try:
        isolated = provision_isolated_phase6_database(
            bootstrap,
            apply_migration_005_flag=False,
            apply_migration_009_flag=apply_009,
            create_runtime_role=apply_009,
        )
    except BaseException:
        bootstrap.engine.dispose()
        raise
    return bootstrap, isolated


def _runtime_settings(isolated) -> Settings:
    return Settings(
        _env_file=None,
        database_url=build_role_database_url(
            isolated.url,
            username=LEAST_PRIVILEGED_RUNTIME_ROLE,
            password=LEAST_PRIVILEGED_RUNTIME_PASSWORD,
        ),
    )


def test_fault_missing_table_or_wrong_schema_rejected():
    bootstrap, isolated = _open_isolated_db(apply_009=True)
    try:
        with isolated.engine.begin() as conn:
            conn.execute(text("DROP TABLE app.checkpoint_writes"))

        close_postgres_checkpointer()
        with pytest.raises(ServiceUnavailableError):
            get_postgres_checkpointer(_runtime_settings(isolated))

        contract = verify_checkpoint_db_contract(isolated.engine, prefix="pg_")
        assert contract["pg_migration_009_tables_in_app_only"] == "FAIL"

        # Place unintended copy in public schema -> must still FAIL placement check
        with isolated.engine.begin() as conn:
            conn.execute(
                text(
                    "CREATE TABLE public.checkpoints ("
                    "thread_id text NOT NULL, checkpoint_ns text NOT NULL DEFAULT '', "
                    "checkpoint_id text NOT NULL, parent_checkpoint_id text, type text, "
                    "checkpoint jsonb NOT NULL, metadata jsonb NOT NULL DEFAULT '{}'::jsonb, "
                    "PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id))"
                )
            )
        contract_pub = verify_checkpoint_db_contract(isolated.engine, prefix="pg_")
        assert contract_pub["pg_migration_009_tables_in_app_only"] == "FAIL"
    finally:
        close_postgres_checkpointer()
        cleanup_isolated_grievance_database(bootstrap, isolated)
        bootstrap.engine.dispose()


def test_fault_missing_pk_index_column_type_or_migration_metadata():
    bootstrap, isolated = _open_isolated_db(apply_009=True)
    try:
        # 1. Drop thread index
        with isolated.engine.begin() as conn:
            conn.execute(text("DROP INDEX app.checkpoints_thread_id_idx"))
        close_postgres_checkpointer()
        with pytest.raises(ServiceUnavailableError):
            get_postgres_checkpointer(_runtime_settings(isolated))
        assert verify_checkpoint_db_contract(isolated.engine)["pg_primary_keys_and_indexes"] == "FAIL"

        # Restore index, drop PK on checkpoint_blobs
        with isolated.engine.begin() as conn:
            conn.execute(text("CREATE INDEX checkpoints_thread_id_idx ON app.checkpoints (thread_id)"))
            conn.execute(text("ALTER TABLE app.checkpoint_blobs DROP CONSTRAINT checkpoint_blobs_pkey"))
        close_postgres_checkpointer()
        with pytest.raises(ServiceUnavailableError):
            get_postgres_checkpointer(_runtime_settings(isolated))

        # Restore PK, corrupt column type on checkpoints.metadata
        with isolated.engine.begin() as conn:
            conn.execute(
                text("ALTER TABLE app.checkpoint_blobs ADD CONSTRAINT checkpoint_blobs_pkey PRIMARY KEY (thread_id, checkpoint_ns, channel, version)")
            )
            conn.execute(text("ALTER TABLE app.checkpoints ALTER COLUMN metadata DROP DEFAULT"))
            conn.execute(text("ALTER TABLE app.checkpoints ALTER COLUMN metadata TYPE text USING metadata::text"))
        close_postgres_checkpointer()
        with pytest.raises(ServiceUnavailableError):
            get_postgres_checkpointer(_runtime_settings(isolated))
        assert verify_checkpoint_db_contract(isolated.engine)["pg_columns_match_postgres_saver"] == "FAIL"

        # Restore column type, make nullable checkpoint_blobs.blob NOT NULL -> must FAIL
        with isolated.engine.begin() as conn:
            conn.execute(text("ALTER TABLE app.checkpoints ALTER COLUMN metadata DROP DEFAULT"))
            conn.execute(text("ALTER TABLE app.checkpoints ALTER COLUMN metadata TYPE jsonb USING metadata::jsonb"))
            conn.execute(text("ALTER TABLE app.checkpoints ALTER COLUMN metadata SET DEFAULT '{}'::jsonb"))
            conn.execute(text("ALTER TABLE app.checkpoint_blobs ALTER COLUMN blob SET NOT NULL"))
        close_postgres_checkpointer()
        with pytest.raises(ServiceUnavailableError):
            get_postgres_checkpointer(_runtime_settings(isolated))
        assert verify_checkpoint_db_contract(isolated.engine)["pg_columns_match_postgres_saver"] == "FAIL"

        # Restore nullable blob, corrupt migration version metadata
        with isolated.engine.begin() as conn:
            conn.execute(text("ALTER TABLE app.checkpoint_blobs ALTER COLUMN blob DROP NOT NULL"))
            conn.execute(text("DELETE FROM app.checkpoint_migrations WHERE v = 9"))
        close_postgres_checkpointer()
        with pytest.raises(ServiceUnavailableError):
            get_postgres_checkpointer(_runtime_settings(isolated))
        assert verify_checkpoint_db_contract(isolated.engine)["pg_migration_version_metadata"] == "FAIL"
    finally:
        close_postgres_checkpointer()
        cleanup_isolated_grievance_database(bootstrap, isolated)
        bootstrap.engine.dispose()


def test_fault_disabled_rls_and_unauthorized_client_privileges():
    bootstrap, isolated = _open_isolated_db(apply_009=True)
    try:
        with isolated.engine.begin() as conn:
            conn.execute(text("ALTER TABLE app.checkpoints DISABLE ROW LEVEL SECURITY"))
        assert verify_checkpoint_db_contract(isolated.engine)["pg_rls_and_client_privileges_restricted"] == "FAIL"

        with isolated.engine.begin() as conn:
            conn.execute(text("ALTER TABLE app.checkpoints ENABLE ROW LEVEL SECURITY"))
            conn.execute(text("GRANT USAGE ON SCHEMA app TO authenticated"))
            conn.execute(text("GRANT SELECT (thread_id) ON TABLE app.checkpoints TO authenticated"))
        assert verify_checkpoint_db_contract(isolated.engine)["pg_rls_and_client_privileges_restricted"] == "FAIL"
    finally:
        close_postgres_checkpointer()
        cleanup_isolated_grievance_database(bootstrap, isolated)
        bootstrap.engine.dispose()


def test_fault_wrong_search_path_bad_connection_and_pool_exhaustion():
    bootstrap, isolated = _open_isolated_db(apply_009=True)
    try:
        # 1. Wrong search_path (public instead of app)
        from langgraph.checkpoint.postgres import PostgresSaver
        from psycopg.rows import dict_row
        from psycopg_pool import ConnectionPool

        bad_pool = ConnectionPool(
            conninfo=isolated.url.replace("postgresql+psycopg://", "postgresql://"),
            min_size=1,
            max_size=1,
            open=True,
            kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
            configure=lambda c: c.execute("SET search_path TO public"),
        )
        try:
            with pytest.raises(ServiceUnavailableError):
                verify_checkpoint_schema(PostgresSaver(bad_pool))
        finally:
            bad_pool.close()

        # 2. Unavailable connection
        close_postgres_checkpointer()
        with pytest.raises(DatabaseNotConfiguredError):
            get_postgres_checkpointer(Settings(_env_file=None, database_url=None))

        dead_settings = Settings(
            _env_file=None,
            database_url="postgresql+psycopg://user:secretpass@127.0.0.1:59999/nonexistent_db",
            ai_checkpoint_pool_timeout_seconds=1.0,
        )
        with pytest.raises(ServiceUnavailableError) as exc_info:
            get_postgres_checkpointer(dead_settings)
        assert "secretpass" not in str(exc_info.value)

        # 3. Pool exhaustion timeout
        close_postgres_checkpointer()
        tiny_settings = Settings(
            _env_file=None,
            database_url=build_role_database_url(
                isolated.url,
                username=LEAST_PRIVILEGED_RUNTIME_ROLE,
                password=LEAST_PRIVILEGED_RUNTIME_PASSWORD,
            ),
            ai_checkpoint_pool_max_size=1,
            ai_checkpoint_pool_timeout_seconds=0.3,
        )
        from psycopg_pool import PoolTimeout

        saver = get_postgres_checkpointer(tiny_settings)
        with saver.conn.connection():
            with pytest.raises(PoolTimeout):
                with saver.conn.connection(timeout=0.2):
                    pass
    finally:
        close_postgres_checkpointer()
        cleanup_isolated_grievance_database(bootstrap, isolated)
        bootstrap.engine.dispose()


def test_fault_corrupted_checkpoint_ownership_and_replayed_confirmation():
    bootstrap, isolated = _open_isolated_db(apply_009=True)
    try:
        close_postgres_checkpointer()
        saver = get_postgres_checkpointer(_runtime_settings(isolated))
        orch = NyaySaathiOrchestrator(
            master_port=CatalogPolicyMasterAdapter(load_catalog()),
            checkpointer=saver,
        )
        owner_scope = CallerScope(
            caller_id="citizen-owner-1",
            role="CITIZEN",
            agent_id=AgentId.A01,
            trace_id="trace-fault-1",
        )
        res = orch.start_workflow(
            track=WorkflowTrack.INTAKE_DRAFT,
            caller_scope=owner_scope,
            title="Broken drain near Hadgaon market",
            raw_text="Broken drain near Hadgaon market",
            category_id_hint="C008",
            taluka_hint="Hadgaon",
            requires_confirmation=True,
        )
        assert res.status == "AWAITING_CONFIRMATION"

        # Invalid ownership fails before touching graph
        with pytest.raises(AuthorizationError):
            orch.resume_confirmation(
                thread_id=res.thread_id,
                caller_id="citizen-attacker-2",
                confirmed=True,
            )

        # Valid confirmation finishes cleanly, replay fails
        done = orch.resume_confirmation(
            thread_id=res.thread_id,
            caller_id="citizen-owner-1",
            confirmed=True,
        )
        assert done.submission_ready is True
        with pytest.raises(ServiceValidationError):
            orch.resume_confirmation(
                thread_id=res.thread_id,
                caller_id="citizen-owner-1",
                confirmed=True,
            )

        # Corrupt persisted checkpoint metadata payload -> retrieval fails closed (never silent fallback)
        corrupt_thread = f"corrupt-{uuid.uuid4().hex[:8]}"
        with isolated.engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO app.checkpoints (thread_id, checkpoint_ns, checkpoint_id, type, checkpoint, metadata) "
                    "VALUES (:tid, '', 'cp-bad', 'msgpack', "
                    "'{\"v\": 4, \"id\": \"cp-bad\", \"channel_versions\": {\"__start__\": \"0001\"}}'::jsonb, "
                    "'{\"invalid\": true}'::jsonb)"
                ),
                {"tid": corrupt_thread},
            )
            conn.execute(
                text(
                    "INSERT INTO app.checkpoint_blobs (thread_id, checkpoint_ns, channel, version, type, blob) "
                    "VALUES (:tid, '', '__start__', '0001', 'msgpack', E'\\\\xDEADBEAF')"
                ),
                {"tid": corrupt_thread},
            )
        with pytest.raises(Exception):
            saver.get_tuple({"configurable": {"thread_id": corrupt_thread, "checkpoint_ns": ""}})

        # Verify canonical fingerprint detects row/content mutations deterministically
        with isolated.engine.connect() as conn:
            c1, d1 = collect_phase6_table_fingerprints(conn)
        with isolated.engine.begin() as conn:
            conn.execute(
                text("UPDATE app.checkpoints SET type = 'json' WHERE thread_id = :tid"),
                {"tid": corrupt_thread},
            )
        with isolated.engine.connect() as conn:
            c2, d2 = collect_phase6_table_fingerprints(conn)
        assert c1["checkpoints"] == c2["checkpoints"]
        assert d1["checkpoints"] != d2["checkpoints"]
    finally:
        close_postgres_checkpointer()
        cleanup_isolated_grievance_database(bootstrap, isolated)
        bootstrap.engine.dispose()
