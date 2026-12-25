from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
import re
from types import SimpleNamespace
import uuid

import pytest

from backend.app.models.grievance_feedback import (
    GrievanceFeedback,
    GrievanceFeedbackRequest,
    GrievanceReopening,
)
from backend.app.schemas.grievance import normalize_tracking_number
from backend.tests.grievance_feedback_db_support import (
    MIGRATION_008_PATH,
    PHASE_5C_FINGERPRINT_COLUMNS,
    collect_phase5c_table_fingerprints,
    compute_canonical_rows_digest,
    execute_migration_008_in_transaction,
    make_synthetic_tracking_number,
    strip_outer_transaction_wrapper,
)
from scripts.ci.verify_phase_5c_postgres import (
    _cmd_verify_sql,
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
        self.rolled_back = False
        self.closed = False

    def cursor(self):
        return _FakeCursor(self._sets)

    def rollback(self):
        self.rolled_back = True

    def close(self):
        self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self.close()
        return False

    def execute(self, *_args, **_kwargs):
        return None


class _FakeEngine:
    def __init__(self, sets):
        self._sets = sets
        self.raw_conns: list[_FakeConn] = []
        self.sa_conns: list[_FakeConn] = []

    def raw_connection(self):
        c = _FakeConn(self._sets)
        self.raw_conns.append(c)
        return c

    def connect(self):
        c = _FakeConn(self._sets)
        self.sa_conns.append(c)
        return c

    def dispose(self):
        pass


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
    # FIX-03: SQL schema-only failure leaves sql_execution_ok=True and feedback_integrity_ready=True while overall fails
    res = verify_phase_5c_sql(_FakeEngine([(list(bad_s.keys()), [tuple(bad_s.values())]), i_set]), sql_file)
    assert res["sql_execution_ok"] is True
    assert res["sql_schema_and_security_ready"] is False
    assert res["sql_feedback_integrity_ready"] is True
    assert res["schema_and_security_ready"] is False
    assert res["feedback_integrity_ready"] is True
    assert res["overall_ready"] is False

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


def test_phase_5c_synthetic_tracking_numbers_match_canonical_contract():
    # Valid generator produces canonical 12-char suffix accepted by normalize_tracking_number
    assert make_synthetic_tracking_number("RQINT5C", 1) == "NYAY-2026-RQINT5C00001"
    assert make_synthetic_tracking_number("RQINT5C", 2) == "NYAY-2026-RQINT5C00002"
    assert normalize_tracking_number("NYAY-2026-RQINT5C00001") == "NYAY-2026-RQINT5C00001"

    # Originally failing 11-char fixtures MUST be rejected by canonical validator
    for bad_suffix in ("RQINT5C0001", "RQINT5C0002"):
        with pytest.raises(ValueError):
            normalize_tracking_number("NYAY-2026-" + bad_suffix)

    # Reject overly long prefix or negative index
    with pytest.raises(ValueError):
        make_synthetic_tracking_number("ABCDEFGHIJKLM", 1)
    with pytest.raises(ValueError):
        make_synthetic_tracking_number("BAD!", 1)
    with pytest.raises(ValueError):
        make_synthetic_tracking_number("AB", -1)

    # Audit every hardcoded NYAY-XXXX-... literal across Phase 5C tests, CI helpers & verifier
    phase5c_files = list(Path("backend/tests").glob("*grievance_feedback*.py")) + [
        Path("scripts/ci/verify_phase_5c_postgres.py"),
        Path("scripts/verify_grievance_feedback.py"),
    ]
    pattern = re.compile(r"NYAY-\d{4}-[A-Z0-9]+")
    found = 0
    for fpath in phase5c_files:
        for match in pattern.findall(fpath.read_text(encoding="utf-8")):
            found += 1
            assert normalize_tracking_number(match) == match, f"Malformed tracking literal {match!r} in {fpath}"
    assert found >= 5


def test_phase5c_sql_verifier_readiness_matrix_and_type_guards(tmp_path, monkeypatch):
    import scripts.verify_grievance_feedback as vgf

    sql_file = tmp_path / "verify.sql"
    sql_file.write_text("SELECT 1;", encoding="utf-8")
    syntax_file = tmp_path / "bad.sql"
    syntax_file.write_text("SYNTAX_ERROR;", encoding="utf-8")

    s_row = _healthy_5c_schema_row()
    i_row = _healthy_5c_integrity_row()
    s_set = (list(s_row.keys()), [tuple(s_row.values())])
    i_set = (list(i_row.keys()), [tuple(i_row.values())])

    # 1. Healthy SQL + healthy Python -> all True + rollback + close
    monkeypatch.setattr(vgf, "_run_sql_verification_assertions", lambda _c: (True, True, True, True, None))
    eng_ok = _FakeEngine([s_set, i_set])
    res_ok = verify_phase_5c_sql(eng_ok, sql_file)
    assert res_ok["sql_execution_ok"] is True and res_ok["sql_structure_ok"] is True
    assert res_ok["schema_and_security_ready"] is True and res_ok["feedback_integrity_ready"] is True
    assert res_ok["overall_ready"] is True
    assert eng_ok.raw_conns[0].rolled_back and eng_ok.raw_conns[0].closed
    assert eng_ok.sa_conns[0].rolled_back and eng_ok.sa_conns[0].closed

    # 2. Data-only SQL + Python failure -> schema True, data False, overall False
    monkeypatch.setattr(vgf, "_run_sql_verification_assertions", lambda _c: (True, True, True, False, "data=['missing_feedback_request_outcomes']"))
    bad_i = dict(i_row, missing_feedback_request_outcomes=1, phase_5c_feedback_integrity_ready=False)
    res_data = verify_phase_5c_sql(_FakeEngine([s_set, (list(bad_i.keys()), [tuple(bad_i.values())])]), sql_file)
    assert res_data["sql_execution_ok"] is True
    assert res_data["schema_and_security_ready"] is True
    assert res_data["feedback_integrity_ready"] is False
    assert res_data["overall_ready"] is False

    # 3. Schema-only SQL + Python failure -> schema False, data True, overall False
    monkeypatch.setattr(vgf, "_run_sql_verification_assertions", lambda _c: (False, True, True, True, "bad_fks=['x']"))
    bad_s = dict(s_row, valid_fks=10, phase_5c_schema_and_security_ready=False)
    res_sch = verify_phase_5c_sql(_FakeEngine([(list(bad_s.keys()), [tuple(bad_s.values())]), i_set]), sql_file)
    assert res_sch["sql_execution_ok"] is True
    assert res_sch["schema_and_security_ready"] is False
    assert res_sch["feedback_integrity_ready"] is True
    assert res_sch["overall_ready"] is False

    # 4. Combined schema + data failure -> both False
    monkeypatch.setattr(vgf, "_run_sql_verification_assertions", lambda _c: (False, True, True, False, "bad"))
    res_both = verify_phase_5c_sql(_FakeEngine([(list(bad_s.keys()), [tuple(bad_s.values())]), (list(bad_i.keys()), [tuple(bad_i.values())])]), sql_file)
    assert res_both["schema_and_security_ready"] is False and res_both["feedback_integrity_ready"] is False and res_both["overall_ready"] is False

    # 5. SQL execution failure -> fail closed on execution + both categories
    monkeypatch.setattr(vgf, "_run_sql_verification_assertions", lambda _c: (True, True, True, True, None))
    eng_err = _FakeEngine([s_set, i_set])
    res_err = verify_phase_5c_sql(eng_err, syntax_file)
    assert res_err["sql_execution_ok"] is False and res_err["schema_and_security_ready"] is False and res_err["feedback_integrity_ready"] is False and res_err["overall_ready"] is False
    assert eng_err.raw_conns[0].rolled_back and eng_err.raw_conns[0].closed

    # 6-11. Missing, duplicate, 0-row, multi-row summary sets -> sql_structure_ok=False & overall_ready=False
    for malformed_sets in (
        [i_set],
        [s_set],
        [s_set, s_set, i_set],
        [s_set, i_set, i_set],
        [(list(s_row.keys()), []), i_set],
        [s_set, (list(i_row.keys()), [tuple(i_row.values()), tuple(i_row.values())])],
    ):
        ok_m, sum_m, _ = evaluate_phase_5c_sql_file(_FakeEngine(malformed_sets), sql_file)
        assert ok_m is False and sum_m["sql_execution_ok"] is True and sum_m["sql_structure_ok"] is False

    # 12-16. Bad counter/boolean types (bool as counter, string as counter, negative counter, truthy string boolean)
    for bad_counter in (True, "0", -1):
        bad_c_i = dict(i_row, orphan_feedback=bad_counter)
        ok_t, sum_t, _ = evaluate_phase_5c_sql_file(_FakeEngine([s_set, (list(bad_c_i.keys()), [tuple(bad_c_i.values())])]), sql_file)
        assert ok_t is False and sum_t["sql_structure_ok"] is False and sum_t["feedback_integrity_ready"] is False
    bad_b_s = dict(s_row, phase_5c_schema_and_security_ready="true")
    ok_b, sum_b, _ = evaluate_phase_5c_sql_file(_FakeEngine([(list(bad_b_s.keys()), [tuple(bad_b_s.values())]), i_set]), sql_file)
    assert ok_b is False and sum_b["sql_structure_ok"] is False and sum_b["schema_and_security_ready"] is False

    # 17-19. Python-only schema fail, Python-only data fail, SQL-only fail with Python passing
    monkeypatch.setattr(vgf, "_run_sql_verification_assertions", lambda _c: (True, False, True, True, "bad_triggers=['t']"))
    r_py_s = verify_phase_5c_sql(_FakeEngine([s_set, i_set]), sql_file)
    assert r_py_s["sql_schema_and_security_ready"] is True and r_py_s["python_schema_and_security_ready"] is False and r_py_s["schema_and_security_ready"] is False and r_py_s["feedback_integrity_ready"] is True

    monkeypatch.setattr(vgf, "_run_sql_verification_assertions", lambda _c: (True, True, True, False, "data=['sla_violations']"))
    r_py_d = verify_phase_5c_sql(_FakeEngine([s_set, i_set]), sql_file)
    assert r_py_d["sql_feedback_integrity_ready"] is True and r_py_d["python_feedback_integrity_ready"] is False and r_py_d["feedback_integrity_ready"] is False and r_py_d["schema_and_security_ready"] is True

    # 21-22. Bad FK/index counts + CLI exit code check
    bad_cnt = dict(s_row, valid_indexes=14)
    ok_cnt, _, _ = evaluate_phase_5c_sql_file(_FakeEngine([(list(bad_cnt.keys()), [tuple(bad_cnt.values())]), i_set]), sql_file)
    assert ok_cnt is False

    import scripts.ci.verify_phase_5c_postgres as ci5c
    monkeypatch.setattr(ci5c, "validate_ci_environment", lambda stage="identity-ready": (_FakeEngine([(list(bad_cnt.keys()), [tuple(bad_cnt.values())]), i_set]), {}))
    monkeypatch.setattr(vgf, "_run_sql_verification_assertions", lambda _c: (True, True, True, True, None))
    assert _cmd_verify_sql(SimpleNamespace(sql_file=str(sql_file), output="")) == 1
    monkeypatch.setattr(ci5c, "validate_ci_environment", lambda stage="identity-ready": (_FakeEngine([s_set, i_set]), {}))
    assert _cmd_verify_sql(SimpleNamespace(sql_file=str(sql_file), output="")) == 0


def test_phase5c_fingerprint_columns_and_canonical_hashing():
    # ORM model column completeness check against Migration 008 schema contract
    assert PHASE_5C_FINGERPRINT_COLUMNS["grievance_feedback"] == tuple(c.key for c in GrievanceFeedback.__table__.columns)
    assert PHASE_5C_FINGERPRINT_COLUMNS["grievance_reopenings"] == tuple(c.key for c in GrievanceReopening.__table__.columns)
    assert PHASE_5C_FINGERPRINT_COLUMNS["grievance_feedback_requests"] == tuple(c.key for c in GrievanceFeedbackRequest.__table__.columns)

    fb_id = uuid.UUID("11111111-1111-4111-8111-111111111111")
    gid = uuid.UUID("22222222-2222-4222-8222-222222222222")
    rid = uuid.UUID("33333333-3333-4333-8333-333333333333")
    cid = uuid.UUID("44444444-4444-4444-8444-444444444444")
    roid = uuid.UUID("55555555-5555-4555-8555-555555555555")
    rqid = uuid.UUID("66666666-6666-4666-8666-666666666666")
    ik = uuid.UUID("77777777-7777-4777-8777-777777777777")
    from datetime import timezone

    ts = datetime(2026, 7, 1, 10, 30, 0, tzinfo=UTC)
    ts_ist = datetime(2026, 7, 1, 16, 0, 0, tzinfo=timezone(timedelta(hours=5, minutes=30)))

    fb_row = (fb_id, gid, rid, 1, cid, "CONFIRM", "तक्रार पूर्णपणे सुटली.\nLine 2", None, 5, "RESOLVED", "CLOSED", 5, ts)
    fb_row_ist = (fb_id, gid, rid, 1, cid, "CONFIRM", "तक्रार पूर्णपणे सुटली.\nLine 2", None, 5, "RESOLVED", "CLOSED", 5, ts_ist)
    ro_row = (roid, gid, rid, 1, cid, fb_id, "CLOSED_GRIEVANCE_REOPEN", "पाणी पुन्हा साचले.\nLine 2", "CLOSED", "REOPENED", 6, ts)
    rq_row = (rqid, cid, gid, rid, "REOPEN_CLOSED_GRIEVANCE", ik, "a" * 64, "CLOSED", "REOPENED", 6, roid, ts)

    c1, d1 = compute_canonical_rows_digest("grievance_feedback", PHASE_5C_FINGERPRINT_COLUMNS["grievance_feedback"], [fb_row])
    c2, d2 = compute_canonical_rows_digest("grievance_feedback", PHASE_5C_FINGERPRINT_COLUMNS["grievance_feedback"], [fb_row_ist])
    assert c1 == c2 == 1 and d1 == d2

    # Mutate every non-id column in all 3 tables individually while keeping row count & (id, grievance_id, resolution_id) identical!
    mutations_by_table = {
        "grievance_feedback": (fb_row, {
            "grievance_id": uuid.uuid4(),
            "resolution_id": uuid.uuid4(),
            "resolution_cycle": 2,
            "citizen_id": uuid.uuid4(),
            "decision": "DISPUTE",
            "confirmation_comment": "",  # NULL vs empty string!
            "dispute_reason": "",        # NULL vs empty string!
            "satisfaction_rating": 4,
            "previous_status": "CLOSED",
            "resulting_status": "REOPENED",
            "resulting_version": 9,
            "created_at": ts + timedelta(seconds=1),
        }),
        "grievance_reopenings": (ro_row, {
            "grievance_id": uuid.uuid4(),
            "resolution_id": uuid.uuid4(),
            "resolution_cycle": 2,
            "citizen_id": uuid.uuid4(),
            "related_feedback_id": uuid.uuid4(),
            "reopening_source": "RESOLUTION_DISPUTE",
            "reopen_reason": None,
            "previous_status": "RESOLVED",
            "resulting_status": "CLOSED",
            "resulting_version": 7,
            "reopened_at": ts + timedelta(seconds=1),
        }),
        "grievance_feedback_requests": (rq_row, {
            "actor_user_id": uuid.uuid4(),
            "grievance_id": uuid.uuid4(),
            "resolution_id": uuid.uuid4(),
            "action_type": "DISPUTE_RESOLUTION",
            "idempotency_key": uuid.uuid4(),
            "request_fingerprint": "b" * 64,
            "previous_status": "RESOLVED",
            "resulting_status": "CLOSED",
            "resulting_version": 7,
            "result_reference": uuid.uuid4(),
            "created_at": ts + timedelta(seconds=1),
        }),
    }
    for tbl, (orig_row, mut_map) in mutations_by_table.items():
        cols = PHASE_5C_FINGERPRINT_COLUMNS[tbl]
        _, base_d = compute_canonical_rows_digest(tbl, cols, [orig_row])
        for col_name, new_val in mut_map.items():
            idx = cols.index(col_name)
            mut_row = tuple(new_val if i == idx else v for i, v in enumerate(orig_row))
            _, mut_d = compute_canonical_rows_digest(tbl, cols, [mut_row])
            assert mut_d != base_d, f"Column mutation in {tbl}.{col_name} went undetected!"

    # NULL vs "" vs "None" and True vs 1 must be distinguishable
    _, d_null = compute_canonical_rows_digest("t", ("v",), [(None,)])
    _, d_empty = compute_canonical_rows_digest("t", ("v",), [("",)])
    _, d_none_str = compute_canonical_rows_digest("t", ("v",), [("None",)])
    _, d_bool = compute_canonical_rows_digest("t", ("v",), [(True,)])
    _, d_one = compute_canonical_rows_digest("t", ("v",), [(1,)])
    assert len({d_null, d_empty, d_none_str, d_bool, d_one}) == 5

    # Baseline A (scope="shared") tolerates newly added Phase 5C tables, Baseline B (scope="full") detects content-only diff without leaking content
    shared_only_a = {"counts": {"grievance_feedback": -1}, "digests": {"grievance_feedback": ""}, "phase5c_posture": "p1"}
    shared_after = {"counts": {"grievance_feedback": 0}, "digests": {"grievance_feedback": d_null}, "phase5c_posture": "p2"}
    assert compare_feedback_ci_fingerprints(shared_only_a, shared_after, scope="shared") == []
    full_diffs = compare_feedback_ci_fingerprints(
        {"counts": {"grievance_feedback": 1}, "digests": {"grievance_feedback": d_empty}, "phase5c_posture": "p2"},
        {"counts": {"grievance_feedback": 1}, "digests": {"grievance_feedback": d_null}, "phase5c_posture": "p2"},
        scope="full",
    )
    assert full_diffs == ["content digest mismatch for 'grievance_feedback'"]

    # SQLite-backed collect_phase5c_table_fingerprints canonical ordering & empty vs missing tables
    from sqlalchemy import create_engine, text as sa_text
    eng = create_engine("sqlite+pysqlite:///:memory:")
    with eng.begin() as conn:
        conn.execute(sa_text("ATTACH DATABASE ':memory:' AS app"))
        cols_fb = ", ".join(f"{c} TEXT" for c in PHASE_5C_FINGERPRINT_COLUMNS["grievance_feedback"])
        cols_ro = ", ".join(f"{c} TEXT" for c in PHASE_5C_FINGERPRINT_COLUMNS["grievance_reopenings"])
        cols_rq = ", ".join(f"{c} TEXT" for c in PHASE_5C_FINGERPRINT_COLUMNS["grievance_feedback_requests"])
        for tbl_n, cols_sql in (("grievance_feedback", cols_fb), ("grievance_reopenings", cols_ro), ("grievance_feedback_requests", cols_rq)):
            conn.execute(sa_text(f"CREATE TABLE app.{tbl_n} ({cols_sql})"))

    class _CompatConn:
        def __init__(self, inner):
            self._inner = inner

        def execute(self, stmt, params=None):
            s = str(stmt)
            if "to_regclass" in s:
                tbl_short = params["t"].split(".", 1)[1]
                r = self._inner.execute(sa_text("SELECT 1 FROM app.sqlite_master WHERE type='table' AND name=:n"), {"n": tbl_short}).scalar_one_or_none()
                return SimpleNamespace(scalar_one=lambda: r is not None)
            return self._inner.execute(stmt, params or {})

    with eng.connect() as conn:
        empty_c, empty_d = collect_phase5c_table_fingerprints(_CompatConn(conn))  # type: ignore[arg-type]
        assert empty_c == {"grievance_feedback": 0, "grievance_feedback_requests": 0, "grievance_reopenings": 0}
        assert all(len(v) == 64 for v in empty_d.values())
    with eng.begin() as conn:
        conn.execute(sa_text("INSERT INTO app.grievance_feedback (id, grievance_id) VALUES ('2', 'g2'), ('1', 'g1')"))
    with eng.connect() as conn:
        pop_c, pop_d = collect_phase5c_table_fingerprints(_CompatConn(conn))  # type: ignore[arg-type]
        assert pop_c["grievance_feedback"] == 2
        assert pop_d["grievance_feedback"] != empty_d["grievance_feedback"]
    with eng.begin() as conn:
        conn.execute(sa_text("DROP TABLE app.grievance_feedback_requests"))
    with eng.connect() as conn:
        miss_c, miss_d = collect_phase5c_table_fingerprints(_CompatConn(conn))  # type: ignore[arg-type]
        assert miss_c["grievance_feedback_requests"] == -1 and miss_d["grievance_feedback_requests"] == ""
    eng.dispose()
