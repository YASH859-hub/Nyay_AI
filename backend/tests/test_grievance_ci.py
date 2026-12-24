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
    validate_stage_on_connection,
)
from scripts.verify_grievances import _strip_outer_parens
from scripts.verify_identity import _matches_allowed_values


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
    # Verify bootstrap and CI stage ordering
    expected_sequence = [
        "preflight --stage pre-marker",
        "init_grievance_test.sql",
        "preflight --stage post-marker",
        "004_identity_schema.sql",
        "preflight --stage identity-ready",
        "capture-fingerprint --output",
        "006_grievance_foundation.sql",
        "verify-sql --sql-file scripts/sql/verification/phase_5a_grievances.sql",
        "seed-preservation",
        "test_grievance_integration.py",
        "test_grievance_fault_injection.py",
        "test_grievance_verifier_fault_injection.py",
        "python -m scripts.verify_grievances --docker",
        "check-junit",
        "compare-fingerprint",
        "write-summary",
    ]
    cursor = 0
    for token in expected_sequence:
        idx = content.find(token, cursor)
        assert idx != -1, f"Workflow step sequence out of order or missing token: {token}"
        cursor = idx + len(token)

    # Confirm no tab characters in YAML
    assert "\t" not in content
    # Ensure no untrusted github.event.* interpolations in shell run blocks
    assert not re.search(r"\$\{\{\s*github\.event\.", content)


def test_validate_stage_on_connection_marker_bootstrap_and_identity_contracts():
    class _ScalarResult:
        def __init__(self, value):
            self._value = value

        def one(self):
            return self._value

        def scalar_one(self):
            return self._value

        def scalar_one_or_none(self):
            return self._value

        def scalars(self):
            return self

        def all(self):
            return list(self._value)

    class _FakeConn:
        def __init__(
            self,
            *,
            marker_rel=12345,
            has_marker_col=True,
            markers=("nyay_grievance_test_v1",),
            prereqs=(True, True, True, True, True, True, True, False, False),
            counts=(16, 20, 30, 800),
            trigger_ok=False,
        ):
            self.marker_rel = marker_rel
            self.has_marker_col = has_marker_col
            self.markers = list(markers)
            self.prereqs = prereqs
            self.counts = counts
            self.trigger_ok = trigger_ok
            self.executed_sql: list[str] = []

        def execute(self, stmt, _params=None):
            sql = str(stmt)
            self.executed_sql.append(sql)
            assert "marker_value" not in sql
            if "current_database()" in sql:
                return _ScalarResult(("nyay_grievance_test", "nyay_grievance_test", 170005, True))
            if "to_regclass('app.test_environment_marker')" in sql and "pg_attribute" not in sql:
                return _ScalarResult(self.marker_rel)
            if "pg_attribute" in sql and "attname = 'marker'" in sql:
                return _ScalarResult(self.has_marker_col)
            if "FROM app.test_environment_marker" in sql:
                return _ScalarResult(self.markers)
            if "to_regclass('app.profiles')" in sql:
                return _ScalarResult(self.prereqs)
            if "FROM app.mock_grievance_history" in sql:
                return _ScalarResult(self.counts)
            if "provision_auth_profile" in sql:
                return _ScalarResult(self.trigger_ok)
            raise AssertionError(f"Unexpected SQL: {sql}")

    # 1. Pre-marker succeeds cleanly before init_grievance_test.sql
    pre = validate_stage_on_connection(_FakeConn(marker_rel=None), stage="pre-marker")
    assert pre["stage"] == "pre-marker"

    # 2. Post-marker passes before 004_identity_schema.sql (app.profiles absent)
    post_conn = _FakeConn(prereqs=(True, True, True, True, True, True, True, False, False))
    post = validate_stage_on_connection(post_conn, stage="post-marker")
    assert post["identity_tables_present"] is False
    assert post["reference_counts"]["mock_history"] == 800

    # 3. Identity-ready fails before 004 or when trigger missing, passes after 004
    with pytest.raises(RuntimeError, match="Identity tables"):
        validate_stage_on_connection(_FakeConn(), stage="identity-ready")
    with pytest.raises(RuntimeError, match="provisioning trigger"):
        validate_stage_on_connection(
            _FakeConn(prereqs=(True, True, True, True, True, True, True, True, True), trigger_ok=False),
            stage="identity-ready",
        )
    id_info = validate_stage_on_connection(
        _FakeConn(prereqs=(True, True, True, True, True, True, True, True, True), trigger_ok=True),
        stage="identity-ready",
    )
    assert id_info["identity_tables_present"] is True
    assert id_info["identity_trigger_present"] is True

    # 4. Marker & mandatory bootstrap failure modes fail closed
    with pytest.raises(RuntimeError, match="relation"):
        validate_stage_on_connection(_FakeConn(marker_rel=None), stage="post-marker")
    with pytest.raises(RuntimeError, match="column 'marker'"):
        validate_stage_on_connection(_FakeConn(has_marker_col=False), stage="post-marker")
    with pytest.raises(RuntimeError, match="0 row"):
        validate_stage_on_connection(_FakeConn(markers=()), stage="post-marker")
    with pytest.raises(RuntimeError, match="expected", flags=0) if False else pytest.raises(RuntimeError, match="marker"):
        validate_stage_on_connection(_FakeConn(markers=("wrong_marker",)), stage="post-marker")
    with pytest.raises(RuntimeError, match="2 row"):
        validate_stage_on_connection(
            _FakeConn(markers=("nyay_grievance_test_v1", "extra_marker")),
            stage="post-marker",
        )
    with pytest.raises(RuntimeError, match="bootstrap tables"):
        validate_stage_on_connection(
            _FakeConn(prereqs=(True, True, True, True, False, True, True, False, False)),
            stage="post-marker",
        )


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
    setup_error = tmp_path / "setup_error.xml"
    setup_error.write_text(
        '<testsuites><testsuite name="pytest" tests="1" failures="0" errors="1" skipped="0"/></testsuites>',
        encoding="utf-8",
    )

    for label, path, expected_msg in (
        ("missing", tmp_path / "nope.xml", "unreadable"),
        ("zero", zero, "zero tests"),
        ("skipped", skipped, "skipped tests=5"),
        ("failed", failed, "failures=1"),
        ("setup_error", setup_error, "errors=1"),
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

    ref_cols = ["departments_count", "categories_count", "historical_grievances_count", "talukas_count", "auth_users_count", "profiles_count", "memberships_count", "embeddings_table_present", "embeddings_count"]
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

    # Scenario A: 005 absent -> embeddings_table_present=False, embeddings_count=None
    ok_sets_no_005 = [
        (ref_cols, [(20, 30, 800, 16, 2, 2, 1, False, None)]),
        (schema_cols, [(0, 6, 3, 0, 0, 0, 0, 0, 0, 0, 0, 0, True, True)]),
        (data_cols, [(True, 2, 2, 0, 0, 0, 0, 0, 0, True)]),
    ]
    passed, summary, errs = evaluate_sql_verification(_FakeEngine(ok_sets_no_005), sql_file)
    assert passed is True
    assert errs == []
    assert summary["total_grievances"] == 2
    assert summary["embeddings_table_present"] is False
    assert summary["embeddings_count"] is None

    # Scenario B: 005 present -> preserves embedding count accurately
    ok_sets_with_005 = [
        (ref_cols, [(20, 30, 800, 16, 2, 2, 1, True, 541)]),
        (schema_cols, [(0, 6, 3, 0, 0, 0, 0, 0, 0, 0, 0, 0, True, True)]),
        (data_cols, [(True, 2, 2, 0, 0, 0, 0, 0, 0, True)]),
    ]
    passed_b, summary_b, _ = evaluate_sql_verification(_FakeEngine(ok_sets_with_005), sql_file)
    assert passed_b is True
    assert summary_b["embeddings_table_present"] is True
    assert summary_b["embeddings_count"] == 541

    # Missing summary result set fails closed
    passed_empty, _, errs_empty = evaluate_sql_verification(_FakeEngine([ok_sets_no_005[1]]), sql_file)
    assert passed_empty is False
    assert errs_empty

    # Failing trigger/boolean case
    bad_sets = [
        (schema_cols, [(0, 6, 3, 0, 0, 1, 0, 0, 0, 0, 0, 0, True, False)]),
        (data_cols, [(True, 2, 2, 0, 0, 1, 0, 0, 0, False)]),
    ]
    passed_bad, _, errs_bad = evaluate_sql_verification(_FakeEngine(bad_sets), sql_file)
    assert passed_bad is False
    assert any("invalid_triggers" in e for e in errs_bad)
    assert any("missing_initial_events" in e for e in errs_bad)


def test_canonical_pg17_deparser_expressions_and_optional_embedding_sql():
    # PostgreSQL 17 deparsed expressions accept valid canonical shapes and reject bypasses
    assert _strip_outer_parens(
        "(tracking_number ~ '^NYAY-[0-9]{4}-[A-Z0-9]{12}$'::text)"
    ) == "tracking_number ~ '^NYAY-[0-9]{4}-[A-Z0-9]{12}$'::text"
    assert _strip_outer_parens(
        "(status <> ALL (ARRAY['RESOLVED'::text, 'CLOSED'::text]))"
    ) == "status <> ALL (ARRAY['RESOLVED'::text, 'CLOSED'::text])"
    assert _matches_allowed_values(
        _strip_outer_parens("(priority = ANY (ARRAY['LOW'::text, 'MEDIUM'::text, 'HIGH'::text, 'CRITICAL'::text]))"),
        "priority",
        {"LOW", "MEDIUM", "HIGH", "CRITICAL"},
    )
    assert not _matches_allowed_values(
        "priority = ANY (ARRAY['LOW'::text, 'MEDIUM'::text, 'HIGH'::text, 'CRITICAL'::text, 'BACKDOOR'::text])",
        "priority",
        {"LOW", "MEDIUM", "HIGH", "CRITICAL"},
    )

    # Confirm phase_5a_grievances.sql has no static reference to app.grievance_history_embeddings outside to_regclass/query_to_xml
    sql_verif = (REPO_ROOT / "scripts" / "sql" / "verification" / "phase_5a_grievances.sql").read_text(encoding="utf-8")
    non_comment_sql = "\n".join(
        line for line in sql_verif.splitlines() if not line.strip().startswith("--")
    )
    for match in re.finditer(r"app\.grievance_history_embeddings", non_comment_sql):
        window = non_comment_sql[max(0, match.start() - 120):match.end() + 40]
        assert "to_regclass" in window or "query_to_xml" in window, (
            f"Unconditional optional relation reference in SQL verification: {window}"
        )

    # Confirm migration 006 and verification SQL both include exact PG17.5 text CHECKs and unambiguous trigger_contract alias
    mig_006 = (REPO_ROOT / "scripts" / "sql" / "migrations" / "006_grievance_foundation.sql").read_text(encoding="utf-8")
    assert "AS trigger_contract(" in mig_006
    verify_block = mig_006.split("DO $verify$", 1)[1]
    assert "AS req(" not in verify_block
    assert "#variable_conflict" not in mig_006
    # Confirm migration 006 runs $preflight_security$ before function replacement, RLS enablement, and privilege revocation
    preflight_idx = mig_006.find("DO $preflight_security$")
    assert preflight_idx != -1
    assert preflight_idx < mig_006.find("CREATE OR REPLACE FUNCTION app.is_valid_grievance_event_metadata")
    assert preflight_idx < mig_006.find("ALTER TABLE app.grievances ENABLE ROW LEVEL SECURITY")
    assert preflight_idx < mig_006.find("REVOKE ALL ON TABLE app.grievances FROM anon")

    # Confirm Query 15 col_check in phase_5a_grievances.sql validates column defaults (FIX-01)
    q15_section = sql_verif.split("-- 15. Consolidated Phase 5A", 1)[1].split("fk_check AS", 1)[0]
    assert "pg_catalog.pg_attrdef" in q15_section
    assert "one_default" in q15_section
    assert "submitted_default" in q15_section
    assert "empty_jsonb_default" in q15_section
    assert "ec.def_kind IS NULL AND ad.adbin IS NULL" in q15_section

    for exact_expr in (
        "(((char_length(btrim((title)::text)) >= 5) AND (char_length(btrim((title)::text)) <= 200)) AND ((title)::text = btrim((title)::text)))",
        "(((char_length(btrim(description)) >= 10) AND (char_length(btrim(description)) <= 5000)) AND (description = btrim(description)))",
        "((location_description IS NULL) OR (((char_length(btrim((location_description)::text)) >= 1) AND (char_length(btrim((location_description)::text)) <= 500)) AND ((location_description)::text = btrim((location_description)::text))))",
    ):
        assert exact_expr in mig_006
        assert exact_expr in sql_verif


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
