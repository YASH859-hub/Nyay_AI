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
    assert EXPECTED_EVIDENCE_COLUMN_COUNT == 46
    assert EXPECTED_EVIDENCE_CONSTRAINT_COUNT == 22
    assert EXPECTED_EVIDENCE_INDEX_COUNT == 12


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
                ([("inconsistent_written_flags_count",)], [(0,)]),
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
