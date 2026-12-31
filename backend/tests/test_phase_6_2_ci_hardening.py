"""Offline CI, YAML, SQL audit, JUnit accounting, SecretStr, and rollback safety tests."""

from __future__ import annotations

import ast
from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
from types import SimpleNamespace
import uuid

from pydantic import SecretStr
import pytest
from sqlalchemy import text
from sqlalchemy.dialects import postgresql
import yaml

from backend.app.core.config import Settings
from backend.app.database.connection import normalize_database_url
from backend.app.intelligence.orchestration import checkpointer as ckpt_mod
from backend.app.intelligence.orchestration.contracts import Agent04IncidentCandidates
from backend.app.intelligence.prediction.deadline import Alert, assess as assess_deadline
from backend.app.services.exceptions import ServiceUnavailableError
from backend.app.services.grievance_policy import compute_sla_due_at
from backend.tests import test_notification_integration as notif_int_mod
from backend.tests.test_ai_phase_6_1_integration import _citizen_user
from scripts.ci.verify_phase_5a_postgres import CI_CITIZEN_ID
from scripts.ci.verify_phase_6_postgres import CI_PHASE6_ACTIVE_GRV_1, CI_PHASE6_ACTIVE_GRV_2
from scripts.ci.verify_phase_6_2_postgres import (
    EXPECTED_NOTIFICATION_COLUMN_COUNT,
    EXPECTED_NOTIFICATION_CONSTRAINT_COUNT,
    EXPECTED_NOTIFICATION_INDEX_COUNT,
    check_junit_suites,
    evaluate_notification_sql_file,
    main as phase62_ci_main,
)
from scripts.run_notification_dispatcher import _enqueue_synthetic_event
from scripts.verify_ai_checkpoints import (
    EXPECTED_COLUMN_DEFAULTS,
    EXPECTED_COLUMNS,
    verify_checkpoint_db_contract,
)
from scripts.verify_notifications import (
    DOCKER_MANDATORY_CHECKS,
    OFFLINE_MANDATORY_CHECKS,
    VERIFIER_CITIZEN_ID,
    main as verify_notifications_main,
    verify_notification_db_contract,
)

_REPO_ROOT = Path(__file__).resolve().parents[2]
_WORKFLOW_PATH = _REPO_ROOT / ".github" / "workflows" / "phase-6-2-postgres.yml"
_COMPOSE_PATH = _REPO_ROOT / "docker-compose.notifications.yml"
_MIGRATION_010_PATH = _REPO_ROOT / "scripts" / "sql" / "migrations" / "010_notification_outbox.sql"
_ROLLBACK_010_PATH = _REPO_ROOT / "scripts" / "sql" / "rollback" / "010_notification_outbox.sql"
_AUDIT_010_PATH = _REPO_ROOT / "scripts" / "sql" / "verification" / "phase_6_2_notifications.sql"
_PHASE_6_1_INT_PATH = _REPO_ROOT / "backend" / "tests" / "test_ai_phase_6_1_integration.py"


class _FakeRawCursor:
    def __init__(self, result_sets: list[tuple[list[str] | None, list[tuple[object, ...]]]]) -> None:
        self._sets = result_sets
        self._idx = 0
        self.executed_sql: str | None = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    @property
    def description(self):
        if self._idx >= len(self._sets):
            return None
        cols = self._sets[self._idx][0]
        if cols is None:
            return None
        return [(c,) for c in cols]

    def execute(self, sql: str) -> None:
        self.executed_sql = sql

    def fetchall(self):
        return list(self._sets[self._idx][1])

    def nextset(self) -> bool:
        self._idx += 1
        return self._idx < len(self._sets)


class _FakeRawConn:
    def __init__(self, result_sets: list[tuple[list[str] | None, list[tuple[object, ...]]]]) -> None:
        self._cursor = _FakeRawCursor(result_sets)
        self.autocommit = False

    def cursor(self) -> _FakeRawCursor:
        return self._cursor

    def close(self) -> None:
        return None


def _valid_fake_result_sets() -> list[tuple[list[str] | None, list[tuple[object, ...]]]]:
    return [
        (["passed"], [(True,)] * 16),
        (["contract_ok"], [(True,)] * EXPECTED_NOTIFICATION_COLUMN_COUNT),
        (["constraint_ok"], [(True,)] * EXPECTED_NOTIFICATION_CONSTRAINT_COUNT),
        (["index_ok"], [(True,)] * EXPECTED_NOTIFICATION_INDEX_COUNT),
        (["monotonic_trigger_hardened"], [(True,)]),
        (["rls_enabled", "zero_client_policies"], [(True, True)] * 5),
        (["has_table_priv", "has_col_priv"], [(False, False)] * 10),
        (["has_execute_priv"], [(False,)] * 2),
        (["table_schema", "table_name", "grantee", "privilege_type"], []),
    ]


def test_offline_notification_verifier_passes_all_checks(capsys) -> None:
    rc = verify_notifications_main(["--offline"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "FINAL RESULT: PASS" in out
    assert f"Mandatory checks passed: {len(OFFLINE_MANDATORY_CHECKS)}/{len(OFFLINE_MANDATORY_CHECKS)}" in out
    assert len(DOCKER_MANDATORY_CHECKS) == 12


def test_phase62_workflow_and_compose_hardening() -> None:
    wf_raw = _WORKFLOW_PATH.read_text(encoding="utf-8")
    wf = yaml.safe_load(wf_raw)
    assert wf["name"] == "Phase 6.2 Notification PostgreSQL Integration"
    assert wf["permissions"] == {"contents": "read"}
    assert "continue-on-error" not in wf_raw
    assert ":54331" in wf_raw
    assert ":54332" not in wf_raw
    assert "54332" not in wf_raw
    assert "nyay_grievance_test" in wf_raw
    assert wf["jobs"]["phase62-postgres"]["services"]["postgres"]["image"] == "pgvector/pgvector:pg17"
    assert "verify_notifications --docker" in wf_raw
    assert "rollback-populated-refusal" in wf_raw

    cmp = yaml.safe_load(_COMPOSE_PATH.read_text(encoding="utf-8"))
    services = cmp["services"]
    assert "db-init" in services
    assert not services["n8n"]["image"].endswith(":latest")
    for app_svc in ("backend", "notification-dispatcher", "sla-monitor"):
        assert services[app_svc]["depends_on"]["db-init"]["condition"] == "service_completed_successfully"
        assert "env_file" not in services[app_svc]


def test_migration_010_and_rollback_static_hardening_contracts() -> None:
    mig = _MIGRATION_010_PATH.read_text(encoding="utf-8")
    assert "ERRCODE = 'P0001'" in mig
    assert "NEW.delivered_at IS DISTINCT FROM OLD.delivered_at" in mig
    assert "DO $drift$" in mig
    assert "IGNORED_STALE" in mig

    rb = _ROLLBACK_010_PATH.read_text(encoding="utf-8")
    assert "IN ACCESS EXCLUSIVE MODE" in rb
    assert "app.allow_notification_rollback" in rb

    audit = _AUDIT_010_PATH.read_text(encoding="utf-8")
    assert "BEGIN TRANSACTION READ ONLY;" in audit
    assert "has_table_privilege" in audit
    assert "has_any_column_privilege" in audit
    assert "has_function_privilege" in audit
    assert "pg_get_indexdef" in audit


def test_evaluate_notification_sql_file_rejects_empty_comment_missing_and_drifted(tmp_path: Path) -> None:
    valid_sets = _valid_fake_result_sets()
    valid_engine = SimpleNamespace(raw_connection=lambda: _FakeRawConn(valid_sets))
    assert evaluate_notification_sql_file(valid_engine, _AUDIT_010_PATH)["overall_ready"] is True  # type: ignore[arg-type]

    empty_sql = tmp_path / "empty.sql"
    empty_sql.write_text("   \n", encoding="utf-8")
    with pytest.raises(ValueError):
        evaluate_notification_sql_file(valid_engine, empty_sql)  # type: ignore[arg-type]

    comment_sql = tmp_path / "comment.sql"
    comment_sql.write_text("-- only a comment\n", encoding="utf-8")
    comment_engine = SimpleNamespace(raw_connection=lambda: _FakeRawConn([]))
    assert evaluate_notification_sql_file(comment_engine, comment_sql)["overall_ready"] is False  # type: ignore[arg-type]

    partial_sets = valid_sets[:-1]
    partial_engine = SimpleNamespace(raw_connection=lambda: _FakeRawConn(partial_sets))
    assert evaluate_notification_sql_file(partial_engine, _AUDIT_010_PATH)["overall_ready"] is False  # type: ignore[arg-type]

    failed_trigger_sets = _valid_fake_result_sets()
    failed_trigger_sets[4] = (["monotonic_trigger_hardened"], [(False,)])
    drifted_engine = SimpleNamespace(raw_connection=lambda: _FakeRawConn(failed_trigger_sets))
    assert evaluate_notification_sql_file(drifted_engine, _AUDIT_010_PATH)["overall_ready"] is False  # type: ignore[arg-type]


def test_check_junit_suites_rejects_malformed_empty_skipped_or_missing(tmp_path: Path) -> None:
    good = tmp_path / "good.xml"
    good.write_text('<testsuite tests="2" failures="0" errors="0" skipped="0"/>', encoding="utf-8")
    malformed = tmp_path / "bad.xml"
    malformed.write_text("<testsuite", encoding="utf-8")
    zero_tests = tmp_path / "zero.xml"
    zero_tests.write_text('<testsuite tests="0" failures="0" errors="0" skipped="0"/>', encoding="utf-8")
    skipped = tmp_path / "skip.xml"
    skipped.write_text('<testsuite tests="2" failures="0" errors="0" skipped="1"/>', encoding="utf-8")

    out_ok = tmp_path / "ok.json"
    assert check_junit_suites([f"good={good}"], output_path=out_ok) == 0
    assert json.loads(out_ok.read_text(encoding="utf-8"))["ok"] is True

    for bad_label, bad_path in (
        ("missing", tmp_path / "missing.xml"),
        ("malformed", malformed),
        ("zero", zero_tests),
        ("skipped", skipped),
    ):
        out_bad = tmp_path / f"{bad_label}.json"
        rc = check_junit_suites([f"good={good}", f"{bad_label}={bad_path}"], output_path=out_bad)
        assert rc == 1
        assert json.loads(out_bad.read_text(encoding="utf-8"))["ok"] is False


def test_secretstr_database_url_and_phase61_ast_guard() -> None:
    cfg = Settings(
        _env_file=None,
        database_url="postgresql://nyay:pass123@127.0.0.1:54331/nyay_grievance_test",
    )
    assert isinstance(cfg.database_url, SecretStr)
    sa_url = normalize_database_url(cfg.database_url)
    assert sa_url.drivername == "postgresql+psycopg"
    assert sa_url.host == "127.0.0.1"
    assert sa_url.port == 54331

    tree = ast.parse(_PHASE_6_1_INT_PATH.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "create_engine":
            first_arg = node.args[0]
            assert isinstance(first_arg, ast.Call)
            assert isinstance(first_arg.func, ast.Name)
            assert first_arg.func.id == "normalize_database_url"


def test_ci_helpers_and_enqueue_synthetic_fail_closed_on_unsafe_targets(monkeypatch, tmp_path: Path) -> None:
    # 1. Non-disposable URL rejected by phase 6.2 CI helper before any rollback/DDL
    monkeypatch.setenv("TEST_DATABASE_URL", "postgresql+psycopg://postgres:secret@db.example.supabase.co:5432/postgres")
    monkeypatch.setenv("TEST_DISPOSABLE_MUTATION", "true")
    monkeypatch.setenv("TEST_DATABASE_MARKER", "nyay_grievance_test_v1")
    with pytest.raises(RuntimeError):
        phase62_ci_main(["rollback-reinstall"])

    # 2. _enqueue_synthetic_event refuses production / missing mutation flag with zero DB opens
    opened = 0

    def _forbid_session_factory():
        nonlocal opened
        opened += 1
        raise AssertionError("get_session_factory must never be called on unsafe target")

    monkeypatch.setattr("scripts.run_notification_dispatcher.get_session_factory", _forbid_session_factory)
    monkeypatch.setattr(
        "scripts.run_notification_dispatcher.get_settings",
        lambda: Settings(_env_file=None, app_env="production", cors_allowed_origins=["https://nyay.example"]),
    )
    assert _enqueue_synthetic_event(alias="citizen-demo", locale="mr", template="grievance_registered") == 2

    monkeypatch.setattr(
        "scripts.run_notification_dispatcher.get_settings",
        lambda: Settings(_env_file=None, app_env="development"),
    )
    monkeypatch.setenv("TEST_DISPOSABLE_MUTATION", "false")
    assert _enqueue_synthetic_event(alias="citizen-demo", locale="mr", template="grievance_registered") == 2
    assert opened == 0


def test_cli_entrypoints_help_exits_cleanly() -> None:
    for mod_main in (phase62_ci_main, verify_notifications_main):
        with pytest.raises(SystemExit) as exc:
            mod_main(["--help"])
        assert exc.value.code == 0


def test_fix01_fix02_no_double_uuid_conversion_and_a04_str_contract() -> None:
    # Verify CI constants are true uuid.UUID objects and never double-converted in Phase 6.1 tests
    assert isinstance(CI_CITIZEN_ID, uuid.UUID)
    assert isinstance(CI_PHASE6_ACTIVE_GRV_1, uuid.UUID)
    assert isinstance(CI_PHASE6_ACTIVE_GRV_2, uuid.UUID)

    source = _PHASE_6_1_INT_PATH.read_text(encoding="utf-8")
    tree = ast.parse(source)
    ci_uuid_names = {
        "CI_CITIZEN_ID",
        "CI_STAFF_ID",
        "CI_SUPERVISOR_ID",
        "CI_PHASE6_ACTIVE_GRV_1",
        "CI_PHASE6_ACTIVE_GRV_2",
    }
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "uuid"
            and node.func.attr == "UUID"
            and node.args
            and isinstance(node.args[0], ast.Name)
        ):
            assert node.args[0].id not in ci_uuid_names

    # Verify TestClient is context-managed in Phase 6.1 integration tests
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
            fn = node.value.func
            if isinstance(fn, ast.Name) and fn.id == "TestClient":
                raise AssertionError("TestClient(app) must use a `with` context manager")

    # Verify A04 member_grievance_refs uses str(uuid) rather than raw UUID objects
    a04 = Agent04IncidentCandidates(
        backend_available=True,
        member_grievance_refs=(str(CI_PHASE6_ACTIVE_GRV_1), str(CI_PHASE6_ACTIVE_GRV_2)),
    )
    assert CI_PHASE6_ACTIVE_GRV_1 not in a04.member_grievance_refs  # type: ignore[operator]
    assert str(CI_PHASE6_ACTIVE_GRV_1) in a04.member_grievance_refs


def test_fix03_fix04_notification_integration_respects_immutability_and_isolation() -> None:
    notif_int_path = _REPO_ROOT / "backend" / "tests" / "test_notification_integration.py"
    src = notif_int_path.read_text(encoding="utf-8")
    assert "UPDATE app.grievances SET submitted_at" not in src
    for immutable_tbl in (
        "DELETE FROM app.grievance_feedback_requests",
        "DELETE FROM app.grievance_reopenings",
        "DELETE FROM app.grievance_feedback",
        "DELETE FROM app.grievance_workflow_audit",
        "DELETE FROM app.grievance_events",
    ):
        assert immutable_tbl not in src
    assert '@pytest.fixture(scope="function")\ndef phase6_2_pg_db' in src

    # Offline SLA warning window positioning without modifying immutable submitted_at/sla_due_at
    submitted = datetime(2026, 4, 15, 10, 0, tzinfo=UTC)
    sla_days = 5
    due_at = compute_sla_due_at(submitted, sla_days)
    monitor_clock = due_at - timedelta(hours=6)
    res = assess_deadline(
        submitted_at=submitted,
        sla_days=sla_days,
        now=monitor_clock,
        warning_window=timedelta(hours=24),
    )
    assert res.alert == Alert.WARNING
    assert res.deadline == due_at


def test_fix05_failed_checkpointer_init_closes_pool_without_leaking_sessions(monkeypatch) -> None:
    closed_pools: list[str] = []

    class _FakePool:
        def close(self) -> None:
            closed_pools.append("closed")

    ckpt_mod.close_postgres_checkpointer()
    monkeypatch.setattr(ckpt_mod, "ConnectionPool", lambda **_kwargs: _FakePool())
    monkeypatch.setattr(ckpt_mod, "PostgresSaver", lambda pool: SimpleNamespace(conn=pool))

    def _fail_schema(_saver):
        raise ServiceUnavailableError("bad schema")

    monkeypatch.setattr(ckpt_mod, "verify_checkpoint_schema", _fail_schema)
    settings = Settings(
        _env_file=None,
        database_url="postgresql+psycopg://nyay_ai_runtime:pw@127.0.0.1:54331/nyay_test",
    )
    try:
        with pytest.raises(ServiceUnavailableError):
            ckpt_mod.get_postgres_checkpointer(settings)
        assert closed_pools == ["closed"]
        assert ckpt_mod._CHECKPOINT_POOL is None
    finally:
        ckpt_mod.close_postgres_checkpointer()


def test_fix01_citizen_user_helper_returns_uuid_offline() -> None:
    citizen = _citizen_user()
    assert isinstance(citizen.user_id, uuid.UUID)
    assert citizen.user_id == CI_CITIZEN_ID


def test_fix05_fixture_cleanup_preserves_original_exception_and_disposes_engines(monkeypatch) -> None:
    events: list[str] = []

    class _Engine:
        def __init__(self, label: str) -> None:
            self._label = label

        def dispose(self) -> None:
            events.append(f"dispose:{self._label}")

    fake_bootstrap = SimpleNamespace(engine=_Engine("bootstrap"))
    fake_isolated = SimpleNamespace(engine=_Engine("isolated"))

    monkeypatch.setattr(notif_int_mod, "validate_disposable_grievance_bootstrap", lambda: fake_bootstrap)
    monkeypatch.setattr(notif_int_mod, "provision_isolated_phase6_2_database", lambda _b: fake_isolated)
    monkeypatch.setattr(notif_int_mod, "seed_workflow_preservation_fixture", lambda _e: None)

    def _failing_cleanup(_b, _i):
        events.append("cleanup_attempted")
        raise RuntimeError("secondary cleanup error")

    monkeypatch.setattr(notif_int_mod, "cleanup_isolated_grievance_database", _failing_cleanup)
    monkeypatch.setenv("RUN_DB_INTEGRATION_TESTS", "true")

    gen = notif_int_mod.phase6_2_pg_db.__wrapped__()
    next(gen)
    with pytest.raises(ValueError, match="primary test failure"):
        gen.throw(ValueError("primary test failure"))
    assert events == ["cleanup_attempted", "dispose:bootstrap"]


def test_fix06_phase6_and_62_sql_text_statements_have_no_unintended_json_bindparams() -> None:
    pg_dialect = postgresql.dialect()
    target_paths = [
        _REPO_ROOT / "backend" / "tests" / "test_notification_fault_injection.py",
        _REPO_ROOT / "backend" / "tests" / "test_notification_integration.py",
        _REPO_ROOT / "backend" / "tests" / "test_ai_phase_6_1_integration.py",
        _REPO_ROOT / "backend" / "tests" / "test_ai_phase_6_1_fault_injection.py",
        _REPO_ROOT / "scripts" / "verify_notifications.py",
        _REPO_ROOT / "scripts" / "verify_ai_checkpoints.py",
    ]
    for path in target_paths:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "text" and node.args:
                arg = node.args[0]
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                    compiled = text(arg.value).compile(dialect=pg_dialect)
                    bad_params = {p for p in compiled.params if p in {"true", "false", "1", "ok", "tampered"}}
                    assert not bad_params, f"{path.name} leaked unintended bind params {bad_params} in {arg.value!r}"


def test_fix07_missing_table_and_null_privilege_results_fail_cleanly() -> None:
    # 1. evaluate_notification_sql_file rejects None (NULL) privilege booleans strictly
    null_tbl_priv_sets = _valid_fake_result_sets()
    null_tbl_priv_sets[6] = (["has_table_priv", "has_col_priv"], [(None, None)] * 10)
    eng_null_tbl = SimpleNamespace(raw_connection=lambda: _FakeRawConn(null_tbl_priv_sets))
    res_tbl = evaluate_notification_sql_file(eng_null_tbl, _AUDIT_010_PATH)  # type: ignore[arg-type]
    assert res_tbl["overall_ready"] is False
    assert res_tbl["priv_bool_ok"] is False

    null_fn_priv_sets = _valid_fake_result_sets()
    null_fn_priv_sets[7] = (["has_execute_priv"], [(None,)] * 2)
    eng_null_fn = SimpleNamespace(raw_connection=lambda: _FakeRawConn(null_fn_priv_sets))
    res_fn = evaluate_notification_sql_file(eng_null_fn, _AUDIT_010_PATH)  # type: ignore[arg-type]
    assert res_fn["overall_ready"] is False
    assert res_fn["func_priv_ok"] is False

    # 2. verify_notification_db_contract handles missing tables & missing function cleanly
    class _FakeExecRes:
        def __init__(self, *, scalars=None, rows=None, scalar=None):
            self._scalars = scalars or []
            self._rows = rows or []
            self._scalar = scalar

        def scalars(self):
            return list(self._scalars)

        def all(self):
            return list(self._rows)

        def scalar_one(self):
            return self._scalar

        def scalar_one_or_none(self):
            return self._scalar

    class _FakeConn:
        def __init__(self, fn_oid):
            self._fn_oid = fn_oid

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def rollback(self):
            return None

        def execute(self, stmt, _params=None):
            sql = str(stmt)
            if "SET TRANSACTION READ ONLY" in sql:
                return _FakeExecRes()
            if "n.nspname = 'app'" in sql and "c.relkind IN ('r','p')" in sql:
                return _FakeExecRes(scalars=["notification_outbox", "notification_deliveries"])
            if "n.nspname = 'public'" in sql:
                return _FakeExecRes(scalars=[])
            if "pg_catalog.pg_index" in sql:
                return _FakeExecRes(scalars=[])
            if "pg_catalog.pg_trigger" in sql:
                return _FakeExecRes(scalar=self._fn_oid is not None)
            if "c.relrowsecurity" in sql:
                return _FakeExecRes(rows=[("notification_outbox", True)])
            if "pg_catalog.pg_proc" in sql:
                return _FakeExecRes(scalar=self._fn_oid)
            return _FakeExecRes(scalar=0)

    fake_eng_missing = SimpleNamespace(connect=lambda: _FakeConn(fn_oid=None))
    contract = verify_notification_db_contract(fake_eng_missing)  # type: ignore[arg-type]
    assert contract["notification_schema_in_app_only"] == "FAIL"
    assert contract["security_rls_and_revoked_client_privileges"] == "FAIL"

    # Also verify SQL audit uses LEFT JOIN pg_class / pg_proc rather than unguarded 'app.' || tbl text casts
    audit_sql = _AUDIT_010_PATH.read_text(encoding="utf-8")
    assert "pg_catalog.has_table_privilege(r.rolname, 'app.' ||" not in audit_sql
    assert "pg_catalog.has_function_privilege(\n        r.rolname,\n        'app.enforce_notification_delivery_monotonic()'" not in audit_sql


def test_fix08_notification_docker_verifier_seeds_citizen_via_auth_users() -> None:
    verifier_src = (_REPO_ROOT / "scripts" / "verify_notifications.py").read_text(encoding="utf-8")
    assert "VERIFIER_CITIZEN_ID" in verifier_src
    assert isinstance(VERIFIER_CITIZEN_ID, uuid.UUID)
    assert "INSERT INTO auth.users" in verifier_src
    assert "SELECT 1 FROM app.profiles WHERE id = :cid" in verifier_src
    assert "INSERT INTO app.profiles" not in verifier_src


def test_fix09_checkpoint_contract_verifier_checks_server_defaults() -> None:
    class _FakeRes:
        def __init__(self, *, scalars=None, rows=None, scalar=None):
            self._scalars = scalars or []
            self._rows = rows or []
            self._scalar = scalar

        def scalars(self):
            return self

        def all(self):
            return list(self._rows) if self._rows else list(self._scalars)

        def scalar_one(self):
            return self._scalar

    def _healthy_col_rows():
        rows = []
        for tbl, cols in EXPECTED_COLUMNS.items():
            for col, (typ, nn) in cols.items():
                rows.append((tbl, col, typ, nn, EXPECTED_COLUMN_DEFAULTS.get((tbl, col))))
        return rows

    class _FakeCkptConn:
        def __init__(self, col_rows):
            self._col_rows = col_rows

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def rollback(self):
            return None

        def execute(self, stmt, _params=None):
            sql = str(stmt)
            if "SET TRANSACTION READ ONLY" in sql:
                return _FakeRes()
            if "pg_catalog.has_table_privilege" in sql:
                return _FakeRes(scalar=0)
            if "n.nspname = 'app'" in sql and "c.relkind IN ('r', 'p')" in sql and "attname" not in sql and "relrowsecurity" not in sql:
                return _FakeRes(scalars=list(EXPECTED_COLUMNS.keys()))
            if "n.nspname = 'public'" in sql:
                return _FakeRes(scalars=[])
            if "pg_catalog.pg_get_expr" in sql:
                return _FakeRes(rows=self._col_rows)
            if "con.contype = 'p'" in sql:
                return _FakeRes(
                    rows=[
                        ("checkpoint_migrations", ["v"]),
                        ("checkpoints", ["thread_id", "checkpoint_ns", "checkpoint_id"]),
                        ("checkpoint_blobs", ["thread_id", "checkpoint_ns", "channel", "version"]),
                        ("checkpoint_writes", ["thread_id", "checkpoint_ns", "checkpoint_id", "task_id", "idx"]),
                    ]
                )
            if "pg_catalog.pg_index" in sql:
                return _FakeRes(
                    rows=[
                        ("checkpoints_thread_id_idx", "checkpoints", ["thread_id"]),
                        ("checkpoint_blobs_thread_id_idx", "checkpoint_blobs", ["thread_id"]),
                        ("checkpoint_writes_thread_id_idx", "checkpoint_writes", ["thread_id"]),
                    ]
                )
            if "FROM app.checkpoint_migrations" in sql:
                return _FakeRes(scalars=list(range(10)))
            if "c.relrowsecurity" in sql:
                return _FakeRes(rows=[(t, True) for t in EXPECTED_COLUMNS])
            return _FakeRes(scalar=0)

    # Healthy contract -> PASS
    ok_res = verify_checkpoint_db_contract(SimpleNamespace(connect=lambda: _FakeCkptConn(_healthy_col_rows())))  # type: ignore[arg-type]
    assert ok_res["pg_columns_match_postgres_saver"] == "PASS"

    # Missing default on checkpoints.checkpoint_ns -> FAIL
    missing_def = [
        (tbl, col, typ, nn, None if (tbl, col) == ("checkpoints", "checkpoint_ns") else d)
        for tbl, col, typ, nn, d in _healthy_col_rows()
    ]
    miss_res = verify_checkpoint_db_contract(SimpleNamespace(connect=lambda: _FakeCkptConn(missing_def)))  # type: ignore[arg-type]
    assert miss_res["pg_columns_match_postgres_saver"] == "FAIL"

    # Wrong default on checkpoints.metadata -> FAIL
    wrong_def = [
        (tbl, col, typ, nn, "'{\"wrong\":1}'::jsonb" if (tbl, col) == ("checkpoints", "metadata") else d)
        for tbl, col, typ, nn, d in _healthy_col_rows()
    ]
    wrong_res = verify_checkpoint_db_contract(SimpleNamespace(connect=lambda: _FakeCkptConn(wrong_def)))  # type: ignore[arg-type]
    assert wrong_res["pg_columns_match_postgres_saver"] == "FAIL"


def test_section_k_workflows_collect_independent_diagnostics_without_masking_failures() -> None:
    p6_raw = (_REPO_ROOT / ".github" / "workflows" / "phase-6-postgres.yml").read_text(encoding="utf-8")
    p62_raw = _WORKFLOW_PATH.read_text(encoding="utf-8")
    for raw in (p6_raw, p62_raw):
        assert "continue-on-error" not in raw
        assert "if: always()" in raw
        assert "if: ${{ !cancelled() && steps." in raw
        assert "junit_integration.xml" in raw
        assert "junit_fault.xml" in raw
        assert "junit_unit.xml" in raw


def test_fix10_lifespan_closes_checkpointer_only_on_exit_and_phase61_stays_inside_lifespan(monkeypatch) -> None:
    from fastapi.testclient import TestClient

    from backend.app.main import app

    lifecycle_events: list[str] = []
    monkeypatch.setattr("backend.app.main.close_postgres_checkpointer", lambda: lifecycle_events.append("close_ckpt"))
    monkeypatch.setattr("backend.app.main.dispose_engine", lambda: lifecycle_events.append("dispose_engine"))

    with TestClient(app) as client:
        resp = client.get("/health")
        assert resp.status_code == 200
        assert lifecycle_events == []
    assert lifecycle_events == ["close_ckpt", "dispose_engine"]

    # Confirm test_pg_checkpoint_redaction_and_citizen_privacy_isolation keeps confirm/inspect inside `with TestClient(app)`
    tree = ast.parse(_PHASE_6_1_INT_PATH.read_text(encoding="utf-8"))
    target_fn = next(
        n
        for n in tree.body
        if isinstance(n, ast.FunctionDef)
        and n.name == "test_pg_checkpoint_redaction_and_citizen_privacy_isolation"
    )
    with_nodes = [
        n
        for n in ast.walk(target_fn)
        if isinstance(n, ast.With)
        and any(
            isinstance(item.context_expr, ast.Call)
            and isinstance(item.context_expr.func, ast.Name)
            and item.context_expr.func.id == "TestClient"
            for item in n.items
        )
    ]
    assert len(with_nodes) == 1
    with_src = ast.unparse(with_nodes[0])
    assert "confirm_citizen_intake" in with_src
    assert "clarify_service" in with_src
    assert "_assert_no_canary_in_pg_checkpoint" in with_src


def test_fix11_fault_injection_tests_split_and_use_make_url() -> None:
    fi_src = (_REPO_ROOT / "backend" / "tests" / "test_ai_phase_6_1_fault_injection.py").read_text(encoding="utf-8")
    tree = ast.parse(fi_src)
    fn_names = {n.name for n in tree.body if isinstance(n, ast.FunctionDef)}
    assert "test_fault_transaction_pooler_port_rejected_before_connect" in fn_names
    assert "test_fault_unexpected_client_column_grant_rejected" in fn_names
    assert "test_fault_transaction_pooler_port_and_client_column_grant_rejected" not in fn_names
    assert "DatabaseNotConfiguredError" in fi_src
    assert "make_url(" in fi_src
    assert '.replace(":5432/", ":6543/")' not in fi_src


def test_phase62_synthetic_tracking_numbers_match_migration_006_constraint() -> None:
    """Validate every Phase 6.2 synthetic NYAY-YYYY-XXXXXXXXXXXX tracking generator matches migration 006."""
    import re
    import uuid as uuid_mod

    pattern = re.compile(r"^NYAY-[0-9]{4}-[A-Z0-9]{12}$")
    sources = {
        "test_notification_integration.py": (_REPO_ROOT / "backend" / "tests" / "test_notification_integration.py").read_text(encoding="utf-8"),
        "verify_notifications.py": (_REPO_ROOT / "scripts" / "verify_notifications.py").read_text(encoding="utf-8"),
    }
    evaluated = 0
    for filename, src in sources.items():
        tree = ast.parse(src)
        for node in ast.walk(tree):
            if isinstance(node, ast.JoinedStr) and node.values:
                first = node.values[0]
                if isinstance(first, ast.Constant) and isinstance(first.value, str) and first.value.startswith("NYAY-"):
                    expr_src = ast.unparse(node)
                    for idx in (0, 1, 2):
                        candidate = eval(expr_src, {"uuid": uuid_mod}, {"idx": idx})  # noqa: S307
                        assert pattern.fullmatch(candidate), (
                            f"{filename} tracking generator {expr_src!r} produced invalid {candidate!r}"
                        )
                        evaluated += 1
    assert evaluated >= 9
