"""Offline CI, YAML, Migration 009 vs PostgresSaver parity, and verifier unit tests."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from langgraph.checkpoint.postgres import PostgresSaver
import pytest
import yaml

from backend.app.core.exceptions import AuthorizationError
from backend.app.database.catalog import load_catalog
from backend.app.intelligence.orchestration import (
    AgentId,
    CallerScope,
    CatalogPolicyMasterAdapter,
    NyaySaathiOrchestrator,
    WorkflowTrack,
    redact_text,
)
from scripts.ci.verify_phase_6_postgres import (
    compare_phase6_ci_fingerprints,
    evaluate_junit_reports,
    evaluate_phase6_sql_file,
    main as phase6_ci_main,
    seed_phase6_preservation_fixture,
)
from scripts.verify_ai_checkpoints import (
    DOCKER_MANDATORY_CHECKS,
    EXPECTED_COLUMNS,
    EXPECTED_INDEXES,
    OFFLINE_MANDATORY_CHECKS,
    main as verify_ai_main,
    verify_checkpoint_db_contract,
)

_REPO_ROOT = Path(__file__).resolve().parents[2]
_WORKFLOW_PATH = _REPO_ROOT / ".github" / "workflows" / "phase-6-postgres.yml"
_REQUIREMENTS_PATH = _REPO_ROOT / "backend" / "requirements.txt"
_MIGRATION_009 = _REPO_ROOT / "scripts" / "sql" / "migrations" / "009_ai_checkpoints.sql"


def test_offline_verifier_passes_all_mandatory_checks(capsys):
    exit_code = verify_ai_main(["--offline"])
    out = capsys.readouterr().out
    assert exit_code == 0
    assert "FINAL RESULT: PASS" in out
    assert f"Mandatory checks passed: {len(OFFLINE_MANDATORY_CHECKS)}/{len(OFFLINE_MANDATORY_CHECKS)}" in out
    assert len(DOCKER_MANDATORY_CHECKS) > len(OFFLINE_MANDATORY_CHECKS)


def test_phase_6_workflow_yaml_security_and_triggers():
    raw_yaml = _WORKFLOW_PATH.read_text(encoding="utf-8")
    data = yaml.safe_load(raw_yaml)
    assert data["name"] == "Phase 6 AI PostgreSQL Integration"
    assert data["permissions"] == {"contents": "read"}
    triggers = data[True] if True in data else data["on"]
    assert "dev/yash" in triggers["push"]["branches"]
    assert "develop" in triggers["pull_request"]["branches"]
    assert "workflow_dispatch" in triggers

    jobs = data["jobs"]
    assert len(jobs) == 1
    job = next(iter(jobs.values()))
    assert job["runs-on"] in {"ubuntu-latest", "ubuntu-24.04"}
    assert job["services"]["postgres"]["image"] == "pgvector/pgvector:pg17"
    assert "continue-on-error" not in raw_yaml

    reqs = _REQUIREMENTS_PATH.read_text(encoding="utf-8")
    assert "langgraph-checkpoint-postgres==3.3.0" in reqs
    assert "psycopg-pool==3.3.4" in reqs
    assert "PostgresSaver" in raw_yaml or "langgraph-checkpoint-postgres==3.3.0" in raw_yaml


def test_migration_009_ddl_matches_installed_postgres_saver_migrations():
    mig_sql = _MIGRATION_009.read_text(encoding="utf-8")
    combined_saver_sql = "\n".join(PostgresSaver.MIGRATIONS)
    assert len(PostgresSaver.MIGRATIONS) == 10
    for table_name, columns in EXPECTED_COLUMNS.items():
        assert table_name in combined_saver_sql
        assert f"app.{table_name}" in mig_sql
        for col in columns:
            assert col in mig_sql
            if col != "task_path" or "task_path" in combined_saver_sql:
                assert col in combined_saver_sql


def test_junit_accounting_and_fingerprint_comparison_unit_contracts(tmp_path: Path):
    good_xml = tmp_path / "good.xml"
    good_xml.write_text(
        '<testsuite tests="4" failures="0" errors="0" skipped="0"><testcase name="a"/></testsuite>',
        encoding="utf-8",
    )
    skipped_xml = tmp_path / "skip.xml"
    skipped_xml.write_text(
        '<testsuite tests="2" failures="0" errors="0" skipped="1"><testcase name="b"/></testsuite>',
        encoding="utf-8",
    )
    ok_good, _, probs_good = evaluate_junit_reports([("good", good_xml)])
    assert ok_good is True
    assert probs_good == []

    ok_skip, _, probs_skip = evaluate_junit_reports([("skip", skipped_xml)])
    assert ok_skip is False
    assert any("skipped" in p for p in probs_skip)

    base_fp = {
        "counts": {"checkpoints": 1, "checkpoint_blobs": 1, "grievance_history_embeddings": 5},
        "digests": {"checkpoints": "aaa", "checkpoint_blobs": "bbb", "grievance_history_embeddings": "ccc"},
        "phase6_posture": "p1",
    }
    mutated_fp = {
        "counts": {"checkpoints": 1, "checkpoint_blobs": 1, "grievance_history_embeddings": 5},
        "digests": {"checkpoints": "zzz", "checkpoint_blobs": "bbb", "grievance_history_embeddings": "ccc"},
        "phase6_posture": "p1",
    }
    diffs = compare_phase6_ci_fingerprints(base_fp, mutated_fp, scope="full")
    assert any("checkpoints" in d for d in diffs)
    assert phase6_ci_main(["check-junit", "--suite", f"good={good_xml}"]) == 0
    assert phase6_ci_main(["check-junit", "--suite", f"skip={skipped_xml}"]) == 1


def test_runtime_redaction_and_deactivated_user_resume_guard_offline():
    orch = NyaySaathiOrchestrator(master_port=CatalogPolicyMasterAdapter(load_catalog()))
    scope = CallerScope(
        caller_id="cit-1",
        role="CITIZEN",
        agent_id=AgentId.A01,
        trace_id="trace-off-1",
    )
    res = orch.start_workflow(
        track=WorkflowTrack.INTAKE_DRAFT,
        caller_scope=scope,
        raw_text="Broken drain near Hadgaon market password=Secret99 sk-testkey1234567890abcd",
        category_id_hint="C008",
        taluka_hint="Hadgaon",
        requires_confirmation=True,
    )
    snap = orch._graph.get_state({"configurable": {"thread_id": res.thread_id}})
    persisted_raw = snap.values.get("raw_text", "")
    assert "Secret99" not in persisted_raw
    assert "sk-testkey1234567890abcd" not in persisted_raw
    assert "[REDACTED_SECRET]" in persisted_raw

    with pytest.raises(AuthorizationError):
        orch.resume_confirmation(
            thread_id=res.thread_id,
            caller_id="cit-1",
            confirmed=True,
            caller_scope=scope,
            is_active=False,
        )

    assert "Secret99" not in redact_text("password=Secret99 api_key=abc12345")


def test_evaluate_phase6_sql_file_validates_all_seven_result_sets(tmp_path: Path):
    sql_file = _REPO_ROOT / "scripts" / "sql" / "verification" / "phase_6_ai_checkpoints.sql"

    class _FakeCursor:
        def __init__(self, sets):
            self._sets = sets
            self._idx = 0

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def execute(self, _sql):
            self._idx = 0

        @property
        def description(self):
            cols, _rows = self._sets[self._idx]
            return [(c,) for c in cols]

        def fetchall(self):
            return self._sets[self._idx][1]

        def nextset(self):
            self._idx += 1
            return self._idx < len(self._sets)

    col_rows = [
        (tbl, col, typ, typ, nn, nn, True)
        for tbl, cols in EXPECTED_COLUMNS.items()
        for col, (typ, nn) in cols.items()
    ]
    good_sets = [
        (["object_kind", "object_name", "passed"], [("table", f"t{i}", True) for i in range(13)]),
        (["table_name", "column_name", "expected_type", "actual_type", "expected_notnull", "actual_notnull", "contract_ok"], col_rows),
        (["table_name", "rls_enabled", "has_valid_pk", "policy_count"], [(t, True, True, 0) for t in EXPECTED_COLUMNS]),
        (["index_name", "index_ready"], [(idx, True) for idx in EXPECTED_INDEXES]),
        (["distinct_versions", "min_version", "max_version", "version_metadata_ok"], [(10, 0, 9, True)]),
        (["table_name", "grantee", "has_table_priv", "has_col_priv"], [(f"t{i}", "anon", False, False) for i in range(8)]),
        (["table_schema", "table_name", "grantee", "privilege_type"], []),
    ]
    fake_engine = SimpleNamespace(
        raw_connection=lambda: SimpleNamespace(autocommit=False, cursor=lambda: _FakeCursor(good_sets), close=lambda: None)
    )
    ok_res = evaluate_phase6_sql_file(fake_engine, sql_file)  # type: ignore[arg-type]
    assert ok_res["overall_ready"] is True
    assert ok_res["schema_and_security_ready"] is True

    # Fail closed if migration version metadata is stale
    bad_sets = list(good_sets)
    bad_sets[4] = (["distinct_versions", "min_version", "max_version", "version_metadata_ok"], [(9, 0, 8, False)])
    bad_engine = SimpleNamespace(
        raw_connection=lambda: SimpleNamespace(autocommit=False, cursor=lambda: _FakeCursor(bad_sets), close=lambda: None)
    )
    bad_res = evaluate_phase6_sql_file(bad_engine, sql_file)  # type: ignore[arg-type]
    assert bad_res["schema_and_security_ready"] is True
    assert bad_res["version_metadata_ok"] is False
    assert bad_res["overall_ready"] is False


def test_seed_phase6_preservation_fixture_satisfies_exact_sla_deadline(monkeypatch):
    import scripts.ci.verify_phase_6_postgres as p6_mod
    from datetime import timedelta

    recorded_grievance_params: list[dict[str, object]] = []
    recorded_embedding_params: list[dict[str, object]] = []

    class _ScalarResult:
        def __init__(self, val, rows=None):
            self._val = val
            self._rows = rows or []

        def scalar_one_or_none(self):
            return self._val

        def mappings(self):
            return SimpleNamespace(all=lambda: self._rows)

    class _FakeConn:
        def execute(self, stmt, params=None):
            sql = str(stmt)
            if "INSERT INTO app.grievances" in sql and params:
                recorded_grievance_params.append(dict(params))
                return _ScalarResult(None)
            if "FROM app.mock_grievance_history" in sql:
                return _ScalarResult(
                    None,
                    rows=[
                        {
                            "grievance_id": "H0001",
                            "complaint_text": "Synthetic water pipeline issue in Hadgaon.",
                        }
                    ],
                )
            if "INSERT INTO app.grievance_history_embeddings" in sql and params:
                recorded_embedding_params.append(dict(params))
                return _ScalarResult(None)
            return _ScalarResult(None)

    class _FakeBegin:
        def __enter__(self):
            return _FakeConn()

        def __exit__(self, *_a):
            return False

    fake_engine = SimpleNamespace(begin=lambda: _FakeBegin())
    monkeypatch.setattr(p6_mod, "seed_feedback_preservation_fixture", lambda _eng: {})
    monkeypatch.setattr(p6_mod, "ensure_least_privileged_runtime_role", lambda _eng: None)

    seed_phase6_preservation_fixture(fake_engine)  # type: ignore[arg-type]
    assert len(recorded_grievance_params) == 2
    for params in recorded_grievance_params:
        assert params["due"] == params["ts"] + timedelta(hours=24 * 3)  # type: ignore[operator]
    assert len(recorded_embedding_params) == 1
    assert len(str(recorded_embedding_params[0]["chash"])) == 64


def test_verify_checkpoint_db_contract_handles_missing_tables_without_undefined_table_error():
    executed_sql: list[str] = []

    class _FakeResult:
        def __init__(self, *, scalars_list=None, rows_list=None, scalar_val=0):
            self._scalars = scalars_list or []
            self._rows = rows_list or []
            self._scalar = scalar_val

        def scalars(self):
            return SimpleNamespace(all=lambda: self._scalars)

        def all(self):
            return self._rows

        def scalar_one(self):
            return self._scalar

    class _FakeConn:
        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def execute(self, stmt, _params=None):
            sql = str(stmt)
            executed_sql.append(sql)
            if "WHERE n.nspname = 'app'" in sql and "c.relkind IN ('r', 'p')" in sql:
                return _FakeResult(
                    scalars_list=["checkpoint_migrations", "checkpoints", "checkpoint_blobs"]
                )
            if "WHERE n.nspname = 'public'" in sql:
                return _FakeResult(scalars_list=[])
            if "SELECT c.relname, c.relrowsecurity" in sql:
                return _FakeResult(
                    rows_list=[
                        ("checkpoint_migrations", True),
                        ("checkpoints", True),
                        ("checkpoint_blobs", True),
                    ]
                )
            if "SELECT COUNT(*)" in sql:
                return _FakeResult(scalar_val=0)
            return _FakeResult(scalars_list=[], rows_list=[])

        def rollback(self):
            return None

    fake_engine = SimpleNamespace(connect=lambda: _FakeConn())
    contract = verify_checkpoint_db_contract(fake_engine, prefix="pg_")  # type: ignore[arg-type]
    assert contract["pg_migration_009_tables_in_app_only"] == "FAIL"
    assert contract["pg_rls_and_client_privileges_restricted"] == "FAIL"
    priv_queries = [q for q in executed_sql if "has_table_privilege" in q]
    assert len(priv_queries) == 1
    assert "pg_catalog.has_table_privilege(r.rolname, c.oid" in priv_queries[0]
    assert "'app.' || t.tbl" not in priv_queries[0]
