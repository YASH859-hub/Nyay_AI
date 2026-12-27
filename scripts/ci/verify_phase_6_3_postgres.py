"""CI helpers for Phase 6.3 Evidence PostgreSQL 17 & isolated Storage verification."""

from __future__ import annotations

import argparse
from datetime import UTC, datetime, timedelta
import json
import os
from pathlib import Path
import uuid

from sqlalchemy import text
from sqlalchemy.engine import Engine

from backend.app.storage.base import generate_opaque_object_keys
from backend.tests.evidence_db_support import (
    MIGRATION_011_PATH,
    ROLLBACK_011_PATH,
    apply_migration_011,
    collect_phase6_3_table_fingerprints,
    ensure_evidence_runtime_role,
)
from scripts.ci.verify_phase_5a_postgres import (
    CI_CITIZEN_ID,
    evaluate_junit_reports,
    validate_ci_environment,
)
from scripts.ci.verify_phase_6_2_postgres import (
    collect_phase6_2_table_fingerprints,
    seed_notification_preservation_fixture,
)
from scripts.ci.verify_phase_6_postgres import validate_phase6_stage

EXPECTED_EVIDENCE_COLUMN_COUNT = 48
EXPECTED_EVIDENCE_CONSTRAINT_COUNT = 42
EXPECTED_EVIDENCE_INDEX_COUNT = 13

EXPECTED_CRITICAL_INTEGRATION_TESTS: tuple[str, ...] = (
    "test_pg_runtime_role_isolation_and_preflight",
    "test_pg_full_evidence_lifecycle_workflow_dispute_reopen_and_audit",
    "test_pg_retry_quotas_duplicates_and_replay_all_types",
    "test_pg_concurrent_same_key_conflicting_key_dedup_and_quota",
    "test_pg_concurrent_stale_worker_cleanup_and_delete_races",
    "test_pg_inflight_reassignment_deactivation_and_workflow_advancement",
    "test_pg_inflight_citizen_deactivation",
    "test_pg_inflight_officer_deactivation",
    "test_pg_inflight_workflow_advancement",
    "test_pg_stale_worker_failure_after_successful_takeover",
    "test_pg_cleanup_preserves_quarantined_evidence",
    "test_pg_ambiguous_storage_timeout_reconciliation",
    "test_pg_delayed_stale_cleanup_cannot_destroy_replacement_evidence",
    "test_pg_abandoned_ready_evidence_cleanup_and_role_change",
    "test_pg_evidence_privacy_and_authorization_matrix",
)


def _get_ci_engine(*, stage: str = "phase63-ready") -> tuple[Engine, dict[str, object]]:
    require_post = stage != "pre-marker"
    mapped_stage = "identity-ready" if stage == "phase63-ready" else stage
    engine, info = validate_ci_environment(
        require_post_marker=require_post,
        stage=mapped_stage,
    )
    if stage == "phase63-ready":
        try:
            info = validate_phase6_stage(engine, stage="phase6-ready")
            with engine.connect() as conn:
                has_010 = conn.execute(
                    text("SELECT pg_catalog.to_regclass('app.notification_outbox') IS NOT NULL")
                ).scalar_one()
            if not has_010:
                raise RuntimeError("Migration 010 tables missing before Phase 6.3.")
        except Exception:
            engine.dispose()
            raise
    return engine, info


def _collect_all_fingerprints(conn, *, scope: str) -> tuple[dict[str, int], dict[str, str]]:
    counts, digests = collect_phase6_2_table_fingerprints(
        conn,
        include_notifications=True,
    )
    if scope == "full":
        c63, d63 = collect_phase6_3_table_fingerprints(conn)
        counts.update(c63)
        digests.update(d63)
    return counts, digests


def evaluate_evidence_sql_file(engine: Engine, sql_path: Path, json_out: Path) -> int:
    raw_sql = sql_path.read_text(encoding="utf-8")
    if "BEGIN TRANSACTION READ ONLY;" not in raw_sql or "COMMIT;" not in raw_sql:
        raise RuntimeError("Evidence SQL verification file must enforce BEGIN TRANSACTION READ ONLY.")

    raw_conn = engine.raw_connection()
    result_sets: list[list[dict[str, object]]] = []
    try:
        raw_conn.autocommit = True
        with raw_conn.cursor() as cur:
            cur.execute(raw_sql)
            while True:
                if cur.description is not None:
                    cols = [desc[0] for desc in cur.description]
                    rows = [dict(zip(cols, row)) for row in cur.fetchall()]
                    result_sets.append(rows)
                if not cur.nextset():
                    break
    finally:
        raw_conn.close()

    ok = (
        len(result_sets) == 7
        and all(bool(r.get("passed")) for r in result_sets[0])
        and len(result_sets[1]) == EXPECTED_EVIDENCE_COLUMN_COUNT
        and all(bool(r.get("contract_ok")) for r in result_sets[1])
        and len(result_sets[2]) == EXPECTED_EVIDENCE_CONSTRAINT_COUNT
        and all(bool(r.get("constraint_ok")) for r in result_sets[2])
        and len(result_sets[3]) == EXPECTED_EVIDENCE_INDEX_COUNT
        and all(bool(r.get("index_ok")) for r in result_sets[3])
        and len(result_sets[4]) == 4
        and all(bool(r.get("trigger_ok")) for r in result_sets[4])
        and len(result_sets[5]) == 2
        and all(
            bool(r.get("rls_enabled"))
            and int(r.get("client_policy_count") or 0) == 0
            and not bool(r.get("client_has_table_or_col_priv"))
            for r in result_sets[5]
        )
        and int(result_sets[6][0].get("inconsistent_written_flags_count") or 0) == 0
        and int(result_sets[6][0].get("cross_grievance_assignment_count") or 0) == 0
        and int(result_sets[6][0].get("cross_grievance_resolution_count") or 0) == 0
        and int(result_sets[6][0].get("cross_scope_feedback_count") or 0) == 0
        and int(result_sets[6][0].get("cross_scope_reopening_count") or 0) == 0
        and int(result_sets[6][0].get("active_duplicate_count") or 0) == 0
        and int(result_sets[6][0].get("orphan_audit_count") or 0) == 0
    )
    payload = {"ok": ok, "result_set_count": len(result_sets)}
    json_out.parent.mkdir(parents=True, exist_ok=True)
    json_out.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(json.dumps(payload, indent=2))
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Phase 6.3 PostgreSQL CI Helpers")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_pre = sub.add_parser("preflight")
    p_pre.add_argument("--stage", choices=["pre-marker", "post-marker", "phase63-ready"], required=True)

    p_fp = sub.add_parser("capture-fingerprint")
    p_fp.add_argument("--output", type=Path, required=True)
    p_fp.add_argument("--scope", choices=["pre-011", "full"], default="full")

    p_cmp = sub.add_parser("compare-fingerprint")
    p_cmp.add_argument("--baseline", type=Path, required=True)
    p_cmp.add_argument("--label", required=True)
    p_cmp.add_argument("--scope", choices=["pre-011", "full"], default="full")
    p_cmp.add_argument("--result-file", type=Path, default=None)

    sub.add_parser("rollback-reinstall")
    sub.add_parser("seed-preservation")
    sub.add_parser("rollback-populated-refusal")

    p_sql = sub.add_parser("verify-sql")
    p_sql.add_argument("--sql-file", type=Path, required=True)
    p_sql.add_argument("--output", type=Path, required=True)

    p_j = sub.add_parser("check-junit")
    p_j.add_argument("--suite", action="append", default=[])
    p_j.add_argument("--output", type=Path, required=True)

    p_sum = sub.add_parser("write-summary")
    p_sum.add_argument("--suite", action="append", default=[])
    p_sum.add_argument("--stage", action="append", default=[])

    args = parser.parse_args(argv)

    if args.cmd == "check-junit":
        import xml.etree.ElementTree as ET

        specs = [(s.split("=", 1)[0], Path(s.split("=", 1)[1])) for s in args.suite]
        ok, results, problems = evaluate_junit_reports(specs)
        # Enforce non-empty suites, zero skips, and critical integration test presence
        for label, xml_path in specs:
            if not xml_path.exists():
                continue
            try:
                root = ET.parse(xml_path).getroot()
                cases = {
                    str(tc.attrib.get("name", "")).split("[", 1)[0]
                    for tc in root.iter("testcase")
                }
            except Exception as exc:
                ok = False
                problems.append(f"{label}: failed XML testcase inspection ({exc})")
                continue
            if not cases:
                ok = False
                problems.append(f"{label}: suite contains zero testcases")
            if label == "test_evidence_integration":
                missing = [t for t in EXPECTED_CRITICAL_INTEGRATION_TESTS if t not in cases]
                if missing:
                    ok = False
                    problems.append(
                        f"{label}: missing critical tests: {', '.join(missing)}"
                    )
        for item in results:
            if item.tests <= 0:
                ok = False
                problems.append(f"{item.label}: tests count is 0")
            if item.skipped > 0:
                ok = False
                problems.append(f"{item.label}: unexpected skipped={item.skipped}")
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            json.dumps(
                {"ok": ok, "suites": [r.__dict__ for r in results], "problems": problems},
                indent=2,
            ),
            encoding="utf-8",
        )
        return 0 if ok else 1

    if args.cmd == "write-summary":
        specs = [(s.split("=", 1)[0], Path(s.split("=", 1)[1])) for s in args.suite]
        _, results, problems = evaluate_junit_reports(specs)
        lines = [
            "## Phase 6.3 — Evidence Storage & PostgreSQL 17 Summary",
            "",
            "| Stage | Outcome |",
            "| --- | --- |",
        ]
        for st in args.stage:
            k, v = st.split("=", 1)
            lines.append(f"| {k} | {v} |")
        lines.extend(
            [
                "",
                "### Pytest Suite Accounting",
                "",
                "| Suite | Total | Passed | Failed | Errors | Skipped |",
                "| --- | ---: | ---: | ---: | ---: | ---: |",
            ]
        )
        for item in results:
            lines.append(
                f"| {item.label} | {item.tests} | {item.passed} | {item.failures} | {item.errors} | {item.skipped} |"
            )
        if problems:
            lines.extend(["", "### Problems", *[f"- {p}" for p in problems]])
        summary_path = os.getenv("GITHUB_STEP_SUMMARY", "").strip()
        md = "\n".join(lines) + "\n"
        if summary_path:
            Path(summary_path).write_text(md, encoding="utf-8")
        else:
            print(md)
        return 0

    env_stage = args.stage if args.cmd == "preflight" else "post-marker"
    engine, info = _get_ci_engine(stage=env_stage)
    try:
        if args.cmd == "preflight":
            print(json.dumps({"ok": True, **info}, indent=2))
            return 0

        if args.cmd == "capture-fingerprint":
            with engine.connect() as conn:
                counts, digests = _collect_all_fingerprints(conn, scope=args.scope)
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(
                json.dumps({"counts": counts, "digests": digests}, indent=2),
                encoding="utf-8",
            )
            return 0

        if args.cmd == "compare-fingerprint":
            expected = json.loads(args.baseline.read_text(encoding="utf-8"))
            with engine.connect() as conn:
                counts, digests = _collect_all_fingerprints(conn, scope=args.scope)
            diffs = [
                k
                for k in expected["counts"]
                if expected["counts"][k] != counts.get(k) or expected["digests"][k] != digests.get(k)
            ]
            ok = len(diffs) == 0
            out = {"label": args.label, "ok": ok, "diffs": diffs}
            if args.result_file:
                args.result_file.parent.mkdir(parents=True, exist_ok=True)
                args.result_file.write_text(json.dumps(out, indent=2), encoding="utf-8")
            print(json.dumps(out, indent=2))
            return 0 if ok else 1

        if args.cmd == "rollback-reinstall":
            rb_sql = ROLLBACK_011_PATH.read_text(encoding="utf-8")
            denied = False
            try:
                with engine.connect().execution_options(isolation_level="AUTOCOMMIT", no_parameters=True) as conn:
                    conn.exec_driver_sql(rb_sql)
            except Exception:
                denied = True
            if not denied:
                raise RuntimeError("Unguarded rollback 011 unexpectedly succeeded!")
            guarded_rb = rb_sql.replace(
                "SET LOCAL statement_timeout = '60s';",
                "SET LOCAL statement_timeout = '60s';\nSET LOCAL app.allow_evidence_rollback = 'true';",
            )
            with engine.connect().execution_options(isolation_level="AUTOCOMMIT", no_parameters=True) as conn:
                conn.exec_driver_sql(guarded_rb)
            apply_migration_011(engine)
            print("Empty rollback-reinstall PASS")
            return 0

        if args.cmd == "seed-preservation":
            summary = seed_notification_preservation_fixture(engine)
            ensure_evidence_runtime_role(engine)
            now = datetime.now(UTC)
            with engine.begin() as conn:
                existing_grv = conn.execute(
                    text("SELECT id FROM app.grievances WHERE tracking_number = 'NYAY-2026-CI63PRES0001'")
                ).scalar_one_or_none()
                if existing_grv is None:
                    grv_id = uuid.uuid4()
                    att_id = uuid.uuid4()
                    img_k, thm_k = generate_opaque_object_keys(att_id)
                    conn.execute(
                        text(
                            "INSERT INTO app.grievances ("
                            "id, tracking_number, citizen_id, title, description, original_language, "
                            "category_id, department_id, taluka_name, status, priority, sla_days, sla_due_at, "
                            "is_sensitive, identity_hiding, auto_resolution_allowed, submission_channel, "
                            "submitted_at, created_at, updated_at, version"
                            ") VALUES ("
                            ":gid, 'NYAY-2026-CI63PRES0001', :cid, 'Phase 6.3 Preservation Evidence Case', "
                            "'Preservation grievance used for Migration 011 reapply and rollback guard.', "
                            "'en', 'C001', 'D001', 'Hadgaon', 'SUBMITTED', 'HIGH', 5, :due, false, false, true, 'WEB', :sub, :sub, :sub, 1)"
                        ),
                        {"gid": grv_id, "cid": CI_CITIZEN_ID, "sub": now, "due": now + timedelta(days=5)},
                    )
                    conn.execute(
                        text(
                            "INSERT INTO app.grievance_attachments ("
                            "id, grievance_id, uploaded_by, evidence_type, storage_bucket, storage_object_key, "
                            "thumbnail_object_key, source_mime_type, source_size_bytes, source_sha256, "
                            "mime_type, file_size_bytes, thumbnail_size_bytes, width, height, thumbnail_width, thumbnail_height, "
                            "content_sha256, thumbnail_sha256, upload_status, request_fingerprint, "
                            "storage_object_written, thumbnail_object_written, pending_expires_at, finalized_at, created_at, updated_at"
                            ") VALUES ("
                            ":aid, :gid, :uid, 'CITIZEN_INITIAL', 'grievance-evidence', :ik, :tk, "
                            "'image/jpeg', 2000, :h1, 'image/webp', 1200, 350, 800, 600, 480, 360, :h2, :h3, "
                            "'LINKED', :fp, true, true, :exp, :sub, :sub, :sub)"
                        ),
                        {
                            "aid": att_id,
                            "gid": grv_id,
                            "uid": CI_CITIZEN_ID,
                            "ik": img_k,
                            "tk": thm_k,
                            "h1": "1" * 64,
                            "h2": "2" * 64,
                            "h3": "3" * 64,
                            "fp": "4" * 64,
                            "exp": now + timedelta(minutes=30),
                            "sub": now,
                        },
                    )
                    conn.execute(
                        text(
                            "INSERT INTO app.grievance_attachment_audit ("
                            "attachment_id, grievance_id, event_type, actor_user_id, actor_role, detail_code, occurred_at"
                            ") VALUES (:aid, :gid, 'EVIDENCE_LINKED', :uid, 'CITIZEN', 'PRESERVATION_SEED', :sub)"
                        ),
                        {"aid": att_id, "gid": grv_id, "uid": CI_CITIZEN_ID, "sub": now},
                    )
                else:
                    att_id = conn.execute(
                        text("SELECT id FROM app.grievance_attachments WHERE grievance_id = :gid ORDER BY created_at LIMIT 1"),
                        {"gid": existing_grv},
                    ).scalar_one()
            print(json.dumps({"ok": True, **summary, "phase6_3_sentinel": str(att_id)}, indent=2))
            return 0

        if args.cmd == "rollback-populated-refusal":
            rb_sql = ROLLBACK_011_PATH.read_text(encoding="utf-8")
            guarded_rb = rb_sql.replace(
                "SET LOCAL statement_timeout = '60s';",
                "SET LOCAL statement_timeout = '60s';\nSET LOCAL app.allow_evidence_rollback = 'true';",
            )
            refused = False
            try:
                with engine.connect().execution_options(isolation_level="AUTOCOMMIT", no_parameters=True) as conn:
                    conn.exec_driver_sql(guarded_rb)
            except Exception:
                refused = True
            if not refused:
                raise RuntimeError("Populated rollback unexpectedly succeeded!")
            print("Populated rollback refused OK")
            return 0

        if args.cmd == "verify-sql":
            return evaluate_evidence_sql_file(engine, args.sql_file, args.output)

        return 1
    finally:
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
