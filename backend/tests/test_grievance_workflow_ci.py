from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from scripts.ci.verify_phase_5b_postgres import (
    compare_workflow_ci_fingerprints,
    evaluate_sql_verification_file,
    validate_ci_environment,
    verify_phase_5b_sql,
)
import scripts.ci.verify_phase_5b_postgres as ci_mod


class _FakeCursor:
    def __init__(self, sets):
        self._sets = list(sets)
        self._idx = -1
        self.description = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def execute(self, sql_text: str):
        if "SYNTAX_ERROR" in sql_text:
            raise RuntimeError("Simulated SQL error")
        self._idx = 0
        self._load_current()

    def _load_current(self):
        if 0 <= self._idx < len(self._sets):
            cols, _rows = self._sets[self._idx]
            self.description = [SimpleNamespace(name=c) for c in cols] if cols is not None else None
        else:
            self.description = None

    def fetchall(self):
        if 0 <= self._idx < len(self._sets):
            return self._sets[self._idx][1]
        return []

    def nextset(self):
        self._idx += 1
        if self._idx < len(self._sets):
            self._load_current()
            return True
        self.description = None
        return False


class _FakeRawConn:
    def __init__(self, sets):
        self._sets = sets
        self.autocommit = False

    def cursor(self):
        return _FakeCursor(self._sets)

    def close(self):
        pass


class _FakeEngine:
    def __init__(self, sets):
        self._sets = sets

    def raw_connection(self):
        return _FakeRawConn(self._sets)

    def connect(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def execute(self, *_args, **_kwargs):
        return None

    def rollback(self):
        pass


def _healthy_schema_row():
    return {
        "phase_5b_schema_and_security_ready": True,
        "prerequisites_intact": True,
        "valid_fks": 16,
        "valid_indexes": 11,
        "valid_checks": 22,
        "bad_columns": 0,
        "invalid_triggers": 0,
        "invalid_functions": 0,
        "missing_roles": 0,
        "rls_disabled_tables": 0,
        "unexpected_policies": 0,
        "exposed_table_privileges": 0,
        "exposed_column_privileges": 0,
    }


def _healthy_integrity_row():
    return {
        "workflow_tables_present": True,
        "phase_5b_workflow_integrity_ready": True,
        "multiple_active_assignments": 0,
        "missing_active_assignment_for_status": 0,
        "active_assignment_on_terminal_grievance": 0,
        "resolved_without_resolution": 0,
        "sensitive_resolutions": 0,
        "invalid_officer_assignments": 0,
    }


def test_phase_5b_ci_workflow_yaml_and_fail_closed_guards(monkeypatch):
    wf_path = Path(".github/workflows/phase-5b-postgres.yml")
    assert wf_path.exists()
    raw = wf_path.read_text(encoding="utf-8")

    assert "pull_request_target" not in raw
    assert "contents: read" in raw
    assert "continue-on-error" not in raw
    assert "pgvector/pgvector:pg17" in raw
    assert "Apply Migration 007 twice and verify shared table preservation" in raw
    assert "Run Phase 5B PostgreSQL integration tests" in raw
    assert "Run Phase 5B PostgreSQL concurrency tests" in raw
    assert "Run Phase 5B database fault-injection tests" in raw
    assert "Run Phase 5B verifier fault-injection tests" in raw
    assert "Run Phase 5B Docker verifier twice" in raw
    assert "Validate pytest JUnit XML test accounting" in raw
    assert "Verify BASELINE B preservation and clean post-test state" in raw

    monkeypatch.delenv("TEST_DISPOSABLE_MUTATION", raising=False)
    try:
        validate_ci_environment(stage="pre-marker")
    except RuntimeError:
        pass
    else:
        raise AssertionError("Expected RuntimeError when TEST_DISPOSABLE_MUTATION is missing")

    base = {
        "database": "nyay_grievance_test",
        "counts": {"grievance_assignments": 1},
        "digests": {"grievance_assignments": "abc"},
        "phase5a_posture": "p5a",
        "phase5b_posture": "p5b",
        "synthetic_roles": [],
        "unexpected_child_dbs": [],
        "idle_in_transaction_count": 0,
    }
    curr = {
        "database": "nyay_grievance_test",
        "counts": {"grievance_assignments": 2},
        "digests": {"grievance_assignments": "def"},
        "phase5a_posture": "p5a",
        "phase5b_posture": "p5b",
        "synthetic_roles": [],
        "unexpected_child_dbs": [],
        "idle_in_transaction_count": 0,
    }
    diffs = compare_workflow_ci_fingerprints(base, curr, scope="full")
    assert any("grievance_assignments" in d for d in diffs)


def test_ci_sql_verifier_executes_file_and_rejects_every_failure_mode(tmp_path, monkeypatch):
    sql_file = tmp_path / "verify.sql"
    sql_file.write_text("SELECT 1;", encoding="utf-8")

    s_row = _healthy_schema_row()
    i_row = _healthy_integrity_row()
    s_set = (list(s_row.keys()), [tuple(s_row.values())])
    i_set = (list(i_row.keys()), [tuple(i_row.values())])

    # 1. Healthy execution passes
    ok, _sum, errs = evaluate_sql_verification_file(_FakeEngine([s_set, i_set]), sql_file)
    assert ok is True and errs == []

    # 2. Schema ready False -> fails
    bad_s = dict(s_row, phase_5b_schema_and_security_ready=False)
    ok, _, _ = evaluate_sql_verification_file(
        _FakeEngine([(list(bad_s.keys()), [tuple(bad_s.values())]), i_set]),
        sql_file,
    )
    assert ok is False

    # 3. NULL boolean -> fails
    null_i = dict(i_row, phase_5b_workflow_integrity_ready=None)
    ok, _, _ = evaluate_sql_verification_file(
        _FakeEngine([s_set, (list(null_i.keys()), [tuple(null_i.values())])]),
        sql_file,
    )
    assert ok is False

    # 4. Missing summary column -> fails
    ok, _, _ = evaluate_sql_verification_file(_FakeEngine([(["other"], [(True,)]), i_set]), sql_file)
    assert ok is False

    # 5. Missing summary result set -> fails
    ok, _, _ = evaluate_sql_verification_file(_FakeEngine([s_set]), sql_file)
    assert ok is False

    # 6. Duplicate summary result set -> fails
    ok, _, _ = evaluate_sql_verification_file(_FakeEngine([s_set, s_set, i_set]), sql_file)
    assert ok is False

    # 7. SQL error -> fails
    err_file = tmp_path / "err.sql"
    err_file.write_text("SYNTAX_ERROR;", encoding="utf-8")
    ok, _, _ = evaluate_sql_verification_file(_FakeEngine([]), err_file)
    assert ok is False

    # 8. Invalid SQL path -> fails
    ok, _, _ = evaluate_sql_verification_file(_FakeEngine([s_set, i_set]), tmp_path / "missing.sql")
    assert ok is False

    # 9. Healthy Python verifier paired with unhealthy SQL summary -> fails
    import scripts.verify_grievance_workflow as vgw
    monkeypatch.setattr(vgw, "_run_sql_verification_assertions", lambda _c: (True, True, True, True, None))
    res = verify_phase_5b_sql(
        _FakeEngine([(list(bad_s.keys()), [tuple(bad_s.values())]), i_set]),
        sql_file,
    )
    assert res["python_verification_ok"] is True
    assert res["sql_execution_ok"] is False
    assert res["schema_and_security_ready"] is False


def test_migration_007_in_transaction_helper_preserves_regex_and_uses_no_parameters():
    import pytest
    from backend.tests.grievance_workflow_db_support import (
        MIGRATION_007_PATH,
        execute_migration_007_in_transaction,
        strip_outer_transaction_wrapper,
    )

    raw_sql = MIGRATION_007_PATH.read_text(encoding="utf-8")
    stripped = strip_outer_transaction_wrapper(raw_sql)

    # Outer transaction boundaries removed cleanly
    assert not stripped.lstrip().upper().startswith("BEGIN;")
    assert not stripped.rstrip().upper().endswith("COMMIT;")
    # Internal PL/pgSQL BEGIN blocks and regexes containing ':name' remain completely intact
    assert "DO $prereq$" in stripped
    assert "DO $verify$" in stripped
    assert "(?:officer_role_snapshot" in stripped
    assert "BEGIN" in stripped

    with pytest.raises(ValueError, match="outer BEGIN;"):
        strip_outer_transaction_wrapper("SELECT 1;\nCOMMIT;\n")
    with pytest.raises(ValueError, match="outer COMMIT;"):
        strip_outer_transaction_wrapper("BEGIN;\nSELECT 1;\n")

    recorded: list[tuple[str, dict[str, object] | None]] = []

    class _FakeTxConn:
        def exec_driver_sql(self, stmt: str, *, execution_options: dict[str, object] | None = None):
            recorded.append((stmt, execution_options))

        def execute(self, *_args, **_kwargs):
            raise AssertionError("execute(text(...)) must not be called; use exec_driver_sql")

    execute_migration_007_in_transaction(_FakeTxConn())  # type: ignore[arg-type]
    assert len(recorded) == 1
    executed_sql, exec_opts = recorded[0]
    assert exec_opts == {"no_parameters": True}
    assert "(?:officer_role_snapshot" in executed_sql
    assert "DO $verify$" in executed_sql
    assert "COMMIT;" not in executed_sql.rstrip()[-20:]
