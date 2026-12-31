"""Strict CI verification helper for Extension 01 PostgreSQL 17 workflow.

Enforces:
- Disposable database URL validation (loopback, port 54331, nyay_grievance_test,
  no connection-option redirection, no credentials in diagnostics).
- Deterministic SHA-256 row-content fingerprinting for app.talukas (16 rows) and
  app.mock_grievance_history (800 rows) before and after integration tests.
- Strict JUnit XML accounting across single or multiple <testsuite> elements,
  verifying mandatory test identities, zero failures/errors, and zero skipped
  PostgreSQL integration tests without relying on Python `assert`.
- Sanitized GitHub Actions step summary generation even after early failures.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import sys
from typing import Any
from urllib.parse import parse_qsl, urlsplit
import xml.etree.ElementTree as ET

from sqlalchemy import create_engine, text

APPROVED_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
EXPECTED_TEST_PORT = 54331
EXPECTED_TEST_DB = "nyay_grievance_test"
EXPECTED_TEST_USER = "nyay_grievance_test"
EXPECTED_TEST_MARKER = "nyay_grievance_test_v1"

FORBIDDEN_DSN_QUERY_KEYS = frozenset(
    {
        "host",
        "hostaddr",
        "port",
        "dbname",
        "database",
        "user",
        "service",
        "passfile",
        "pgservice",
        "target_session_attrs",
        "options",
        "load_balance_hosts",
    }
)

REQUIRED_POSTGRES_INTEGRATION_TESTS: tuple[str, ...] = (
    "test_pg_01_v1_to_v4_lifecycle_effective_deadlines_and_append_only_triggers",
    "test_pg_02_fix03_local_rule_submission_receipt_matches_persisted_row",
    "test_pg_03_fix04_stale_revision_unknown_keys_and_urgent_protected_intake",
    "test_pg_04_fix06_durable_reconciliation_deliveries_failure_and_recovery",
    "test_pg_05_fix05_sla_monitor_evaluates_effective_deadline",
    "test_pg_06_concurrent_submissions_serialize_cleanly_under_policy_lock",
    "test_pg_07_concurrent_policy_activation_versus_grievance_submission",
    "test_pg_08_fix01_strict_version_columns_completeness_and_open_case_coverage",
    "test_pg_09_fix02_ordered_policy_activation_and_concurrent_sequence_safety",
    "test_pg_10_fix03_closed_grievance_historical_policy_and_reopening_preservation",
)

MIN_OFFLINE_TESTS = 20

_HISTORY_COLUMNS: tuple[str, ...] = (
    "grievance_id",
    "complaint_text",
    "category_id",
    "category",
    "subcategory",
    "department_id",
    "broad_location_taluka",
    "broad_location_locality",
    "submission_date",
    "resolution_date",
    "status",
    "resolution_text",
    "citizen_feedback",
    "priority",
    "sla_days",
    "sensitive",
    "identity_hiding",
    "resolution_actor",
    "ai_auto_closed",
    "data_origin",
)


def validate_disposable_database_url(raw_url: str | None) -> str:
    """Validate isolated local PostgreSQL 17 DSN without leaking credentials."""
    if not raw_url or not isinstance(raw_url, str) or not raw_url.strip():
        raise RuntimeError("TEST_DATABASE_URL must be set for disposable PG17 execution.")
    cleaned = raw_url.strip()
    if any(ch in cleaned for ch in ("\r", "\n", "\x00")):
        raise RuntimeError("TEST_DATABASE_URL contains forbidden control characters.")

    parsed = urlsplit(cleaned)
    scheme = (parsed.scheme or "").casefold()
    if not scheme.startswith("postgresql"):
        raise RuntimeError(f"Unsupported database scheme {scheme!r}; expected postgresql.")

    netloc_host_part = parsed.netloc.rsplit("@", 1)[-1]
    if "," in netloc_host_part:
        raise RuntimeError("Refusing multi-host database URL for disposable PG17 tests.")

    host = (parsed.hostname or "").casefold()
    if host not in APPROVED_LOOPBACK_HOSTS:
        raise RuntimeError(
            f"Refusing non-loopback host {host!r} for disposable PG17 execution."
        )
    if parsed.port != EXPECTED_TEST_PORT:
        raise RuntimeError(
            f"TEST_DATABASE_URL port must be {EXPECTED_TEST_PORT}, got {parsed.port!r}."
        )
    if parsed.username != EXPECTED_TEST_USER:
        raise RuntimeError(
            f"TEST_DATABASE_URL user must be {EXPECTED_TEST_USER!r}, got {parsed.username!r}."
        )
    path_parts = [p for p in parsed.path.split("/") if p]
    if len(path_parts) != 1 or path_parts[0] != EXPECTED_TEST_DB:
        raise RuntimeError(
            f"TEST_DATABASE_URL database must be {EXPECTED_TEST_DB!r}."
        )

    for key, _ in parse_qsl(parsed.query, keep_blank_values=True):
        if key.casefold() in FORBIDDEN_DSN_QUERY_KEYS:
            raise RuntimeError(
                f"Refusing TEST_DATABASE_URL query parameter {key!r} that could redirect target."
            )

    return cleaned


def open_validated_disposable_engine(
    *,
    require_mutation_opt_in: bool = True,
    require_marker: bool = True,
):
    """Create and validate a disposable PG17 SQLAlchemy engine, disposing on any error."""
    if require_mutation_opt_in:
        if os.getenv("TEST_DISPOSABLE_MUTATION", "").strip().lower() != "true":
            raise RuntimeError(
                "TEST_DISPOSABLE_MUTATION=true is required for disposable PG17 execution."
            )
    raw_url = validate_disposable_database_url(os.getenv("TEST_DATABASE_URL"))
    engine = create_engine(raw_url, pool_pre_ping=True)
    try:
        with engine.connect() as conn:
            cur_db, cur_user, ver_num, ver_str = conn.execute(
                text(
                    "SELECT pg_catalog.current_database(), CURRENT_USER, "
                    "pg_catalog.current_setting('server_version_num')::integer, "
                    "pg_catalog.current_setting('server_version')"
                )
            ).one()
            if cur_db != EXPECTED_TEST_DB or cur_user != EXPECTED_TEST_USER:
                raise RuntimeError(
                    f"Connected disposable target mismatch: db={cur_db!r}, user={cur_user!r}."
                )
            if int(ver_num) < 170000 or int(ver_num) >= 180000:
                raise RuntimeError(
                    f"Expected PostgreSQL 17, got server_version_num={ver_num!r}."
                )
            if require_marker:
                marker = conn.execute(
                    text(
                        "SELECT marker FROM app.test_environment_marker "
                        "WHERE marker = :m LIMIT 1"
                    ),
                    {"m": EXPECTED_TEST_MARKER},
                ).scalar_one_or_none()
                if marker != EXPECTED_TEST_MARKER:
                    raise RuntimeError(
                        f"Missing required disposable database marker {EXPECTED_TEST_MARKER!r}."
                    )
        return engine, str(ver_str)
    except Exception:
        engine.dispose()
        raise


def compute_rows_sha256(table_name: str, columns: tuple[str, ...], rows: list[tuple[Any, ...]]) -> tuple[int, str]:
    """Compute deterministic row count + SHA-256 digest over ordered rows."""
    hasher = hashlib.sha256()
    header = json.dumps({"table": table_name, "columns": list(columns)}, separators=(",", ":"))
    hasher.update(header.encode("utf-8"))
    hasher.update(b"\n")
    for row in rows:
        serialized = json.dumps([str(v) if v is not None else None for v in row], separators=(",", ":"))
        hasher.update(serialized.encode("utf-8"))
        hasher.update(b"\n")
    return len(rows), hasher.hexdigest()


def capture_baseline_fingerprints(conn) -> dict[str, Any]:
    """Capture deterministic fingerprints for app.talukas (16) and app.mock_grievance_history (800)."""
    taluka_rows = [
        tuple(r)
        for r in conn.execute(text("SELECT name FROM app.talukas ORDER BY name ASC")).all()
    ]
    taluka_cnt, taluka_sha = compute_rows_sha256("app.talukas", ("name",), taluka_rows)

    hist_cols_sql = ", ".join(_HISTORY_COLUMNS)
    history_rows = [
        tuple(r)
        for r in conn.execute(
            text(f"SELECT {hist_cols_sql} FROM app.mock_grievance_history ORDER BY grievance_id ASC")
        ).all()
    ]
    hist_cnt, hist_sha = compute_rows_sha256(
        "app.mock_grievance_history", _HISTORY_COLUMNS, history_rows
    )

    return {
        "talukas": {"count": taluka_cnt, "sha256": taluka_sha},
        "mock_grievance_history": {"count": hist_cnt, "sha256": hist_sha},
    }


def compare_baseline_fingerprints(
    before: dict[str, Any], after: dict[str, Any]
) -> tuple[bool, list[str]]:
    """Compare baseline fingerprints strictly (both row counts AND SHA-256 digests)."""
    problems: list[str] = []
    expected_counts = {"talukas": 16, "mock_grievance_history": 800}
    for key, exp_count in expected_counts.items():
        b_item = before.get(key)
        a_item = after.get(key)
        if not isinstance(b_item, dict) or not isinstance(a_item, dict):
            problems.append(f"Missing fingerprint section for {key}.")
            continue
        if b_item.get("count") != exp_count:
            problems.append(
                f"Baseline {key} expected {exp_count} rows, got {b_item.get('count')}."
            )
        if a_item.get("count") != b_item.get("count"):
            problems.append(
                f"{key} row count drifted: before={b_item.get('count')} after={a_item.get('count')}."
            )
        if a_item.get("sha256") != b_item.get("sha256"):
            problems.append(
                f"{key} content digest drifted: before={b_item.get('sha256')} after={a_item.get('sha256')}."
            )
    return (len(problems) == 0), problems


@dataclass(frozen=True, slots=True)
class JUnitSuiteStats:
    label: str
    tests: int
    passed: int
    failures: int
    errors: int
    skipped: int
    testcase_names: tuple[str, ...]


def parse_junit_report(label: str, xml_path: Path) -> tuple[JUnitSuiteStats | None, list[str]]:
    """Parse one JUnit XML file supporting both <testsuite> and <testsuites> roots."""
    problems: list[str] = []
    if not xml_path.is_file():
        return None, [f"{label}: missing JUnit XML report."]
    raw = xml_path.read_text(encoding="utf-8", errors="replace").strip()
    if not raw:
        return None, [f"{label}: empty JUnit XML report."]
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        return None, [f"{label}: malformed JUnit XML ({exc})."]

    if root.tag == "testsuite":
        suites = [root]
    elif root.tag == "testsuites":
        suites = list(root.findall("testsuite"))
    else:
        return None, [f"{label}: unexpected JUnit XML root element <{root.tag}>."]

    if not suites:
        return None, [f"{label}: JUnit XML contains zero <testsuite> elements."]

    total_tests = 0
    total_failures = 0
    total_errors = 0
    total_skipped = 0
    executed_names: list[str] = []
    skipped_names: set[str] = set()

    for suite in suites:
        try:
            s_tests = int(suite.attrib.get("tests", "0"))
            s_failures = int(suite.attrib.get("failures", "0"))
            s_errors = int(suite.attrib.get("errors", "0"))
            s_skipped = int(suite.attrib.get("skipped", "0"))
        except ValueError:
            return None, [f"{label}: non-integer testsuite count attribute in JUnit XML."]

        total_tests += s_tests
        total_failures += s_failures
        total_errors += s_errors
        total_skipped += s_skipped

        for tc in suite.findall("testcase"):
            tc_name = (tc.attrib.get("name") or "").strip()
            if tc_name:
                executed_names.append(tc_name)
                if tc.find("skipped") is not None:
                    skipped_names.add(tc_name)

    if total_tests == 0 or len(executed_names) == 0:
        problems.append(f"{label}: JUnit XML reported zero testcases.")

    passed = max(0, total_tests - total_failures - total_errors - total_skipped)
    non_skipped = tuple(n for n in executed_names if n not in skipped_names)
    return (
        JUnitSuiteStats(
            label=label,
            tests=total_tests,
            passed=passed,
            failures=total_failures,
            errors=total_errors,
            skipped=total_skipped,
            testcase_names=non_skipped,
        ),
        problems,
    )


def evaluate_e01_junit_reports(
    *,
    offline_xml: Path,
    postgres_xml: Path,
    min_offline_tests: int = MIN_OFFLINE_TESTS,
    required_postgres_tests: tuple[str, ...] = REQUIRED_POSTGRES_INTEGRATION_TESTS,
) -> tuple[bool, dict[str, JUnitSuiteStats], list[str]]:
    """Evaluate offline and PostgreSQL 17 JUnit reports with strict identity enforcement."""
    problems: list[str] = []
    results: dict[str, JUnitSuiteStats] = {}

    off_stats, off_probs = parse_junit_report("offline", offline_xml)
    problems.extend(off_probs)
    if off_stats is not None:
        results["offline"] = off_stats
        if off_stats.tests < min_offline_tests:
            problems.append(
                f"offline: expected at least {min_offline_tests} tests, got {off_stats.tests}."
            )
        if off_stats.failures > 0 or off_stats.errors > 0:
            problems.append(
                f"offline: failures={off_stats.failures}, errors={off_stats.errors}."
            )
        if off_stats.skipped > 0:
            problems.append(f"offline: unexpected skipped tests ({off_stats.skipped}).")

    pg_stats, pg_probs = parse_junit_report("postgres_integration", postgres_xml)
    problems.extend(pg_probs)
    if pg_stats is not None:
        results["postgres_integration"] = pg_stats
        min_pg = len(required_postgres_tests)
        if pg_stats.tests < min_pg:
            problems.append(
                f"postgres_integration: expected at least {min_pg} tests, got {pg_stats.tests}."
            )
        if pg_stats.failures > 0 or pg_stats.errors > 0:
            problems.append(
                f"postgres_integration: failures={pg_stats.failures}, errors={pg_stats.errors}."
            )
        if pg_stats.skipped > 0:
            problems.append(
                f"postgres_integration: skipped mandatory PG17 tests ({pg_stats.skipped})."
            )

        observed_base_names = {name.split("[", 1)[0] for name in pg_stats.testcase_names}
        missing = [req for req in required_postgres_tests if req not in observed_base_names]
        if missing:
            problems.append(
                "postgres_integration: missing mandatory test scenarios: "
                + ", ".join(missing)
            )

    return (len(problems) == 0), results, problems


def render_sanitized_summary(
    *,
    pg_version: str,
    stages: list[tuple[str, str]],
    junit_results: dict[str, JUnitSuiteStats],
    junit_problems: list[str],
    preservation_status: str,
    overall_passed: bool,
) -> str:
    """Render sanitized Markdown summary for $GITHUB_STEP_SUMMARY."""
    lines: list[str] = [
        "### Extension 01 — Live Policy PostgreSQL 17 Verification Summary",
        "",
        f"- **PostgreSQL Server**: `{pg_version or 'unknown'}`",
        f"- **Database Preservation (16 talukas + 800 history SHA-256)**: `{preservation_status}`",
        f"- **Overall Result**: `{'PASS' if overall_passed else 'FAIL'}`",
        "",
        "#### Stage Outcomes",
        "| Stage | Outcome |",
        "|---|---|",
    ]
    for label, outcome in stages:
        lines.append(f"| {label} | `{outcome}` |")

    lines.extend(
        [
            "",
            "#### Pytest Accounting",
            "| Suite | Total | Passed | Failed | Errors | Skipped |",
            "|---|---:|---:|---:|---:|---:|",
        ]
    )
    for label in ("offline", "postgres_integration"):
        st = junit_results.get(label)
        if st is None:
            lines.append(f"| `{label}` | — | — | — | — | — |")
        else:
            lines.append(
                f"| `{label}` | {st.tests} | {st.passed} | {st.failures} | {st.errors} | {st.skipped} |"
            )

    if junit_problems:
        lines.extend(["", "#### Accounting Diagnostics"])
        for prob in junit_problems:
            lines.append(f"- {prob}")

    return "\n".join(lines) + "\n"


def _cmd_capture_fingerprint(args: argparse.Namespace) -> int:
    engine, pg_ver = open_validated_disposable_engine(
        require_mutation_opt_in=True, require_marker=True
    )
    try:
        with engine.connect() as conn:
            fp = capture_baseline_fingerprints(conn)
        payload = {"pg_version": pg_ver, "fingerprints": fp}
        out = Path(args.output)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
        print(
            f"Captured E01 baseline fingerprints: "
            f"talukas={fp['talukas']['count']} ({fp['talukas']['sha256'][:12]}), "
            f"history={fp['mock_grievance_history']['count']} ({fp['mock_grievance_history']['sha256'][:12]})"
        )
        return 0
    finally:
        engine.dispose()


def _cmd_compare_fingerprint(args: argparse.Namespace) -> int:
    baseline_path = Path(args.baseline)
    if not baseline_path.is_file():
        print("ERROR: Missing baseline fingerprint file.", file=sys.stderr)
        return 1
    before_payload = json.loads(baseline_path.read_text(encoding="utf-8"))
    before_fp = before_payload.get("fingerprints", {})

    engine, _ = open_validated_disposable_engine(
        require_mutation_opt_in=True, require_marker=True
    )
    try:
        with engine.connect() as conn:
            after_fp = capture_baseline_fingerprints(conn)
        ok, problems = compare_baseline_fingerprints(before_fp, after_fp)
        result = {"passed": ok, "problems": problems, "after": after_fp}
        if args.result_file:
            rf = Path(args.result_file)
            rf.parent.mkdir(parents=True, exist_ok=True)
            rf.write_text(json.dumps(result, indent=2, sort_keys=True), encoding="utf-8")
        if not ok:
            for p in problems:
                print(f"PRESERVATION FAILURE: {p}", file=sys.stderr)
            return 1
        print(
            f"Preservation PASS: talukas={after_fp['talukas']['count']} "
            f"history={after_fp['mock_grievance_history']['count']} "
            f"digest={after_fp['mock_grievance_history']['sha256'][:12]}"
        )
        return 0
    finally:
        engine.dispose()


def _cmd_check_junit(args: argparse.Namespace) -> int:
    ok, results, problems = evaluate_e01_junit_reports(
        offline_xml=Path(args.offline),
        postgres_xml=Path(args.postgres),
    )
    for label, st in results.items():
        print(
            f"{label}: total={st.tests} passed={st.passed} "
            f"failures={st.failures} errors={st.errors} skipped={st.skipped}"
        )
    if args.output:
        out = Path(args.output)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(
            json.dumps(
                {
                    "passed": ok,
                    "problems": problems,
                    "suites": {
                        k: {
                            "tests": v.tests,
                            "passed": v.passed,
                            "failures": v.failures,
                            "errors": v.errors,
                            "skipped": v.skipped,
                        }
                        for k, v in results.items()
                    },
                },
                indent=2,
                sort_keys=True,
            ),
            encoding="utf-8",
        )
    if not ok:
        for p in problems:
            print(f"JUNIT GATE FAILURE: {p}", file=sys.stderr)
        return 1
    return 0


def _cmd_write_summary(args: argparse.Namespace) -> int:
    pg_version = "unknown"
    if args.pg_version_file and Path(args.pg_version_file).is_file():
        pg_version = Path(args.pg_version_file).read_text(encoding="utf-8").strip() or "unknown"

    stages: list[tuple[str, str]] = []
    all_stages_ok = True
    for raw_stage in args.stage or []:
        if "=" in raw_stage:
            name, outcome = raw_stage.split("=", 1)
        else:
            name, outcome = raw_stage, "unknown"
        stages.append((name.strip(), outcome.strip()))
        if outcome.strip() != "success":
            all_stages_ok = False

    junit_ok, results, problems = evaluate_e01_junit_reports(
        offline_xml=Path(args.offline),
        postgres_xml=Path(args.postgres),
    )

    preservation_status = "NOT_EXECUTED"
    preservation_ok = False
    if args.preservation_file and Path(args.preservation_file).is_file():
        pres = json.loads(Path(args.preservation_file).read_text(encoding="utf-8"))
        preservation_ok = bool(pres.get("passed"))
        preservation_status = "PASS" if preservation_ok else "FAIL"

    overall_passed = bool(all_stages_ok and junit_ok and preservation_ok)
    md = render_sanitized_summary(
        pg_version=pg_version,
        stages=stages,
        junit_results=results,
        junit_problems=problems,
        preservation_status=preservation_status,
        overall_passed=overall_passed,
    )
    summary_file = os.getenv("GITHUB_STEP_SUMMARY")
    if summary_file:
        with Path(summary_file).open("a", encoding="utf-8") as fh:
            fh.write(md)
    else:
        print(md)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Extension 01 PostgreSQL 17 CI helper")
    sub = parser.add_subparsers(dest="command", required=True)

    cap = sub.add_parser("capture-fingerprint")
    cap.add_argument("--output", required=True)

    cmp_p = sub.add_parser("compare-fingerprint")
    cmp_p.add_argument("--baseline", required=True)
    cmp_p.add_argument("--result-file", default=None)

    ju = sub.add_parser("check-junit")
    ju.add_argument("--offline", required=True)
    ju.add_argument("--postgres", required=True)
    ju.add_argument("--output", default=None)

    ws = sub.add_parser("write-summary")
    ws.add_argument("--offline", required=True)
    ws.add_argument("--postgres", required=True)
    ws.add_argument("--pg-version-file", default=None)
    ws.add_argument("--preservation-file", default=None)
    ws.add_argument("--stage", action="append", default=[])

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "capture-fingerprint":
        return _cmd_capture_fingerprint(args)
    if args.command == "compare-fingerprint":
        return _cmd_compare_fingerprint(args)
    if args.command == "check-junit":
        return _cmd_check_junit(args)
    if args.command == "write-summary":
        return _cmd_write_summary(args)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
