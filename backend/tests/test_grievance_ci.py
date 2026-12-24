"""Offline unit tests for the Phase 5A PostgreSQL GitHub Actions CI workflow and helpers."""

from __future__ import annotations

import json
from pathlib import Path
import re

import pytest

from scripts.ci.verify_phase_5a_postgres import (
    compare_fingerprints,
    evaluate_junit_reports,
    evaluate_sql_verification,
    main as ci_main,
    render_step_summary,
    validate_ci_environment,
)


REPO_ROOT = Path(__file__).resolve().parents[2]
PHASE5A_WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "phase-5a-postgres.yml"
VERIFY_WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "verify.yml"


def _clean_fingerprint() -> dict:
    return {
        "database": "nyay_grievance_test",
        "server_version_num": 170004,
        "counts": {
            "auth_users": 2,
            "talukas": 16,
            "department_directory": 20,
            "grievance_category_master": 30,
            "mock_grievance_history": 800,
            "profiles": 2,
            "department_memberships": 1,
            "grievances": 2,
            "grievance_events": 2,
        },
        "digests": {
            "auth_users": "a1",
            "talukas": "t1",
            "department_directory": "d1",
            "grievance_category_master": "c1",
            "mock_grievance_history": "m1",
            "profiles": "p1",
            "department_memberships": "dm1",
            "grievances": "g1",
            "grievance_events": "ge1",
        },
        "phase5a_posture": {
            "tables_present": True,
            "triggers_digest": "tr1",
            "indexes_digest": "ix1",
            "constraints_digest": "cn1",
            "rls_digest": "rls1",
            "privileges_digest": "pr1",
        },
        "synthetic_roles": [],
        "unexpected_child_dbs": [],
        "idle_in_transaction_count": 0,
    }


def test_phase5a_workflow_security_triggers_and_steps():
    assert PHASE5A_WORKFLOW_PATH.exists()
    assert VERIFY_WORKFLOW_PATH.exists()

    content = PHASE5A_WORKFLOW_PATH.read_text(encoding="utf-8")
    verify_content = VERIFY_WORKFLOW_PATH.read_text(encoding="utf-8")

    # Preserve existing offline workflow contract
    assert "name: Verify foundation" in verify_content
    assert "python -m pytest -q backend/tests" in verify_content

    # Minimum permissions & safe triggers (never pull_request_target or repo secrets)
    assert "permissions:\n  contents: read" in content
    assert "pull_request_target" not in content
    assert "secrets." not in content
    assert "self-hosted" not in content
    assert "privileged:" not in content
    assert "docker.sock" not in content
    assert "persist-credentials: false" in content

    # Branch/manual triggers and PostgreSQL 17 service container config
    for required in (
        "dev/yash",
        "develop",
        "workflow_dispatch:",
        "runs-on: ubuntu-24.04",
        "image: pgvector/pgvector:pg17",
        "54331:5432",
        "POSTGRES_DB: nyay_grievance_test",
        "POSTGRES_USER: nyay_grievance_test",
        'TEST_DISPOSABLE_MUTATION: "true"',
        'TEST_DATABASE_MARKER: "nyay_grievance_test_v1"',
        'RUN_DB_INTEGRATION_TESTS: "true"',
        "init_grievance_test.sql",
        "004_identity_schema.sql",
        "006_grievance_foundation.sql",
        "phase_5a_grievances.sql",
        "test_grievance_integration.py",
        "test_grievance_fault_injection.py",
        "test_grievance_verifier_fault_injection.py",
        "python -m scripts.verify_grievances --docker",
        "check-junit",
        "write-summary",
        "if: always()",
    ):
        assert required in content, f"Missing expected workflow configuration: {required}"

    # Verify migration 006 and verify_grievances --docker are both invoked at least twice
    assert content.count("006_grievance_foundation.sql") >= 2
    assert content.count("python -m scripts.verify_grievances --docker") >= 2
    # Confirm no tab characters in YAML
    assert "\t" not in content
    # Ensure no untrusted github.event.* interpolations in shell run blocks
    assert not re.search(r"\$\{\{\s*github\.event\.", content)


def test_validate_ci_environment_rejects_unsafe_targets(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("TEST_DISPOSABLE_MUTATION", "true")
    monkeypatch.setenv("TEST_DATABASE_MARKER", "nyay_grievance_test_v1")
    monkeypatch.setenv(
        "TEST_DATABASE_URL",
        "postgresql+psycopg://nyay_grievance_test:synthetic@127.0.0.1:54331/nyay_grievance_test",
    )
    monkeypatch.delenv("DATABASE_URL", raising=False)
    for var in ("SUPABASE_URL", "SUPABASE_SERVICE_ROLE_KEY", "SUPABASE_JWT_SECRET"):
        monkeypatch.delenv(var, raising=False)

    monkeypatch.setenv("TEST_DISPOSABLE_MUTATION", "false")
    with pytest.raises(RuntimeError, match="TEST_DISPOSABLE_MUTATION"):
        validate_ci_environment()
    monkeypatch.setenv("TEST_DISPOSABLE_MUTATION", "true")

    monkeypatch.setenv("TEST_DATABASE_MARKER", "wrong_marker")
    with pytest.raises(RuntimeError, match="TEST_DATABASE_MARKER"):
        validate_ci_environment()
    monkeypatch.setenv("TEST_DATABASE_MARKER", "nyay_grievance_test_v1")

    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "forbidden")
    with pytest.raises(RuntimeError, match="SUPABASE_SERVICE_ROLE_KEY"):
        validate_ci_environment()
    monkeypatch.delenv("SUPABASE_SERVICE_ROLE_KEY")

    for bad_url, pattern in (
        ("sqlite:///local.db", "PostgreSQL"),
        ("postgresql+psycopg://nyay_grievance_test:pw@127.0.0.1:54331/nyay_grievance_test?sslmode=disable", "query"),
        ("postgresql+psycopg://nyay_grievance_test:pw@db.supabase.co:54331/nyay_grievance_test", "host"),
        ("postgresql+psycopg://nyay_grievance_test:pw@127.0.0.1:5432/nyay_grievance_test", "port"),
        ("postgresql+psycopg://nyay_grievance_test:pw@127.0.0.1:54331/postgres", "database"),
        ("postgresql+psycopg://postgres:pw@127.0.0.1:54331/nyay_grievance_test", "username"),
    ):
        monkeypatch.setenv("TEST_DATABASE_URL", bad_url)
        with pytest.raises(RuntimeError, match=pattern):
            validate_ci_environment()


def test_junit_gate_rejects_missing_zero_skipped_and_failed(tmp_path: Path):
    good = tmp_path / "good.xml"
    good.write_text(
        '<testsuites><testsuite name="pytest" tests="3" failures="0" errors="0" skipped="0"/></testsuites>',
        encoding="utf-8",
    )
    ok, results, problems = evaluate_junit_reports([("good", good)])
    assert ok is True
    assert problems == []
    assert results[0].passed == 3

    zero = tmp_path / "zero.xml"
    zero.write_text(
        '<testsuites><testsuite name="pytest" tests="0" failures="0" errors="0" skipped="0"/></testsuites>',
        encoding="utf-8",
    )
    skipped = tmp_path / "skipped.xml"
    skipped.write_text(
        '<testsuites><testsuite name="pytest" tests="5" failures="0" errors="0" skipped="5"/></testsuites>',
        encoding="utf-8",
    )
    failed = tmp_path / "failed.xml"
    failed.write_text(
        '<testsuites><testsuite name="pytest" tests="2" failures="1" errors="0" skipped="0"/></testsuites>',
        encoding="utf-8",
    )

    for label, path, expected_msg in (
        ("missing", tmp_path / "nope.xml", "unreadable"),
        ("zero", zero, "zero tests"),
        ("skipped", skipped, "skipped tests=5"),
        ("failed", failed, "failures=1"),
    ):
        ok_bad, _, probs = evaluate_junit_reports([(label, path)])
        assert ok_bad is False
        assert any(expected_msg in p for p in probs)


def test_compare_fingerprints_detects_deletions_drift_and_leaks():
    base = _clean_fingerprint()
    curr = _clean_fingerprint()
    assert compare_fingerprints(base, curr, scope="full") == []

    # Shared scope ignores operational tables when pre-006 baseline has no grievances keys
    pre006 = _clean_fingerprint()
    pre006["counts"].pop("grievances")
    pre006["counts"].pop("grievance_events")
    pre006["digests"].pop("grievances")
    pre006["digests"].pop("grievance_events")
    pre006["phase5a_posture"] = {"tables_present": False}
    assert compare_fingerprints(pre006, curr, scope="shared") == []

    # Mutation or leaked resources fail loudly
    drifted = _clean_fingerprint()
    drifted["counts"]["grievances"] = 0
    drifted["digests"]["grievances"] = "changed"
    drifted["synthetic_roles"] = ["syn_ro_title"]
    drifted["unexpected_child_dbs"] = ["nyay_grievance_session_abc"]
    drifted["idle_in_transaction_count"] = 2
    diffs = compare_fingerprints(base, drifted, scope="full")
    assert len(diffs) >= 5


def test_evaluate_sql_verification_fails_on_unready_summary(tmp_path: Path):
    sql_file = tmp_path / "audit.sql"
    sql_file.write_text("-- placeholder read-only verification", encoding="utf-8")

    class _FakeCursor:
        def __init__(self, sets):
            self._sets = sets
            self._idx = 0

        @property
        def description(self):
            cols, _ = self._sets[self._idx]
            return [type("Col", (), {"name": c})() for c in cols]

        def execute(self, _sql):
            return None

        def fetchall(self):
            return self._sets[self._idx][1]

        def nextset(self):
            self._idx += 1
            return self._idx < len(self._sets)

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    class _FakeRawConn:
        def __init__(self, sets):
            self._sets = sets
            self.autocommit = False

        def cursor(self):
            return _FakeCursor(self._sets)

        def close(self):
            return None

    class _FakeEngine:
        def __init__(self, sets):
            self._sets = sets

        def raw_connection(self):
            return _FakeRawConn(self._sets)

    schema_cols = [
        "bad_columns",
        "valid_fks",
        "valid_uniques",
        "invalid_checks",
        "invalid_indexes",
        "invalid_triggers",
        "invalid_functions",
        "missing_roles",
        "rls_disabled_tables",
        "unexpected_policies",
        "exposed_table_privileges",
        "exposed_column_privileges",
        "reference_data_valid",
        "phase_5a_schema_and_security_ready",
    ]
    data_cols = [
        "operational_tables_present",
        "total_grievances",
        "total_events",
        "missing_citizens",
        "orphan_events",
        "missing_initial_events",
        "invalid_sla_rows",
        "policy_violations",
        "invalid_event_rows",
        "data_integrity_ready",
    ]

    ok_sets = [
        (schema_cols, [(0, 6, 3, 0, 0, 0, 0, 0, 0, 0, 0, 0, True, True)]),
        (data_cols, [(True, 2, 2, 0, 0, 0, 0, 0, 0, True)]),
    ]
    passed, summary, errs = evaluate_sql_verification(_FakeEngine(ok_sets), sql_file)
    assert passed is True
    assert errs == []
    assert summary["total_grievances"] == 2

    # Failing trigger/boolean case
    bad_sets = [
        (schema_cols, [(0, 6, 3, 0, 0, 1, 0, 0, 0, 0, 0, 0, True, False)]),
        (data_cols, [(True, 2, 2, 0, 0, 1, 0, 0, 0, False)]),
    ]
    passed_bad, _, errs_bad = evaluate_sql_verification(_FakeEngine(bad_sets), sql_file)
    assert passed_bad is False
    assert any("invalid_triggers" in e for e in errs_bad)
    assert any("missing_initial_events" in e for e in errs_bad)


def test_step_summary_renders_statuses_without_secrets(tmp_path: Path):
    junit_xml = tmp_path / "junit_integration.xml"
    junit_xml.write_text(
        '<testsuites><testsuite name="pytest" tests="4" failures="0" errors="0" skipped="0"/></testsuites>',
        encoding="utf-8",
    )
    missing_xml = tmp_path / "junit_missing.xml"
    sql_init = tmp_path / "sql_initial.json"
    sql_init.write_text(
        json.dumps(
            {
                "phase_5a_schema_and_security_ready": True,
                "data_integrity_ready": True,
                "total_grievances": 0,
                "total_events": 0,
            }
        ),
        encoding="utf-8",
    )
    pres = tmp_path / "preservation.json"
    pres.write_text(json.dumps({"ok": False}), encoding="utf-8")
    summary_out = tmp_path / "summary.md"

    rc = ci_main(
        [
            "write-summary",
            "--suite",
            f"test_grievance_integration={junit_xml}",
            "--suite",
            f"test_grievance_fault_injection={missing_xml}",
            "--sql-initial",
            str(sql_init),
            "--preservation-json",
            str(pres),
            "--stage",
            "Preflight=success",
            "--stage",
            "Migration 006 Apply x2=failure",
            "--output",
            str(summary_out),
        ]
    )
    assert rc == 0
    md = summary_out.read_text(encoding="utf-8")
    assert "PASS" in md
    assert "FAIL" in md
    assert "NOT RUN" in md
    assert "postgresql://" not in md
    assert "postgres" in md.lower()

    # Empty stages fallback check
    direct = render_step_summary(stages=[], junit_results=[])
    assert "NOT RUN" in direct
