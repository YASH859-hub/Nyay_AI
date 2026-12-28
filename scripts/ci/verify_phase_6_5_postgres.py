"""CI helpers for Phase 6.5 PostgreSQL 17 AI_SYSTEM Audit & Langfuse Integration."""

from __future__ import annotations

import argparse
from datetime import UTC, datetime
import json
import os
from pathlib import Path
import sys
from typing import Any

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
    JUnitSuiteResult,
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

SUPPORTED_PREFLIGHT_STAGES = (
    "pre-marker",
    "post-marker",
    "identity-ready",
    "phase65-ready",
)


def parse_suite_specs(raw_suites: list[str]) -> list[tuple[str, Path]]:
    """Parse and validate `label=path` suite arguments into `(label, Path)` pairs."""
    specs: list[tuple[str, Path]] = []
    for raw in raw_suites:
        if "=" not in raw:
            raise ValueError(f"Expected 'label=path' for --suite, got {raw!r}.")
        label, path_str = raw.split("=", 1)
        cleaned_label = label.strip()
        cleaned_path = path_str.strip()
        if not cleaned_label or not cleaned_path:
            raise ValueError(f"Both label and path must be non-empty in --suite {raw!r}.")
        specs.append((cleaned_label, Path(cleaned_path)))
    return specs


def parse_stage_pairs(raw_stages: list[str]) -> list[tuple[str, str]]:
    """Parse `stage_name=outcome` pairs safely for summary rendering."""
    pairs: list[tuple[str, str]] = []
    for raw in raw_stages:
        if "=" in raw:
            name, outcome = raw.split("=", 1)
            pairs.append((name.strip() or "Unnamed Stage", outcome.strip() or "unknown"))
        elif raw.strip():
            pairs.append((raw.strip(), "unknown"))
    return pairs


def validate_phase65_stage(engine: Engine, *, stage: str) -> dict[str, Any]:
    """Validate pre-marker, post-marker, identity-ready, or phase65-ready DB state."""
    if stage not in SUPPORTED_PREFLIGHT_STAGES:
        raise ValueError(f"Unsupported Phase 6.5 preflight stage: {stage!r}")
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
                raise RuntimeError(
                    f"Missing Phase 6.5 prerequisite tables: {', '.join(missing)}"
                )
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
    base_counts = baseline.get("counts", {})
    curr_counts = current.get("counts", {})
    base_digests = baseline.get("digests", {})
    curr_digests = current.get("digests", {})
    for tbl in ("ai_execution_runs", "ai_execution_events"):
        if base_counts.get(tbl) != curr_counts.get(tbl):
            diffs.append(
                f"count_changed:{tbl}:{base_counts.get(tbl)}->{curr_counts.get(tbl)}"
            )
        if base_digests.get(tbl) != curr_digests.get(tbl):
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
    return {
        "sentinel_run_id": str(run.id),
        "trace_id": CI_PHASE65_SENTINEL_TRACE_ID,
    }


def render_phase65_step_summary(
    *,
    stage_pairs: list[tuple[str, str]],
    junit_ok: bool | None,
    junit_results: list[JUnitSuiteResult],
    junit_problems: list[str],
) -> str:
    """Render sanitized Markdown step summary (safe even after early preflight failures)."""
    lines = [
        "## Phase 6.5 — AI_SYSTEM Audit & Langfuse PostgreSQL 17 Summary",
        "",
        f"- **Generated (UTC)**: `{datetime.now(UTC).strftime('%Y-%m-%d %H:%M:%S UTC')}`",
        "- **Database Target**: Disposable PostgreSQL 17 + pgvector (`nyay_grievance_test`, port `54331`)",
        "- **Hosted Supabase Connection**: `NONE`",
        "- **Live Production Langfuse Connection**: `NONE`",
        "",
        "### Verification Stages",
        "",
        "| Stage | Outcome |",
        "| --- | --- |",
    ]
    if stage_pairs:
        for name, outcome in stage_pairs:
            lines.append(f"| {name} | `{outcome}` |")
    else:
        lines.append("| _(no stage outcomes provided)_ | `unknown` |")

    lines.extend(["", "### Pytest Suite Accounting (JUnit XML)", ""])
    if junit_results:
        lines.extend(
            [
                "| Suite | Total | Passed | Failed | Errors | Skipped | Status |",
                "| --- | ---: | ---: | ---: | ---: | ---: | --- |",
            ]
        )
        for item in junit_results:
            status = "PASS" if item.ok else "FAIL"
            lines.append(
                f"| `{item.label}` | {item.tests} | {item.passed} | "
                f"{item.failures} | {item.errors} | {item.skipped} | {status} |"
            )
    elif junit_ok is None:
        lines.append("_No JUnit suites configured._")
    else:
        lines.append("_NOT RUN — JUnit XML reports unavailable (earlier stage did not complete)._")

    if junit_problems:
        lines.extend(["", "### JUnit Accounting Problems", ""])
        for prob in junit_problems:
            lines.append(f"- {prob}")
    lines.append("")
    return "\n".join(lines)


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Phase 6.5 PostgreSQL 17 CI helper")
    sub = parser.add_subparsers(dest="command", required=True)

    p_pre = sub.add_parser("preflight")
    p_pre.add_argument(
        "--stage",
        choices=SUPPORTED_PREFLIGHT_STAGES,
        default="phase65-ready",
    )

    p_cap = sub.add_parser("capture-fingerprint")
    p_cap.add_argument("--output", required=True)

    p_cmp = sub.add_parser("compare-fingerprint")
    p_cmp.add_argument("--baseline", required=True)
    p_cmp.add_argument("--label", required=True)
    p_cmp.add_argument("--scope", choices=("shared", "full"), default="full")
    p_cmp.add_argument("--result-file")

    p_sql = sub.add_parser("verify-sql")
    p_sql.add_argument("--sql-file", default=str(VERIFICATION_6_5_SQL_PATH))
    p_sql.add_argument("--output")

    sub.add_parser("seed-preservation")

    p_junit = sub.add_parser("check-junit")
    p_junit.add_argument("--suite", action="append", required=True)
    p_junit.add_argument("--output")

    p_sum = sub.add_parser("write-summary")
    p_sum.add_argument("--suite", action="append", default=[])
    p_sum.add_argument("--stage", action="append", default=[])
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)

    if args.command == "check-junit":
        suite_specs = parse_suite_specs(list(args.suite))
        ok, results, problems = evaluate_junit_reports(suite_specs)
        payload = {
            "ok": ok,
            "passed": ok,
            "problems": problems,
            "suites": [
                {
                    "label": r.label,
                    "tests": r.tests,
                    "passed": r.passed,
                    "failures": r.failures,
                    "errors": r.errors,
                    "skipped": r.skipped,
                    "ok": r.ok,
                }
                for r in results
            ],
        }
        if args.output:
            out_path = Path(args.output)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        print(json.dumps(payload, indent=2))
        if not ok:
            for prob in problems:
                print(f"JUNIT VALIDATION FAILURE: {prob}", file=sys.stderr)
            return 1
        return 0

    if args.command == "write-summary":
        stage_pairs = parse_stage_pairs(list(args.stage or ()))
        junit_ok: bool | None = None
        results: list[JUnitSuiteResult] = []
        problems: list[str] = []
        if args.suite:
            try:
                suite_specs = parse_suite_specs(list(args.suite))
                junit_ok, results, problems = evaluate_junit_reports(suite_specs)
            except ValueError as exc:
                junit_ok = False
                problems = [f"invalid --suite argument: {exc}"]
        body = render_phase65_step_summary(
            stage_pairs=stage_pairs,
            junit_ok=junit_ok,
            junit_results=results,
            junit_problems=problems,
        )
        summary_path = os.getenv("GITHUB_STEP_SUMMARY")
        if summary_path:
            out_file = Path(summary_path)
            out_file.parent.mkdir(parents=True, exist_ok=True)
            with out_file.open("a", encoding="utf-8") as fh:
                fh.write(body)
        print(body)
        return 0

    # Database-backed commands: map stage cleanly onto shared validator contract.
    stage_for_env = args.stage if args.command == "preflight" else "phase65-ready"
    require_post_marker = stage_for_env != "pre-marker"
    shared_stage = (
        "identity-ready" if stage_for_env == "phase65-ready" else stage_for_env
    )
    engine, info = validate_ci_environment(
        require_post_marker=require_post_marker,
        stage=shared_stage,
    )
    try:
        if args.command == "preflight":
            if args.stage == "phase65-ready":
                info = validate_phase65_stage(engine, stage="phase65-ready")
            print(json.dumps({"ok": True, **info}, indent=2, default=str))
            return 0

        if args.command == "capture-fingerprint":
            fp = capture_phase65_ci_fingerprint(engine)
            out_path = Path(args.output)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(
                json.dumps(fp, indent=2, sort_keys=True), encoding="utf-8"
            )
            print(json.dumps({"ok": True, "counts": fp["counts"]}, indent=2))
            return 0

        if args.command == "compare-fingerprint":
            baseline = json.loads(Path(args.baseline).read_text(encoding="utf-8"))
            current = capture_phase65_ci_fingerprint(engine)
            diffs = compare_phase65_ci_fingerprints(
                baseline, current, scope=args.scope
            )
            payload = {
                "ok": not diffs,
                "passed": not diffs,
                "label": args.label,
                "scope": args.scope,
                "diffs": diffs,
                "counts": current["counts"],
            }
            if args.result_file:
                rf = Path(args.result_file)
                rf.parent.mkdir(parents=True, exist_ok=True)
                rf.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            print(json.dumps(payload, indent=2))
            return 0 if not diffs else 1

        if args.command == "verify-sql":
            sql_path = Path(args.sql_file)
            if not sql_path.is_file():
                raise FileNotFoundError(
                    f"Phase 6.5 SQL verification file not found: {sql_path}"
                )
            with engine.connect() as conn:
                checks = audit_postgres_schema_readonly(conn)
                conn.rollback()
            all_passed = bool(checks) and all(c.passed for c in checks)
            payload = {
                "sql_file": sql_path.name,
                "ok": all_passed,
                "passed": all_passed,
                "checks": [
                    {
                        "group": c.group,
                        "name": c.name,
                        "passed": c.passed,
                        "detail": c.detail,
                    }
                    for c in checks
                ],
            }
            if args.output:
                out_path = Path(args.output)
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            print(json.dumps(payload, indent=2))
            return 0 if all_passed else 1

        if args.command == "seed-preservation":
            seeded = seed_phase65_preservation_fixture(engine)
            print(json.dumps({"ok": True, **seeded}, indent=2))
            return 0
    finally:
        engine.dispose()

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
