"""Offline regression tests for Phase 6.5 PostgreSQL 17 GitHub Actions workflow & CI helpers."""

from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any

import pytest
import yaml

from backend.tests.grievance_db_support import EXPECTED_GRIEVANCE_DB_PORT
import scripts.ci.verify_phase_6_5_postgres as phase65_ci
from scripts.ci.verify_phase_5a_postgres import JUnitSuiteResult
from scripts.verify_ai_audit import CheckResult

_REPO_ROOT = Path(__file__).resolve().parents[2]
_WORKFLOW_PATH = _REPO_ROOT / ".github" / "workflows" / "phase-6-5-ai-audit-postgres.yml"
_INTEGRATION_TEST_PATH = _REPO_ROOT / "backend" / "tests" / "test_ai_audit_integration.py"
_VERIFIER_PATH = _REPO_ROOT / "scripts" / "verify_ai_audit.py"


class _DummyConn:
    def __init__(self, *, present_tables: set[str] | None = None) -> None:
        self._present = present_tables or {
            "app.checkpoints",
            "app.notification_outbox",
            "app.grievance_attachments",
        }
        self.rolled_back = False

    def __enter__(self) -> "_DummyConn":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        return None

    def execute(self, stmt: Any, params: dict[str, Any] | None = None):
        class _Res:
            def __init__(self, val: Any) -> None:
                self._val = val

            def scalar_one_or_none(self) -> Any:
                return self._val

        rel = (params or {}).get("rel")
        return _Res(rel if rel in self._present else None)

    def rollback(self) -> None:
        self.rolled_back = True


class _DummyEngine:
    def __init__(self, *, present_tables: set[str] | None = None) -> None:
        self.disposed = False
        self.conn = _DummyConn(present_tables=present_tables)

    def connect(self) -> _DummyConn:
        return self.conn

    def dispose(self) -> None:
        self.disposed = True


# ---------------------------------------------------------------------------
# 1. Workflow YAML port consistency, security, & prerequisite migration order
# ---------------------------------------------------------------------------
def test_phase_6_5_workflow_uses_consistent_expected_port_and_security_posture() -> None:
    raw = _WORKFLOW_PATH.read_text(encoding="utf-8")
    data = yaml.safe_load(raw)

    assert data["name"] == "Phase 6.5 AI Audit & Langfuse PostgreSQL Integration"
    assert data["permissions"] == {"contents": "read"}
    assert "continue-on-error" not in raw
    assert "54335" not in raw

    expected_port = str(EXPECTED_GRIEVANCE_DB_PORT)
    assert expected_port == "54331"

    job = data["jobs"]["phase65-ai-audit-postgres"]
    assert job["services"]["postgres"]["image"] == "pgvector/pgvector:pg17"
    assert job["services"]["postgres"]["ports"] == [f"{expected_port}:5432"]
    assert f"@127.0.0.1:{expected_port}/nyay_grievance_test" in job["env"]["TEST_DATABASE_URL"]

    # Every pg_isready and psql invocation in the workflow must use port 54331
    ports_used = re.findall(r"-p\s+(\d+)", raw)
    assert len(ports_used) >= 14
    assert all(p == expected_port for p in ports_used)

    # Confirm migration order 004..012 in bootstrap + migration_012 steps
    migration_order = re.findall(r"scripts/sql/migrations/(0\d{2}_[a-z0-9_]+\.sql)", raw)
    for num in ("004_", "005_", "006_", "007_", "008_", "009_", "010_", "011_", "012_"):
        assert any(m.startswith(num) for m in migration_order), f"Missing migration {num} in workflow"

    # Prevent IsolatedGrievanceDatabase.database_url regression across Phase 6.5 files
    assert "isolated.database_url" not in _INTEGRATION_TEST_PATH.read_text(encoding="utf-8")
    assert "isolated.database_url" not in _VERIFIER_PATH.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# 2-6. Preflight stages (pre-marker, post-marker, phase65-ready), tuple
#      unpacking, and engine disposal on both success and failure
# ---------------------------------------------------------------------------
def test_preflight_stages_pass_exact_shared_validator_arguments_and_dispose_engine(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    calls: list[tuple[bool, str | None]] = []
    engines: list[_DummyEngine] = []

    def _fake_validate_ci_env(*, require_post_marker: bool = True, stage: str | None = None):
        calls.append((require_post_marker, stage))
        eng = _DummyEngine()
        engines.append(eng)
        return eng, {"database": "nyay_grievance_test", "stage": stage}

    monkeypatch.setattr(phase65_ci, "validate_ci_environment", _fake_validate_ci_env)
    monkeypatch.setattr(
        phase65_ci,
        "validate_phase6_stage",
        lambda eng, *, stage: {"database": "nyay_grievance_test", "stage": stage, "pgvector_schema": "extensions"},
    )

    # 1. pre-marker
    rc_pre = phase65_ci.main(["preflight", "--stage", "pre-marker"])
    assert rc_pre == 0
    out_pre = json.loads(capsys.readouterr().out)
    assert out_pre["ok"] is True and out_pre["stage"] == "pre-marker"

    # 2. post-marker
    rc_post = phase65_ci.main(["preflight", "--stage", "post-marker"])
    assert rc_post == 0
    out_post = json.loads(capsys.readouterr().out)
    assert out_post["ok"] is True and out_post["stage"] == "post-marker"

    # 3. phase65-ready maps to shared identity-ready first, then checks Phase 6.5 tables
    rc_65 = phase65_ci.main(["preflight", "--stage", "phase65-ready"])
    assert rc_65 == 0
    out_65 = json.loads(capsys.readouterr().out)
    assert out_65["ok"] is True and out_65["stage"] == "phase65-ready"

    assert calls == [
        (False, "pre-marker"),
        (True, "post-marker"),
        (True, "identity-ready"),
    ]
    assert len(engines) == 3
    assert all(e.disposed for e in engines)


def test_phase65_ready_missing_prerequisite_disposes_engine_on_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    eng = _DummyEngine(present_tables={"app.checkpoints"})  # missing notification_outbox & grievance_attachments

    monkeypatch.setattr(
        phase65_ci,
        "validate_ci_environment",
        lambda **kw: (eng, {"database": "nyay_grievance_test", "stage": "identity-ready"}),
    )
    monkeypatch.setattr(
        phase65_ci,
        "validate_phase6_stage",
        lambda _eng, *, stage: {"database": "nyay_grievance_test", "stage": stage},
    )

    with pytest.raises(RuntimeError, match="Missing Phase 6.5 prerequisite tables"):
        phase65_ci.main(["preflight", "--stage", "phase65-ready"])
    assert eng.disposed is True


# ---------------------------------------------------------------------------
# 7-14. JUnit XML accounting: Path conversion, valid/missing/malformed/zero/
#       failed/skipped suites, triple-value unpacking, & .label attribute
# ---------------------------------------------------------------------------
def test_parse_suite_specs_converts_paths_and_rejects_malformed_arguments() -> None:
    specs = phase65_ci.parse_suite_specs(["unit=/tmp/unit.xml", "int = /tmp/int.xml"])
    assert specs == [("unit", Path("/tmp/unit.xml")), ("int", Path("/tmp/int.xml"))]
    assert all(isinstance(p, Path) for _, p in specs)

    for bad in ("missing_equals", "=only_path.xml", "only_label="):
        with pytest.raises(ValueError):
            phase65_ci.parse_suite_specs([bad])


def test_check_junit_handles_valid_missing_malformed_zero_failed_and_skipped_reports(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    valid_xml = tmp_path / "valid.xml"
    valid_xml.write_text(
        '<testsuite tests="3" failures="0" errors="0" skipped="0">'
        '<testcase name="t1"/><testcase name="t2"/><testcase name="t3"/>'
        "</testsuite>",
        encoding="utf-8",
    )
    zero_xml = tmp_path / "zero.xml"
    zero_xml.write_text(
        '<testsuite tests="0" failures="0" errors="0" skipped="0"></testsuite>',
        encoding="utf-8",
    )
    failed_xml = tmp_path / "failed.xml"
    failed_xml.write_text(
        '<testsuite tests="2" failures="1" errors="0" skipped="0">'
        '<testcase name="t1"/><testcase name="t2"><failure message="boom"/></testcase>'
        "</testsuite>",
        encoding="utf-8",
    )
    skipped_xml = tmp_path / "skipped.xml"
    skipped_xml.write_text(
        '<testsuite tests="2" failures="0" errors="0" skipped="1">'
        '<testcase name="t1"/><testcase name="t2"><skipped/></testcase>'
        "</testsuite>",
        encoding="utf-8",
    )
    malformed_xml = tmp_path / "malformed.xml"
    malformed_xml.write_text("<testsuite><unclosed>", encoding="utf-8")
    missing_xml = tmp_path / "does_not_exist.xml"

    # 1. Valid XML -> exit 0, uses .label & .passed
    out_ok = tmp_path / "out" / "ok.json"
    rc_ok = phase65_ci.main(
        ["check-junit", "--suite", f"suite_valid={valid_xml}", "--output", str(out_ok)]
    )
    assert rc_ok == 0
    payload_ok = json.loads(out_ok.read_text(encoding="utf-8"))
    assert payload_ok["ok"] is True
    assert payload_ok["problems"] == []
    assert payload_ok["suites"] == [
        {
            "label": "suite_valid",
            "tests": 3,
            "passed": 3,
            "failures": 0,
            "errors": 0,
            "skipped": 0,
            "ok": True,
        }
    ]
    capsys.readouterr()

    # 2. Missing XML -> exit 1 (no AttributeError on str.exists)
    rc_missing = phase65_ci.main(["check-junit", "--suite", f"suite_missing={missing_xml}"])
    assert rc_missing == 1
    out_missing = json.loads(capsys.readouterr().out)
    assert out_missing["ok"] is False
    assert any("suite_missing" in p for p in out_missing["problems"])

    # 3. Malformed XML -> exit 1
    rc_bad = phase65_ci.main(["check-junit", "--suite", f"suite_malformed={malformed_xml}"])
    assert rc_bad == 1
    out_bad = json.loads(capsys.readouterr().out)
    assert out_bad["ok"] is False
    assert any("suite_malformed" in p for p in out_bad["problems"])

    # 4. Zero collected tests -> exit 1
    rc_zero = phase65_ci.main(["check-junit", "--suite", f"suite_zero={zero_xml}"])
    assert rc_zero == 1
    out_zero = json.loads(capsys.readouterr().out)
    assert out_zero["ok"] is False
    assert any("zero tests" in p.lower() for p in out_zero["problems"])

    # 5. Failed test -> exit 1
    rc_fail = phase65_ci.main(["check-junit", "--suite", f"suite_failed={failed_xml}"])
    assert rc_fail == 1
    out_fail = json.loads(capsys.readouterr().out)
    assert out_fail["ok"] is False
    assert out_fail["suites"][0]["label"] == "suite_failed"
    assert out_fail["suites"][0]["passed"] == 1
    assert out_fail["suites"][0]["failures"] == 1

    # 6. Unexpected skipped test -> exit 1
    rc_skip = phase65_ci.main(["check-junit", "--suite", f"suite_skipped={skipped_xml}"])
    assert rc_skip == 1
    out_skip = json.loads(capsys.readouterr().out)
    assert out_skip["ok"] is False
    assert any("skipped" in p.lower() for p in out_skip["problems"])


# ---------------------------------------------------------------------------
# 15-16. Summary generation after early preflight failure AND full success
# ---------------------------------------------------------------------------
def test_write_summary_handles_early_preflight_failure_with_missing_junit_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    summary_file = tmp_path / "step_summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary_file))

    rc = phase65_ci.main(
        [
            "write-summary",
            "--suite",
            f"test_ai_audit_integration={tmp_path / 'missing_int.xml'}",
            "--suite",
            f"test_ai_audit_unit={tmp_path / 'missing_unit.xml'}",
            "--stage",
            "PG Client & Preflight=failure",
            "--stage",
            "Bootstrap & Migrations 004-011=skipped",
        ]
    )
    assert rc == 0
    stdout_md = capsys.readouterr().out
    written_md = summary_file.read_text(encoding="utf-8")
    assert stdout_md.strip() == written_md.strip()
    assert "| PG Client & Preflight | `failure` |" in written_md
    assert "| Bootstrap & Migrations 004-011 | `skipped` |" in written_md
    assert "JUnit Accounting Problems" in written_md
    assert "test_ai_audit_integration" in written_md
    assert "PASS" not in written_md


def test_write_summary_renders_passing_suites_using_label_and_counts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    summary_file = tmp_path / "step_summary_pass.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary_file))

    unit_xml = tmp_path / "unit.xml"
    unit_xml.write_text(
        '<testsuite tests="12" failures="0" errors="0" skipped="0"></testsuite>',
        encoding="utf-8",
    )
    int_xml = tmp_path / "int.xml"
    int_xml.write_text(
        '<testsuite tests="4" failures="0" errors="0" skipped="0"></testsuite>',
        encoding="utf-8",
    )

    rc = phase65_ci.main(
        [
            "write-summary",
            "--suite",
            f"test_ai_audit_integration={int_xml}",
            "--suite",
            f"test_ai_audit_unit={unit_xml}",
            "--stage",
            "PG Client & Preflight=success",
            "--stage",
            "BASELINE B Preservation=success",
        ]
    )
    assert rc == 0
    md = summary_file.read_text(encoding="utf-8")
    assert "| `test_ai_audit_integration` | 4 | 4 | 0 | 0 | 0 | PASS |" in md
    assert "| `test_ai_audit_unit` | 12 | 12 | 0 | 0 | 0 | PASS |" in md
    assert "JUnit Accounting Problems" not in md
    assert capsys.readouterr().out.strip() == md.strip()


# ---------------------------------------------------------------------------
# 17. CLI subcommands (capture-fingerprint, compare-fingerprint, verify-sql,
#     seed-preservation) with isolated doubles & guaranteed engine disposal
# ---------------------------------------------------------------------------
def test_cli_db_subcommands_unpack_tuple_and_dispose_engines(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    created_engines: list[_DummyEngine] = []

    def _fake_validate(**kw):
        eng = _DummyEngine()
        created_engines.append(eng)
        return eng, {"database": "nyay_grievance_test", "stage": kw.get("stage")}

    fake_fp = {
        "database": "nyay_grievance_test",
        "counts": {
            "ai_execution_runs": 1,
            "ai_execution_events": 2,
            "checkpoints": 1,
            "grievance_history_embeddings": 5,
        },
        "digests": {
            "ai_execution_runs": "aaa",
            "ai_execution_events": "bbb",
            "checkpoints": "ccc",
            "grievance_history_embeddings": "ddd",
        },
        "phase5a_posture": "p5a",
        "phase6_posture": "p6",
        "phase65_posture": "p65",
    }

    monkeypatch.setattr(phase65_ci, "validate_ci_environment", _fake_validate)
    monkeypatch.setattr(phase65_ci, "capture_phase65_ci_fingerprint", lambda _eng: dict(fake_fp))
    monkeypatch.setattr(
        phase65_ci,
        "seed_phase65_preservation_fixture",
        lambda _eng: {"sentinel_run_id": "00000000-0000-4000-8000-000000000001", "trace_id": phase65_ci.CI_PHASE65_SENTINEL_TRACE_ID},
    )
    monkeypatch.setattr(
        phase65_ci,
        "audit_postgres_schema_readonly",
        lambda _conn: [
            CheckResult("AUDIT SCHEMA", "tables_and_no_json_columns", True, "ok"),
            CheckResult("AUDIT SECURITY", "rls_and_zero_client_privileges", True, "ok"),
        ],
    )

    # capture-fingerprint
    fp_file = tmp_path / "nested" / "baseline.json"
    assert phase65_ci.main(["capture-fingerprint", "--output", str(fp_file)]) == 0
    assert json.loads(fp_file.read_text(encoding="utf-8"))["phase65_posture"] == "p65"
    capsys.readouterr()

    # compare-fingerprint (identical -> 0)
    res_file = tmp_path / "nested" / "cmp.json"
    assert (
        phase65_ci.main(
            [
                "compare-fingerprint",
                "--baseline",
                str(fp_file),
                "--label",
                "final",
                "--scope",
                "full",
                "--result-file",
                str(res_file),
            ]
        )
        == 0
    )
    assert json.loads(res_file.read_text(encoding="utf-8"))["ok"] is True
    capsys.readouterr()

    # compare-fingerprint (drift -> 1)
    mutated = dict(fake_fp)
    mutated["phase65_posture"] = "drifted"
    monkeypatch.setattr(phase65_ci, "capture_phase65_ci_fingerprint", lambda _eng: mutated)
    assert (
        phase65_ci.main(
            [
                "compare-fingerprint",
                "--baseline",
                str(fp_file),
                "--label",
                "drift",
                "--scope",
                "full",
            ]
        )
        == 1
    )
    capsys.readouterr()

    # verify-sql (pass -> 0)
    sql_out = tmp_path / "nested" / "sql.json"
    assert phase65_ci.main(["verify-sql", "--output", str(sql_out)]) == 0
    assert json.loads(sql_out.read_text(encoding="utf-8"))["ok"] is True
    capsys.readouterr()

    # verify-sql (failing check -> 1)
    monkeypatch.setattr(
        phase65_ci,
        "audit_postgres_schema_readonly",
        lambda _conn: [CheckResult("AUDIT SECURITY", "rls_and_zero_client_privileges", False, "leaked")],
    )
    assert phase65_ci.main(["verify-sql", "--output", str(sql_out)]) == 1
    assert json.loads(sql_out.read_text(encoding="utf-8"))["ok"] is False
    capsys.readouterr()

    # seed-preservation
    assert phase65_ci.main(["seed-preservation"]) == 0
    seed_out = json.loads(capsys.readouterr().out)
    assert seed_out["ok"] is True
    assert seed_out["trace_id"] == phase65_ci.CI_PHASE65_SENTINEL_TRACE_ID

    # Every single DB command created and disposed its engine cleanly!
    assert len(created_engines) == 6
    assert all(e.disposed for e in created_engines)


# ---------------------------------------------------------------------------
# 18. PostgreSQL 17 SQL syntax guard — forbid invalid pg_catalog.coalesce &
#     other schema-qualified SQL special expressions across Phase 6.5 files
# ---------------------------------------------------------------------------
def test_phase_6_5_sql_forbids_schema_qualified_special_expressions_and_preserves_security() -> None:
    """Prevent invalid PostgreSQL syntax such as pg_catalog.coalesce(...) across all Phase 6.5 SQL
    and Python files while preserving legitimate pg_catalog functions & security protections."""
    forbidden_re = re.compile(
        r"\bpg_catalog\.(coalesce|nullif|greatest|least|trim|substring|extract|position|overlay|cast|case|array)\s*\(",
        re.IGNORECASE,
    )
    phase_6_5_files = (
        _REPO_ROOT / "scripts" / "sql" / "migrations" / "012_ai_system_audit.sql",
        _REPO_ROOT / "scripts" / "sql" / "rollback" / "012_ai_system_audit.sql",
        _REPO_ROOT / "scripts" / "sql" / "verification" / "phase_6_5_ai_audit.sql",
        _REPO_ROOT / "scripts" / "verify_ai_audit.py",
        _REPO_ROOT / "scripts" / "ci" / "verify_phase_6_5_postgres.py",
        _REPO_ROOT / "backend" / "tests" / "ai_audit_db_support.py",
        _REPO_ROOT / "backend" / "tests" / "test_ai_audit_integration.py",
        _REPO_ROOT / "backend" / "tests" / "test_ai_audit_fault_injection.py",
        _REPO_ROOT / "backend" / "app" / "models" / "ai_audit.py",
        _REPO_ROOT / "backend" / "app" / "repositories" / "ai_audit.py",
    )

    for path in phase_6_5_files:
        text = path.read_text(encoding="utf-8")
        matches = forbidden_re.findall(text)
        assert not matches, f"Invalid schema-qualified SQL expression in {path.name}: {matches}"

    mig_sql = (_REPO_ROOT / "scripts" / "sql" / "migrations" / "012_ai_system_audit.sql").read_text(
        encoding="utf-8"
    )
    ver_sql = (_REPO_ROOT / "scripts" / "sql" / "verification" / "phase_6_5_ai_audit.sql").read_text(
        encoding="utf-8"
    )
    ver_py = (_REPO_ROOT / "scripts" / "verify_ai_audit.py").read_text(encoding="utf-8")

    # Confirm valid COALESCE(...) usage and preserved legitimate pg_catalog functions & security guards
    assert "COALESCE(pg_catalog.max(e.sequence_number), 0) + 1" in mig_sql
    assert "ANY(COALESCE(p.proconfig, ARRAY[]::text[]))" in mig_sql
    assert "ANY(COALESCE(p.proconfig, ARRAY[]::text[]))" in ver_sql
    assert "ANY(COALESCE(p.proconfig, ARRAY[]::text[]))" in ver_py
    assert "pg_catalog.pg_advisory_xact_lock(" in mig_sql
    assert "pg_catalog.hashtextextended(" in mig_sql
    assert "SECURITY INVOKER" in mig_sql
    assert "SET search_path = pg_catalog" in mig_sql
    assert "SECURITY DEFINER" not in mig_sql


# ---------------------------------------------------------------------------
# 19. Real compute_canonical_rows_digest & collect_phase65_table_fingerprints
#     offline regression tests (ZERO mocking of digest computation!)
# ---------------------------------------------------------------------------
class _FakeAuditConn:
    """Minimal connection double returning deterministic rows for app.ai_execution_* queries."""

    def __init__(
        self,
        *,
        present_tables: set[str],
        rows_by_table: dict[str, list[tuple[Any, ...]]] | None = None,
    ) -> None:
        self._present = set(present_tables)
        self._rows = rows_by_table or {}
        self.executed_queries: list[str] = []

    def execute(self, stmt: Any, params: dict[str, Any] | None = None):
        sql = str(stmt)
        self.executed_queries.append(sql)

        class _Result:
            def __init__(self, scalar_val: Any = None, all_rows: list[tuple[Any, ...]] | None = None) -> None:
                self._scalar = scalar_val
                self._rows = all_rows if all_rows is not None else []

            def scalar_one_or_none(self) -> Any:
                return self._scalar

            def scalar_one(self) -> Any:
                return self._scalar

            def all(self) -> list[tuple[Any, ...]]:
                return list(self._rows)

        if "to_regclass" in sql:
            rel = (params or {}).get("rel")
            return _Result(scalar_val=rel if rel in self._present else None)
        if "FROM app.ai_execution_runs" in sql:
            return _Result(all_rows=self._rows.get("ai_execution_runs", []))
        if "FROM app.ai_execution_events" in sql:
            return _Result(all_rows=self._rows.get("ai_execution_events", []))
        raise AssertionError(f"Unexpected SQL in _FakeAuditConn: {sql}")


def test_collect_phase65_table_fingerprints_uses_real_digest_for_missing_empty_and_populated_tables() -> None:
    """Verify real compute_canonical_rows_digest contract across:
    1. Missing audit tables
    2. Empty audit tables
    3. Populated audit tables
    4. Exact integer row counts
    5. Exact 64-char hex SHA-256 digests
    6. Repeated fingerprint consistency
    7. JSON serialization/deserialization round-trip equality
    8. Content changes with unchanged row counts
    9. Migration 012 populated-table reapplication comparison
    10. Shared vs full fingerprint comparison scopes
    """
    from datetime import UTC, datetime
    import uuid

    from backend.tests.ai_audit_db_support import (
        PHASE_6_5_FINGERPRINT_TABLES,
        collect_phase65_table_fingerprints,
    )

    sha256_re = re.compile(r"^[0-9a-f]{64}$")

    # Verify deterministic SQL ordering is preserved on both queries
    assert "ORDER BY id" in PHASE_6_5_FINGERPRINT_TABLES["ai_execution_runs"][0]
    assert "ORDER BY run_id, sequence_number, id" in PHASE_6_5_FINGERPRINT_TABLES["ai_execution_events"][0]

    # 1. Missing audit tables (pre-Migration 012 BASELINE A)
    missing_conn = _FakeAuditConn(present_tables=set())
    c_missing, d_missing = collect_phase65_table_fingerprints(missing_conn)  # type: ignore[arg-type]
    assert c_missing == {}
    assert d_missing == {}

    # 2. Empty audit tables (immediately after fresh Migration 012)
    both_tables = {"app.ai_execution_runs", "app.ai_execution_events"}
    empty_conn = _FakeAuditConn(
        present_tables=both_tables,
        rows_by_table={"ai_execution_runs": [], "ai_execution_events": []},
    )
    c_empty, d_empty = collect_phase65_table_fingerprints(empty_conn)  # type: ignore[arg-type]
    assert c_empty == {"ai_execution_runs": 0, "ai_execution_events": 0}
    assert all(isinstance(v, int) for v in c_empty.values())
    assert set(d_empty.keys()) == {"ai_execution_runs", "ai_execution_events"}
    assert all(sha256_re.fullmatch(v) for v in d_empty.values())

    # 3-6. Populated audit tables: exact counts, 64-char SHA-256 digests, repeated consistency
    run_id = uuid.UUID("65000000-0000-4000-8000-000000000001")
    ev_id = uuid.UUID("65000000-0000-4000-8000-000000000002")
    ts = datetime(2026, 12, 28, 12, 0, 0, tzinfo=UTC)
    run_row = (
        run_id,
        "trace-ci-phase65-sentinel-0001",
        "thread-ci-phase65-sentinel-0001",
        "AI_SYSTEM",
        "CITIZEN",
        "INTAKE_DRAFT",
        None,
        "nyay-langgraph-v9.6.5",
        "nyay-master-policy-v9",
        ts,
    )
    event_row = (
        ev_id,
        run_id,
        "step:1:A01:intake_extract",
        1,
        "AI_SYSTEM",
        "A01",
        "AGENT_COMPLETED",
        "intake_extract",
        "OK",
        None,
        ["R1_DEFAULT"],
        0,
        ["EVIDENCE_ABSENT"],
        0.92,
        False,
        True,
        False,
        30,
        "qwen3:8b",
        None,
        120,
        45,
        ts,
    )
    pop_conn_1 = _FakeAuditConn(
        present_tables=both_tables,
        rows_by_table={"ai_execution_runs": [run_row], "ai_execution_events": [event_row]},
    )
    pop_conn_2 = _FakeAuditConn(
        present_tables=both_tables,
        rows_by_table={"ai_execution_runs": [run_row], "ai_execution_events": [event_row]},
    )
    c_pop_1, d_pop_1 = collect_phase65_table_fingerprints(pop_conn_1)  # type: ignore[arg-type]
    c_pop_2, d_pop_2 = collect_phase65_table_fingerprints(pop_conn_2)  # type: ignore[arg-type]
    assert c_pop_1 == {"ai_execution_runs": 1, "ai_execution_events": 1}
    assert c_pop_1 == c_pop_2
    assert d_pop_1 == d_pop_2
    assert all(sha256_re.fullmatch(v) for v in d_pop_1.values())
    assert d_pop_1["ai_execution_runs"] != d_empty["ai_execution_runs"]
    assert d_pop_1["ai_execution_events"] != d_empty["ai_execution_events"]

    # 7. JSON serialization/deserialization round-trip equality
    fp_baseline_b = {
        "database": "nyay_grievance_test",
        "counts": {
            "checkpoints": 1,
            "grievance_history_embeddings": 5,
            **c_pop_1,
        },
        "digests": {
            "checkpoints": "0" * 64,
            "grievance_history_embeddings": "1" * 64,
            **d_pop_1,
        },
        "phase5a_posture": "p5a",
        "phase6_posture": "p6",
        "phase65_posture": "p65",
    }
    fp_roundtrip = json.loads(json.dumps(fp_baseline_b, sort_keys=True))
    assert fp_roundtrip == fp_baseline_b

    # 9. Migration 012 populated-table reapplication comparison (unchanged -> zero diffs)
    assert phase65_ci.compare_phase65_ci_fingerprints(fp_baseline_b, fp_roundtrip, scope="full") == []

    # 8. Content change with UNCHANGED row count must produce a different digest & fail full comparison
    mutated_event_row = list(event_row)
    mutated_event_row[8] = "FALLBACK"  # outcome mutated while row count stays 1!
    mut_conn = _FakeAuditConn(
        present_tables=both_tables,
        rows_by_table={
            "ai_execution_runs": [run_row],
            "ai_execution_events": [tuple(mutated_event_row)],
        },
    )
    c_mut, d_mut = collect_phase65_table_fingerprints(mut_conn)  # type: ignore[arg-type]
    assert c_mut == c_pop_1  # row count unchanged!
    assert d_mut["ai_execution_events"] != d_pop_1["ai_execution_events"]

    fp_mutated = {
        **fp_baseline_b,
        "counts": {**fp_baseline_b["counts"], **c_mut},
        "digests": {**fp_baseline_b["digests"], **d_mut},
    }
    full_diffs = phase65_ci.compare_phase65_ci_fingerprints(fp_baseline_b, fp_mutated, scope="full")
    assert "digest_changed:ai_execution_events" in full_diffs

    # 10. Shared vs full scope: pre-012 BASELINE A vs post-012 (tables added) passes shared scope
    fp_baseline_a = {
        "database": "nyay_grievance_test",
        "counts": {"checkpoints": 1, "grievance_history_embeddings": 5, **c_missing},
        "digests": {"checkpoints": "0" * 64, "grievance_history_embeddings": "1" * 64, **d_missing},
        "phase5a_posture": "p5a",
        "phase6_posture": "p6",
        "phase65_posture": "pre012",
    }
    fp_post_012 = {
        "database": "nyay_grievance_test",
        "counts": {"checkpoints": 1, "grievance_history_embeddings": 5, **c_empty},
        "digests": {"checkpoints": "0" * 64, "grievance_history_embeddings": "1" * 64, **d_empty},
        "phase5a_posture": "p5a",
        "phase6_posture": "p6",
        "phase65_posture": "post012",
    }
    assert phase65_ci.compare_phase65_ci_fingerprints(fp_baseline_a, fp_post_012, scope="shared") == []
    assert phase65_ci.compare_phase65_ci_fingerprints(fp_baseline_a, fp_post_012, scope="full") != []
