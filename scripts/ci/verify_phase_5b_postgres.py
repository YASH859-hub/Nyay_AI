"""Disposability, preservation, SQL, JUnit, and summary helpers for Phase 5B PostgreSQL CI.

Executes exclusively against validated local/service PostgreSQL 17 test targets.
Never reads credentials files or prints connection URLs, passwords, raw complaint
text, or personal identifiers.
"""

from __future__ import annotations

import argparse
from datetime import UTC, datetime
import json
import os
from pathlib import Path
import sys
from typing import Any
import uuid

from sqlalchemy import text
from sqlalchemy.engine import Engine

from backend.tests.grievance_workflow_db_support import VERIFICATION_5B_SQL_PATH
from scripts.ci.verify_phase_5a_postgres import (
    CI_CITIZEN_ID,
    CI_MEMBERSHIP_ID,
    CI_STAFF_ID,
    JUnitSuiteResult,
    _sha256_digest,
    capture_fingerprint as capture_5a_fingerprint,
    compare_fingerprints as compare_5a_fingerprints,
    evaluate_junit_reports,
    parse_junit_xml,
    seed_preservation_fixture as seed_5a_preservation,
    validate_ci_environment,
)

CI_SUPERVISOR_ID = uuid.UUID("5b000000-0000-4000-8000-000000000001")
CI_SUPERVISOR_MEMBERSHIP_ID = uuid.UUID("5b000000-0000-4000-8000-000000000002")
CI_WORKFLOW_GRIEVANCE_ID = uuid.UUID("5b000000-0000-4000-8000-000000000011")
CI_WORKFLOW_EVENT_SUBMIT_ID = uuid.UUID("5b000000-0000-4000-8000-000000000021")
CI_WORKFLOW_EVENT_ASSIGN_ID = uuid.UUID("5b000000-0000-4000-8000-000000000022")
CI_WORKFLOW_ASSIGNMENT_ID = uuid.UUID("5b000000-0000-4000-8000-000000000031")
CI_WORKFLOW_AUDIT_ID = uuid.UUID("5b000000-0000-4000-8000-000000000041")
CI_WORKFLOW_REQUEST_ID = uuid.UUID("5b000000-0000-4000-8000-000000000051")
CI_WORKFLOW_IDEMPOTENCY_KEY = uuid.UUID("5b000000-0000-4000-8000-000000000061")


def capture_workflow_ci_fingerprint(engine: Engine) -> dict[str, Any]:
    fp = capture_5a_fingerprint(engine)
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        extra_counts = {}
        extra_digests = {}
        for table_name, order_col in (
            ("grievance_assignments", "id"),
            ("grievance_resolutions", "id"),
            ("grievance_workflow_audit", "id"),
            ("grievance_workflow_requests", "id"),
        ):
            present = bool(
                conn.execute(
                    text("SELECT pg_catalog.to_regclass(:t) IS NOT NULL"),
                    {"t": f"app.{table_name}"},
                ).scalar_one()
            )
            if present:
                rows = conn.execute(
                    text(
                        f"SELECT id, grievance_id FROM app.{table_name} ORDER BY {order_col}"
                    )
                ).all()
                extra_counts[table_name] = len(rows)
                extra_digests[table_name] = _sha256_digest(rows)
            else:
                extra_counts[table_name] = -1
                extra_digests[table_name] = ""

        posture_rows = conn.execute(
            text(
                """
                SELECT c.relname, c.relrowsecurity,
                       (SELECT COUNT(*) FROM pg_catalog.pg_constraint con WHERE con.conrelid = c.oid) AS con_cnt,
                       (SELECT COUNT(*) FROM pg_catalog.pg_trigger t WHERE t.tgrelid = c.oid AND NOT t.tgisinternal) AS trig_cnt
                FROM pg_catalog.pg_class c
                JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'app'
                  AND c.relname IN (
                      'grievance_assignments',
                      'grievance_resolutions',
                      'grievance_workflow_audit',
                      'grievance_workflow_requests'
                  )
                ORDER BY c.relname
                """
            )
        ).all()
        fp["phase5b_posture"] = _sha256_digest(posture_rows)
        fp["counts"].update(extra_counts)
        fp["digests"].update(extra_digests)
    return fp


def compare_workflow_ci_fingerprints(
    baseline: dict[str, Any],
    current: dict[str, Any],
    *,
    scope: str = "full",
) -> list[str]:
    diffs = compare_5a_fingerprints(baseline, current, scope=scope)
    if scope == "full":
        for key in (
            "grievance_assignments",
            "grievance_resolutions",
            "grievance_workflow_audit",
            "grievance_workflow_requests",
        ):
            if key in baseline.get("counts", {}) and current.get("counts", {}).get(key) != baseline["counts"][key]:
                diffs.append(f"row count mismatch for '{key}'")
            if key in baseline.get("digests", {}) and current.get("digests", {}).get(key) != baseline["digests"][key]:
                diffs.append(f"content digest mismatch for '{key}'")
        if baseline.get("phase5b_posture") != current.get("phase5b_posture"):
            diffs.append("phase5b schema/security posture digest changed")
    return diffs


def seed_workflow_preservation_fixture(engine: Engine) -> dict[str, Any]:
    seed_5a_preservation(engine)
    now = datetime(2026, 4, 2, 10, 0, 0, tzinfo=UTC)
    with engine.begin() as conn:
        taluka = conn.execute(text("SELECT name FROM app.talukas ORDER BY name LIMIT 1")).scalar_one()
        reg_cat = conn.execute(
            text(
                "SELECT category_id, responsible_department_id, sla_days, default_priority, auto_resolution_allowed "
                "FROM app.grievance_category_master "
                "WHERE sensitive IS FALSE AND identity_hiding IS FALSE "
                "ORDER BY category_id LIMIT 1"
            )
        ).mappings().one()

        conn.execute(
            text(
                "INSERT INTO auth.users (id, email) VALUES (:id, :email) ON CONFLICT (id) DO NOTHING"
            ),
            {"id": CI_SUPERVISOR_ID, "email": "ci-supervisor-preservation@example.invalid"},
        )
        conn.execute(
            text(
                "UPDATE app.profiles SET display_name = 'CI Preservation Supervisor', "
                "preferred_language = 'en', taluka_name = :taluka, platform_role = 'STAFF', is_active = true "
                "WHERE id = :uid"
            ),
            {"uid": CI_SUPERVISOR_ID, "taluka": taluka},
        )
        conn.execute(
            text(
                "INSERT INTO app.department_memberships (id, user_id, department_id, department_role, is_active) "
                "VALUES (:mid, :uid, :dept, 'SUPERVISOR', true) "
                "ON CONFLICT (user_id, department_id) DO NOTHING"
            ),
            {
                "mid": CI_SUPERVISOR_MEMBERSHIP_ID,
                "uid": CI_SUPERVISOR_ID,
                "dept": reg_cat["responsible_department_id"],
            },
        )
        sup_mem_id = conn.execute(
            text(
                "SELECT id FROM app.department_memberships WHERE user_id = :uid AND department_id = :dept"
            ),
            {"uid": CI_SUPERVISOR_ID, "dept": reg_cat["responsible_department_id"]},
        ).scalar_one()
        off_mem_id = conn.execute(
            text(
                "SELECT id FROM app.department_memberships WHERE user_id = :uid AND department_id = :dept"
            ),
            {"uid": CI_STAFF_ID, "dept": reg_cat["responsible_department_id"]},
        ).scalar_one()

        conn.execute(
            text(
                """
                INSERT INTO app.grievances (
                    id, tracking_number, citizen_id, title, description, original_language,
                    category_id, department_id, taluka_name, status, priority, sla_days,
                    sla_due_at, is_sensitive, identity_hiding, auto_resolution_allowed,
                    submission_channel, submitted_at, created_at, updated_at, version
                ) VALUES (
                    :gid, 'NYAY-2026-CI5BPRES0001', :cid,
                    'Synthetic CI Workflow Preservation Case',
                    'Non-sensitive synthetic preservation fixture assigned in CI.',
                    'en', :cat_id, :dept_id, :taluka, 'ASSIGNED', :priority,
                    :sla_days, :sla_due_at, false, false, :auto_res,
                    'WEB', :ts, :ts, :ts, 2
                ) ON CONFLICT (id) DO NOTHING
                """
            ),
            {
                "gid": CI_WORKFLOW_GRIEVANCE_ID,
                "cid": CI_CITIZEN_ID,
                "cat_id": reg_cat["category_id"],
                "dept_id": reg_cat["responsible_department_id"],
                "taluka": taluka,
                "priority": reg_cat["default_priority"],
                "sla_days": reg_cat["sla_days"],
                "sla_due_at": datetime.fromtimestamp(
                    now.timestamp() + reg_cat["sla_days"] * 86400, tz=UTC
                ),
                "auto_res": reg_cat["auto_resolution_allowed"],
                "ts": now,
            },
        )
        conn.execute(
            text(
                """
                INSERT INTO app.grievance_events (
                    id, grievance_id, event_type, previous_status, new_status,
                    actor_type, actor_user_id, occurred_at, event_sequence,
                    citizen_visible, metadata
                ) VALUES (
                    :eid, :gid, 'SUBMITTED', NULL, 'SUBMITTED',
                    'CITIZEN', :cid, :ts, 1, true, '{}'::jsonb
                ) ON CONFLICT (id) DO NOTHING
                """
            ),
            {"eid": CI_WORKFLOW_EVENT_SUBMIT_ID, "gid": CI_WORKFLOW_GRIEVANCE_ID, "cid": CI_CITIZEN_ID, "ts": now},
        )
        conn.execute(
            text(
                """
                INSERT INTO app.grievance_assignments (
                    id, grievance_id, department_id, officer_membership_id,
                    assigned_by_membership_id, officer_role_snapshot,
                    assigned_by_role_snapshot, assigned_at, assignment_reason,
                    is_active, created_at, updated_at
                ) VALUES (
                    :aid, :gid, :dept, :off_mid, :sup_mid, 'OFFICER',
                    'SUPERVISOR', :ts, 'CI preservation assignment',
                    true, :ts, :ts
                ) ON CONFLICT (id) DO NOTHING
                """
            ),
            {
                "aid": CI_WORKFLOW_ASSIGNMENT_ID,
                "gid": CI_WORKFLOW_GRIEVANCE_ID,
                "dept": reg_cat["responsible_department_id"],
                "off_mid": off_mem_id,
                "sup_mid": sup_mem_id,
                "ts": now,
            },
        )
        conn.execute(
            text(
                """
                INSERT INTO app.grievance_events (
                    id, grievance_id, event_type, previous_status, new_status,
                    actor_type, actor_user_id, occurred_at, event_sequence,
                    citizen_visible, metadata
                ) VALUES (
                    :eid, :gid, 'ASSIGNED', 'SUBMITTED', 'ASSIGNED',
                    'STAFF', :sup_uid, :ts, 2, true, jsonb_build_object('department_id', CAST(:dept AS text))
                ) ON CONFLICT (id) DO NOTHING
                """
            ),
            {
                "eid": CI_WORKFLOW_EVENT_ASSIGN_ID,
                "gid": CI_WORKFLOW_GRIEVANCE_ID,
                "sup_uid": CI_SUPERVISOR_ID,
                "dept": reg_cat["responsible_department_id"],
                "ts": now,
            },
        )
        conn.execute(
            text(
                """
                INSERT INTO app.grievance_workflow_audit (
                    id, grievance_id, assignment_id, action_type, previous_status,
                    new_status, actor_membership_id, actor_role_snapshot, department_id,
                    target_officer_membership_id, internal_reason, grievance_version, occurred_at
                ) VALUES (
                    :auid, :gid, :aid, 'ASSIGN', 'SUBMITTED', 'ASSIGNED',
                    :sup_mid, 'SUPERVISOR', :dept, :off_mid, 'CI preservation assignment',
                    2, :ts
                ) ON CONFLICT (id) DO NOTHING
                """
            ),
            {
                "auid": CI_WORKFLOW_AUDIT_ID,
                "gid": CI_WORKFLOW_GRIEVANCE_ID,
                "aid": CI_WORKFLOW_ASSIGNMENT_ID,
                "sup_mid": sup_mem_id,
                "dept": reg_cat["responsible_department_id"],
                "off_mid": off_mem_id,
                "ts": now,
            },
        )
        conn.execute(
            text(
                """
                INSERT INTO app.grievance_workflow_requests (
                    id, actor_user_id, grievance_id, action_type, idempotency_key,
                    request_fingerprint, resulting_version, result_status, result_reference, created_at
                ) VALUES (
                    :rid, :sup_uid, :gid, 'ASSIGN', :ik,
                    repeat('a', 64), 2, 'ASSIGNED', :aid, :ts
                ) ON CONFLICT (id) DO NOTHING
                """
            ),
            {
                "rid": CI_WORKFLOW_REQUEST_ID,
                "sup_uid": CI_SUPERVISOR_ID,
                "gid": CI_WORKFLOW_GRIEVANCE_ID,
                "ik": CI_WORKFLOW_IDEMPOTENCY_KEY,
                "aid": CI_WORKFLOW_ASSIGNMENT_ID,
                "ts": now,
            },
        )
    return {"workflow_grievance_id": str(CI_WORKFLOW_GRIEVANCE_ID)}


def verify_phase_5b_sql(engine: Engine, sql_path: Path) -> dict[str, Any]:
    from scripts.verify_grievance_workflow import _run_sql_verification_assertions

    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        s_ok, i_ok, p_ok, d_ok, diag = _run_sql_verification_assertions(conn)
        conn.rollback()

    return {
        "sql_file": str(sql_path.name),
        "schema_and_security_ready": bool(s_ok and i_ok and p_ok),
        "workflow_integrity_ready": bool(d_ok),
        "diagnostic": diag,
    }


def _cmd_preflight(args: argparse.Namespace) -> int:
    engine, info = validate_ci_environment(stage=args.stage)
    engine.dispose()
    print(json.dumps(info, sort_keys=True))
    return 0


def _cmd_capture_fingerprint(args: argparse.Namespace) -> int:
    engine, _ = validate_ci_environment(stage="identity-ready")
    try:
        fp = capture_workflow_ci_fingerprint(engine)
    finally:
        engine.dispose()
    Path(args.output).write_text(json.dumps(fp, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return 0


def _cmd_compare_fingerprint(args: argparse.Namespace) -> int:
    baseline = json.loads(Path(args.baseline).read_text(encoding="utf-8"))
    engine, _ = validate_ci_environment(stage="identity-ready")
    try:
        current = capture_workflow_ci_fingerprint(engine)
    finally:
        engine.dispose()
    diffs = compare_workflow_ci_fingerprints(baseline, current, scope=args.scope)
    payload = {"label": args.label, "scope": args.scope, "ok": len(diffs) == 0, "diffs": diffs}
    if args.result_file:
        Path(args.result_file).write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(payload, sort_keys=True))
    return 0 if not diffs else 1


def _cmd_seed_preservation(args: argparse.Namespace) -> int:
    engine, _ = validate_ci_environment(stage="identity-ready")
    try:
        summary = seed_workflow_preservation_fixture(engine)
    finally:
        engine.dispose()
    print(json.dumps(summary, sort_keys=True))
    return 0


def _cmd_verify_sql(args: argparse.Namespace) -> int:
    engine, _ = validate_ci_environment(stage="identity-ready")
    try:
        result = verify_phase_5b_sql(engine, Path(args.sql_file))
    finally:
        engine.dispose()
    if args.output:
        Path(args.output).write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(result, sort_keys=True))
    ok = result["schema_and_security_ready"] and result["workflow_integrity_ready"]
    return 0 if ok else 1


def _cmd_check_junit(args: argparse.Namespace) -> int:
    suites = []
    for raw in args.suite:
        label, path_str = raw.split("=", 1)
        suites.append((label.strip(), Path(path_str.strip())))
    ok, results, problems = evaluate_junit_reports(suites)
    payload = {
        "ok": ok,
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
        "problems": problems,
    }
    if args.output:
        Path(args.output).write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(payload, sort_keys=True))
    return 0 if ok else 1


def _cmd_write_summary(args: argparse.Namespace) -> int:
    lines = ["## Phase 5B PostgreSQL 17 CI Verification Summary", ""]
    if args.stage:
        lines.extend(["### Stage Results", "", "| Stage | Outcome |", "| --- | --- |"])
        for raw_stage in args.stage:
            name, outcome = raw_stage.split("=", 1)
            lines.append(f"| {name.strip()} | {outcome.strip().upper()} |")
        lines.append("")
    if args.suite:
        lines.extend(["### PostgreSQL Test Suites", "", "| Suite | Tests | Passed | Failures | Errors | Skipped |", "| --- | ---: | ---: | ---: | ---: | ---: |"])
        for raw in args.suite:
            label, path_str = raw.split("=", 1)
            p = Path(path_str.strip())
            r = parse_junit_xml(label.strip(), p) if p.exists() else JUnitSuiteResult(label.strip(), "__NOT_RUN__", 0, 0, 0, 0)
            lines.append(f"| `{r.label}` | {r.tests} | {r.passed} | {r.failures} | {r.errors} | {r.skipped} |")
        lines.append("")

    markdown = "\n".join(lines)
    summary_target = args.output or os.getenv("GITHUB_STEP_SUMMARY", "")
    if summary_target:
        with Path(summary_target).open("a", encoding="utf-8") as fh:
            fh.write(markdown + "\n")
    else:
        print(markdown)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Phase 5B PostgreSQL 17 CI helper")
    sub = parser.add_subparsers(dest="command", required=True)

    p_pre = sub.add_parser("preflight")
    p_pre.add_argument("--stage", choices=("pre-marker", "post-marker", "identity-ready"), default="post-marker")
    p_pre.set_defaults(func=_cmd_preflight)

    p_cap = sub.add_parser("capture-fingerprint")
    p_cap.add_argument("--output", required=True)
    p_cap.set_defaults(func=_cmd_capture_fingerprint)

    p_cmp = sub.add_parser("compare-fingerprint")
    p_cmp.add_argument("--baseline", required=True)
    p_cmp.add_argument("--label", required=True)
    p_cmp.add_argument("--scope", choices=("shared", "full"), default="full")
    p_cmp.add_argument("--result-file", default="")
    p_cmp.set_defaults(func=_cmd_compare_fingerprint)

    p_seed = sub.add_parser("seed-preservation")
    p_seed.set_defaults(func=_cmd_seed_preservation)

    p_sql = sub.add_parser("verify-sql")
    p_sql.add_argument("--sql-file", default=str(VERIFICATION_5B_SQL_PATH))
    p_sql.add_argument("--output", default="")
    p_sql.set_defaults(func=_cmd_verify_sql)

    p_jun = sub.add_parser("check-junit")
    p_jun.add_argument("--suite", action="append", required=True)
    p_jun.add_argument("--output", default="")
    p_jun.set_defaults(func=_cmd_check_junit)

    p_sum = sub.add_parser("write-summary")
    p_sum.add_argument("--suite", action="append", default=[])
    p_sum.add_argument("--stage", action="append", default=[])
    p_sum.add_argument("--output", default="")
    p_sum.set_defaults(func=_cmd_write_summary)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
