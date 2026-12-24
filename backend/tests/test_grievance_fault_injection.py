from __future__ import annotations

import io
import os
import uuid

import pytest
from sqlalchemy import text

from backend.app.core.config import get_settings
from backend.app.database.connection import dispose_engine
from backend.tests.grievance_db_support import (
    MIGRATION_006_PATH,
    ROLLBACK_006_PATH,
    VERIFICATION_5A_SQL_PATH,
    capture_grievance_db_fingerprint,
    cleanup_isolated_grievance_database,
    provision_isolated_grievance_database,
    validate_disposable_grievance_bootstrap,
)
from scripts.verify_grievances import (
    _verify_grievance_data_integrity,
    _verify_indexes_and_triggers,
    _verify_rls_and_privileges,
    _verify_schema_constraints_and_fks,
    verify_grievances,
)


def _run_sql_verification_summary(engine) -> dict[str, object]:
    sql_text = VERIFICATION_5A_SQL_PATH.read_text(encoding="utf-8")
    raw_conn = engine.raw_connection()
    result_sets: list[tuple[list[str], list[tuple]]] = []
    try:
        raw_conn.autocommit = True
        with raw_conn.cursor() as cur:
            cur.execute(sql_text)
            while True:
                if cur.description is not None:
                    cols = [desc.name for desc in cur.description]
                    rows = cur.fetchall()
                    result_sets.append((cols, rows))
                if not cur.nextset():
                    break
    finally:
        raw_conn.close()
    schema_cols, schema_rows = result_sets[-2]
    data_cols, data_rows = result_sets[-1]
    assert len(schema_rows) == 1 and len(data_rows) == 1
    combined = {**dict(zip(schema_cols, schema_rows[0])), **dict(zip(data_cols, data_rows[0]))}
    combined["phase_5a_ready"] = bool(
        combined.get("phase_5a_schema_and_security_ready")
        and combined.get("data_integrity_ready")
    )
    return combined


def _run_hosted_verifier(isolated, monkeypatch: pytest.MonkeyPatch) -> tuple[int, str]:
    dispose_engine()
    get_settings.cache_clear()
    monkeypatch.setenv("RUN_HOSTED_GRIEVANCE_VERIFICATION", "true")
    monkeypatch.setenv("DATABASE_URL", isolated.url)
    buf = io.StringIO()
    try:
        code = verify_grievances(mode="hosted", output=buf)
    finally:
        dispose_engine()
        get_settings.cache_clear()
    return code, buf.getvalue()


@pytest.fixture
def isolated_fault_db():
    if os.getenv("RUN_DB_INTEGRATION_TESTS", "").lower() != "true":
        pytest.skip("Set RUN_DB_INTEGRATION_TESTS=true to run Docker grievance fault-injection tests.")
    bootstrap = validate_disposable_grievance_bootstrap()
    isolated = provision_isolated_grievance_database(bootstrap, apply_migration_006=True)
    try:
        yield bootstrap, isolated
    finally:
        dispose_engine()
        get_settings.cache_clear()
        cleanup_isolated_grievance_database(bootstrap, isolated)
        bootstrap.engine.dispose()


@pytest.mark.integration
def test_migration_006_reapplication_and_guarded_rollback_in_docker():
    if os.getenv("RUN_DB_INTEGRATION_TESTS", "").lower() != "true":
        pytest.skip("Set RUN_DB_INTEGRATION_TESTS=true to run Docker migration lifecycle tests.")
    bootstrap = validate_disposable_grievance_bootstrap()
    before_parent = capture_grievance_db_fingerprint(bootstrap.engine)
    isolated = provision_isolated_grievance_database(bootstrap, apply_migration_006=False)
    try:
        mig_sql = MIGRATION_006_PATH.read_text(encoding="utf-8")
        rb_sql = ROLLBACK_006_PATH.read_text(encoding="utf-8")

        # 1. Fresh migration 006 apply -> PASS
        with isolated.engine.connect().execution_options(isolation_level="AUTOCOMMIT", no_parameters=True) as conn:
            conn.exec_driver_sql(mig_sql)
        assert _run_sql_verification_summary(isolated.engine)["phase_5a_ready"] is True

        # 2. Safe reapplication (run 006 a second time) -> PASS
        with isolated.engine.connect().execution_options(isolation_level="AUTOCOMMIT", no_parameters=True) as conn:
            conn.exec_driver_sql(mig_sql)
        assert _run_sql_verification_summary(isolated.engine)["phase_5a_ready"] is True

        # 3. Rollback blocked without explicit opt-in or with 'false'
        for bad_opt_in in (None, "false", "yes", ""):
            with pytest.raises(Exception, match="Rollback blocked"):
                with isolated.engine.connect().execution_options(isolation_level="AUTOCOMMIT", no_parameters=True) as conn:
                    if bad_opt_in is not None:
                        conn.exec_driver_sql(f"SET app.allow_grievance_rollback = '{bad_opt_in}';")
                    else:
                        conn.exec_driver_sql("RESET app.allow_grievance_rollback;")
                    conn.exec_driver_sql(rb_sql)

        # 4. Rollback blocked when operational grievance data exists
        uid = uuid.uuid4()
        with isolated.engine.begin() as conn:
            conn.execute(text("INSERT INTO auth.users(id, email) VALUES (:id, 'rb@example.invalid')"), {"id": uid})
            conn.execute(
                text(
                    "WITH ts AS (SELECT now() AS t) "
                    "INSERT INTO app.grievances("
                    "tracking_number, citizen_id, title, description, original_language, "
                    "category_id, department_id, taluka_name, status, priority, sla_days, "
                    "sla_due_at, is_sensitive, identity_hiding, auto_resolution_allowed, submitted_at"
                    ") SELECT "
                    "'NYAY-2026-RBTEST123456', :cid, 'Rollback guard title', "
                    "'Testing rollback refusal when populated.', 'en', 'C001', 'D001', 'Nanded', "
                    "'SUBMITTED', 'HIGH', 5, ts.t + (5 * interval '24 hours'), false, false, true, ts.t FROM ts"
                ),
                {"cid": uid},
            )
        with pytest.raises(Exception, match="Rollback blocked"):
            with isolated.engine.connect().execution_options(isolation_level="AUTOCOMMIT", no_parameters=True) as conn:
                conn.exec_driver_sql("SET app.allow_grievance_rollback = 'true';")
                conn.exec_driver_sql(rb_sql)

        # 5. Clean empty DB with explicit opt-in rolls back without CASCADE and allows fresh reapply
        with isolated.engine.begin() as conn:
            conn.execute(text("DELETE FROM app.grievances"))
        with isolated.engine.connect().execution_options(isolation_level="AUTOCOMMIT", no_parameters=True) as conn:
            conn.exec_driver_sql("SET app.allow_grievance_rollback = 'true';")
            conn.exec_driver_sql(rb_sql)
        with isolated.engine.connect() as conn:
            assert conn.execute(text("SELECT to_regclass('app.grievances')")).scalar_one() is None
            assert conn.execute(text("SELECT count(*) FROM app.department_directory")).scalar_one() == 20

        # Reapply cleanly after rollback
        with isolated.engine.connect().execution_options(isolation_level="AUTOCOMMIT", no_parameters=True) as conn:
            conn.exec_driver_sql(mig_sql)
        assert _run_sql_verification_summary(isolated.engine)["phase_5a_ready"] is True
    finally:
        cleanup_isolated_grievance_database(bootstrap, isolated)
        after_parent = capture_grievance_db_fingerprint(bootstrap.engine)
        assert before_parent == after_parent
        bootstrap.engine.dispose()


@pytest.mark.integration
def test_grievance_fault_injection_privileges_rls_and_catalog(
    isolated_fault_db,
    monkeypatch: pytest.MonkeyPatch,
):
    _, isolated = isolated_fault_db
    engine = isolated.engine

    # Healthy baseline passes both Python hosted verifier and SQL verification summary
    code_ok, out_ok = _run_hosted_verifier(isolated, monkeypatch)
    assert code_ok == 0, out_ok
    assert _run_sql_verification_summary(engine)["phase_5a_ready"] is True

    # Disabled RLS on grievances & grievance_events -> FAIL, restore -> PASS
    for tbl in ("app.grievances", "app.grievance_events"):
        with engine.begin() as conn:
            conn.exec_driver_sql(f"ALTER TABLE {tbl} DISABLE ROW LEVEL SECURITY")
        assert _run_hosted_verifier(isolated, monkeypatch)[0] == 1
        assert _run_sql_verification_summary(engine)["phase_5a_ready"] is False
        with engine.begin() as conn:
            conn.exec_driver_sql(f"ALTER TABLE {tbl} ENABLE ROW LEVEL SECURITY")
        assert _run_hosted_verifier(isolated, monkeypatch)[0] == 0

    # Direct anon SELECT, authenticated INSERT, column SELECT, and inherited role grant -> FAIL
    helper_role = f"nyay_griev_helper_{uuid.uuid4().hex[:8]}"
    for grant_sql, revoke_sql in (
        ("GRANT SELECT ON app.grievances TO anon", "REVOKE SELECT ON app.grievances FROM anon"),
        ("GRANT INSERT ON app.grievances TO authenticated", "REVOKE INSERT ON app.grievances FROM authenticated"),
        ("GRANT SELECT (description) ON app.grievances TO authenticated", "REVOKE SELECT (description) ON app.grievances FROM authenticated"),
    ):
        with engine.begin() as conn:
            conn.exec_driver_sql(grant_sql)
        assert _run_hosted_verifier(isolated, monkeypatch)[0] == 1
        assert _run_sql_verification_summary(engine)["phase_5a_ready"] is False
        with engine.begin() as conn:
            conn.exec_driver_sql(revoke_sql)
        assert _run_hosted_verifier(isolated, monkeypatch)[0] == 0

    with engine.begin() as conn:
        conn.exec_driver_sql(f'CREATE ROLE "{helper_role}" NOLOGIN')
        conn.exec_driver_sql(f'GRANT SELECT ON app.grievance_events TO "{helper_role}"')
        conn.exec_driver_sql(f'GRANT "{helper_role}" TO anon')
    try:
        assert _run_hosted_verifier(isolated, monkeypatch)[0] == 1
    finally:
        with engine.begin() as conn:
            conn.exec_driver_sql(f'REVOKE "{helper_role}" FROM anon')
            conn.exec_driver_sql(f'REVOKE SELECT ON app.grievance_events FROM "{helper_role}"')
            conn.exec_driver_sql(f'DROP ROLE "{helper_role}"')
    assert _run_hosted_verifier(isolated, monkeypatch)[0] == 0

    # Disabled append-only event protection -> FAIL, restore -> PASS
    with engine.begin() as conn:
        conn.exec_driver_sql("ALTER TABLE app.grievance_events DISABLE TRIGGER grievance_events_append_only_row_guard")
    assert _run_hosted_verifier(isolated, monkeypatch)[0] == 1
    assert _run_sql_verification_summary(engine)["invalid_triggers"] == 1
    with engine.begin() as conn:
        conn.exec_driver_sql("ALTER TABLE app.grievance_events ENABLE TRIGGER grievance_events_append_only_row_guard")
    assert _run_hosted_verifier(isolated, monkeypatch)[0] == 0

    # Dropped index -> FAIL, restore -> PASS
    with engine.begin() as conn:
        conn.exec_driver_sql("DROP INDEX app.grievances_department_sla_due_idx")
    assert _run_hosted_verifier(isolated, monkeypatch)[0] == 1
    assert _run_sql_verification_summary(engine)["invalid_indexes"] == 1
    with engine.begin() as conn:
        conn.exec_driver_sql(
            "CREATE INDEX grievances_department_sla_due_idx "
            "ON app.grievances (department_id, sla_due_at ASC, id ASC) "
            "WHERE status NOT IN ('RESOLVED', 'CLOSED')"
        )
    assert _run_hosted_verifier(isolated, monkeypatch)[0] == 0

    # Wrong FK / missing unique / missing SLA constraint -> FAIL
    with engine.begin() as conn:
        conn.exec_driver_sql("ALTER TABLE app.grievances DROP CONSTRAINT grievances_sla_days_check")
    assert _run_hosted_verifier(isolated, monkeypatch)[0] == 1
    with engine.begin() as conn:
        conn.exec_driver_sql("ALTER TABLE app.grievances ADD CONSTRAINT grievances_sla_days_check CHECK (sla_days > 0)")
    assert _run_hosted_verifier(isolated, monkeypatch)[0] == 0

    with engine.begin() as conn:
        conn.exec_driver_sql("ALTER TABLE app.grievances DROP CONSTRAINT grievances_tracking_number_key")
    assert _run_hosted_verifier(isolated, monkeypatch)[0] == 1
    with engine.begin() as conn:
        conn.exec_driver_sql("ALTER TABLE app.grievances ADD CONSTRAINT grievances_tracking_number_key UNIQUE (tracking_number)")
    assert _run_hosted_verifier(isolated, monkeypatch)[0] == 0

    with engine.begin() as conn:
        conn.exec_driver_sql("ALTER TABLE app.grievances DROP CONSTRAINT grievances_citizen_id_fkey")
    assert _run_hosted_verifier(isolated, monkeypatch)[0] == 1
    with engine.begin() as conn:
        conn.exec_driver_sql(
            "ALTER TABLE app.grievances ADD CONSTRAINT grievances_citizen_id_fkey "
            "FOREIGN KEY (citizen_id) REFERENCES app.profiles(id) ON DELETE RESTRICT"
        )
    assert _run_hosted_verifier(isolated, monkeypatch)[0] == 0

    # Missing initial event (inserted without event) -> FAIL, then repair -> PASS
    uid = uuid.uuid4()
    gid = uuid.uuid4()
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO auth.users(id, email) VALUES (:id, 'noev@example.invalid')"), {"id": uid})
        conn.execute(
            text(
                "WITH ts AS (SELECT now() AS t) "
                "INSERT INTO app.grievances("
                "id, tracking_number, citizen_id, title, description, original_language, "
                "category_id, department_id, taluka_name, status, priority, sla_days, "
                "sla_due_at, is_sensitive, identity_hiding, auto_resolution_allowed, submitted_at"
                ") SELECT "
                ":gid, 'NYAY-2026-NOEVENT12345', :cid, 'Missing event grievance', "
                "'Testing missing initial SUBMITTED event detection.', 'en', 'C001', 'D001', 'Nanded', "
                "'SUBMITTED', 'HIGH', 5, ts.t + (5 * interval '24 hours'), false, false, true, ts.t FROM ts"
            ),
            {"gid": gid, "cid": uid},
        )
    assert _run_hosted_verifier(isolated, monkeypatch)[0] == 1
    assert _run_sql_verification_summary(engine)["missing_initial_events"] == 1
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO app.grievance_events("
                "grievance_id, event_type, new_status, actor_type, actor_user_id, event_sequence, citizen_visible"
                ") VALUES (:gid, 'SUBMITTED', 'SUBMITTED', 'CITIZEN', :cid, 1, true)"
            ),
            {"gid": gid, "cid": uid},
        )
    assert _run_hosted_verifier(isolated, monkeypatch)[0] == 0

    # Missing grievance_events table -> FAIL cleanly
    with engine.begin() as conn:
        conn.exec_driver_sql("DROP TABLE app.grievance_events")
    assert _run_hosted_verifier(isolated, monkeypatch)[0] == 1
    assert _run_sql_verification_summary(engine)["phase_5a_ready"] is False


@pytest.mark.integration
def test_bootstrap_safety_guards_reject_unsafe_targets(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("TEST_DISPOSABLE_MUTATION", "false")
    with pytest.raises(RuntimeError, match="TEST_DISPOSABLE_MUTATION=true"):
        validate_disposable_grievance_bootstrap()

    monkeypatch.setenv("TEST_DISPOSABLE_MUTATION", "true")
    monkeypatch.setenv("TEST_DATABASE_MARKER", "wrong_marker")
    with pytest.raises(RuntimeError, match="TEST_DATABASE_MARKER"):
        validate_disposable_grievance_bootstrap()

    monkeypatch.setenv("TEST_DATABASE_MARKER", "nyay_grievance_test_v1")
    monkeypatch.setenv("TEST_DATABASE_URL", "postgresql+psycopg://postgres:pw@db.supabase.co:5432/postgres")
    with pytest.raises(RuntimeError, match="loopback"):
        validate_disposable_grievance_bootstrap()

    monkeypatch.setenv("TEST_DATABASE_URL", "postgresql+psycopg://nyay_grievance_test:pw@127.0.0.1:54331/nyay_grievance_test?sslmode=disable")
    with pytest.raises(RuntimeError, match="query"):
        validate_disposable_grievance_bootstrap()
