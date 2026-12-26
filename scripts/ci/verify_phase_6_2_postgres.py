"""GitHub Actions PostgreSQL 17 CI helper for Phase 6.2 notifications."""

from __future__ import annotations

import argparse
from datetime import UTC, datetime
import json
import os
from pathlib import Path
import uuid

from sqlalchemy import text
from sqlalchemy.engine import Engine

from backend.tests.notification_db_support import (
    MIGRATION_010_PATH,
    PHASE_6_2_NOTIFICATION_TABLES,
    ROLLBACK_010_PATH,
    apply_migration_010,
    collect_phase6_2_table_fingerprints,
    ensure_notification_runtime_role,
)
from scripts.ci.verify_phase_5a_postgres import (
    JUnitSuiteResult,
    evaluate_junit_reports,
    parse_junit_xml,
    validate_ci_environment,
)
from scripts.ci.verify_phase_6_postgres import (
    seed_phase6_preservation_fixture,
    validate_phase6_stage,
)

EXPECTED_NOTIFICATION_COLUMN_COUNT = 54
EXPECTED_NOTIFICATION_CONSTRAINT_COUNT = 23
EXPECTED_NOTIFICATION_INDEX_COUNT = 8


def _get_ci_engine(*, stage: str = "phase6-ready") -> tuple[Engine, dict[str, object]]:
    """Validate disposable CI PostgreSQL 17 environment and return engine."""
    require_post = stage != "pre-marker"
    mapped_stage = "identity-ready" if stage == "phase6-ready" else stage
    engine, info = validate_ci_environment(
        require_post_marker=require_post,
        stage=mapped_stage,
    )
    if stage == "phase6-ready":
        try:
            info = validate_phase6_stage(engine, stage="phase6-ready")
        except Exception:
            engine.dispose()
            raise
    return engine, info


def evaluate_notification_sql_file(engine: Engine, sql_file: Path) -> dict[str, object]:
    """Execute Phase 6.2 read-only verification SQL cleanly across all result sets."""
    sql_text = sql_file.read_text(encoding="utf-8")
    if not sql_text.strip():
        raise ValueError(f"SQL verification file is empty: {sql_file}")

    raw_conn = engine.raw_connection()
    result_sets: list[list[dict[str, object]]] = []
    try:
        raw_conn.autocommit = True
        with raw_conn.cursor() as cur:
            cur.execute(sql_text)
            while True:
                if cur.description is not None:
                    cols = [desc[0] for desc in cur.description]
                    rows = [dict(zip(cols, row)) for row in cur.fetchall()]
                    result_sets.append(rows)
                if not cur.nextset():
                    break
    finally:
        raw_conn.close()

    preflight_ok = (
        len(result_sets) == 9
        and len(result_sets[0]) == 16
        and all(bool(r.get("passed")) for r in result_sets[0])
    )
    columns_ok = (
        len(result_sets) == 9
        and len(result_sets[1]) == EXPECTED_NOTIFICATION_COLUMN_COUNT
        and all(bool(r.get("contract_ok")) for r in result_sets[1])
    )
    constraints_ok = (
        len(result_sets) == 9
        and len(result_sets[2]) == EXPECTED_NOTIFICATION_CONSTRAINT_COUNT
        and all(bool(r.get("constraint_ok")) for r in result_sets[2])
    )
    indexes_ok = (
        len(result_sets) == 9
        and len(result_sets[3]) == EXPECTED_NOTIFICATION_INDEX_COUNT
        and all(bool(r.get("index_ok")) for r in result_sets[3])
    )
    trigger_ok = (
        len(result_sets) == 9
        and len(result_sets[4]) == 1
        and bool(result_sets[4][0].get("monotonic_trigger_hardened"))
    )
    rls_ok = (
        len(result_sets) == 9
        and len(result_sets[5]) == len(PHASE_6_2_NOTIFICATION_TABLES)
        and all(
            bool(r.get("rls_enabled")) and bool(r.get("zero_client_policies"))
            for r in result_sets[5]
        )
    )
    priv_bool_ok = (
        len(result_sets) == 9
        and len(result_sets[6]) == 10
        and all(
            not bool(r.get("has_table_priv")) and not bool(r.get("has_col_priv"))
            for r in result_sets[6]
        )
    )
    func_priv_ok = (
        len(result_sets) == 9
        and len(result_sets[7]) == 2
        and all(not bool(r.get("has_execute_priv")) for r in result_sets[7])
    )
    info_grants_ok = len(result_sets) == 9 and len(result_sets[8]) == 0

    overall_ready = (
        preflight_ok
        and columns_ok
        and constraints_ok
        and indexes_ok
        and trigger_ok
        and rls_ok
        and priv_bool_ok
        and func_priv_ok
        and info_grants_ok
    )
    return {
        "overall_ready": overall_ready,
        "result_set_count": len(result_sets),
        "preflight_ok": preflight_ok,
        "columns_ok": columns_ok,
        "constraints_ok": constraints_ok,
        "indexes_ok": indexes_ok,
        "trigger_ok": trigger_ok,
        "rls_ok": rls_ok,
        "priv_bool_ok": priv_bool_ok,
        "func_priv_ok": func_priv_ok,
        "info_grants_ok": info_grants_ok,
        "verified_at": datetime.now(UTC).isoformat(),
    }


def capture_baseline(engine: Engine, output_path: Path, *, scope: str) -> dict[str, object]:
    include_notif = scope == "full"
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        counts, digests = collect_phase6_2_table_fingerprints(
            conn, include_notifications=include_notif
        )
        conn.rollback()
    payload: dict[str, object] = {"counts": counts, "digests": digests}
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
    return payload


def compare_baseline(
    engine: Engine,
    baseline_path: Path,
    *,
    label: str,
    scope: str,
    result_file: Path | None,
) -> int:
    expected = json.loads(baseline_path.read_text(encoding="utf-8"))
    include_notif = scope == "full"
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        counts, digests = collect_phase6_2_table_fingerprints(
            conn, include_notifications=include_notif
        )
        conn.rollback()

    mismatches: list[str] = []
    for k in expected["counts"]:
        if expected["counts"][k] != counts.get(k) or expected["digests"][k] != digests.get(k):
            mismatches.append(k)
    ok = not mismatches
    if result_file is not None:
        result_file.parent.mkdir(parents=True, exist_ok=True)
        result_file.write_text(
            json.dumps({"label": label, "ok": ok, "mismatches": mismatches}, indent=2),
            encoding="utf-8",
        )
    print(f"[{label}] preservation={'PASS' if ok else 'FAIL'} mismatches={mismatches}")
    return 0 if ok else 1


def seed_notification_preservation_fixture(engine: Engine) -> dict[str, object]:
    """Seed deterministic Phase 6 + Phase 6.2 sentinel records for preservation & rollback checks."""
    summary = seed_phase6_preservation_fixture(engine)
    ensure_notification_runtime_role(engine)
    sentinel_event_id = "evt-ci62-sentinel-001"
    sentinel_action_key = "ci62:sentinel:grievance:citizen-demo"
    with engine.begin() as conn:
        outbox_id = conn.execute(
            text(
                "SELECT id FROM app.notification_outbox WHERE action_key = :ak"
            ),
            {"ak": sentinel_action_key},
        ).scalar_one_or_none()
        if outbox_id is None:
            outbox_id = uuid.uuid4()
            conn.execute(
                text(
                    "INSERT INTO app.notification_outbox ("
                    "id, event_id, action_key, grievance_id, source_event_id, event_type, "
                    "recipient_alias, preferred_language, template, trace_id, is_sensitive_masked"
                    ") VALUES ("
                    ":oid, :eid, :ak, NULL, NULL, 'GRIEVANCE_REGISTERED', "
                    "'citizen-demo', 'mr', 'grievance_registered', 'trc-ci62-sentinel', false)"
                ),
                {
                    "oid": outbox_id,
                    "eid": sentinel_event_id,
                    "ak": sentinel_action_key,
                },
            )
    summary["phase6_2_sentinel_outbox"] = str(outbox_id)
    return summary


def rollback_and_reinstall(engine: Engine, *, rollback_sql_path: Path = ROLLBACK_010_PATH) -> int:
    """Verify guarded rollback refuses without setting, runs when allowed & empty, then reinstalls."""
    raw_rb = rollback_sql_path.read_text(encoding="utf-8")
    # 1. Unguarded rollback must raise and preserve tables
    rejected = False
    try:
        with engine.connect().execution_options(
            isolation_level="AUTOCOMMIT", no_parameters=True
        ) as conn:
            conn.exec_driver_sql(raw_rb)
    except Exception:
        rejected = True
    if not rejected:
        raise RuntimeError("Unguarded rollback 010 unexpectedly succeeded!")

    with engine.connect() as conn:
        present_after_refusal = conn.execute(
            text("SELECT pg_catalog.to_regclass('app.notification_outbox') IS NOT NULL")
        ).scalar_one()
    if not present_after_refusal:
        raise RuntimeError("Unguarded rollback dropped app.notification_outbox!")

    # 2. Explicitly guarded rollback on empty tables must succeed
    guarded_rb = raw_rb.replace(
        "SET LOCAL statement_timeout = '60s';",
        "SET LOCAL statement_timeout = '60s';\nSET LOCAL app.allow_notification_rollback = 'true';",
    )
    with engine.connect().execution_options(
        isolation_level="AUTOCOMMIT", no_parameters=True
    ) as conn:
        conn.exec_driver_sql(guarded_rb)

    with engine.connect() as conn:
        dropped = conn.execute(
            text("SELECT pg_catalog.to_regclass('app.notification_outbox') IS NULL")
        ).scalar_one()
    if not dropped:
        raise RuntimeError("Guarded rollback on empty tables did not drop app.notification_outbox!")

    # 3. Reinstall Migration 010 cleanly
    apply_migration_010(engine)
    print("Rollback guard & reinstall PASS")
    return 0


def rollback_populated_refusal(
    engine: Engine,
    *,
    rollback_sql_path: Path = ROLLBACK_010_PATH,
) -> int:
    """Verify rollback fails cleanly even with allow flag set when notification tables are populated."""
    raw_rb = rollback_sql_path.read_text(encoding="utf-8")
    guarded_rb = raw_rb.replace(
        "SET LOCAL statement_timeout = '60s';",
        "SET LOCAL statement_timeout = '60s';\nSET LOCAL app.allow_notification_rollback = 'true';",
    )
    rejected = False
    try:
        with engine.connect().execution_options(
            isolation_level="AUTOCOMMIT", no_parameters=True
        ) as conn:
            conn.exec_driver_sql(guarded_rb)
    except Exception:
        rejected = True
    if not rejected:
        raise RuntimeError("Populated rollback 010 unexpectedly succeeded!")

    with engine.connect() as conn:
        row_cnt = conn.execute(text("SELECT COUNT(*) FROM app.notification_outbox")).scalar_one()
    if int(row_cnt or 0) <= 0:
        raise RuntimeError("Notification outbox rows missing after populated rollback refusal!")
    print(f"Populated rollback refusal PASS (rows_preserved={row_cnt})")
    return 0


def check_junit_suites(suites: list[str], *, output_path: Path) -> int:
    specs: list[tuple[str, Path]] = []
    for entry in suites:
        name, path_str = entry.split("=", 1)
        specs.append((name, Path(path_str)))
    ok, results, problems = evaluate_junit_reports(specs)
    payload = {
        "ok": ok,
        "problems": problems,
        "suites": [
            {
                "label": s.label,
                "total": s.tests,
                "passed": s.passed,
                "failures": s.failures,
                "errors": s.errors,
                "skipped": s.skipped,
                "ok": s.ok,
            }
            for s in results
        ],
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(json.dumps(payload, indent=2))
    return 0 if ok else 1


def render_phase62_step_summary(
    *,
    stage_pairs: list[tuple[str, str]],
    junit_results: list[JUnitSuiteResult],
    junit_problems: list[str],
) -> str:
    lines = [
        "## Phase 6.2 — Notification Outbox & PostgreSQL 17 Summary",
        "",
        f"- **Generated (UTC)**: `{datetime.now(UTC).strftime('%Y-%m-%d %H:%M:%S UTC')}`",
        "- **Database Target**: Disposable PostgreSQL 17 + pgvector (`nyay_grievance_test`, loopback `127.0.0.1:54331`)",
        "- **Hosted Supabase Connection**: `NONE`",
        "",
        "### Verification Stages",
        "",
        "| Stage | Outcome |",
        "| --- | --- |",
    ]
    for stage_name, outcome in stage_pairs:
        lines.append(f"| {stage_name} | `{outcome}` |")
    lines.extend(
        [
            "",
            "### Pytest Suite Accounting (JUnit XML)",
            "",
            "| Suite | Total | Passed | Failed | Errors | Skipped | Status |",
            "| --- | ---: | ---: | ---: | ---: | ---: | --- |",
        ]
    )
    for res in junit_results:
        status = "PASS" if res.ok else "FAIL"
        lines.append(
            f"| `{res.label}` | {res.tests} | {res.passed} | {res.failures} | {res.errors} | {res.skipped} | **{status}** |"
        )
    if junit_problems:
        lines.extend(["", "#### JUnit Accounting Problems", ""])
        for prob in junit_problems:
            lines.append(f"- `{prob}`")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Phase 6.2 CI PostgreSQL 17 verifier helper")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_pre = sub.add_parser("preflight")
    p_pre.add_argument("--stage", choices=["pre-marker", "post-marker", "phase6-ready"], required=True)

    p_cap = sub.add_parser("capture-fingerprint")
    p_cap.add_argument("--output", type=Path, required=True)
    p_cap.add_argument("--scope", choices=["pre-010", "full"], default="full")

    p_cmp = sub.add_parser("compare-fingerprint")
    p_cmp.add_argument("--baseline", type=Path, required=True)
    p_cmp.add_argument("--label", required=True)
    p_cmp.add_argument("--scope", choices=["pre-010", "full"], default="full")
    p_cmp.add_argument("--result-file", type=Path)

    p_sql = sub.add_parser("verify-sql")
    p_sql.add_argument("--sql-file", type=Path, required=True)
    p_sql.add_argument("--output", type=Path, required=True)

    sub.add_parser("seed-preservation")
    sub.add_parser("rollback-reinstall")
    sub.add_parser("rollback-populated-refusal")

    p_junit = sub.add_parser("check-junit")
    p_junit.add_argument("--suite", action="append", default=[])
    p_junit.add_argument("--output", type=Path, required=True)

    p_sum = sub.add_parser("write-summary")
    p_sum.add_argument("--suite", action="append", default=[])
    p_sum.add_argument("--stage", action="append", default=[])

    args = parser.parse_args(argv)
    if args.cmd == "check-junit":
        return check_junit_suites(args.suite, output_path=args.output)

    if args.cmd == "write-summary":
        specs = [(item.split("=", 1)[0], Path(item.split("=", 1)[1])) for item in args.suite]
        stage_pairs = [tuple(item.split("=", 1)) for item in args.stage]  # type: ignore[misc]
        _, results, problems = evaluate_junit_reports(specs)
        md = render_phase62_step_summary(
            stage_pairs=stage_pairs,
            junit_results=results,
            junit_problems=problems,
        )
        summary_file = os.getenv("GITHUB_STEP_SUMMARY")
        if summary_file:
            Path(summary_file).write_text(md, encoding="utf-8")
        print(md)
        return 0

    env_stage = args.stage if args.cmd == "preflight" else "post-marker"
    engine, info = _get_ci_engine(stage=env_stage)
    try:
        if args.cmd == "preflight":
            print(json.dumps({"ok": True, **info}, indent=2))
            return 0
        if args.cmd == "capture-fingerprint":
            payload = capture_baseline(engine, args.output, scope=args.scope)
            print(json.dumps({"ok": True, "counts": payload["counts"]}, indent=2))
            return 0
        if args.cmd == "compare-fingerprint":
            return compare_baseline(
                engine,
                args.baseline,
                label=args.label,
                scope=args.scope,
                result_file=args.result_file,
            )
        if args.cmd == "verify-sql":
            payload = evaluate_notification_sql_file(engine, args.sql_file)
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            print(json.dumps(payload, indent=2))
            return 0 if bool(payload["overall_ready"]) else 1
        if args.cmd == "seed-preservation":
            seeded = seed_notification_preservation_fixture(engine)
            print(json.dumps({"ok": True, **seeded}, indent=2))
            return 0
        if args.cmd == "rollback-reinstall":
            return rollback_and_reinstall(engine, rollback_sql_path=ROLLBACK_010_PATH)
        if args.cmd == "rollback-populated-refusal":
            return rollback_populated_refusal(engine, rollback_sql_path=ROLLBACK_010_PATH)
    finally:
        engine.dispose()
    return 1


__all__ = [
    "EXPECTED_NOTIFICATION_COLUMN_COUNT",
    "EXPECTED_NOTIFICATION_CONSTRAINT_COUNT",
    "EXPECTED_NOTIFICATION_INDEX_COUNT",
    "check_junit_suites",
    "evaluate_junit_reports",
    "evaluate_notification_sql_file",
    "main",
    "parse_junit_xml",
    "render_phase62_step_summary",
    "rollback_and_reinstall",
    "rollback_populated_refusal",
    "seed_notification_preservation_fixture",
]


if __name__ == "__main__":
    raise SystemExit(main())
