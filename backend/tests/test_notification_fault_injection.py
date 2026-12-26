"""Isolated PostgreSQL 17 fault-injection tests for Phase 6.2 notification outbox & triggers."""

from __future__ import annotations

import os
import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import SQLAlchemyError

from backend.tests.notification_db_support import (
    NOTIFY_RUNTIME_PASSWORD,
    NOTIFY_RUNTIME_ROLE,
    ROLLBACK_010_PATH,
    build_role_database_url,
    cleanup_isolated_grievance_database,
    provision_isolated_phase6_2_database,
    validate_disposable_grievance_bootstrap,
)
from scripts.verify_notifications import verify_notification_db_contract

pytestmark = pytest.mark.integration


def _open_isolated_db():
    if os.getenv("RUN_DB_INTEGRATION_TESTS", "").lower() != "true":
        pytest.skip("Set RUN_DB_INTEGRATION_TESTS=true to run notification fault-injection tests.")
    bootstrap = validate_disposable_grievance_bootstrap()
    isolated = provision_isolated_phase6_2_database(bootstrap)
    return bootstrap, isolated


def test_fault_missing_table_public_shadow_and_client_privileges_rejected() -> None:
    bootstrap, isolated = _open_isolated_db()
    try:
        # 1. Unexpected table in public schema fails placement check
        with isolated.engine.begin() as conn:
            conn.execute(text("CREATE TABLE public.notification_outbox (id uuid PRIMARY KEY)"))
        assert verify_notification_db_contract(isolated.engine)["notification_schema_in_app_only"] == "FAIL"

        # 2. Missing table in app schema fails placement check
        with isolated.engine.begin() as conn:
            conn.execute(text("DROP TABLE public.notification_outbox"))
            conn.execute(text("DROP TABLE app.sla_alert_claims"))
        assert verify_notification_db_contract(isolated.engine)["notification_schema_in_app_only"] == "FAIL"

        # 3. Disabled RLS fails security check
        with isolated.engine.begin() as conn:
            conn.execute(text("ALTER TABLE app.notification_outbox DISABLE ROW LEVEL SECURITY"))
        assert verify_notification_db_contract(isolated.engine)["security_rls_and_revoked_client_privileges"] == "FAIL"

        # 4. Unauthorized column grant to authenticated fails security check
        with isolated.engine.begin() as conn:
            conn.execute(text("ALTER TABLE app.notification_outbox ENABLE ROW LEVEL SECURITY"))
            conn.execute(text("GRANT USAGE ON SCHEMA app TO authenticated"))
            conn.execute(text("GRANT SELECT (event_id) ON TABLE app.notification_outbox TO authenticated"))
        assert verify_notification_db_contract(isolated.engine)["security_rls_and_revoked_client_privileges"] == "FAIL"
    finally:
        cleanup_isolated_grievance_database(bootstrap, isolated)
        bootstrap.engine.dispose()


def test_fault_monotonic_trigger_payload_immutability_and_guarded_rollback() -> None:
    bootstrap, isolated = _open_isolated_db()
    tmp_unauth = f"nyay_unauth_{uuid.uuid4().hex[:8]}"
    try:
        # 1. Direct SQL monotonic regression and payload mutation blocked by trigger
        rt_engine = create_engine(
            build_role_database_url(
                isolated.url, username=NOTIFY_RUNTIME_ROLE, password=NOTIFY_RUNTIME_PASSWORD
            )
        )
        try:
            with rt_engine.begin() as conn:
                oid = uuid.uuid4()
                did = f"dlv-fault-{uuid.uuid4().hex[:8]}"
                conn.execute(
                    text(
                        "INSERT INTO app.notification_outbox "
                        "(id, event_id, action_key, event_type, recipient_alias, preferred_language, template, trace_id) "
                        "VALUES (:oid, :eid, :ak, 'GRIEVANCE_REGISTERED', 'citizen-demo', 'mr', 'grievance_registered', 'trc-f')"
                    ),
                    {"oid": oid, "eid": f"evt-{uuid.uuid4().hex[:8]}", "ak": f"ak-{uuid.uuid4().hex[:8]}"},
                )
                conn.execute(
                    text(
                        "INSERT INTO app.notification_deliveries "
                        "(delivery_id, outbox_id, channel, canonical_payload, payload_hash, status, delivered_at) "
                        "VALUES (:did, :oid, 'email', '{\"ok\":true}', :ph, 'DELIVERED', now())"
                    ),
                    {"did": did, "oid": oid, "ph": "a" * 64},
                )
                with pytest.raises(SQLAlchemyError):
                    with conn.begin_nested():
                        conn.execute(
                            text("UPDATE app.notification_deliveries SET status='FAILED', delivered_at=NULL WHERE delivery_id=:did"),
                            {"did": did},
                        )
                with pytest.raises(SQLAlchemyError):
                    with conn.begin_nested():
                        conn.execute(
                            text("UPDATE app.notification_deliveries SET canonical_payload='{\"tampered\":1}' WHERE delivery_id=:did"),
                            {"did": did},
                        )
        finally:
            rt_engine.dispose()

        # 2. Populated notification tables refuse guarded rollback
        rb_sql = ROLLBACK_010_PATH.read_text(encoding="utf-8").replace(
            "SET LOCAL statement_timeout = '60s';",
            "SET LOCAL statement_timeout = '60s';\nSET LOCAL app.allow_notification_rollback = 'true';",
        )
        with pytest.raises(SQLAlchemyError):
            with isolated.engine.connect().execution_options(isolation_level="AUTOCOMMIT", no_parameters=True) as conn:
                conn.exec_driver_sql(rb_sql)

        # 3. Unauthorized NOBYPASSRLS role without grants/policy cannot read outbox
        with isolated.engine.begin() as conn:
            conn.exec_driver_sql(
                f"CREATE ROLE {tmp_unauth} WITH LOGIN PASSWORD 'tmp_unauth_pwd' NOSUPERUSER NOBYPASSRLS"
            )
        unauth_engine = create_engine(
            build_role_database_url(isolated.url, username=tmp_unauth, password="tmp_unauth_pwd")
        )
        try:
            with pytest.raises(SQLAlchemyError):
                with unauth_engine.connect() as conn:
                    conn.execute(text("SELECT COUNT(*) FROM app.notification_outbox")).scalar_one()
        finally:
            unauth_engine.dispose()
    finally:
        cleanup_isolated_grievance_database(bootstrap, isolated)
        with bootstrap.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.exec_driver_sql(f'DROP ROLE IF EXISTS "{tmp_unauth}"')
        bootstrap.engine.dispose()
