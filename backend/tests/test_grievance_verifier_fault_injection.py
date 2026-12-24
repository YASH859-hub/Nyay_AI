from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
import io
import os
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import sessionmaker

from backend.app.core.config import get_settings
from backend.app.database.connection import dispose_engine
from backend.app.repositories import (
    CategoryRepository,
    DepartmentRepository,
    GrievanceEventRepository,
    GrievanceRepository,
    TalukaRepository,
)
from backend.app.repositories.profile import ProfileRepository
from backend.app.schemas.auth import AuthenticatedUserContext
from backend.app.schemas.grievance import GrievanceCreateRequest
from backend.app.schemas.grievance_event import (
    GrievanceEventType,
    sanitize_event_metadata,
)
from backend.app.schemas.identity import PlatformRole, PreferredLanguage
from backend.app.services.exceptions import IdempotencyConflictError
from backend.app.services.grievance import GrievanceService
from backend.app.services.grievance_policy import (
    compute_sla_due_at,
    compute_sla_metrics,
)
from backend.tests.grievance_db_support import (
    MIGRATION_006_PATH,
    ROLLBACK_006_PATH,
    VERIFICATION_5A_SQL_PATH,
    capture_grievance_db_fingerprint,
    cleanup_isolated_grievance_database,
    provision_isolated_grievance_database,
    validate_disposable_grievance_bootstrap,
)
import scripts.verify_grievances as verify_grievances_module
from scripts.verify_grievances import verify_grievances


def _sql_summary(engine) -> tuple[dict[str, object], dict[str, object]]:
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
    return dict(zip(schema_cols, schema_rows[0])), dict(zip(data_cols, data_rows[0]))


def _run_hosted(isolated, monkeypatch: pytest.MonkeyPatch) -> tuple[int, str]:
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


def _assert_migration_006_fails_on_drift(engine) -> None:
    mig_sql = MIGRATION_006_PATH.read_text(encoding="utf-8")
    with pytest.raises(DBAPIError) as exc_info:
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT", no_parameters=True) as conn:
            conn.exec_driver_sql(mig_sql)
    sqlstate = getattr(exc_info.value.orig, "sqlstate", None)
    assert sqlstate == "P0001" or "drift" in str(exc_info.value).lower() or "already exists" in str(exc_info.value).lower()


@pytest.fixture
def isolated_db():
    if os.getenv("RUN_DB_INTEGRATION_TESTS", "").lower() != "true":
        pytest.skip("Set RUN_DB_INTEGRATION_TESTS=true to run Docker fault-injection tests T01-T80.")
    bootstrap = validate_disposable_grievance_bootstrap()
    before_parent = capture_grievance_db_fingerprint(bootstrap.engine)
    isolated = provision_isolated_grievance_database(bootstrap, apply_migration_006=True)
    try:
        yield bootstrap, isolated
    finally:
        dispose_engine()
        get_settings.cache_clear()
        cleanup_isolated_grievance_database(bootstrap, isolated)
        after_parent = capture_grievance_db_fingerprint(bootstrap.engine)
        assert before_parent == after_parent
        bootstrap.engine.dispose()


# ============================================================
# OFFLINE UNIT VERIFICATION FOR FIX-03, FIX-04 & VERIFIER STAGE HANDLING
# ============================================================


def test_offline_strict_metadata_and_sla_hours_and_stage_isolation(monkeypatch: pytest.MonkeyPatch):
    # T34-T41 offline metadata enforcement
    assert sanitize_event_metadata(GrievanceEventType.SUBMITTED, {}) == {}
    assert sanitize_event_metadata(GrievanceEventType.SUBMITTED, None) == {}
    for bad_meta in (
        {"email": "canary@example.invalid"},
        {"detail": {"email": "canary@example.invalid"}},
        {"detail": {"phone": "9999999999"}},
        {"detail": {"citizen_id": str(uuid.uuid4())}},
        {"tags": ["a"]},
        {"category_id": "free text with spaces and @"},
        {"sla_days": True},
        {"sla_days": 0},
        {"priority": "SUPER_HIGH"},
    ):
        with pytest.raises(ValueError):
            sanitize_event_metadata(GrievanceEventType.SUBMITTED, bad_meta)

    # T51 & T62 offline SLA exact 24h*sla_days & boundary
    submitted = datetime(2026, 3, 8, 12, 0, 0, tzinfo=UTC)
    due = compute_sla_due_at(submitted, 5)
    assert int((due - submitted).total_seconds()) == 5 * 24 * 3600
    assert compute_sla_metrics(status="SUBMITTED", sla_due_at=due, now=due - timedelta(seconds=1)) == (False, 1)
    assert compute_sla_metrics(status="SUBMITTED", sla_due_at=due, now=due) == (False, 0)
    assert compute_sla_metrics(status="SUBMITTED", sla_due_at=due, now=due + timedelta(microseconds=1)) == (True, 0)

    # T79 offline sanitized diagnostic on connection outage (no fabricated schema failures)
    monkeypatch.setenv("RUN_HOSTED_GRIEVANCE_VERIFICATION", "true")
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://user:SUPER_SECRET_PASSWORD@127.0.0.1:1/bad_db")
    dispose_engine()
    get_settings.cache_clear()
    buf = io.StringIO()
    try:
        code = verify_grievances(mode="hosted", output=buf)
    finally:
        dispose_engine()
        get_settings.cache_clear()
    report = buf.getvalue()
    assert code == 1
    assert "SUPER_SECRET_PASSWORD" not in report
    assert f"{'hosted_db_connection':<44} FAIL" in report
    assert f"{'hosted_schema_constraints_and_fks':<44} SKIPPED" in report


# ============================================================
# GROUP 1 — SCHEMA DRIFT FAULT INJECTION (T01-T20)
# ============================================================


@pytest.mark.integration
@pytest.mark.parametrize(
    "fault_id,inject_sql,restore_sql",
    [
        ("T01_nullable_citizen_id", "ALTER TABLE app.grievances ALTER COLUMN citizen_id DROP NOT NULL", "ALTER TABLE app.grievances ALTER COLUMN citizen_id SET NOT NULL"),
        ("T02_wrong_title_len", "ALTER TABLE app.grievances ALTER COLUMN title TYPE varchar(50)", "ALTER TABLE app.grievances ALTER COLUMN title TYPE varchar(200)"),
        ("T03_wrong_sla_ts_type", "ALTER TABLE app.grievances ALTER COLUMN sla_due_at TYPE timestamp without time zone", "ALTER TABLE app.grievances ALTER COLUMN sla_due_at TYPE timestamp with time zone"),
        ("T04_wrong_version_default", "ALTER TABLE app.grievances ALTER COLUMN version SET DEFAULT 0", "ALTER TABLE app.grievances ALTER COLUMN version SET DEFAULT 1"),
        ("T04b_removed_version_default", "ALTER TABLE app.grievances ALTER COLUMN version DROP DEFAULT", "ALTER TABLE app.grievances ALTER COLUMN version SET DEFAULT 1"),
        ("T04c_wrong_status_default", "ALTER TABLE app.grievances ALTER COLUMN status SET DEFAULT 'CLOSED'", "ALTER TABLE app.grievances ALTER COLUMN status SET DEFAULT 'SUBMITTED'"),
        ("T04d_wrong_bool_default", "ALTER TABLE app.grievance_events ALTER COLUMN citizen_visible SET DEFAULT true", "ALTER TABLE app.grievance_events ALTER COLUMN citizen_visible SET DEFAULT false"),
        ("T04e_wrong_metadata_default", "ALTER TABLE app.grievance_events ALTER COLUMN metadata SET DEFAULT '[]'::jsonb", "ALTER TABLE app.grievance_events ALTER COLUMN metadata SET DEFAULT '{}'::jsonb"),
        ("T05_wrong_fk_target", "ALTER TABLE app.grievances DROP CONSTRAINT grievances_citizen_id_fkey; ALTER TABLE app.grievances ADD CONSTRAINT grievances_citizen_id_fkey FOREIGN KEY (citizen_id) REFERENCES app.profiles(id) ON DELETE CASCADE", "ALTER TABLE app.grievances DROP CONSTRAINT grievances_citizen_id_fkey; ALTER TABLE app.grievances ADD CONSTRAINT grievances_citizen_id_fkey FOREIGN KEY (citizen_id) REFERENCES app.profiles(id) ON DELETE RESTRICT"),
        ("T06_wrong_unique_idempotency", "ALTER TABLE app.grievances DROP CONSTRAINT grievances_citizen_idempotency_key; ALTER TABLE app.grievances ADD CONSTRAINT grievances_citizen_idempotency_key UNIQUE (idempotency_key)", "ALTER TABLE app.grievances DROP CONSTRAINT grievances_citizen_idempotency_key; ALTER TABLE app.grievances ADD CONSTRAINT grievances_citizen_idempotency_key UNIQUE (citizen_id, idempotency_key)"),
        ("T07_check_true_bypass", "ALTER TABLE app.grievances DROP CONSTRAINT grievances_priority_check; ALTER TABLE app.grievances ADD CONSTRAINT grievances_priority_check CHECK (true)", "ALTER TABLE app.grievances DROP CONSTRAINT grievances_priority_check; ALTER TABLE app.grievances ADD CONSTRAINT grievances_priority_check CHECK (priority IN ('LOW', 'MEDIUM', 'HIGH', 'CRITICAL'))"),
        ("T08_or_true_bypass", "ALTER TABLE app.grievances DROP CONSTRAINT grievances_sla_days_check; ALTER TABLE app.grievances ADD CONSTRAINT grievances_sla_days_check CHECK (sla_days > 0 OR true)", "ALTER TABLE app.grievances DROP CONSTRAINT grievances_sla_days_check; ALTER TABLE app.grievances ADD CONSTRAINT grievances_sla_days_check CHECK (sla_days > 0)"),
        ("T09_extra_priority_enum", "ALTER TABLE app.grievances DROP CONSTRAINT grievances_priority_check; ALTER TABLE app.grievances ADD CONSTRAINT grievances_priority_check CHECK (priority IN ('LOW', 'MEDIUM', 'HIGH', 'CRITICAL', 'BACKDOOR'))", "ALTER TABLE app.grievances DROP CONSTRAINT grievances_priority_check; ALTER TABLE app.grievances ADD CONSTRAINT grievances_priority_check CHECK (priority IN ('LOW', 'MEDIUM', 'HIGH', 'CRITICAL'))"),
        ("T10_sla_index_on_title", "DROP INDEX app.grievances_department_sla_due_idx; CREATE INDEX grievances_department_sla_due_idx ON app.grievances (title)", "DROP INDEX app.grievances_department_sla_due_idx; CREATE INDEX grievances_department_sla_due_idx ON app.grievances (department_id, sla_due_at ASC, id ASC) WHERE status NOT IN ('RESOLVED', 'CLOSED')"),
        ("T11_wrong_index_order", "DROP INDEX app.grievances_citizen_submitted_idx; CREATE INDEX grievances_citizen_submitted_idx ON app.grievances (citizen_id, submitted_at ASC, id ASC)", "DROP INDEX app.grievances_citizen_submitted_idx; CREATE INDEX grievances_citizen_submitted_idx ON app.grievances (citizen_id, submitted_at DESC, id DESC)"),
        ("T12_wrong_partial_pred", "DROP INDEX app.grievances_department_sla_due_idx; CREATE INDEX grievances_department_sla_due_idx ON app.grievances (department_id, sla_due_at ASC, id ASC) WHERE status <> 'CLOSED'", "DROP INDEX app.grievances_department_sla_due_idx; CREATE INDEX grievances_department_sla_due_idx ON app.grievances (department_id, sla_due_at ASC, id ASC) WHERE status NOT IN ('RESOLVED', 'CLOSED')"),
        ("T13_missing_index", "DROP INDEX app.grievance_events_citizen_timeline_idx", "CREATE INDEX grievance_events_citizen_timeline_idx ON app.grievance_events (grievance_id, event_sequence ASC) WHERE citizen_visible IS TRUE"),
        ("T14_disabled_immut_trig", "ALTER TABLE app.grievances DISABLE TRIGGER grievances_protect_immutable_fields", "ALTER TABLE app.grievances ENABLE TRIGGER grievances_protect_immutable_fields"),
        ("T15_wrong_trig_timing", "DROP TRIGGER grievances_protect_immutable_fields ON app.grievances; CREATE TRIGGER grievances_protect_immutable_fields AFTER UPDATE ON app.grievances FOR EACH ROW EXECUTE FUNCTION app.protect_grievance_immutability()", "DROP TRIGGER grievances_protect_immutable_fields ON app.grievances; CREATE TRIGGER grievances_protect_immutable_fields BEFORE UPDATE ON app.grievances FOR EACH ROW EXECUTE FUNCTION app.protect_grievance_immutability()"),
        ("T16_wrong_trig_event", "DROP TRIGGER grievance_events_append_only_row_guard ON app.grievance_events; CREATE TRIGGER grievance_events_append_only_row_guard BEFORE DELETE ON app.grievance_events FOR EACH ROW EXECUTE FUNCTION app.prevent_grievance_event_mutation()", "DROP TRIGGER grievance_events_append_only_row_guard ON app.grievance_events; CREATE TRIGGER grievance_events_append_only_row_guard BEFORE UPDATE OR DELETE ON app.grievance_events FOR EACH ROW EXECUTE FUNCTION app.prevent_grievance_event_mutation()"),
        ("T17_wrong_trig_fn", "CREATE OR REPLACE FUNCTION app.decoy_fn() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RETURN NEW; END; $$; DROP TRIGGER grievances_set_updated_at ON app.grievances; CREATE TRIGGER grievances_set_updated_at BEFORE UPDATE ON app.grievances FOR EACH ROW EXECUTE FUNCTION app.decoy_fn()", "DROP TRIGGER grievances_set_updated_at ON app.grievances; CREATE TRIGGER grievances_set_updated_at BEFORE UPDATE ON app.grievances FOR EACH ROW EXECUTE FUNCTION app.set_grievance_updated_at(); DROP FUNCTION app.decoy_fn()"),
        ("T18_wrong_trig_level", "DROP TRIGGER grievance_events_append_only_truncate_guard ON app.grievance_events; CREATE TRIGGER grievance_events_append_only_truncate_guard AFTER TRUNCATE ON app.grievance_events FOR EACH STATEMENT EXECUTE FUNCTION app.prevent_grievance_event_mutation()", "DROP TRIGGER grievance_events_append_only_truncate_guard ON app.grievance_events; CREATE TRIGGER grievance_events_append_only_truncate_guard BEFORE TRUNCATE ON app.grievance_events FOR EACH STATEMENT EXECUTE FUNCTION app.prevent_grievance_event_mutation()"),
        ("T19_unsafe_search_path", "ALTER FUNCTION app.protect_grievance_immutability() RESET search_path", "ALTER FUNCTION app.protect_grievance_immutability() SET search_path = ''"),
        ("T19b_metadata_fn_unsafe_search_path", "ALTER FUNCTION app.is_valid_grievance_event_metadata(text, jsonb) RESET search_path", "ALTER FUNCTION app.is_valid_grievance_event_metadata(text, jsonb) SET search_path = ''"),
        ("T20_unexpected_secdef", "ALTER FUNCTION app.set_grievance_updated_at() SECURITY DEFINER", "ALTER FUNCTION app.set_grievance_updated_at() SECURITY INVOKER"),
        ("T20b_wrong_title_bounds", "ALTER TABLE app.grievances DROP CONSTRAINT grievances_title_check; ALTER TABLE app.grievances ADD CONSTRAINT grievances_title_check CHECK (char_length(btrim(title)) BETWEEN 1 AND 200 AND title = btrim(title))", "ALTER TABLE app.grievances DROP CONSTRAINT grievances_title_check; ALTER TABLE app.grievances ADD CONSTRAINT grievances_title_check CHECK (char_length(btrim(title)) BETWEEN 5 AND 200 AND title = btrim(title))"),
        ("T20c_wrong_desc_bounds", "ALTER TABLE app.grievances DROP CONSTRAINT grievances_description_check; ALTER TABLE app.grievances ADD CONSTRAINT grievances_description_check CHECK (char_length(btrim(description)) BETWEEN 1 AND 5000 AND description = btrim(description))", "ALTER TABLE app.grievances DROP CONSTRAINT grievances_description_check; ALTER TABLE app.grievances ADD CONSTRAINT grievances_description_check CHECK (char_length(btrim(description)) BETWEEN 10 AND 5000 AND description = btrim(description))"),
        ("T20d_wrong_loc_bounds", "ALTER TABLE app.grievances DROP CONSTRAINT grievances_location_description_check; ALTER TABLE app.grievances ADD CONSTRAINT grievances_location_description_check CHECK (location_description IS NULL OR (char_length(btrim(location_description)) BETWEEN 1 AND 5000 AND location_description = btrim(location_description)))", "ALTER TABLE app.grievances DROP CONSTRAINT grievances_location_description_check; ALTER TABLE app.grievances ADD CONSTRAINT grievances_location_description_check CHECK (location_description IS NULL OR (char_length(btrim(location_description)) BETWEEN 1 AND 500 AND location_description = btrim(location_description)))"),
    ],
)
def test_group1_schema_drift_fault_injection(
    isolated_db,
    monkeypatch: pytest.MonkeyPatch,
    fault_id: str,
    inject_sql: str,
    restore_sql: str,
):
    _, isolated = isolated_db
    engine = isolated.engine
    assert _run_hosted(isolated, monkeypatch)[0] == 0

    with engine.begin() as conn:
        conn.execution_options(no_parameters=True).exec_driver_sql(inject_sql)

    try:
        assert _run_hosted(isolated, monkeypatch)[0] == 1, f"{fault_id} was not caught by Python verifier"
        schema_summary, _ = _sql_summary(engine)
        assert schema_summary["phase_5a_schema_and_security_ready"] is False, f"{fault_id} was not caught by SQL verifier"
        if fault_id not in {"T13_missing_index"}:
            _assert_migration_006_fails_on_drift(engine)
            assert _run_hosted(isolated, monkeypatch)[0] == 1, f"{fault_id} silently repaired by migration 006"
            assert _sql_summary(engine)[0]["phase_5a_schema_and_security_ready"] is False
    finally:
        with engine.begin() as conn:
            conn.execution_options(no_parameters=True).exec_driver_sql(restore_sql)
    assert _run_hosted(isolated, monkeypatch)[0] == 0
    assert _sql_summary(engine)[0]["phase_5a_schema_and_security_ready"] is True


# ============================================================
# GROUP 2 — EFFECTIVE PRIVILEGE & RLS FAULT INJECTION (T21-T33)
# ============================================================


@pytest.mark.integration
@pytest.mark.parametrize(
    "fault_id,inject_sql,restore_sql",
    [
        ("T21_anon_table_select", "GRANT SELECT ON app.grievances TO anon", "REVOKE SELECT ON app.grievances FROM anon"),
        ("T22_anon_col_select_title", "GRANT SELECT (title) ON app.grievances TO anon", "REVOKE SELECT (title) ON app.grievances FROM anon"),
        ("T23_auth_col_select_desc", "GRANT SELECT (description) ON app.grievances TO authenticated", "REVOKE SELECT (description) ON app.grievances FROM authenticated"),
        ("T24_auth_col_update_status", "GRANT UPDATE (status) ON app.grievances TO authenticated", "REVOKE UPDATE (status) ON app.grievances FROM authenticated"),
        ("T25_auth_col_insert", "GRANT INSERT (title) ON app.grievances TO authenticated", "REVOKE INSERT (title) ON app.grievances FROM authenticated"),
        ("T26_public_col_select", "GRANT SELECT (tracking_number) ON app.grievances TO PUBLIC", "REVOKE SELECT (tracking_number) ON app.grievances FROM PUBLIC"),
        ("T27_inherited_anon_col_select", "CREATE ROLE syn_ro_title NOLOGIN; GRANT SELECT (title) ON app.grievances TO syn_ro_title; GRANT syn_ro_title TO anon", "REVOKE syn_ro_title FROM anon; REVOKE SELECT (title) ON app.grievances FROM syn_ro_title; DROP ROLE syn_ro_title"),
        ("T28_inherited_event_metadata", "CREATE ROLE syn_ro_ev NOLOGIN; GRANT SELECT (metadata) ON app.grievance_events TO syn_ro_ev; GRANT syn_ro_ev TO authenticated", "REVOKE syn_ro_ev FROM authenticated; REVOKE SELECT (metadata) ON app.grievance_events FROM syn_ro_ev; DROP ROLE syn_ro_ev"),
        ("T29_anon_truncate", "GRANT TRUNCATE ON app.grievances TO anon", "REVOKE TRUNCATE ON app.grievances FROM anon"),
        ("T30_auth_fn_execute", "GRANT EXECUTE ON FUNCTION app.is_valid_grievance_event_metadata(text, jsonb) TO authenticated", "REVOKE EXECUTE ON FUNCTION app.is_valid_grievance_event_metadata(text, jsonb) FROM authenticated"),
        ("T31_disable_rls_grievances", "ALTER TABLE app.grievances DISABLE ROW LEVEL SECURITY", "ALTER TABLE app.grievances ENABLE ROW LEVEL SECURITY"),
        ("T32_disable_rls_events", "ALTER TABLE app.grievance_events DISABLE ROW LEVEL SECURITY", "ALTER TABLE app.grievance_events ENABLE ROW LEVEL SECURITY"),
        ("T33_permissive_policy", "CREATE POLICY open_read ON app.grievances FOR SELECT TO authenticated USING (true)", "DROP POLICY open_read ON app.grievances"),
    ],
)
def test_group2_privilege_and_rls_fault_injection(
    isolated_db,
    monkeypatch: pytest.MonkeyPatch,
    fault_id: str,
    inject_sql: str,
    restore_sql: str,
):
    _, isolated = isolated_db
    engine = isolated.engine
    assert _run_hosted(isolated, monkeypatch)[0] == 0

    with engine.begin() as conn:
        conn.execution_options(no_parameters=True).exec_driver_sql(inject_sql)

    try:
        assert _run_hosted(isolated, monkeypatch)[0] == 1, f"{fault_id} passed verifier unexpectedly"
        assert _sql_summary(engine)[0]["phase_5a_schema_and_security_ready"] is False
        _assert_migration_006_fails_on_drift(engine)
        assert _run_hosted(isolated, monkeypatch)[0] == 1, f"{fault_id} silently repaired by migration 006"
        assert _sql_summary(engine)[0]["phase_5a_schema_and_security_ready"] is False
    finally:
        with engine.begin() as conn:
            conn.execution_options(no_parameters=True).exec_driver_sql(restore_sql)
    assert _run_hosted(isolated, monkeypatch)[0] == 0
    assert _sql_summary(engine)[0]["phase_5a_schema_and_security_ready"] is True


# ============================================================
# GROUP 3 & 4 — METADATA, PRIVACY IMMUTABILITY & SLA (T34-T62)
# ============================================================


@pytest.mark.integration
def test_group3_and_group4_metadata_privacy_immutability_and_sla_db(isolated_db):
    _, isolated = isolated_db
    engine = isolated.engine
    uid = uuid.uuid4()
    gid_sens = uuid.uuid4()
    gid_reg = uuid.uuid4()

    with engine.begin() as conn:
        conn.execute(text("INSERT INTO auth.users(id, email) VALUES (:id, 'sla@example.invalid')"), {"id": uid})
        # T51: Exact 5-day (5 * 24h) SLA succeeds cleanly under any PG session timezone
        conn.execute(text("SET LOCAL TimeZone = 'America/New_York'"))
        conn.execute(
            text(
                "WITH ts AS (SELECT TIMESTAMPTZ '2026-03-08 01:00:00+00' AS t) "
                "INSERT INTO app.grievances("
                "id, tracking_number, citizen_id, title, description, original_language, "
                "category_id, department_id, taluka_name, status, priority, sla_days, "
                "sla_due_at, is_sensitive, identity_hiding, auto_resolution_allowed, submitted_at"
                ") SELECT "
                ":gid, 'NYAY-2026-SLAVALID1234', :cid, 'Valid DST-safe SLA grievance', "
                "'Testing timezone-independent 120 hour SLA deadline.', 'en', 'C001', 'D001', 'Nanded', "
                "'SUBMITTED', 'HIGH', 5, ts.t + interval '120 hours', false, false, true, ts.t FROM ts"
            ),
            {"gid": gid_reg, "cid": uid},
        )
        # Sensitive grievance baseline
        conn.execute(
            text(
                "WITH ts AS (SELECT now() AS t) "
                "INSERT INTO app.grievances("
                "id, tracking_number, citizen_id, title, description, original_language, "
                "category_id, department_id, taluka_name, status, priority, sla_days, "
                "sla_due_at, is_sensitive, identity_hiding, auto_resolution_allowed, submitted_at"
                ") SELECT "
                ":gid, 'NYAY-2026-SENSVALID123', :cid, 'Sensitive privacy baseline', "
                "'Testing immutable sensitive privacy snapshot flags.', 'en', 'C017', 'D017', 'Nanded', "
                "'SUBMITTED', 'CRITICAL', 1, ts.t + interval '24 hours', true, true, false, ts.t FROM ts"
            ),
            {"gid": gid_sens, "cid": uid},
        )
        # T34: Empty permitted metadata succeeds
        conn.execute(
            text(
                "INSERT INTO app.grievance_events("
                "grievance_id, event_type, new_status, actor_type, actor_user_id, event_sequence, citizen_visible, metadata"
                ") VALUES (:gid, 'SUBMITTED', 'SUBMITTED', 'CITIZEN', :cid, 1, true, '{}'::jsonb)"
            ),
            {"gid": gid_reg, "cid": uid},
        )
        conn.execute(
            text(
                "INSERT INTO app.grievance_events("
                "grievance_id, event_type, new_status, actor_type, actor_user_id, event_sequence, citizen_visible, metadata"
                ") VALUES (:gid, 'SUBMITTED', 'SUBMITTED', 'CITIZEN', :cid, 1, true, '{}'::jsonb)"
            ),
            {"gid": gid_sens, "cid": uid},
        )

    # T35-T41: Prohibited top-level, nested email/phone/citizen_id, array, free-text, malformed metadata fail
    for bad_json in (
        '{"email":"canary@example.invalid"}',
        '{"detail":{"email":"canary@example.invalid"}}',
        '{"detail":{"phone":"9876543210"}}',
        f'{{"detail":{{"citizen_id":"{uid}"}}}}',
        '{"category_id":["C001"]}',
        '{"category_id":"Free text complaint description!"}',
        '["not","an","object"]',
    ):
        with pytest.raises(IntegrityError) as meta_exc:
            with engine.begin() as tx:
                tx.execute(
                    text(
                        "INSERT INTO app.grievance_events("
                        "grievance_id, event_type, new_status, actor_type, event_sequence, metadata"
                        ") VALUES (:gid, 'ROUTED', 'SUBMITTED', 'SYSTEM', 99, CAST(:meta AS jsonb))"
                    ),
                    {"gid": gid_reg, "meta": bad_json},
                )
        assert getattr(meta_exc.value.orig, "sqlstate", None) == "23514"

    # T42-T44 & T61: Sensitive downgrade, identity_hiding downgrade, auto_res enable, deadline rewrite fail
    for bad_update in (
        "UPDATE app.grievances SET is_sensitive = false WHERE id = :id",
        "UPDATE app.grievances SET identity_hiding = false WHERE id = :id",
        "UPDATE app.grievances SET auto_resolution_allowed = true WHERE id = :id",
        "UPDATE app.grievances SET sla_due_at = sla_due_at + interval '48 hours' WHERE id = :id",
    ):
        with pytest.raises(DBAPIError) as upd_exc:
            with engine.begin() as tx:
                tx.execute(text(bad_update), {"id": gid_sens})
        assert getattr(upd_exc.value.orig, "sqlstate", None) in {"P0001", "23514"}

    # T45-T47: Direct event UPDATE, DELETE, TRUNCATE fail
    for bad_ev_op in (
        "UPDATE app.grievance_events SET new_status = 'CLOSED'",
        "DELETE FROM app.grievance_events",
        "TRUNCATE TABLE app.grievance_events",
    ):
        with pytest.raises(DBAPIError) as ev_exc:
            with engine.begin() as tx:
                tx.exec_driver_sql(bad_ev_op)
        assert getattr(ev_exc.value.orig, "sqlstate", None) == "P0001"

    # T52-T59: Invalid SLA deadlines (1 minute, before, equal, -1 day, +1 day, 0, -1, infinity) fail
    for idx, (sla_days_expr, due_expr) in enumerate(
        [
            ("5", "ts.t + interval '1 minute'"),
            ("5", "ts.t - interval '1 hour'"),
            ("5", "ts.t"),
            ("5", "ts.t + interval '96 hours'"),
            ("5", "ts.t + interval '144 hours'"),
            ("0", "ts.t + interval '24 hours'"),
            ("-1", "ts.t + interval '24 hours'"),
            ("5", "'infinity'::timestamptz"),
        ]
    ):
        with pytest.raises(IntegrityError) as sla_exc:
            with engine.begin() as tx:
                tx.execute(
                    text(
                        f"WITH ts AS (SELECT now() AS t) "
                        "INSERT INTO app.grievances("
                        "tracking_number, citizen_id, title, description, original_language, "
                        "category_id, department_id, taluka_name, status, priority, sla_days, "
                        "sla_due_at, is_sensitive, identity_hiding, auto_resolution_allowed, submitted_at"
                        f") SELECT 'NYAY-2026-BADSLA00000{idx}', :cid, 'Invalid SLA grievance', "
                        "'Testing DB enforcement of exact SLA.', 'en', 'C001', 'D001', 'Nanded', "
                        f"'SUBMITTED', 'HIGH', {sla_days_expr}, {due_expr}, false, false, true, ts.t FROM ts"
                    ),
                    {"cid": uid},
                )
        assert getattr(sla_exc.value.orig, "sqlstate", None) == "23514"


# ============================================================
# GROUP 5 — MIGRATION, ROLLBACK & TRANSACTION SAFETY (T63-T80)
# ============================================================


@pytest.mark.integration
def test_group5_migration_reapply_rollback_and_concurrency_T63_to_T80(
    monkeypatch: pytest.MonkeyPatch,
):
    if os.getenv("RUN_DB_INTEGRATION_TESTS", "").lower() != "true":
        pytest.skip("Set RUN_DB_INTEGRATION_TESTS=true to run Docker migration/concurrency tests.")
    bootstrap = validate_disposable_grievance_bootstrap()
    before_parent = capture_grievance_db_fingerprint(bootstrap.engine)
    isolated = provision_isolated_grievance_database(bootstrap, apply_migration_006=False)
    try:
        mig_sql = MIGRATION_006_PATH.read_text(encoding="utf-8")
        rb_sql = ROLLBACK_006_PATH.read_text(encoding="utf-8")

        # T63 & T64: Fresh migration + clean reapplication
        with isolated.engine.connect().execution_options(isolation_level="AUTOCOMMIT", no_parameters=True) as conn:
            conn.exec_driver_sql(mig_sql)
            conn.exec_driver_sql(mig_sql)
        schema_sum, data_sum = _sql_summary(isolated.engine)
        assert schema_sum["phase_5a_schema_and_security_ready"] is True
        assert data_sum["data_integrity_ready"] is True

        # Seed valid citizen for T65, T75-T78
        cit1 = uuid.uuid4()
        cit2 = uuid.uuid4()
        with isolated.engine.begin() as conn:
            conn.execute(text("INSERT INTO auth.users(id, email) VALUES (:u1, 'c1@example.invalid'), (:u2, 'c2@example.invalid')"), {"u1": cit1, "u2": cit2})
            conn.execute(text("UPDATE app.profiles SET display_name = 'C One', taluka_name = 'Nanded' WHERE id = :u1"), {"u1": cit1})
            conn.execute(text("UPDATE app.profiles SET display_name = 'C Two', taluka_name = 'Mukhed' WHERE id = :u2"), {"u2": cit2})

        SessionLocal = sessionmaker(bind=isolated.engine, autoflush=False, expire_on_commit=False)
        ctx1 = AuthenticatedUserContext(user_id=cit1, platform_role=PlatformRole.CITIZEN, preferred_language=PreferredLanguage.ENGLISH, is_active=True)
        ctx2 = AuthenticatedUserContext(user_id=cit2, platform_role=PlatformRole.CITIZEN, preferred_language=PreferredLanguage.ENGLISH, is_active=True)
        shared_key = uuid.uuid4()
        payload = GrievanceCreateRequest(
            title="Road maintenance needed",
            description="Deep potholes on school approach road require urgent repair.",
            category_id="C001",
            taluka_name="Nanded",
            original_language=PreferredLanguage.ENGLISH,
        )

        # T76: Concurrent identical submissions create exactly 1 grievance
        def _worker():
            with SessionLocal() as s:
                return GrievanceService(
                    GrievanceRepository(s), GrievanceEventRepository(s),
                    ProfileRepository(s), CategoryRepository(s),
                    DepartmentRepository(s), TalukaRepository(s),
                ).submit_grievance(ctx1, payload, idempotency_key=shared_key)

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(_worker)
            f2 = pool.submit(_worker)
            r1, rep1 = f1.result()
            r2, rep2 = f2.result()
        assert r1.grievance_id == r2.grievance_id
        assert sorted([rep1, rep2]) == [False, True]

        # T77 & T78: Conflict for same citizen, independent key accepted for second citizen
        with SessionLocal() as s:
            with pytest.raises(IdempotencyConflictError):
                GrievanceService(
                    GrievanceRepository(s), GrievanceEventRepository(s),
                    ProfileRepository(s), CategoryRepository(s),
                    DepartmentRepository(s), TalukaRepository(s),
                ).submit_grievance(ctx1, payload.model_copy(update={"title": "Different grievance title"}), idempotency_key=shared_key)

        with SessionLocal() as s:
            r_other, rep_other = GrievanceService(
                GrievanceRepository(s), GrievanceEventRepository(s),
                ProfileRepository(s), CategoryRepository(s),
                DepartmentRepository(s), TalukaRepository(s),
            ).submit_grievance(ctx2, payload, idempotency_key=shared_key)
        assert rep_other is False and r_other.grievance_id != r1.grievance_id

        # T65: Reapplying 006 preserves populated records
        with isolated.engine.connect().execution_options(isolation_level="AUTOCOMMIT", no_parameters=True) as conn:
            conn.exec_driver_sql(mig_sql)
        assert _sql_summary(isolated.engine)[1]["total_grievances"] == 2

        # T68-T70: Rollback guards block missing auth and populated tables
        with pytest.raises(Exception, match="Rollback blocked"):
            with isolated.engine.connect().execution_options(isolation_level="AUTOCOMMIT", no_parameters=True) as conn:
                conn.exec_driver_sql(rb_sql)
        with pytest.raises(Exception, match="Rollback blocked"):
            with isolated.engine.connect().execution_options(isolation_level="AUTOCOMMIT", no_parameters=True) as conn:
                conn.exec_driver_sql("SET app.allow_grievance_rollback = 'true';")
                conn.exec_driver_sql(rb_sql)

        # Security drift on populated DB: preflight rejects before repair, preserves data, and restores cleanly
        with isolated.engine.begin() as conn:
            conn.exec_driver_sql("GRANT SELECT ON app.grievances TO anon")
        try:
            _assert_migration_006_fails_on_drift(isolated.engine)
            assert _run_hosted(isolated, monkeypatch)[0] == 1
            assert _sql_summary(isolated.engine)[1]["total_grievances"] == 2
        finally:
            with isolated.engine.begin() as conn:
                conn.exec_driver_sql("REVOKE SELECT ON app.grievances FROM anon")
        with isolated.engine.connect().execution_options(isolation_level="AUTOCOMMIT", no_parameters=True) as conn:
            conn.exec_driver_sql(mig_sql)
        assert _sql_summary(isolated.engine)[0]["phase_5a_schema_and_security_ready"] is True
        assert _sql_summary(isolated.engine)[1]["total_grievances"] == 2

        # T66 & T67: Failed migration reapplication leaves existing valid data untouched
        with isolated.engine.begin() as conn:
            conn.exec_driver_sql("ALTER TABLE app.grievances ALTER COLUMN citizen_id DROP NOT NULL")
        _assert_migration_006_fails_on_drift(isolated.engine)
        assert _sql_summary(isolated.engine)[1]["total_grievances"] == 2
    finally:
        cleanup_isolated_grievance_database(bootstrap, isolated)
        after_parent = capture_grievance_db_fingerprint(bootstrap.engine)
        assert before_parent == after_parent
        bootstrap.engine.dispose()
