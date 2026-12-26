"""Offline CI, YAML, SQL audit, JUnit accounting, SecretStr, and rollback safety tests."""

from __future__ import annotations

import ast
import json
from pathlib import Path
from types import SimpleNamespace

from pydantic import SecretStr
import pytest
import yaml

from backend.app.core.config import Settings
from backend.app.database.connection import normalize_database_url
from scripts.ci.verify_phase_6_2_postgres import (
    EXPECTED_NOTIFICATION_COLUMN_COUNT,
    EXPECTED_NOTIFICATION_CONSTRAINT_COUNT,
    EXPECTED_NOTIFICATION_INDEX_COUNT,
    check_junit_suites,
    evaluate_notification_sql_file,
    main as phase62_ci_main,
)
from scripts.run_notification_dispatcher import _enqueue_synthetic_event
from scripts.verify_notifications import (
    DOCKER_MANDATORY_CHECKS,
    OFFLINE_MANDATORY_CHECKS,
    main as verify_notifications_main,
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
