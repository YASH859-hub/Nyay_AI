"""Disposability, preservation, SQL, JUnit, and summary helpers for Phase 5C PostgreSQL CI.

Executes exclusively against validated local/service PostgreSQL 17 test targets.
Never reads credentials files or prints connection URLs, passwords, raw complaint
text, or personal identifiers.
"""

from __future__ import annotations

import argparse
from datetime import UTC, datetime, timedelta
import hashlib
import json
import os
from pathlib import Path
from typing import Any
import uuid

from sqlalchemy import text
from sqlalchemy.engine import Engine

from backend.tests.grievance_feedback_db_support import VERIFICATION_5C_SQL_PATH
from scripts.ci.verify_phase_5a_postgres import (
    CI_CITIZEN_ID,
    CI_STAFF_ID,
    JUnitSuiteResult,
    _sha256_digest,
    evaluate_junit_reports,
    parse_junit_xml,
    validate_ci_environment,
)
from scripts.ci.verify_phase_5b_postgres import (
    CI_SUPERVISOR_ID,
    capture_workflow_ci_fingerprint,
    compare_workflow_ci_fingerprints,
    evaluate_sql_verification_file as _evaluate_sql_file_generic,
    seed_workflow_preservation_fixture,
)

# Synthetic deterministic UUIDs for populated Phase 5C preservation records (confirmed + disputed/multi-cycle)
CI_FB_CONFIRMED_GRIEVANCE_ID = uuid.UUID("5c000000-0000-4000-8000-000000000001")
CI_FB_DISPUTED_GRIEVANCE_ID = uuid.UUID("5c000000-0000-4000-8000-000000000002")


def capture_feedback_ci_fingerprint(engine: Engine) -> dict[str, Any]:
    fp = capture_workflow_ci_fingerprint(engine)
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        extra_counts = {}
        extra_digests = {}
        for table_name, order_col in (
            ("grievance_feedback", "id"),
            ("grievance_reopenings", "id"),
            ("grievance_feedback_requests", "id"),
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
                        f"SELECT id, grievance_id, resolution_id FROM app.{table_name} ORDER BY {order_col}"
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
                      'grievance_feedback',
                      'grievance_reopenings',
                      'grievance_feedback_requests'
                  )
                ORDER BY c.relname
                """
            )
        ).all()
        fp["phase5c_posture"] = _sha256_digest(posture_rows)
        fp["counts"].update(extra_counts)
        fp["digests"].update(extra_digests)
    return fp


def compare_feedback_ci_fingerprints(
    baseline: dict[str, Any],
    current: dict[str, Any],
    *,
    scope: str = "full",
) -> list[str]:
    diffs = compare_workflow_ci_fingerprints(baseline, current, scope=scope)
    if scope == "full":
        for key in (
            "grievance_feedback",
            "grievance_reopenings",
            "grievance_feedback_requests",
        ):
            if key in baseline.get("counts", {}) and current.get("counts", {}).get(key) != baseline["counts"][key]:
                diffs.append(f"row count mismatch for '{key}'")
            if key in baseline.get("digests", {}) and current.get("digests", {}).get(key) != baseline["digests"][key]:
                diffs.append(f"content digest mismatch for '{key}'")
        if baseline.get("phase5c_posture") != current.get("phase5c_posture"):
            diffs.append("phase5c schema/security posture digest changed")
    return diffs


def seed_feedback_preservation_fixture(engine: Engine) -> dict[str, Any]:
    """Seed populated confirmation, dispute, reopening, and multi-cycle preservation records."""
    base_summary = seed_workflow_preservation_fixture(engine)
    t0 = datetime(2026, 4, 2, 11, 0, 0, tzinfo=UTC)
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
        dept_id = reg_cat["responsible_department_id"]
        sup_mem_id = conn.execute(
            text("SELECT id FROM app.department_memberships WHERE user_id = :uid AND department_id = :dept"),
            {"uid": CI_SUPERVISOR_ID, "dept": dept_id},
        ).scalar_one()
        off_mem_id = conn.execute(
            text("SELECT id FROM app.department_memberships WHERE user_id = :uid AND department_id = :dept"),
            {"uid": CI_STAFF_ID, "dept": dept_id},
        ).scalar_one()
        due_dt = t0 + timedelta(hours=24 * int(reg_cat["sla_days"]))

        already = conn.execute(
            text("SELECT 1 FROM app.grievances WHERE id = :gid"),
            {"gid": CI_FB_CONFIRMED_GRIEVANCE_ID},
        ).scalar_one_or_none()
        if already is None:
            # Fixture 1: Confirmed CLOSED -> Explicitly REOPENED -> Cycle 2 RESOLVED (multi-cycle history)
            a1_id = uuid.UUID("5c000000-0000-4000-8000-000000000011")
            r1_id = uuid.UUID("5c000000-0000-4000-8000-000000000021")
            fb1_id = uuid.UUID("5c000000-0000-4000-8000-000000000031")
            ro1_id = uuid.UUID("5c000000-0000-4000-8000-000000000041")
            a2_id = uuid.UUID("5c000000-0000-4000-8000-000000000012")
            r2_id = uuid.UUID("5c000000-0000-4000-8000-000000000022")

            conn.execute(
                text(
                    "INSERT INTO app.grievances ("
                    "id, tracking_number, citizen_id, title, description, original_language, "
                    "category_id, department_id, taluka_name, status, priority, sla_days, sla_due_at, "
                    "is_sensitive, identity_hiding, auto_resolution_allowed, submission_channel, "
                    "submitted_at, created_at, updated_at, version"
                    ") VALUES ("
                    ":gid, 'NYAY-2026-CI5CPRE00001', :cid, 'Preservation feedback grievance 1', "
                    "'Synthetic multi-cycle grievance preservation record.', 'en', :cat, :dept, :tal, "
                    "'IN_PROGRESS', :pri, :sla, :due, false, false, :auto_res, 'WEB', :ts, :ts, :ts, 3)"
                ),
                {
                    "gid": CI_FB_CONFIRMED_GRIEVANCE_ID,
                    "cid": CI_CITIZEN_ID,
                    "cat": reg_cat["category_id"],
                    "dept": dept_id,
                    "tal": taluka,
                    "pri": reg_cat["default_priority"],
                    "sla": int(reg_cat["sla_days"]),
                    "due": due_dt,
                    "auto_res": bool(reg_cat["auto_resolution_allowed"]),
                    "ts": t0,
                },
            )
            conn.execute(
                text(
                    "INSERT INTO app.grievance_events ("
                    "grievance_id, event_type, previous_status, new_status, actor_type, actor_user_id, occurred_at, event_sequence, citizen_visible, metadata"
                    ") VALUES (:gid, 'SUBMITTED', NULL, 'SUBMITTED', 'CITIZEN', :cid, :ts, 1, true, '{}'::jsonb)"
                ),
                {"gid": CI_FB_CONFIRMED_GRIEVANCE_ID, "cid": CI_CITIZEN_ID, "ts": t0},
            )
            conn.execute(
                text(
                    "INSERT INTO app.grievance_assignments ("
                    "id, grievance_id, department_id, officer_membership_id, assigned_by_membership_id, assigned_at, is_active"
                    ") VALUES (:aid, :gid, :dept, :off, :sup, :ts, true)"
                ),
                {
                    "aid": a1_id,
                    "gid": CI_FB_CONFIRMED_GRIEVANCE_ID,
                    "dept": dept_id,
                    "off": off_mem_id,
                    "sup": sup_mem_id,
                    "ts": t0,
                },
            )
            conn.execute(
                text(
                    "INSERT INTO app.grievance_resolutions ("
                    "id, grievance_id, assignment_id, resolved_by_membership_id, department_id, "
                    "resolution_cycle, public_resolution_summary, resolved_at, created_at"
                    ") VALUES ("
                    ":rid, :gid, :aid, :off, :dept, 1, 'Cycle 1 synthetic preservation resolution summary.', :ts, :ts)"
                ),
                {
                    "rid": r1_id,
                    "gid": CI_FB_CONFIRMED_GRIEVANCE_ID,
                    "aid": a1_id,
                    "off": off_mem_id,
                    "dept": dept_id,
                    "ts": t0 + timedelta(minutes=10),
                },
            )
            conn.execute(
                text(
                    "UPDATE app.grievance_assignments "
                    "SET is_active = false, ended_at = :end_ts, ended_by_membership_id = :off, end_reason = 'Resolved by assigned officer' "
                    "WHERE id = :aid"
                ),
                {"aid": a1_id, "end_ts": t0 + timedelta(minutes=10), "off": off_mem_id},
            )
            conn.execute(
                text("UPDATE app.grievances SET status = 'RESOLVED', version = 4 WHERE id = :gid"),
                {"gid": CI_FB_CONFIRMED_GRIEVANCE_ID},
            )
            conn.execute(
                text(
                    "INSERT INTO app.grievance_feedback ("
                    "id, grievance_id, resolution_id, resolution_cycle, citizen_id, decision, "
                    "satisfaction_rating, confirmation_comment, previous_status, resulting_status, resulting_version, created_at"
                    ") VALUES ("
                    ":fbid, :gid, :rid, 1, :cid, 'CONFIRM', 4, 'Preservation confirmation comment.', 'RESOLVED', 'CLOSED', 5, :ts)"
                ),
                {"fbid": fb1_id, "gid": CI_FB_CONFIRMED_GRIEVANCE_ID, "rid": r1_id, "cid": CI_CITIZEN_ID, "ts": t0 + timedelta(minutes=20)},
            )
            conn.execute(
                text("UPDATE app.grievances SET status = 'CLOSED', version = 5 WHERE id = :gid"),
                {"gid": CI_FB_CONFIRMED_GRIEVANCE_ID},
            )
            conn.execute(
                text(
                    "INSERT INTO app.grievance_reopenings ("
                    "id, grievance_id, resolution_id, resolution_cycle, citizen_id, related_feedback_id, "
                    "reopening_source, reopen_reason, previous_status, resulting_status, resulting_version, reopened_at"
                    ") VALUES ("
                    ":roid, :gid, :rid, 1, :cid, :fbid, 'CLOSED_GRIEVANCE_REOPEN', 'Preservation closed reopening recurrence reason.', 'CLOSED', 'REOPENED', 6, :ts)"
                ),
                {"roid": ro1_id, "gid": CI_FB_CONFIRMED_GRIEVANCE_ID, "rid": r1_id, "cid": CI_CITIZEN_ID, "fbid": fb1_id, "ts": t0 + timedelta(minutes=30)},
            )
            conn.execute(
                text(
                    "INSERT INTO app.grievance_assignments ("
                    "id, grievance_id, department_id, officer_membership_id, assigned_by_membership_id, assigned_at, is_active"
                    ") VALUES (:aid, :gid, :dept, :off, :sup, :ts, true)"
                ),
                {
                    "aid": a2_id,
                    "gid": CI_FB_CONFIRMED_GRIEVANCE_ID,
                    "dept": dept_id,
                    "off": off_mem_id,
                    "sup": sup_mem_id,
                    "ts": t0 + timedelta(minutes=40),
                },
            )
            conn.execute(
                text("UPDATE app.grievances SET status = 'IN_PROGRESS', version = 8 WHERE id = :gid"),
                {"gid": CI_FB_CONFIRMED_GRIEVANCE_ID},
            )
            conn.execute(
                text(
                    "INSERT INTO app.grievance_resolutions ("
                    "id, grievance_id, assignment_id, resolved_by_membership_id, department_id, "
                    "resolution_cycle, public_resolution_summary, resolved_at, created_at"
                    ") VALUES ("
                    ":rid, :gid, :aid, :off, :dept, 2, 'Cycle 2 synthetic preservation resolution summary.', :ts, :ts)"
                ),
                {
                    "rid": r2_id,
                    "gid": CI_FB_CONFIRMED_GRIEVANCE_ID,
                    "aid": a2_id,
                    "off": off_mem_id,
                    "dept": dept_id,
                    "ts": t0 + timedelta(minutes=50),
                },
            )
            conn.execute(
                text(
                    "UPDATE app.grievance_assignments "
                    "SET is_active = false, ended_at = :end_ts, ended_by_membership_id = :off, end_reason = 'Resolved by assigned officer' "
                    "WHERE id = :aid"
                ),
                {"aid": a2_id, "end_ts": t0 + timedelta(minutes=50), "off": off_mem_id},
            )
            conn.execute(
                text("UPDATE app.grievances SET status = 'RESOLVED', version = 9 WHERE id = :gid"),
                {"gid": CI_FB_CONFIRMED_GRIEVANCE_ID},
            )
            conn.execute(
                text(
                    "INSERT INTO app.grievance_feedback_requests ("
                    "id, actor_user_id, grievance_id, resolution_id, action_type, idempotency_key, "
                    "request_fingerprint, previous_status, resulting_status, resulting_version, result_reference, created_at"
                    ") VALUES ("
                    ":reqid, :cid, :gid, :rid, 'REOPEN_CLOSED_GRIEVANCE', :ikey, :fp, 'CLOSED', 'REOPENED', 6, :roid, :ts)"
                ),
                {
                    "reqid": uuid.UUID("5c000000-0000-4000-8000-000000000051"),
                    "cid": CI_CITIZEN_ID,
                    "gid": CI_FB_CONFIRMED_GRIEVANCE_ID,
                    "rid": r1_id,
                    "ikey": uuid.UUID("5c000000-0000-4000-8000-000000000061"),
                    "fp": hashlib.sha256(b"ci-5c-preservation-reopen").hexdigest(),
                    "roid": ro1_id,
                    "ts": t0 + timedelta(minutes=30),
                },
            )

        already2 = conn.execute(
            text("SELECT 1 FROM app.grievances WHERE id = :gid"),
            {"gid": CI_FB_DISPUTED_GRIEVANCE_ID},
        ).scalar_one_or_none()
        if already2 is None:
            # Fixture 2: Disputed -> currently REOPENED waiting supervisor assignment
            d_a1 = uuid.UUID("5c000000-0000-4000-8000-000000000111")
            d_r1 = uuid.UUID("5c000000-0000-4000-8000-000000000121")
            d_fb1 = uuid.UUID("5c000000-0000-4000-8000-000000000131")
            d_ro1 = uuid.UUID("5c000000-0000-4000-8000-000000000141")
            conn.execute(
                text(
                    "INSERT INTO app.grievances ("
                    "id, tracking_number, citizen_id, title, description, original_language, "
                    "category_id, department_id, taluka_name, status, priority, sla_days, sla_due_at, "
                    "is_sensitive, identity_hiding, auto_resolution_allowed, submission_channel, "
                    "submitted_at, created_at, updated_at, version"
                    ") VALUES ("
                    ":gid, 'NYAY-2026-CI5CPRE00002', :cid, 'Preservation disputed grievance 2', "
                    "'Synthetic disputed reopened grievance preservation record.', 'en', :cat, :dept, :tal, "
                    "'IN_PROGRESS', :pri, :sla, :due, false, false, :auto_res, 'WEB', :ts, :ts, :ts, 3)"
                ),
                {
                    "gid": CI_FB_DISPUTED_GRIEVANCE_ID,
                    "cid": CI_CITIZEN_ID,
                    "cat": reg_cat["category_id"],
                    "dept": dept_id,
                    "tal": taluka,
                    "pri": reg_cat["default_priority"],
                    "sla": int(reg_cat["sla_days"]),
                    "due": due_dt,
                    "auto_res": bool(reg_cat["auto_resolution_allowed"]),
                    "ts": t0,
                },
            )
            conn.execute(
                text(
                    "INSERT INTO app.grievance_events ("
                    "grievance_id, event_type, previous_status, new_status, actor_type, actor_user_id, occurred_at, event_sequence, citizen_visible, metadata"
                    ") VALUES (:gid, 'SUBMITTED', NULL, 'SUBMITTED', 'CITIZEN', :cid, :ts, 1, true, '{}'::jsonb)"
                ),
                {"gid": CI_FB_DISPUTED_GRIEVANCE_ID, "cid": CI_CITIZEN_ID, "ts": t0},
            )
            conn.execute(
                text(
                    "INSERT INTO app.grievance_assignments ("
                    "id, grievance_id, department_id, officer_membership_id, assigned_by_membership_id, assigned_at, is_active"
                    ") VALUES (:aid, :gid, :dept, :off, :sup, :ts, true)"
                ),
                {
                    "aid": d_a1,
                    "gid": CI_FB_DISPUTED_GRIEVANCE_ID,
                    "dept": dept_id,
                    "off": off_mem_id,
                    "sup": sup_mem_id,
                    "ts": t0,
                },
            )
            conn.execute(
                text(
                    "INSERT INTO app.grievance_resolutions ("
                    "id, grievance_id, assignment_id, resolved_by_membership_id, department_id, "
                    "resolution_cycle, public_resolution_summary, resolved_at, created_at"
                    ") VALUES ("
                    ":rid, :gid, :aid, :off, :dept, 1, 'Disputed cycle 1 preservation resolution summary.', :ts, :ts)"
                ),
                {
                    "rid": d_r1,
                    "gid": CI_FB_DISPUTED_GRIEVANCE_ID,
                    "aid": d_a1,
                    "off": off_mem_id,
                    "dept": dept_id,
                    "ts": t0 + timedelta(minutes=15),
                },
            )
            conn.execute(
                text(
                    "UPDATE app.grievance_assignments "
                    "SET is_active = false, ended_at = :end_ts, ended_by_membership_id = :off, end_reason = 'Resolved by assigned officer' "
                    "WHERE id = :aid"
                ),
                {"aid": d_a1, "end_ts": t0 + timedelta(minutes=15), "off": off_mem_id},
            )
            conn.execute(
                text("UPDATE app.grievances SET status = 'RESOLVED', version = 4 WHERE id = :gid"),
                {"gid": CI_FB_DISPUTED_GRIEVANCE_ID},
            )
            conn.execute(
                text(
                    "INSERT INTO app.grievance_feedback ("
                    "id, grievance_id, resolution_id, resolution_cycle, citizen_id, decision, "
                    "dispute_reason, previous_status, resulting_status, resulting_version, created_at"
                    ") VALUES ("
                    ":fbid, :gid, :rid, 1, :cid, 'DISPUTE', 'Dispute reason for preservation fixture validation.', 'RESOLVED', 'REOPENED', 5, :ts)"
                ),
                {"fbid": d_fb1, "gid": CI_FB_DISPUTED_GRIEVANCE_ID, "rid": d_r1, "cid": CI_CITIZEN_ID, "ts": t0 + timedelta(minutes=25)},
            )
            conn.execute(
                text(
                    "INSERT INTO app.grievance_reopenings ("
                    "id, grievance_id, resolution_id, resolution_cycle, citizen_id, related_feedback_id, "
                    "reopening_source, reopen_reason, previous_status, resulting_status, resulting_version, reopened_at"
                    ") VALUES ("
                    ":roid, :gid, :rid, 1, :cid, :fbid, 'RESOLUTION_DISPUTE', NULL, 'RESOLVED', 'REOPENED', 5, :ts)"
                ),
                {"roid": d_ro1, "gid": CI_FB_DISPUTED_GRIEVANCE_ID, "rid": d_r1, "cid": CI_CITIZEN_ID, "fbid": d_fb1, "ts": t0 + timedelta(minutes=25)},
            )
            conn.execute(
                text("UPDATE app.grievances SET status = 'REOPENED', version = 5 WHERE id = :gid"),
                {"gid": CI_FB_DISPUTED_GRIEVANCE_ID},
            )

    return {
        **base_summary,
        "confirmed_reopened_multi_cycle_grievance": True,
        "disputed_reopened_grievance": True,
    }


def evaluate_phase_5c_sql_file(engine: Engine, sql_path: Path) -> tuple[bool, dict[str, Any], list[str]]:
    if not sql_path.exists():
        return False, {"sql_file": str(sql_path), "errors": ["SQL file does not exist"]}, ["SQL file does not exist"]

    raw_sql = sql_path.read_text(encoding="utf-8")
    errors: list[str] = []
    schema_summary: dict[str, Any] = {}
    integrity_summary: dict[str, Any] = {}
    schema_sets = 0
    integrity_sets = 0

    raw_conn = engine.raw_connection()
    try:
        raw_conn.autocommit = False
        with raw_conn.cursor() as cur:
            cur.execute(raw_sql)
            while True:
                if cur.description is not None:
                    cols = [col.name for col in cur.description]
                    rows = cur.fetchall()
                    if "phase_5c_schema_and_security_ready" in cols:
                        schema_sets += 1
                        if len(rows) == 1:
                            schema_summary = dict(zip(cols, rows[0], strict=True))
                        else:
                            errors.append("Expected 1 row in Phase 5C schema summary result set")
                    if "phase_5c_feedback_integrity_ready" in cols:
                        integrity_sets += 1
                        if len(rows) == 1:
                            integrity_summary = dict(zip(cols, rows[0], strict=True))
                        else:
                            errors.append("Expected 1 row in Phase 5C integrity summary result set")
                if not cur.nextset():
                    break
    except Exception as exc:
        errors.append(f"SQL verification execution failed: {exc.__class__.__name__}")
    finally:
        try:
            raw_conn.rollback()
        except Exception:
            pass
        raw_conn.close()

    if schema_sets != 1:
        errors.append(f"Expected 1 Phase 5C schema summary set, observed {schema_sets}")
    if integrity_sets != 1:
        errors.append(f"Expected 1 Phase 5C integrity summary set, observed {integrity_sets}")

    if schema_summary.get("phase_5c_schema_and_security_ready") is not True:
        errors.append("phase_5c_schema_and_security_ready is not True")
    if integrity_summary.get("phase_5c_feedback_integrity_ready") is not True:
        errors.append("phase_5c_feedback_integrity_ready is not True")

    for zero_field in (
        "bad_columns",
        "invalid_triggers",
        "invalid_functions",
        "missing_roles",
        "rls_disabled_tables",
        "unexpected_policies",
        "exposed_table_privileges",
        "exposed_column_privileges",
    ):
        val = schema_summary.get(zero_field)
        if val is None or int(val) != 0:
            errors.append(f"schema.{zero_field}={val!r}")

    for zero_field in (
        "orphan_feedback",
        "invalid_reopenings",
        "cross_citizen_feedback",
        "duplicate_feedback",
        "duplicate_reopenings",
        "missing_feedback_request_outcomes",
        "missing_reopening_request_outcomes",
        "cross_scope_request_outcomes",
        "mismatched_request_outcomes",
        "dispute_requests_missing_reopening",
        "reopen_requests_invalid_feedback",
        "terminal_with_active_assignment",
        "reopened_with_active_assignment",
        "sla_violations",
    ):
        val = integrity_summary.get(zero_field)
        if val is None or int(val) != 0:
            errors.append(f"integrity.{zero_field}={val!r}")

    summary = {
        "sql_file": sql_path.name,
        "phase_5c_schema_and_security_ready": schema_summary.get("phase_5c_schema_and_security_ready") is True,
        "phase_5c_feedback_integrity_ready": integrity_summary.get("phase_5c_feedback_integrity_ready") is True,
        "valid_fks": int(schema_summary.get("valid_fks") or 0),
        "valid_indexes": int(schema_summary.get("valid_indexes") or 0),
        "valid_checks": int(schema_summary.get("valid_checks") or 0),
        "errors": errors,
    }
    return len(errors) == 0, summary, errors


def verify_phase_5c_sql(engine: Engine, sql_path: Path) -> dict[str, Any]:
    from scripts.verify_grievance_feedback import _run_sql_verification_assertions

    sql_ok, sql_summary, sql_errors = evaluate_phase_5c_sql_file(engine, sql_path)
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        s_ok, i_ok, p_ok, d_ok, py_diag = _run_sql_verification_assertions(conn)
        conn.rollback()

    py_schema_ok = bool(s_ok and i_ok and p_ok)
    py_integrity_ok = bool(d_ok)
    combined_errors = list(sql_errors)
    if not (py_schema_ok and py_integrity_ok) and py_diag:
        combined_errors.append(f"python_verifier:{py_diag}")

    return {
        "sql_file": str(sql_path.name),
        "sql_execution_ok": sql_ok,
        "schema_and_security_ready": bool(
            sql_ok and sql_summary.get("phase_5c_schema_and_security_ready") is True and py_schema_ok
        ),
        "feedback_integrity_ready": bool(
            sql_ok and sql_summary.get("phase_5c_feedback_integrity_ready") is True and py_integrity_ok
        ),
        "python_verification_ok": bool(py_schema_ok and py_integrity_ok),
        "errors": combined_errors,
        "diagnostic": "; ".join(combined_errors) if combined_errors else None,
    }


def _cmd_preflight(args: argparse.Namespace) -> int:
    engine, info = validate_ci_environment(stage=args.stage)
    engine.dispose()
    print(json.dumps(info, sort_keys=True))
    return 0


def _cmd_capture_fingerprint(args: argparse.Namespace) -> int:
    engine, _ = validate_ci_environment(stage="identity-ready")
    try:
        fp = capture_feedback_ci_fingerprint(engine)
    finally:
        engine.dispose()
    Path(args.output).write_text(json.dumps(fp, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return 0


def _cmd_compare_fingerprint(args: argparse.Namespace) -> int:
    baseline = json.loads(Path(args.baseline).read_text(encoding="utf-8"))
    engine, _ = validate_ci_environment(stage="identity-ready")
    try:
        current = capture_feedback_ci_fingerprint(engine)
    finally:
        engine.dispose()
    diffs = compare_feedback_ci_fingerprints(baseline, current, scope=args.scope)
    payload = {"label": args.label, "scope": args.scope, "ok": len(diffs) == 0, "diffs": diffs}
    if args.result_file:
        Path(args.result_file).write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(payload, sort_keys=True))
    return 0 if not diffs else 1


def _cmd_seed_preservation(args: argparse.Namespace) -> int:
    engine, _ = validate_ci_environment(stage="identity-ready")
    try:
        summary = seed_feedback_preservation_fixture(engine)
    finally:
        engine.dispose()
    print(json.dumps(summary, sort_keys=True))
    return 0


def _cmd_verify_sql(args: argparse.Namespace) -> int:
    engine, _ = validate_ci_environment(stage="identity-ready")
    try:
        result = verify_phase_5c_sql(engine, Path(args.sql_file))
    finally:
        engine.dispose()
    if args.output:
        Path(args.output).write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(result, sort_keys=True))
    ok = result["schema_and_security_ready"] and result["feedback_integrity_ready"]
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
    lines = ["## Phase 5C PostgreSQL 17 CI Verification Summary", ""]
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
    parser = argparse.ArgumentParser(description="Phase 5C PostgreSQL 17 CI helper")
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
    p_sql.add_argument("--sql-file", default=str(VERIFICATION_5C_SQL_PATH))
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
