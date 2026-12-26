"""GitHub Actions PostgreSQL 17 CI helper for Phase 6.2 notifications."""

from __future__ import annotations

import argparse
from datetime import UTC, datetime
import json
import os
from pathlib import Path
import sys
import xml.etree.ElementTree as ET

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from backend.tests.notification_db_support import (
    ROLLBACK_010_PATH,
    apply_migration_010,
    collect_phase6_2_table_fingerprints,
)
from scripts.ci.verify_phase_5a_postgres import (
    check_junit_xml,
    preflight_post_marker,
    preflight_pre_marker,
)


def _get_test_engine():
    raw_url = os.getenv("TEST_DATABASE_URL", "").strip()
    if not raw_url:
        raise RuntimeError("TEST_DATABASE_URL is required.")
    parsed = make_url(raw_url).set(drivername="postgresql+psycopg")
    return create_engine(parsed.render_as_string(hide_password=False))


def capture_baseline(output_path: Path, *, scope: str) -> None:
    include_notif = scope == "full"
    engine = _get_test_engine()
    try:
        with engine.connect() as conn:
            conn.execute(text("SET TRANSACTION READ ONLY"))
            counts, digests = collect_phase6_2_table_fingerprints(
                conn, include_notifications=include_notif
            )
            conn.rollback()
    finally:
        engine.dispose()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        json.dumps({"counts": counts, "digests": digests}, indent=2, sort_keys=True),
        encoding="utf-8",
    )


def compare_baseline(baseline_path: Path, *, label: str, scope: str, result_file: Path | None) -> int:
    expected = json.loads(baseline_path.read_text(encoding="utf-8"))
    include_notif = scope == "full"
    engine = _get_test_engine()
    try:
        with engine.connect() as conn:
            conn.execute(text("SET TRANSACTION READ ONLY"))
            counts, digests = collect_phase6_2_table_fingerprints(
                conn, include_notifications=include_notif
            )
            conn.rollback()
    finally:
        engine.dispose()

    mismatches: list[str] = []
    for k in expected["counts"]:
        if expected["counts"][k] != counts.get(k) or expected["digests"][k] != digests.get(k):
            mismatches.append(k)
    ok = not mismatches
    if result_file is not None:
        result_file.parent.mkdir(parents=True, exist_ok=True)
        result_file.write_text(
            json.dumps({"label": label, "passed": ok, "mismatches": mismatches}, indent=2),
            encoding="utf-8",
        )
    print(f"[{label}] preservation={'PASS' if ok else 'FAIL'} mismatches={mismatches}")
    return 0 if ok else 1


def verify_sql(sql_file: Path, *, output_path: Path) -> int:
    raw = sql_file.read_text(encoding="utf-8")
    statements = [s.strip() for s in raw.split(";") if s.strip() and not s.strip().startswith("--")]
    engine = _get_test_engine()
    try:
        with engine.connect() as conn:
            conn.execute(text("SET TRANSACTION READ ONLY"))
            # Run verification checks sequentially inside single read-only session
            for stmt in statements:
                up = stmt.upper()
                if up.startswith("BEGIN") or up in {"ROLLBACK", "COMMIT"}:
                    continue
                rows = conn.execute(text(stmt)).mappings().all()
                for row in rows:
                    for key in ("passed", "rls_enabled", "zero_policies", "client_table_privs_revoked", "client_col_privs_revoked", "monotonic_trigger_present"):
                        if key in row and not bool(row[key]):
                            raise RuntimeError(f"SQL verification check failed on {dict(row)}")
                    if "required_index_count" in row and int(row["required_index_count"]) != 8:
                        raise RuntimeError(f"Expected 8 notification indexes, got {row['required_index_count']}")
            conn.rollback()
    finally:
        engine.dispose()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps({"status": "PASS", "verified_at": datetime.now(UTC).isoformat()}), encoding="utf-8")
    print("SQL verification PASS")
    return 0


def check_junit_suites(suites: list[str], *, output_path: Path) -> int:
    summary = {}
    failed = False
    for entry in suites:
        name, path_str = entry.split("=", 1)
        p = Path(path_str)
        if not p.exists():
            summary[name] = {"error": "FileNotFoundError"}
            failed = True
            continue
        tree = ET.parse(p)
        root = tree.getroot()
        stats = check_junit_xml(p) if callable(check_junit_xml) else None
        total = int(root.attrib.get("tests", 0))
        failures = int(root.attrib.get("failures", 0))
        errors = int(root.attrib.get("errors", 0))
        skipped = int(root.attrib.get("skipped", 0))
        passed = total - failures - errors - skipped
        ok = total > 0 and failures == 0 and errors == 0 and skipped == 0
        summary[name] = {
            "total": total,
            "passed": passed,
            "failures": failures,
            "errors": errors,
            "skipped": skipped,
            "status": "PASS" if ok else "FAIL",
        }
        if not ok:
            failed = True
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(json.dumps(summary, indent=2))
    return 1 if failed else 0


def rollback_and_reinstall() -> int:
    """Verify guarded rollback refuses without setting, runs when allowed & empty, then reinstalls."""
    engine = _get_test_engine()
    raw_rb = ROLLBACK_010_PATH.read_text(encoding="utf-8")
    try:
        # 1. Unguarded rollback must raise
        rejected = False
        try:
            with engine.connect().execution_options(isolation_level="AUTOCOMMIT", no_parameters=True) as conn:
                conn.exec_driver_sql(raw_rb)
        except Exception:
            rejected = True
        if not rejected:
            raise RuntimeError("Unguarded rollback 010 unexpectedly succeeded!")

        # 2. Explicitly guarded rollback on empty tables must succeed
        guarded_rb = raw_rb.replace(
            "SET LOCAL statement_timeout = '60s';",
            "SET LOCAL statement_timeout = '60s';\nSET LOCAL app.allow_notification_rollback = 'true';",
        )
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT", no_parameters=True) as conn:
            conn.exec_driver_sql(guarded_rb)

        # 3. Reinstall Migration 010 cleanly
        apply_migration_010(engine)
        print("Rollback guard & reinstall PASS")
        return 0
    finally:
        engine.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Phase 6.2 CI PostgreSQL 17 verifier helper")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_pre = sub.add_parser("preflight")
    p_pre.add_argument("--stage", choices=["pre-marker", "post-marker"], required=True)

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

    sub.add_parser("rollback-reinstall")

    p_junit = sub.add_parser("check-junit")
    p_junit.add_argument("--suite", action="append", default=[])
    p_junit.add_argument("--output", type=Path, required=True)

    args = parser.parse_args(argv)
    if args.cmd == "preflight":
        if args.stage == "pre-marker":
            return preflight_pre_marker()
        return preflight_post_marker()
    if args.cmd == "capture-fingerprint":
        capture_baseline(args.output, scope=args.scope)
        return 0
    if args.cmd == "compare-fingerprint":
        return compare_baseline(
            args.baseline, label=args.label, scope=args.scope, result_file=args.result_file
        )
    if args.cmd == "verify-sql":
        return verify_sql(args.sql_file, output_path=args.output)
    if args.cmd == "rollback-reinstall":
        return rollback_and_reinstall()
    if args.cmd == "check-junit":
        return check_junit_suites(args.suite, output_path=args.output)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
