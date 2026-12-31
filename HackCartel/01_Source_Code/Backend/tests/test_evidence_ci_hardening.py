"""Offline CI hardening & tracking-format tests for Phase 6.3 workflow and helpers."""

from __future__ import annotations

from pathlib import Path
import re
import uuid

import pytest
import yaml

from backend.app.schemas.grievance_feedback import (
    GrievanceDisputeResolutionRequest,
    GrievanceReopenRequest,
)
from backend.app.schemas.grievance_workflow import GrievanceResolveRequest
from backend.app.services.grievance_feedback_policy import (
    CitizenFeedbackAction,
    compute_citizen_feedback_fingerprint,
)
from backend.app.services.grievance_workflow import compute_workflow_request_fingerprint
from backend.app.schemas.grievance import WorkflowAction
from scripts.ci.verify_phase_6_3_postgres import (
    EXPECTED_EVIDENCE_COLUMN_COUNT,
    EXPECTED_EVIDENCE_CONSTRAINT_COUNT,
    EXPECTED_EVIDENCE_INDEX_COUNT,
)

_REPO_ROOT = Path(__file__).resolve().parents[2]
_TRK_RE = re.compile(r"^NYAY-[0-9]{4}-[A-Z0-9]{12}$")


def test_phase63_workflow_yaml_enforces_isolated_postgres_and_real_storage_jobs() -> None:
    wf_path = _REPO_ROOT / ".github" / "workflows" / "phase-6-3-evidence.yml"
    data = yaml.safe_load(wf_path.read_text(encoding="utf-8"))
    assert data["name"] == "Phase 6.3 Evidence Storage & PostgreSQL Integration"
    jobs = data["jobs"]
    assert "postgres-integration" in jobs
    assert "storage-integration" in jobs

    pg_job = jobs["postgres-integration"]
    assert pg_job["env"]["RUN_DB_INTEGRATION_TESTS"] == "true"
    assert "continue-on-error" not in str(pg_job)

    st_job = jobs["storage-integration"]
    assert st_job["env"]["RUN_REAL_STORAGE_TESTS"] == "true"
    assert "supabase link" not in str(st_job).lower()
    assert "supabase db push" not in str(st_job).lower()


def test_phase63_verification_sql_counts_match_ci_constants() -> None:
    sql = (_REPO_ROOT / "scripts" / "sql" / "verification" / "phase_6_3_evidence.sql").read_text(encoding="utf-8")
    assert "BEGIN TRANSACTION READ ONLY;" in sql
    assert EXPECTED_EVIDENCE_COLUMN_COUNT == 48
    assert EXPECTED_EVIDENCE_CONSTRAINT_COUNT == 42
    assert EXPECTED_EVIDENCE_INDEX_COUNT == 13
    assert "upload_attempt_id" in sql
    assert "processing_lease_expires_at" in sql
    assert "grievance_attachments_ready_cleanup_idx" in sql


def test_phase63_synthetic_tracking_helpers_match_migration_006() -> None:
    from backend.tests.test_evidence_integration import make_synthetic_evidence_tracking_number

    for _ in range(10):
        assert _TRK_RE.fullmatch(make_synthetic_evidence_tracking_number())
    assert _TRK_RE.fullmatch("NYAY-2026-CI63PRES0001")


def test_existing_workflow_and_feedback_idempotency_fingerprints_unchanged_when_no_attachments() -> None:
    gid = uuid.uuid4()
    rid = uuid.uuid4()
    req_resolve = GrievanceResolveRequest(
        expected_version=4,
        public_resolution_summary="Road repaired cleanly across entire junction stretch.",
    )
    assert req_resolve.resolution_attachment_ids == []
    fp_old = compute_workflow_request_fingerprint(
        action=WorkflowAction.RESOLVE,
        grievance_id=gid,
        expected_version=4,
        payload={
            "public_resolution_summary": req_resolve.public_resolution_summary,
            "internal_resolution_notes": req_resolve.internal_resolution_notes,
        },
    )
    assert len(fp_old) == 64

    req_disp = GrievanceDisputeResolutionRequest(
        resolution_id=rid,
        expected_version=5,
        reason="Issue continues after repair completion.",
    )
    assert req_disp.dispute_attachment_ids == []
    req_reop = GrievanceReopenRequest(
        resolution_id=rid,
        expected_version=6,
        reason="Surface failure returned within one week.",
    )
    assert req_reop.reopen_attachment_ids == []
    fp_fb = compute_citizen_feedback_fingerprint(
        action=CitizenFeedbackAction.DISPUTE_RESOLUTION,
        grievance_id=gid,
        resolution_id=rid,
        expected_version=5,
        payload={"reason": req_disp.reason},
    )
    assert len(fp_fb) == 64


def test_migration_011_uses_pg_catalog_strpos_not_schema_qualified_position() -> None:
    mig = (_REPO_ROOT / "scripts" / "sql" / "migrations" / "011_grievance_evidence.sql").read_text(
        encoding="utf-8"
    )
    assert "pg_catalog.position(" not in mig.lower()
    assert "pg_catalog.strpos(caption, '<') = 0" in mig
    assert "pg_catalog.strpos(caption, '>') = 0" in mig


def test_evaluate_evidence_sql_file_handles_comments_with_semicolons(tmp_path: Path) -> None:
    from scripts.ci.verify_phase_6_3_postgres import evaluate_evidence_sql_file

    sql_file = tmp_path / "evidence_audit.sql"
    sql_file.write_text(
        "-- Comment with ; semicolon inside header\nBEGIN TRANSACTION READ ONLY;\nSELECT 1;\nCOMMIT;\n",
        encoding="utf-8",
    )
    out_file = tmp_path / "out.json"

    class _FakeCursor:
        def __init__(self) -> None:
            self._idx = 0
            self._sets = [
                None,
                ([("passed",)], [(True,)]),
                ([("contract_ok",)], [(True,)] * EXPECTED_EVIDENCE_COLUMN_COUNT),
                ([("constraint_ok",)], [(True,)] * EXPECTED_EVIDENCE_CONSTRAINT_COUNT),
                ([("index_ok",)], [(True,)] * EXPECTED_EVIDENCE_INDEX_COUNT),
                ([("trigger_ok",)], [(True,)] * 4),
                (
                    [("rls_enabled",), ("client_policy_count",), ("client_has_table_or_col_priv",)],
                    [(True, 0, False), (True, 0, False)],
                ),
                (
                    [
                        ("inconsistent_written_flags_count",),
                        ("cross_grievance_assignment_count",),
                        ("cross_grievance_resolution_count",),
                        ("cross_scope_feedback_count",),
                        ("cross_scope_reopening_count",),
                        ("active_duplicate_count",),
                        ("orphan_audit_count",),
                    ],
                    [(0, 0, 0, 0, 0, 0, 0)],
                ),
                None,
            ]
            self.executed_sql: list[str] = []

        def __enter__(self):
            return self

        def __exit__(self, *_args) -> None:
            return None

        @property
        def description(self):
            cur = self._sets[self._idx]
            return None if cur is None else cur[0]

        def execute(self, sql: str) -> None:
            self.executed_sql.append(sql)

        def fetchall(self):
            cur = self._sets[self._idx]
            assert cur is not None
            return cur[1]

        def nextset(self) -> bool:
            self._idx += 1
            return self._idx < len(self._sets)

    class _FakeRawConn:
        def __init__(self) -> None:
            self.autocommit = False
            self.closed = False
            self.cur = _FakeCursor()

        def cursor(self) -> _FakeCursor:
            return self.cur

        def close(self) -> None:
            self.closed = True

    class _FakeEngine:
        def __init__(self) -> None:
            self.raw_conn = _FakeRawConn()

        def raw_connection(self) -> _FakeRawConn:
            return self.raw_conn

    fake_engine = _FakeEngine()
    rc = evaluate_evidence_sql_file(fake_engine, sql_file, out_file)  # type: ignore[arg-type]
    assert rc == 0
    assert fake_engine.raw_conn.autocommit is True
    assert fake_engine.raw_conn.closed is True
    assert len(fake_engine.raw_conn.cur.executed_sql) == 1
    assert "BEGIN TRANSACTION READ ONLY;" in fake_engine.raw_conn.cur.executed_sql[0]
    assert '"ok": true' in out_file.read_text(encoding="utf-8").lower()
    assert '"result_set_count": 7' in out_file.read_text(encoding="utf-8").lower()


def test_collect_phase6_3_table_fingerprints_returns_int_counts_and_hex_digests() -> None:
    from datetime import UTC, datetime
    from backend.tests.evidence_db_support import (
        PHASE_6_3_EVIDENCE_TABLES,
        collect_phase6_3_table_fingerprints,
    )

    now = datetime(2026, 7, 1, 12, 0, tzinfo=UTC)
    aid = uuid.uuid4()
    gid = uuid.uuid4()
    uid = uuid.uuid4()

    sample_att_row = (
        aid, gid, uid, "CITIZEN_INITIAL", None, None, None, None,
        "grievance-evidence", f"v1/abcd/{aid}/image.webp", f"v1/abcd/{aid}/thumbnail.webp",
        "image/jpeg", 1024, "1" * 64, "image/webp", 512, 200,
        800, 600, 480, 360, "2" * 64, "3" * 64, None, "LINKED", None, "4" * 64,
        None, True, True, None, None, now, now, now, now, None, None, 1,
    )
    sample_aud_row = (
        uuid.uuid4(), aid, gid, "EVIDENCE_LINKED", uid, "CITIZEN", None, "SEED", now,
    )
    assert len(sample_att_row) == len(PHASE_6_3_EVIDENCE_TABLES["grievance_attachments"][1].split(","))
    assert len(sample_aud_row) == len(PHASE_6_3_EVIDENCE_TABLES["grievance_attachment_audit"][1].split(","))

    class _FakeResult:
        def __init__(self, *, scalar=None, rows=None):
            self._scalar = scalar
            self._rows = rows or []

        def scalar_one(self):
            return self._scalar

        def all(self):
            return self._rows

    class _FakeConn:
        def __init__(self, att_rows):
            self._att_rows = att_rows

        def execute(self, stmt, params=None):
            sql = str(stmt)
            if "to_regclass" in sql:
                return _FakeResult(scalar=True)
            if "FROM app.grievance_attachments" in sql:
                return _FakeResult(rows=self._att_rows)
            if "FROM app.grievance_attachment_audit" in sql:
                return _FakeResult(rows=[sample_aud_row])
            raise AssertionError(f"Unexpected SQL: {sql}")

    c1, d1 = collect_phase6_3_table_fingerprints(_FakeConn([sample_att_row]))  # type: ignore[arg-type]
    assert c1 == {"grievance_attachments": 1, "grievance_attachment_audit": 1}
    assert all(isinstance(v, str) and len(v) == 64 for v in d1.values())

    mutated_att_row = sample_att_row[:-1] + (2,)
    c2, d2 = collect_phase6_3_table_fingerprints(_FakeConn([mutated_att_row]))  # type: ignore[arg-type]
    assert c2["grievance_attachments"] == 1
    assert d2["grievance_attachments"] != d1["grievance_attachments"]
    assert d2["grievance_attachment_audit"] == d1["grievance_attachment_audit"]


def test_phase63_ci_write_summary_and_check_junit_with_real_xml(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    from scripts.ci.verify_phase_6_3_postgres import (
        EXPECTED_CRITICAL_INTEGRATION_TESTS,
        main as ci_main,
    )

    xml_cases = "".join(f'<testcase name="{name}"/>' for name in EXPECTED_CRITICAL_INTEGRATION_TESTS)
    xml_path = tmp_path / "junit_integration.xml"
    xml_path.write_text(
        f'<testsuite name="pytest" tests="{len(EXPECTED_CRITICAL_INTEGRATION_TESTS)}" failures="0" errors="0" skipped="0">'
        f"{xml_cases}</testsuite>",
        encoding="utf-8",
    )
    out_json = tmp_path / "junit_summary.json"
    rc_chk = ci_main(["check-junit", "--suite", f"test_evidence_integration={xml_path}", "--output", str(out_json)])
    assert rc_chk == 0
    assert '"ok": true' in out_json.read_text(encoding="utf-8").lower()

    # Missing critical integration test must fail check-junit
    bad_xml = tmp_path / "junit_missing.xml"
    bad_xml.write_text('<testsuite name="pytest" tests="1" failures="0" errors="0" skipped="0"><testcase name="t1"/></testsuite>', encoding="utf-8")
    assert ci_main(["check-junit", "--suite", f"test_evidence_integration={bad_xml}", "--output", str(tmp_path / "bad.json")]) == 1

    # Unexpected skip must fail check-junit
    skip_xml = tmp_path / "junit_skip.xml"
    skip_xml.write_text('<testsuite name="pytest" tests="1" failures="0" errors="0" skipped="1"><testcase name="t1"><skipped/></testcase></testsuite>', encoding="utf-8")
    assert ci_main(["check-junit", "--suite", f"test_evidence_unit={skip_xml}", "--output", str(tmp_path / "skip.json")]) == 1

    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    rc_sum = ci_main(
        [
            "write-summary",
            "--suite",
            f"test_evidence_integration={xml_path}",
            "--stage",
            "Pytest Integration=success",
        ]
    )
    assert rc_sum == 0
    out_md = capsys.readouterr().out
    assert f"| test_evidence_integration | {len(EXPECTED_CRITICAL_INTEGRATION_TESTS)} | {len(EXPECTED_CRITICAL_INTEGRATION_TESTS)} | 0 | 0 | 0 |" in out_md
    assert "| Pytest Integration | success |" in out_md

    summary_file = tmp_path / "step_summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary_file))
    rc_sum_file = ci_main(
        [
            "write-summary",
            "--suite",
            f"test_evidence_integration={xml_path}",
            "--stage",
            "Pytest Integration=success",
        ]
    )
    assert rc_sum_file == 0
    file_md = summary_file.read_text(encoding="utf-8")
    assert f"| test_evidence_integration | {len(EXPECTED_CRITICAL_INTEGRATION_TESTS)} | {len(EXPECTED_CRITICAL_INTEGRATION_TESTS)} | 0 | 0 | 0 |" in file_md


def test_role_policy_name_and_drift_refusal() -> None:
    from backend.tests.notification_db_support import build_role_policy_name, ensure_role_table_policy

    p1 = build_role_policy_name("ev", "nyay_evidence_runtime", "grievance_attachment_audit")
    p2 = build_role_policy_name("ev", "nyay_notify_runtime", "grievance_attachment_audit")
    p_long = build_role_policy_name("ev_lck", "a_very_long_runtime_role_name_exceeding_normal_limits", "grievance_attachment_audit_history")
    assert p1 != p2
    assert len(p1) <= 63 and len(p2) <= 63 and len(p_long) <= 63

    # Drift & collision detection: existing policy bound to wrong role or wrong cmd must raise RuntimeError
    class _DriftRes:
        def __init__(self, row):
            self._row = row

        def first(self):
            return self._row

    class _WrongRoleConn:
        def execute(self, *_args, **_kwargs):
            return _DriftRes(("PERMISSIVE", ["other_role"], "SELECT", "true", None))

    class _WrongCmdConn:
        def execute(self, *_args, **_kwargs):
            return _DriftRes(("PERMISSIVE", ["nyay_evidence_runtime"], "INSERT", None, "true"))

    with pytest.raises(RuntimeError, match="collision"):
        ensure_role_table_policy(
            _WrongRoleConn(),  # type: ignore[arg-type]
            table_name="profiles",
            role_name="nyay_evidence_runtime",
            policy_name=p1,
            cmd="SELECT",
            using_expr="true",
        )

    with pytest.raises(RuntimeError, match="drift"):
        ensure_role_table_policy(
            _WrongCmdConn(),  # type: ignore[arg-type]
            table_name="profiles",
            role_name="nyay_evidence_runtime",
            policy_name=p1,
            cmd="SELECT",
            using_expr="true",
        )


def test_evidence_runtime_role_grants_function_execute_and_verifier_uses_valid_ci_grievance_id() -> None:
    from backend.tests import evidence_db_support
    from backend.tests.notification_db_support import build_role_policy_name
    from scripts.ci import verify_phase_5a_postgres

    assert hasattr(verify_phase_5a_postgres, "CI_REGULAR_GRIEVANCE_ID")
    verify_ev_src = (_REPO_ROOT / "scripts" / "verify_evidence.py").read_text(encoding="utf-8")
    assert "CI_GRIEVANCE_ID" not in verify_ev_src
    assert "CI_REGULAR_GRIEVANCE_ID" in verify_ev_src

    executed_sql: list[str] = []

    class _Res:
        def scalar_one_or_none(self):
            return None

        def mappings(self):
            return self

        def first(self):
            return None

    class _Conn:
        def exec_driver_sql(self, sql: str) -> None:
            executed_sql.append(sql)

        def execute(self, *_args, **_kwargs):
            return _Res()

    class _Tx:
        def __enter__(self):
            return _Conn()

        def __exit__(self, *_args) -> None:
            return None

    class _Engine:
        def begin(self):
            return _Tx()

    fake_engine = _Engine()
    orig = evidence_db_support.ensure_notification_runtime_role
    try:
        evidence_db_support.ensure_notification_runtime_role = lambda *_args, **_kwargs: None  # type: ignore[assignment]
        evidence_db_support.ensure_evidence_runtime_role(fake_engine)  # type: ignore[arg-type]
    finally:
        evidence_db_support.ensure_notification_runtime_role = orig  # type: ignore[assignment]

    joined = "\n".join(executed_sql)
    ev_grv_pol = build_role_policy_name("ev_rw", "nyay_evidence_runtime", "grievances")
    ev_evt_pol = build_role_policy_name("ev_rw", "nyay_evidence_runtime", "grievance_events")
    ev_prof_lck = build_role_policy_name("ev_lck", "nyay_evidence_runtime", "profiles")
    ev_mem_lck = build_role_policy_name("ev_lck", "nyay_evidence_runtime", "department_memberships")
    assert "GRANT EXECUTE ON FUNCTION app.is_valid_grievance_event_metadata(text, jsonb)" in joined
    assert f'CREATE POLICY "{ev_grv_pol}" ON app."grievances"' in joined
    assert f'CREATE POLICY "{ev_evt_pol}" ON app."grievance_events"' in joined
    assert 'GRANT SELECT, UPDATE ON TABLE app."profiles"' in joined
    assert 'GRANT SELECT, UPDATE ON TABLE app."department_memberships"' in joined
    assert f'CREATE POLICY "{ev_prof_lck}" ON app."profiles"' in joined
    assert 'FOR UPDATE TO "nyay_evidence_runtime" USING (true) WITH CHECK (true)' in joined
    assert f'CREATE POLICY "{ev_mem_lck}" ON app."department_memberships"' in joined


def test_runtime_preflight_helper_and_integration_consumer_contract_agreement(monkeypatch) -> None:
    from types import SimpleNamespace
    from backend.tests import evidence_db_support

    cit_id = uuid.uuid4()
    off_id = uuid.uuid4()
    sup_id = uuid.uuid4()

    class _ScalarRes:
        def __init__(self, *, scalar=None, first_row=None, all_rows=None):
            self._scalar = scalar
            self._first = first_row
            self._all = all_rows or []

        def scalar_one(self):
            return self._scalar

        def first(self):
            return self._first

        def all(self):
            return self._all

    class _AdminConn:
        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return None

        def execute(self, stmt, _params=None):
            sql = str(stmt)
            if "pg_catalog.pg_roles" in sql and "rolsuper" in sql:
                return _ScalarRes(first_row=(False, False, False, False, False))
            if "has_table_privilege" in sql:
                return _ScalarRes(scalar=False)
            raise AssertionError(f"Unexpected admin SQL: {sql}")

    class _RtConn:
        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return None

        def execute(self, stmt, _params=None):
            sql = str(stmt)
            if "SELECT current_user" in sql:
                return _ScalarRes(scalar=evidence_db_support.EVIDENCE_RUNTIME_ROLE)
            if "FROM app.profiles" in sql:
                return _ScalarRes(first_row=("CITIZEN", True, "Citizen", "en", "Hadgaon"))
            if "FROM app.talukas" in sql:
                return _ScalarRes(scalar=16)
            if "FROM app.grievance_category_master" in sql:
                return _ScalarRes(scalar=20)
            if "FROM app.department_directory" in sql:
                return _ScalarRes(scalar=18)
            if "FROM app.department_memberships" in sql:
                return _ScalarRes(all_rows=[(off_id, "OFFICER", True), (sup_id, "SUPERVISOR", True)])
            raise AssertionError(f"Unexpected runtime SQL: {sql}")

    class _FakeEngine:
        def __init__(self, conn_cls):
            self._conn_cls = conn_cls
            self.disposed = False

        def connect(self):
            return self._conn_cls()

        def dispose(self):
            self.disposed = True

    rt_fake = _FakeEngine(_RtConn)
    monkeypatch.setattr(evidence_db_support, "create_engine", lambda *_a, **_kw: rt_fake)
    isolated = SimpleNamespace(
        engine=_FakeEngine(_AdminConn),
        url="postgresql+psycopg://admin:pass@127.0.0.1:54331/nyay_test",
    )
    out = evidence_db_support.verify_evidence_runtime_preflight(
        isolated,  # type: ignore[arg-type]
        citizen_id=cit_id,
        officer_user_id=off_id,
        supervisor_user_id=sup_id,
    )
    assert rt_fake.disposed is True
    assert set(out.keys()) == {
        "runtime_user",
        "taluka_count",
        "category_count",
        "department_count",
        "citizen_visible",
        "memberships_visible",
    }
    assert out["runtime_user"] == evidence_db_support.EVIDENCE_RUNTIME_ROLE
    assert out["citizen_visible"] is True and out["memberships_visible"] is True

    integ_src = (_REPO_ROOT / "backend" / "tests" / "test_evidence_integration.py").read_text(encoding="utf-8")
    assert 'preflight["runtime_user"]' in integ_src
    assert 'preflight["evidence_role"]' not in integ_src
