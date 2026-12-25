from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.tests.grievance_feedback_db_support import (
    MIGRATION_008_PATH,
    execute_migration_008_in_transaction,
    strip_outer_transaction_wrapper,
)
from scripts.ci.verify_phase_5c_postgres import (
    compare_feedback_ci_fingerprints,
    evaluate_phase_5c_sql_file,
    verify_phase_5c_sql,
)


class _FakeCursor:
    def __init__(self, sets):
        self._sets = list(sets)
        self._idx = -1
        self.description = None

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def execute(self, sql_text: str):
        if "SYNTAX_ERROR" in sql_text:
            raise RuntimeError("Simulated SQL error")
        self._idx = 0
        self._load()

    def _load(self):
        if 0 <= self._idx < len(self._sets):
            cols, _rows = self._sets[self._idx]
            self.description = [SimpleNamespace(name=c) for c in cols] if cols is not None else None
        else:
            self.description = None

    def fetchall(self):
        return self._sets[self._idx][1] if 0 <= self._idx < len(self._sets) else []

    def nextset(self):
        self._idx += 1
        if self._idx < len(self._sets):
            self._load()
            return True
        self.description = None
        return False


class _FakeConn:
    def __init__(self, sets):
        self._sets = sets
        self.autocommit = False

    def cursor(self):
        return _FakeCursor(self._sets)

    def rollback(self):
        pass

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def execute(self, *_args, **_kwargs):
        return None


class _FakeEngine:
    def __init__(self, sets):
        self._sets = sets

    def raw_connection(self):
        return _FakeConn(self._sets)

    def connect(self):
        return _FakeConn(self._sets)


def _healthy_5c_schema_row():
    return {
        "phase_5c_schema_and_security_ready": True,
        "prerequisites_intact": True,
        "valid_fks": 11,
        "valid_indexes": 15,
        "valid_checks": 25,
        "bad_columns": 0,
        "invalid_triggers": 0,
        "invalid_functions": 0,
        "missing_roles": 0,
        "rls_disabled_tables": 0,
        "unexpected_policies": 0,
        "exposed_table_privileges": 0,
        "exposed_column_privileges": 0,
    }


def _healthy_5c_integrity_row():
    return {
        "feedback_tables_present": True,
        "phase_5c_feedback_integrity_ready": True,
        "orphan_feedback": 0,
        "invalid_reopenings": 0,
        "cross_citizen_feedback": 0,
        "duplicate_feedback": 0,
        "duplicate_reopenings": 0,
        "missing_feedback_request_outcomes": 0,
        "missing_reopening_request_outcomes": 0,
        "cross_scope_request_outcomes": 0,
        "mismatched_request_outcomes": 0,
        "dispute_requests_missing_reopening": 0,
        "reopen_requests_invalid_feedback": 0,
        "terminal_with_active_assignment": 0,
        "reopened_with_active_assignment": 0,
        "sla_violations": 0,
    }


def test_phase_5c_ci_workflow_and_sql_evaluator(tmp_path, monkeypatch):
    wf = Path(".github/workflows/phase-5c-postgres.yml")
    assert wf.exists()
    raw = wf.read_text(encoding="utf-8")
    assert "pull_request_target" not in raw
    assert "contents: read" in raw
    assert "continue-on-error" not in raw
    assert "pgvector/pgvector:pg17" in raw
    assert "test_grievance_feedback_integration.py" in raw
    assert "test_grievance_feedback_concurrency.py" in raw
    assert "test_grievance_feedback_fault_injection.py" in raw
    assert "test_grievance_feedback_verifier_fault_injection.py" in raw
    assert "verify_grievance_feedback --docker" in raw

    sql_file = tmp_path / "verify_5c.sql"
    sql_file.write_text("SELECT 1;", encoding="utf-8")
    s_row = _healthy_5c_schema_row()
    i_row = _healthy_5c_integrity_row()
    s_set = (list(s_row.keys()), [tuple(s_row.values())])
    i_set = (list(i_row.keys()), [tuple(i_row.values())])

    ok, _sum, errs = evaluate_phase_5c_sql_file(_FakeEngine([s_set, i_set]), sql_file)
    assert ok is True and errs == []

    bad_s = dict(s_row, valid_checks=24, phase_5c_schema_and_security_ready=False)
    ok, _, _ = evaluate_phase_5c_sql_file(_FakeEngine([(list(bad_s.keys()), [tuple(bad_s.values())]), i_set]), sql_file)
    assert ok is False

    bad_i = dict(i_row, duplicate_feedback=1, phase_5c_feedback_integrity_ready=False)
    ok, _, _ = evaluate_phase_5c_sql_file(_FakeEngine([s_set, (list(bad_i.keys()), [tuple(bad_i.values())])]), sql_file)
    assert ok is False

    # Every new outcome counter must reject nonzero, NULL, or missing counters
    for counter in (
        "missing_feedback_request_outcomes",
        "missing_reopening_request_outcomes",
        "cross_scope_request_outcomes",
        "mismatched_request_outcomes",
        "dispute_requests_missing_reopening",
        "reopen_requests_invalid_feedback",
    ):
        nz = dict(i_row, **{counter: 1})
        ok_nz, _, errs_nz = evaluate_phase_5c_sql_file(_FakeEngine([s_set, (list(nz.keys()), [tuple(nz.values())])]), sql_file)
        assert ok_nz is False and any(counter in e for e in errs_nz)

        nul = dict(i_row, **{counter: None})
        ok_nul, _, errs_nul = evaluate_phase_5c_sql_file(_FakeEngine([s_set, (list(nul.keys()), [tuple(nul.values())])]), sql_file)
        assert ok_nul is False and any(counter in e for e in errs_nul)

        missing = {k: v for k, v in i_row.items() if k != counter}
        ok_mis, _, errs_mis = evaluate_phase_5c_sql_file(_FakeEngine([s_set, (list(missing.keys()), [tuple(missing.values())])]), sql_file)
        assert ok_mis is False and any(counter in e for e in errs_mis)

    import scripts.verify_grievance_feedback as vgf
    monkeypatch.setattr(vgf, "_run_sql_verification_assertions", lambda _c: (True, True, True, True, None))
    res = verify_phase_5c_sql(_FakeEngine([(list(bad_s.keys()), [tuple(bad_s.values())]), i_set]), sql_file)
    assert res["sql_execution_ok"] is False and res["schema_and_security_ready"] is False

    base = {
        "database": "nyay_grievance_test",
        "counts": {"grievance_feedback": 1},
        "digests": {"grievance_feedback": "h1"},
        "phase5a_posture": "a",
        "phase5b_posture": "b",
        "phase5c_posture": "c",
        "synthetic_roles": [],
        "unexpected_child_dbs": [],
        "idle_in_transaction_count": 0,
    }
    curr = {
        "database": "nyay_grievance_test",
        "counts": {"grievance_feedback": 0},
        "digests": {"grievance_feedback": "h2"},
        "phase5a_posture": "a",
        "phase5b_posture": "b",
        "phase5c_posture": "c",
        "synthetic_roles": [],
        "unexpected_child_dbs": [],
        "idle_in_transaction_count": 0,
    }
    assert any("grievance_feedback" in d for d in compare_feedback_ci_fingerprints(base, curr, scope="full"))


def test_migration_008_in_transaction_helper_preserves_regex_and_uses_no_parameters():
    raw_sql = MIGRATION_008_PATH.read_text(encoding="utf-8")
    body = strip_outer_transaction_wrapper(raw_sql)
    assert not body.lstrip().upper().startswith("BEGIN;")
    assert not body.rstrip().upper().endswith("COMMIT;")
    assert "DO $prereq$" in body and "DO $verify$" in body
    assert "request_fingerprint" in body

    recorded: list[tuple[str, object]] = []

    class _FakeTx:
        def exec_driver_sql(self, sql: str, *, execution_options=None):
            recorded.append((sql, execution_options))

    execute_migration_008_in_transaction(_FakeTx())  # type: ignore[arg-type]
    assert len(recorded) == 1 and recorded[0][1] == {"no_parameters": True}
    with pytest.raises(ValueError):
        strip_outer_transaction_wrapper("SELECT 1;")
