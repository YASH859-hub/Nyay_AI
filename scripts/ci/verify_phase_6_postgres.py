"""CI helpers for Phase 6 PostgreSQL 17 AI orchestration and checkpoint integration."""

from __future__ import annotations

import argparse
from datetime import UTC, datetime, timedelta
import json
import os
from pathlib import Path
from typing import Any
import uuid

from sqlalchemy import text
from sqlalchemy.engine import Engine

from backend.app.schemas.embedding import (
    DEFAULT_EMBEDDING_DIMENSION,
    DEFAULT_EMBEDDING_MODEL,
    DEFAULT_PREPROCESSING_VERSION,
    build_canonical_passage,
    compute_content_hash,
)
from backend.tests.ai_checkpoint_db_support import (
    LEAST_PRIVILEGED_RUNTIME_ROLE,
    VERIFICATION_6_SQL_PATH,
    collect_phase6_table_fingerprints,
    ensure_least_privileged_runtime_role,
)
from scripts.ci.verify_phase_5a_postgres import (
    CI_CITIZEN_ID,
    JUnitSuiteResult,
    _sha256_digest,
    evaluate_junit_reports,
    validate_ci_environment,
    validate_stage_on_connection,
)
from scripts.ci.verify_phase_5c_postgres import (
    capture_feedback_ci_fingerprint,
    compare_feedback_ci_fingerprints,
    seed_feedback_preservation_fixture,
)
from scripts.verify_ai_checkpoints import EXPECTED_COLUMNS, EXPECTED_INDEXES

CI_PHASE6_SENTINEL_THREAD_ID = "ci-phase6-sentinel-thread-0001"
CI_PHASE6_SENTINEL_CHECKPOINT_ID = "1f000000-0000-6000-8000-000000000001"
CI_PHASE6_ACTIVE_GRV_1 = uuid.UUID("6a000000-0000-4000-8000-000000000001")
CI_PHASE6_ACTIVE_GRV_2 = uuid.UUID("6a000000-0000-4000-8000-000000000002")


def validate_phase6_stage(engine: Engine, *, stage: str) -> dict[str, Any]:
    with engine.connect() as conn:
        if stage == "phase6-ready":
            info = validate_stage_on_connection(conn, stage="identity-ready")
            pgv = conn.execute(
                text(
                    "SELECT n.nspname "
                    "FROM pg_catalog.pg_extension e "
                    "JOIN pg_catalog.pg_namespace n ON n.oid = e.extnamespace "
                    "WHERE e.extname = 'vector'"
                )
            ).scalar_one_or_none()
            if not pgv:
                raise RuntimeError("pgvector extension must be installed for Phase 6 CI.")
            required = (
                "app.grievance_history_embeddings",
                "app.grievances",
                "app.grievance_assignments",
                "app.grievance_resolutions",
                "app.grievance_feedback",
                "app.grievance_reopenings",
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
                raise RuntimeError(f"Missing Phase 6 prerequisite tables: {', '.join(missing)}")
            info["stage"] = "phase6-ready"
            info["pgvector_schema"] = str(pgv)
            return info
        return validate_stage_on_connection(conn, stage=stage)


def capture_phase6_ci_fingerprint(engine: Engine) -> dict[str, Any]:
    fp = capture_feedback_ci_fingerprint(engine)
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        extra_counts, extra_digests = collect_phase6_table_fingerprints(conn)
        posture_rows = conn.execute(
            text(
                "SELECT c.relname, c.relrowsecurity, "
                "(SELECT COUNT(*) FROM pg_catalog.pg_constraint con WHERE con.conrelid = c.oid AND con.contype = 'p') AS pk_cnt, "
                "(SELECT COUNT(*) FROM pg_catalog.pg_index i WHERE i.indrelid = c.oid AND i.indisvalid) AS idx_cnt "
                "FROM pg_catalog.pg_class c "
                "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = 'app' "
                "  AND c.relname IN ('checkpoint_migrations', 'checkpoints', 'checkpoint_blobs', 'checkpoint_writes') "
                "ORDER BY c.relname"
            )
        ).all()
        conn.rollback()
        fp["phase6_posture"] = _sha256_digest(posture_rows)
        fp["counts"].update(extra_counts)
        fp["digests"].update(extra_digests)
    return fp


def compare_phase6_ci_fingerprints(
    baseline: dict[str, Any],
    current: dict[str, Any],
    *,
    scope: str = "full",
) -> list[str]:
    diffs = compare_feedback_ci_fingerprints(baseline, current, scope=scope)
    if scope == "shared":
        for key in ("grievance_history_embeddings",):
            if (
                key in baseline.get("counts", {})
                and current.get("counts", {}).get(key) != baseline["counts"][key]
            ):
                diffs.append(f"shared count mismatch for '{key}'")
            if (
                key in baseline.get("digests", {})
                and current.get("digests", {}).get(key) != baseline["digests"][key]
            ):
                diffs.append(f"shared content digest mismatch for '{key}'")
        return diffs

    for key in (
        "checkpoint_migrations",
        "checkpoints",
        "checkpoint_blobs",
        "checkpoint_writes",
        "grievance_history_embeddings",
    ):
        if (
            key in baseline.get("counts", {})
            and current.get("counts", {}).get(key) != baseline["counts"][key]
        ):
            diffs.append(f"row count mismatch for '{key}'")
        if (
            key in baseline.get("digests", {})
            and current.get("digests", {}).get(key) != baseline["digests"][key]
        ):
            diffs.append(f"content digest mismatch for '{key}'")
    if baseline.get("phase6_posture") != current.get("phase6_posture"):
        diffs.append("phase6 checkpoint schema/security posture digest changed")
    return diffs


def seed_phase6_preservation_fixture(engine: Engine) -> dict[str, Any]:
    """Seed deterministic synthetic embeddings, active grievances, and sentinel checkpoint rows."""
    summary = seed_feedback_preservation_fixture(engine)
    ensure_least_privileged_runtime_role(engine)
    t0 = datetime(2026, 4, 15, 10, 0, 0, tzinfo=UTC)

    with engine.begin() as conn:
        # 1. Synthetic active grievances in D002 (C003 Water Supply) for A04 matching tests.
        for idx, (gid, trk, desc) in enumerate(
            (
                (
                    CI_PHASE6_ACTIVE_GRV_1,
                    "NYAY-2026-CI6ACT000001",
                    "Main water pipeline burst near Hadgaon market flooding residential lane.",
                ),
                (
                    CI_PHASE6_ACTIVE_GRV_2,
                    "NYAY-2026-CI6ACT000002",
                    "Major water pipeline failure near Hadgaon market causing low pressure.",
                ),
            ),
            start=1,
        ):
            row_ts = t0 + timedelta(minutes=idx)
            row_due = row_ts + timedelta(hours=24 * 3)
            exists = conn.execute(
                text("SELECT 1 FROM app.grievances WHERE id = :gid"),
                {"gid": gid},
            ).scalar_one_or_none()
            if exists is None:
                conn.execute(
                    text(
                        "INSERT INTO app.grievances ("
                        "id, tracking_number, citizen_id, title, description, original_language, "
                        "category_id, department_id, taluka_name, location_description, "
                        "status, priority, sla_days, sla_due_at, "
                        "is_sensitive, identity_hiding, auto_resolution_allowed, submission_channel, "
                        "submitted_at, created_at, updated_at, version"
                        ") VALUES ("
                        ":gid, :trk, :cid, 'Water pipeline burst near Hadgaon market', :desc, 'en', "
                        "'C003', 'D002', 'Hadgaon', 'Main chowk Hadgaon', "
                        "'SUBMITTED', 'HIGH', 3, :due, false, false, true, 'WEB', :ts, :ts, :ts, 1)"
                    ),
                    {
                        "gid": gid,
                        "trk": trk,
                        "cid": CI_CITIZEN_ID,
                        "desc": desc,
                        "due": row_due,
                        "ts": row_ts,
                    },
                )
                conn.execute(
                    text(
                        "INSERT INTO app.grievance_events ("
                        "grievance_id, event_type, previous_status, new_status, actor_type, actor_user_id, occurred_at, event_sequence, citizen_visible, metadata"
                        ") VALUES (:gid, 'SUBMITTED', NULL, 'SUBMITTED', 'CITIZEN', :cid, :ts, 1, true, '{}'::jsonb)"
                    ),
                    {"gid": gid, "cid": CI_CITIZEN_ID, "ts": row_ts},
                )

        # 2. Seed synthetic deterministic pgvector embeddings for eligible D002 historical records.
        # Canonical E5 passage hash + unit-normalized synthetic 768-d vector matching test embedder.
        model_ver = "d128750597153bb5987e10b1c3493a34e5a4502a"
        sample_hist = conn.execute(
            text(
                "SELECT grievance_id, category_id, category, subcategory, department_id, "
                "broad_location_taluka, complaint_text "
                "FROM app.mock_grievance_history "
                "WHERE sensitive IS FALSE AND identity_hiding IS FALSE AND department_id = 'D002' "
                "ORDER BY grievance_id LIMIT 5"
            )
        ).mappings().all()
        norm_val = round(1.0 / (DEFAULT_EMBEDDING_DIMENSION ** 0.5), 6)
        unit_vec_lit = "[" + ",".join([f"{norm_val:.6f}"] * DEFAULT_EMBEDDING_DIMENSION) + "]"
        for row in sample_hist:
            passage = build_canonical_passage(
                category=str(row["category"]),
                subcategory=str(row["subcategory"]),
                taluka=str(row["broad_location_taluka"]),
                complaint_text=str(row["complaint_text"]),
            )
            c_hash = compute_content_hash(passage)
            conn.execute(
                text(
                    "INSERT INTO app.grievance_history_embeddings ("
                    "grievance_id, embedding, embedding_model, model_version, preprocessing_version, "
                    "embedding_dimension, content_hash"
                    ") VALUES ("
                    ":gid, CAST(:vec AS extensions.vector), :model, :mver, :pver, :dim, :chash"
                    ") ON CONFLICT (grievance_id, embedding_model, model_version, preprocessing_version) DO NOTHING"
                ),
                {
                    "gid": str(row["grievance_id"]),
                    "vec": unit_vec_lit,
                    "model": DEFAULT_EMBEDDING_MODEL,
                    "mver": model_ver,
                    "pver": DEFAULT_PREPROCESSING_VERSION,
                    "dim": DEFAULT_EMBEDDING_DIMENSION,
                    "chash": c_hash,
                },
            )

        # 3. Pre-existing sentinel checkpoint row so CI proves migration reapplication & tests preserve existing checkpoints.
        cp_exists = conn.execute(
            text(
                "SELECT 1 FROM app.checkpoints WHERE thread_id = :tid AND checkpoint_ns = '' AND checkpoint_id = :cid"
            ),
            {"tid": CI_PHASE6_SENTINEL_THREAD_ID, "cid": CI_PHASE6_SENTINEL_CHECKPOINT_ID},
        ).scalar_one_or_none()
        if cp_exists is None:
            conn.execute(
                text(
                    "INSERT INTO app.checkpoints (thread_id, checkpoint_ns, checkpoint_id, parent_checkpoint_id, type, checkpoint, metadata) "
                    "VALUES (:tid, '', :cid, NULL, 'msgpack', CAST(:cp AS jsonb), CAST(:md AS jsonb))"
                ),
                {
                    "tid": CI_PHASE6_SENTINEL_THREAD_ID,
                    "cid": CI_PHASE6_SENTINEL_CHECKPOINT_ID,
                    "cp": json.dumps({"v": 1, "id": CI_PHASE6_SENTINEL_CHECKPOINT_ID, "sentinel": True}),
                    "md": json.dumps({"source": "input", "step": 0}),
                },
            )
            conn.execute(
                text(
                    "INSERT INTO app.checkpoint_blobs (thread_id, checkpoint_ns, channel, version, type, blob) "
                    "VALUES (:tid, '', 'status', '0001', 'json', CAST(:blob AS bytea)) "
                    "ON CONFLICT DO NOTHING"
                ),
                {"tid": CI_PHASE6_SENTINEL_THREAD_ID, "blob": b'"PRESERVED"'},
            )

    summary["phase6_runtime_role"] = LEAST_PRIVILEGED_RUNTIME_ROLE
    summary["phase6_sentinel_thread"] = CI_PHASE6_SENTINEL_THREAD_ID
    return summary


def evaluate_phase6_sql_file(engine: Engine, sql_file: Path) -> dict[str, Any]:
    """Execute Phase 6 read-only verification SQL cleanly across all result sets."""
    sql_text = sql_file.read_text(encoding="utf-8")
    raw_conn = engine.raw_connection()
    result_sets: list[list[dict[str, Any]]] = []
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

    # Validate result sets from scripts/sql/verification/phase_6_ai_checkpoints.sql:
    # 0: preflight (13 items, all passed=True)
    # 1: exact columns (23 columns matching EXPECTED_COLUMNS, all contract_ok=True)
    # 2: rls & PKs (4 tables, rls_enabled=True, has_valid_pk=True, policy_count=0)
    # 3: indexes (3 indexes, index_ready=True)
    # 4: version metadata (version_metadata_ok=True)
    # 5: role privilege booleans (8 rows, has_table_priv=False, has_col_priv=False)
    # 6: information_schema role grants (0 rows)
    preflight_ok = (
        len(result_sets) == 7
        and len(result_sets[0]) == 13
        and all(bool(r.get("passed")) for r in result_sets[0])
    )
    expected_col_total = sum(len(cols) for cols in EXPECTED_COLUMNS.values())
    columns_ok = (
        len(result_sets) == 7
        and len(result_sets[1]) == expected_col_total
        and all(bool(r.get("contract_ok")) for r in result_sets[1])
    )
    rls_pk_ok = (
        len(result_sets) == 7
        and len(result_sets[2]) == 4
        and all(
            bool(r.get("rls_enabled"))
            and bool(r.get("has_valid_pk"))
            and int(r.get("policy_count") or 0) == 0
            for r in result_sets[2]
        )
    )
    idx_ok = (
        len(result_sets) == 7
        and len(result_sets[3]) == len(EXPECTED_INDEXES)
        and all(bool(r.get("index_ready")) for r in result_sets[3])
    )
    version_ok = (
        len(result_sets) == 7
        and len(result_sets[4]) == 1
        and bool(result_sets[4][0].get("version_metadata_ok"))
    )
    priv_ok = (
        len(result_sets) == 7
        and len(result_sets[5]) == 8
        and all(
            not bool(r.get("has_table_priv")) and not bool(r.get("has_col_priv"))
            for r in result_sets[5]
        )
        and len(result_sets[6]) == 0
    )

    schema_and_security_ready = (
        preflight_ok and columns_ok and rls_pk_ok and idx_ok and priv_ok
    )
    overall_ready = schema_and_security_ready and version_ok
    return {
        "sql_execution_ok": True,
        "preflight_ok": preflight_ok,
        "columns_ok": columns_ok,
        "rls_and_pk_ok": rls_pk_ok,
        "indexes_ok": idx_ok,
        "version_metadata_ok": version_ok,
        "privileges_restricted_ok": priv_ok,
        "schema_and_security_ready": schema_and_security_ready,
        "overall_ready": overall_ready,
    }


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Phase 6 PostgreSQL 17 CI verification helper")
    sub = parser.add_subparsers(dest="command", required=True)

    p_pre = sub.add_parser("preflight")
    p_pre.add_argument(
        "--stage",
        choices=("pre-marker", "post-marker", "identity-ready", "phase6-ready"),
        default="phase6-ready",
    )

    sub.add_parser("seed-preservation")

    p_cap = sub.add_parser("capture-fingerprint")
    p_cap.add_argument("--output", required=True)

    p_cmp = sub.add_parser("compare-fingerprint")
    p_cmp.add_argument("--baseline", required=True)
    p_cmp.add_argument("--label", required=True)
    p_cmp.add_argument("--scope", choices=("shared", "full"), default="full")
    p_cmp.add_argument("--result-file")

    p_sql = sub.add_parser("verify-sql")
    p_sql.add_argument("--sql-file", default=str(VERIFICATION_6_SQL_PATH))
    p_sql.add_argument("--output")

    p_junit = sub.add_parser("check-junit")
    p_junit.add_argument("--suite", action="append", default=[])
    p_junit.add_argument("--output")

    p_sum = sub.add_parser("write-summary")
    p_sum.add_argument("--suite", action="append", default=[])
    p_sum.add_argument("--stage", action="append", default=[])
    return parser.parse_args(argv)


def render_phase6_step_summary(
    *,
    stage_pairs: list[tuple[str, str]],
    junit_results: list[JUnitSuiteResult],
    junit_problems: list[str],
) -> str:
    lines = [
        "## Phase 6 — AI Orchestration & PostgreSQL 17 Checkpointer Summary",
        "",
        f"- **Generated (UTC)**: `{datetime.now(UTC).strftime('%Y-%m-%d %H:%M:%S UTC')}`",
        "- **Database Target**: Disposable PostgreSQL 17 + pgvector (`nyay_grievance_test`)",
        "- **Hosted Supabase Connection**: `NONE`",
        "",
        "### Verification Stages",
        "",
        "| Stage | Outcome |",
        "| --- | --- |",
    ]
    for name, status in stage_pairs:
        lines.append(f"| {name} | `{status}` |")

    lines.extend(["", "### Pytest Suite Accounting (JUnit XML)", ""])
    if junit_results:
        lines.extend(
            [
                "| Suite | Total | Passed | Failed | Errors | Skipped | Status |",
                "| --- | ---: | ---: | ---: | ---: | ---: | --- |",
            ]
        )
        for item in junit_results:
            st = "PASS" if item.ok else "FAIL"
            lines.append(
                f"| `{item.label}` | {item.tests} | {item.passed} | "
                f"{item.failures} | {item.errors} | {item.skipped} | {st} |"
            )
    if junit_problems:
        lines.extend(["", "### JUnit Accounting Problems", ""])
        for prob in junit_problems:
            lines.append(f"- {prob}")
    lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    if args.command == "check-junit":
        suite_specs: list[tuple[str, Path]] = []
        for item in args.suite:
            label, path_str = item.split("=", 1)
            suite_specs.append((label, Path(path_str)))
        ok, results, problems = evaluate_junit_reports(suite_specs)
        payload = {
            "ok": ok,
            "problems": problems,
            "suites": [
                {
                    "label": s.label,
                    "tests": s.tests,
                    "passed": s.passed,
                    "failures": s.failures,
                    "errors": s.errors,
                    "skipped": s.skipped,
                    "ok": s.ok,
                }
                for s in results
            ],
        }
        if args.output:
            out_path = Path(args.output)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        print(json.dumps(payload, indent=2))
        return 0 if ok else 1

    if args.command == "write-summary":
        suite_specs = []
        for item in args.suite:
            label, path_str = item.split("=", 1)
            suite_specs.append((label, Path(path_str)))
        stage_pairs = [tuple(item.split("=", 1)) for item in args.stage]  # type: ignore[misc]
        _, results, problems = evaluate_junit_reports(suite_specs)
        md = render_phase6_step_summary(
            stage_pairs=stage_pairs,
            junit_results=results,
            junit_problems=problems,
        )
        summary_file = os.getenv("GITHUB_STEP_SUMMARY")
        if summary_file:
            Path(summary_file).write_text(md, encoding="utf-8")
        print(md)
        return 0

    stage_for_env = (
        args.stage
        if args.command == "preflight"
        else "phase6-ready"
    )
    require_post = stage_for_env != "pre-marker"
    engine, info = validate_ci_environment(
        require_post_marker=require_post,
        stage="identity-ready" if stage_for_env == "phase6-ready" else stage_for_env,
    )
    try:
        if args.command == "preflight":
            if args.stage == "phase6-ready":
                info = validate_phase6_stage(engine, stage="phase6-ready")
            print(json.dumps({"ok": True, **info}, indent=2))
            return 0

        if args.command == "seed-preservation":
            seeded = seed_phase6_preservation_fixture(engine)
            print(json.dumps({"ok": True, **seeded}, indent=2))
            return 0

        if args.command == "capture-fingerprint":
            fp = capture_phase6_ci_fingerprint(engine)
            out_path = Path(args.output)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(json.dumps(fp, indent=2), encoding="utf-8")
            print(json.dumps({"ok": True, "counts": fp["counts"]}, indent=2))
            return 0

        if args.command == "compare-fingerprint":
            baseline = json.loads(Path(args.baseline).read_text(encoding="utf-8"))
            current = capture_phase6_ci_fingerprint(engine)
            diffs = compare_phase6_ci_fingerprints(baseline, current, scope=args.scope)
            result = {
                "ok": not diffs,
                "label": args.label,
                "scope": args.scope,
                "diffs": diffs,
                "counts": current["counts"],
            }
            if args.result_file:
                rf = Path(args.result_file)
                rf.parent.mkdir(parents=True, exist_ok=True)
                rf.write_text(json.dumps(result, indent=2), encoding="utf-8")
            print(json.dumps(result, indent=2))
            return 0 if not diffs else 1

        if args.command == "verify-sql":
            payload = evaluate_phase6_sql_file(engine, Path(args.sql_file))
            if args.output:
                out_path = Path(args.output)
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            print(json.dumps(payload, indent=2))
            return 0 if payload["overall_ready"] else 1
    finally:
        engine.dispose()

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
