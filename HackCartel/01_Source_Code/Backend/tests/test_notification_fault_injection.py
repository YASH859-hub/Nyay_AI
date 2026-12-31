"""Isolated PostgreSQL 17 fault-injection tests for Phase 6.2 notification outbox & triggers."""

from __future__ import annotations

import json
import os
import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError, SQLAlchemyError

from backend.tests.notification_db_support import (
    NOTIFY_RUNTIME_PASSWORD,
    NOTIFY_RUNTIME_ROLE,
    ROLLBACK_010_PATH,
    VERIFICATION_6_2_SQL_PATH,
    apply_migration_010,
    build_role_database_url,
    cleanup_isolated_grievance_database,
    ensure_notification_runtime_role,
    provision_isolated_phase6_2_database,
    validate_disposable_grievance_bootstrap,
)
from scripts.ci.verify_phase_6_2_postgres import evaluate_notification_sql_file
from scripts.verify_notifications import verify_notification_db_contract

pytestmark = pytest.mark.integration


def _open_isolated_db():
    if os.getenv("RUN_DB_INTEGRATION_TESTS", "").lower() != "true":
        pytest.skip("Set RUN_DB_INTEGRATION_TESTS=true to run notification fault-injection tests.")
    bootstrap = validate_disposable_grievance_bootstrap()
    try:
        isolated = provision_isolated_phase6_2_database(bootstrap)
    except BaseException:
        bootstrap.engine.dispose()
        raise
    return bootstrap, isolated


def _sqlstate(exc: Exception) -> str | None:
    orig = getattr(exc, "orig", exc)
    return getattr(orig, "sqlstate", None)


def test_fault_missing_table_public_shadow_and_client_privileges_rejected() -> None:
    bootstrap, isolated = _open_isolated_db()
    primary_exc: BaseException | None = None
    try:
        # Healthy baseline must pass both contract verifier & read-only audit SQL
        baseline = verify_notification_db_contract(isolated.engine)
        assert baseline["notification_schema_in_app_only"] == "PASS"
        assert baseline["security_rls_and_revoked_client_privileges"] == "PASS"
        assert evaluate_notification_sql_file(isolated.engine, VERIFICATION_6_2_SQL_PATH)["overall_ready"] is True

        # 1. Unexpected table in public schema fails placement check (restored afterward)
        with isolated.engine.begin() as conn:
            conn.execute(text("CREATE TABLE public.notification_outbox (id uuid PRIMARY KEY)"))
        try:
            assert verify_notification_db_contract(isolated.engine)["notification_schema_in_app_only"] == "FAIL"
            assert evaluate_notification_sql_file(isolated.engine, VERIFICATION_6_2_SQL_PATH)["overall_ready"] is False
        finally:
            with isolated.engine.begin() as conn:
                conn.execute(text("DROP TABLE IF EXISTS public.notification_outbox"))
        assert verify_notification_db_contract(isolated.engine)["notification_schema_in_app_only"] == "PASS"

        # 2. Missing app.sla_alert_claims fails cleanly without raising UndefinedTable
        with isolated.engine.begin() as conn:
            conn.execute(text("DROP TABLE app.sla_alert_claims"))
        try:
            dropped_res = verify_notification_db_contract(isolated.engine)
            assert dropped_res["notification_schema_in_app_only"] == "FAIL"
            assert dropped_res["security_rls_and_revoked_client_privileges"] == "FAIL"
            audit_res = evaluate_notification_sql_file(isolated.engine, VERIFICATION_6_2_SQL_PATH)
            assert audit_res["overall_ready"] is False
            assert audit_res["priv_bool_ok"] is False
        finally:
            apply_migration_010(isolated.engine)
            ensure_notification_runtime_role(isolated.engine)
        assert verify_notification_db_contract(isolated.engine)["notification_schema_in_app_only"] == "PASS"
        assert evaluate_notification_sql_file(isolated.engine, VERIFICATION_6_2_SQL_PATH)["overall_ready"] is True

        # 3. Missing core notification table (app.notification_callback_receipts) fails cleanly
        with isolated.engine.begin() as conn:
            conn.execute(text("DROP TABLE app.notification_callback_receipts"))
        try:
            dropped_rcpt = verify_notification_db_contract(isolated.engine)
            assert dropped_rcpt["notification_schema_in_app_only"] == "FAIL"
            assert dropped_rcpt["security_rls_and_revoked_client_privileges"] == "FAIL"
            assert evaluate_notification_sql_file(isolated.engine, VERIFICATION_6_2_SQL_PATH)["overall_ready"] is False
        finally:
            apply_migration_010(isolated.engine)
            ensure_notification_runtime_role(isolated.engine)
        assert evaluate_notification_sql_file(isolated.engine, VERIFICATION_6_2_SQL_PATH)["overall_ready"] is True

        # 4. Disabled RLS fails security check independently (restored afterward)
        with isolated.engine.begin() as conn:
            conn.execute(text("ALTER TABLE app.notification_outbox DISABLE ROW LEVEL SECURITY"))
        try:
            assert verify_notification_db_contract(isolated.engine)["security_rls_and_revoked_client_privileges"] == "FAIL"
            assert evaluate_notification_sql_file(isolated.engine, VERIFICATION_6_2_SQL_PATH)["overall_ready"] is False
        finally:
            with isolated.engine.begin() as conn:
                conn.execute(text("ALTER TABLE app.notification_outbox ENABLE ROW LEVEL SECURITY"))
        assert verify_notification_db_contract(isolated.engine)["security_rls_and_revoked_client_privileges"] == "PASS"

        # 5. Unauthorized column grant to authenticated fails security check independently
        with isolated.engine.begin() as conn:
            conn.execute(text("GRANT USAGE ON SCHEMA app TO authenticated"))
            conn.execute(text("GRANT SELECT (event_id) ON TABLE app.notification_outbox TO authenticated"))
        try:
            assert verify_notification_db_contract(isolated.engine)["security_rls_and_revoked_client_privileges"] == "FAIL"
            assert evaluate_notification_sql_file(isolated.engine, VERIFICATION_6_2_SQL_PATH)["overall_ready"] is False
        finally:
            with isolated.engine.begin() as conn:
                conn.execute(text("REVOKE ALL ON TABLE app.notification_outbox FROM authenticated"))
                conn.execute(text("REVOKE USAGE ON SCHEMA app FROM authenticated"))
        assert evaluate_notification_sql_file(isolated.engine, VERIFICATION_6_2_SQL_PATH)["overall_ready"] is True

        # 6. Missing monotonic trigger & function fails cleanly without UndefinedFunction
        with isolated.engine.begin() as conn:
            conn.execute(text("DROP TRIGGER trg_notification_delivery_monotonic ON app.notification_deliveries"))
            conn.execute(text("DROP FUNCTION app.enforce_notification_delivery_monotonic()"))
        try:
            no_fn_res = verify_notification_db_contract(isolated.engine)
            assert no_fn_res["notification_schema_in_app_only"] == "FAIL"
            assert no_fn_res["security_rls_and_revoked_client_privileges"] == "FAIL"
            audit_no_fn = evaluate_notification_sql_file(isolated.engine, VERIFICATION_6_2_SQL_PATH)
            assert audit_no_fn["overall_ready"] is False
            assert audit_no_fn["func_priv_ok"] is False
        finally:
            apply_migration_010(isolated.engine)
            ensure_notification_runtime_role(isolated.engine)
        assert evaluate_notification_sql_file(isolated.engine, VERIFICATION_6_2_SQL_PATH)["overall_ready"] is True

        # 7. Unauthorized EXECUTE grant on monotonic function fails SQL audit independently
        with isolated.engine.begin() as conn:
            conn.execute(text("GRANT EXECUTE ON FUNCTION app.enforce_notification_delivery_monotonic() TO PUBLIC"))
        try:
            assert verify_notification_db_contract(isolated.engine)["security_rls_and_revoked_client_privileges"] == "FAIL"
            assert evaluate_notification_sql_file(isolated.engine, VERIFICATION_6_2_SQL_PATH)["overall_ready"] is False
        finally:
            with isolated.engine.begin() as conn:
                conn.execute(text("REVOKE ALL ON FUNCTION app.enforce_notification_delivery_monotonic() FROM PUBLIC"))
                conn.execute(text("REVOKE ALL ON FUNCTION app.enforce_notification_delivery_monotonic() FROM anon"))
                conn.execute(text("REVOKE ALL ON FUNCTION app.enforce_notification_delivery_monotonic() FROM authenticated"))
        assert evaluate_notification_sql_file(isolated.engine, VERIFICATION_6_2_SQL_PATH)["overall_ready"] is True
    except BaseException as exc:
        primary_exc = exc
        raise
    finally:
        try:
            try:
                cleanup_isolated_grievance_database(bootstrap, isolated)
            except BaseException:
                if primary_exc is None:
                    raise
        finally:
            bootstrap.engine.dispose()


def test_fault_monotonic_trigger_payload_immutability_and_guarded_rollback() -> None:
    bootstrap, isolated = _open_isolated_db()
    tmp_unauth = f"nyay_unauth_{uuid.uuid4().hex[:8]}"
    primary_exc: BaseException | None = None
    try:
        rt_engine = create_engine(
            build_role_database_url(
                isolated.url, username=NOTIFY_RUNTIME_ROLE, password=NOTIFY_RUNTIME_PASSWORD
            ),
            pool_pre_ping=True,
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
                        "VALUES (:did, :oid, 'email', :payload, :ph, 'DELIVERED', now())"
                    ),
                    {"did": did, "oid": oid, "payload": json.dumps({"ok": True}), "ph": "a" * 64},
                )
                # 1a. Status regression must raise SQLSTATE P0001
                with pytest.raises(DBAPIError) as exc_regress:
                    with conn.begin_nested():
                        conn.execute(
                            text("UPDATE app.notification_deliveries SET status='FAILED', delivered_at=NULL WHERE delivery_id=:did"),
                            {"did": did},
                        )
                assert _sqlstate(exc_regress.value) == "P0001"

                # 1b. Modifying delivered_at while keeping status=DELIVERED must raise SQLSTATE P0001
                with pytest.raises(DBAPIError) as exc_del_at:
                    with conn.begin_nested():
                        conn.execute(
                            text("UPDATE app.notification_deliveries SET delivered_at = delivered_at - interval '10 minutes' WHERE delivery_id=:did"),
                            {"did": did},
                        )
                assert _sqlstate(exc_del_at.value) == "P0001"

                # 1c. Tampering canonical_payload must raise SQLSTATE P0001
                with pytest.raises(DBAPIError) as exc_payload:
                    with conn.begin_nested():
                        conn.execute(
                            text("UPDATE app.notification_deliveries SET canonical_payload = :payload WHERE delivery_id = :did"),
                            {"payload": json.dumps({"tampered": 1}), "did": did},
                        )
                assert _sqlstate(exc_payload.value) == "P0001"
        finally:
            rt_engine.dispose()

        # 2. Populated notification tables refuse guarded rollback and preserve rows
        rb_sql = ROLLBACK_010_PATH.read_text(encoding="utf-8").replace(
            "SET LOCAL statement_timeout = '60s';",
            "SET LOCAL statement_timeout = '60s';\nSET LOCAL app.allow_notification_rollback = 'true';",
        )
        with pytest.raises(SQLAlchemyError):
            with isolated.engine.connect().execution_options(isolation_level="AUTOCOMMIT", no_parameters=True) as conn:
                conn.exec_driver_sql(rb_sql)
        with isolated.engine.connect() as conn:
            assert int(conn.execute(text("SELECT COUNT(*) FROM app.notification_outbox")).scalar_one()) >= 1

        # 3. Unauthorized NOBYPASSRLS role without grants/policy cannot read outbox
        with isolated.engine.begin() as conn:
            conn.exec_driver_sql(
                f"CREATE ROLE {tmp_unauth} WITH LOGIN PASSWORD 'tmp_unauth_pwd' NOSUPERUSER NOBYPASSRLS"
            )
        unauth_engine = create_engine(
            build_role_database_url(isolated.url, username=tmp_unauth, password="tmp_unauth_pwd"),
            pool_pre_ping=True,
        )
        try:
            with pytest.raises(SQLAlchemyError):
                with unauth_engine.connect() as conn:
                    conn.execute(text("SELECT COUNT(*) FROM app.notification_outbox")).scalar_one()
        finally:
            unauth_engine.dispose()
    except BaseException as exc:
        primary_exc = exc
        raise
    finally:
        try:
            try:
                cleanup_isolated_grievance_database(bootstrap, isolated)
            except BaseException:
                if primary_exc is None:
                    raise
        finally:
            try:
                with bootstrap.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
                    conn.exec_driver_sql(f'DROP ROLE IF EXISTS "{tmp_unauth}"')
            except BaseException:
                if primary_exc is None:
                    raise
            finally:
                bootstrap.engine.dispose()
