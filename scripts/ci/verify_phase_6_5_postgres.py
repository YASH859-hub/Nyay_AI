"""CI helpers for Phase 6.5 PostgreSQL 17 AI_SYSTEM Audit & Langfuse Integration."""

from __future__ import annotations

import argparse
from datetime import UTC, datetime
import json
import os
from pathlib import Path
from typing import Any
import uuid

from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from backend.app.services.ai_audit import AIAuditService
from backend.tests.ai_audit_db_support import (
    VERIFICATION_6_5_SQL_PATH,
    collect_phase65_table_fingerprints,
    ensure_ai_audit_runtime_role,
)
from scripts.ci.verify_phase_5a_postgres import (
    _sha256_digest,
    evaluate_junit_reports,
    validate_ci_environment,
    validate_stage_on_connection,
)
from scripts.ci.verify_phase_6_postgres import (
    capture_phase6_ci_fingerprint,
    compare_phase6_ci_fingerprints,
    seed_phase6_preservation_fixture,
    validate_phase6_stage,
)
from scripts.verify_ai_audit import audit_postgres_schema_readonly

CI_PHASE65_SENTINEL_TRACE_ID = "trace-ci-phase65-sentinel-0001"
CI_PHASE65_SENTINEL_RUN_KEY = "thread-ci-phase65-sentinel-0001"


def validate_phase65_stage(engine: Engine, *, stage: str) -> dict[str, Any]:
    if stage == "phase65-ready":
        info = validate_phase6_stage(engine, stage="phase6-ready")
        with engine.connect() as conn:
            required = (
                "app.checkpoints",
                "app.notification_outbox",
                "app.grievance_attachments",
            )
            missing = [
                rel
                for rel in required
                if conn.execute(
                    text("SELECT pg_catalog.to_regclass(:rel)"),
                    {"rel": rel},
                ).scalar_one_or_none()
                is None
            ]
            if missing:
                raise RuntimeError(f"Missing Phase 6.5 prerequisite tables: {', '.join(missing)}")
        info["stage"] = "phase65-ready"
        return info
    with engine.connect() as conn:
        return validate_stage_on_connection(conn, stage=stage)


def capture_phase65_ci_fingerprint(engine: Engine) -> dict[str, Any]:
    fp = capture_phase6_ci_fingerprint(engine)
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        extra_counts, extra_digests = collect_phase65_table_fingerprints(conn)
        posture_rows = conn.execute(
            text(
                "SELECT c.relname, c.relrowsecurity, "
                "(SELECT COUNT(*) FROM pg_catalog.pg_constraint con WHERE con.conrelid = c.oid AND con.convalidated) AS con_cnt, "
                "(SELECT COUNT(*) FROM pg_catalog.pg_index i WHERE i.indrelid = c.oid AND i.indisvalid) AS idx_cnt, "
                "(SELECT COUNT(*) FROM pg_catalog.pg_trigger t WHERE t.tgrelid = c.oid AND NOT t.tgisinternal AND t.tgenabled = 'O') AS trg_cnt "
                "FROM pg_catalog.pg_class c "
                "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = 'app' "
                "  AND c.relname IN ('ai_execution_runs', 'ai_execution_events') "
                "ORDER BY c.relname"
            )
        ).all()
        conn.rollback()
        fp["phase65_posture"] = _sha256_digest(posture_rows)
        fp["counts"].update(extra_counts)
        fp["digests"].update(extra_digests)
    return fp


def compare_phase65_ci_fingerprints(
    baseline: dict[str, Any],
    current: dict[str, Any],
    *,
    scope: str = "full",
) -> list[str]:
    diffs = compare_phase6_ci_fingerprints(baseline, current, scope=scope)
    if scope == "shared":
        return diffs
    if baseline.get("phase65_posture") != current.get("phase65_posture"):
        diffs.append("phase65_posture_changed")
    for tbl in ("ai_execution_runs", "ai_execution_events"):
        if baseline["counts"].get(tbl) != current["counts"].get(tbl):
            diffs.append(f"count_changed:{tbl}:{baseline['counts'].get(tbl)}->{current['counts'].get(tbl)}")
        if baseline["digests"].get(tbl) != current["digests"].get(tbl):
            diffs.append(f"digest_changed:{tbl}")
    return diffs


def seed_phase65_preservation_fixture(engine: Engine) -> dict[str, Any]:
    seed_phase6_preservation_fixture(engine)
    ensure_ai_audit_runtime_role(engine)
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    svc = AIAuditService(session_factory=factory)
    run = svc.start_run(
        trace_id=CI_PHASE65_SENTINEL_TRACE_ID,
        initiating_role="CITIZEN",
        workflow_track="INTAKE_DRAFT",
        logical_run_key=CI_PHASE65_SENTINEL_RUN_KEY,
    )
    svc.record_agent_event(
        run_id=run.id,
        event_key="step:1:A01:intake_extract",
        agent_id="A01",
        action="intake_extract",
        outcome="OK",
        model_name="qwen3:8b",
        input_token_count=120,
        output_token_count=45,
        duration_ms=30,
    )
    return {"sentinel_run_id": str(run.id), "trace_id": CI_PHASE65_SENTINEL_TRACE_ID}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Phase 6.5 PostgreSQL 17 CI helper")
    sub = parser.add_subparsers(dest="command", required=True)

    p_pre = sub.add_parser("preflight")
    p_pre.add_argument("--stage", required=True)

    p_cap = sub.add_parser("capture-fingerprint")
    p_cap.add_argument("--output", required=True)

    p_cmp = sub.add_parser("compare-fingerprint")
    p_cmp.add_argument("--baseline", required=True)
    p_cmp.add_argument("--label", required=True)
    p_cmp.add_argument("--scope", choices=("shared", "full"), default="full")
    p_cmp.add_argument("--result-file")

    p_sql = sub.add_parser("verify-sql")
    p_sql.add_argument("--output", required=True)

    sub.add_parser("seed-preservation")

    p_junit = sub.add_parser("check-junit")
    p_junit.add_argument("--suite", action="append", required=True)
    p_junit.add_argument("--output", required=True)

    p_sum = sub.add_parser("write-summary")
    p_sum.add_argument("--suite", action="append", default=[])
    p_sum.add_argument("--stage", action="append", default=[])

    args = parser.parse_args(argv)

    if args.command == "preflight":
        env = validate_ci_environment()
        info = validate_phase65_stage(env.engine, stage=args.stage)
        print(json.dumps(info, indent=2, default=str))
        return 0

    if args.command == "capture-fingerprint":
        env = validate_ci_environment()
        fp = capture_phase65_ci_fingerprint(env.engine)
        Path(args.output).write_text(json.dumps(fp, indent=2, sort_keys=True), encoding="utf-8")
        print(f"Captured Phase 6.5 fingerprint -> {args.output}")
        return 0

    if args.command == "compare-fingerprint":
        env = validate_ci_environment()
        baseline = json.loads(Path(args.baseline).read_text(encoding="utf-8"))
        current = capture_phase65_ci_fingerprint(env.engine)
        diffs = compare_phase65_ci_fingerprints(baseline, current, scope=args.scope)
        payload = {"label": args.label, "scope": args.scope, "passed": not diffs, "diffs": diffs}
        if args.result_file:
            Path(args.result_file).write_text(json.dumps(payload, indent=2), encoding="utf-8")
        print(json.dumps(payload, indent=2))
        return 0 if not diffs else 1

    if args.command == "verify-sql":
        env = validate_ci_environment()
        with env.engine.connect() as conn:
            checks = audit_postgres_schema_readonly(conn)
            conn.rollback()
        payload = {
            "sql_file": str(VERIFICATION_6_5_SQL_PATH.name),
            "passed": all(c.passed for c in checks),
            "checks": [c.__dict__ for c in checks],
        }
        Path(args.output).write_text(json.dumps(payload, indent=2), encoding="utf-8")
        print(json.dumps(payload, indent=2))
        return 0 if payload["passed"] else 1

    if args.command == "seed-preservation":
        env = validate_ci_environment()
        info = seed_phase65_preservation_fixture(env.engine)
        print(json.dumps(info, indent=2))
        return 0

    if args.command == "check-junit":
        suite_pairs = [tuple(item.split("=", 1)) for item in args.suite]
        results, problems = evaluate_junit_reports(suite_pairs)
        summary = {
            "passed": not problems,
            "problems": problems,
            "suites": [r.__dict__ for r in results],
        }
        Path(args.output).write_text(json.dumps(summary, indent=2), encoding="utf-8")
        print(json.dumps(summary, indent=2))
        return 0 if not problems else 1

    if args.command == "write-summary":
        lines = [
            "## Phase 6.5 — AI_SYSTEM Audit & Langfuse PostgreSQL 17 Summary",
            f"- Generated (UTC): `{datetime.now(UTC).strftime('%Y-%m-%d %H:%M:%S UTC')}`",
            "- Hosted Supabase Connection: `NONE`",
            "- Live Production Langfuse Connection: `NONE`",
            "",
            "| Stage | Outcome |",
            "|---|---|",
        ]
        for st in args.stage:
            k, _, v = st.partition("=")
            lines.append(f"| {k} | `{v}` |")
        if args.suite:
            suite_pairs = [tuple(item.split("=", 1)) for item in args.suite]
            results, problems = evaluate_junit_reports(suite_pairs)
            lines.extend(["", "| Suite | Total | Passed | Failed | Errors | Skipped |", "|---|---:|---:|---:|---:|---:|"])
            for r in results:
                lines.append(f"| {r.name} | {r.tests} | {r.passed} | {r.failures} | {r.errors} | {r.skipped} |")
            if problems:
                lines.append("")
                lines.append("### JUnit Accounting Problems")
                for p in problems:
                    lines.append(f"- {p}")
        body = "\n".join(lines) + "\n"
        summary_path = os.getenv("GITHUB_STEP_SUMMARY")
        if summary_path:
            with open(summary_path, "a", encoding="utf-8") as fh:
                fh.write(body)
        print(body)
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
