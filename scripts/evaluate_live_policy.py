"""Evaluate all supplied HackFusion 4.0 Live Policy Update cases (24,000 rows) + invalid_V3 snapshots.

Runs strictly offline through the production deterministic policy loader and resolver:
- Zero external model calls
- Zero database writes or hosted connections
- Zero deduplication of repeated complaint text
- Never modifies supplied datasets
"""

from __future__ import annotations

import argparse
import csv
from dataclasses import dataclass
from datetime import UTC, date, datetime
import hashlib
import json
from pathlib import Path
import sys
from typing import Any

from backend.app.policies.live.loader import (
    REQUIRED_SNAPSHOT_FILES,
    load_policy_snapshot_from_csv_texts,
    load_policy_snapshot_from_dir,
)
from backend.app.policies.live.resolver import (
    ASIA_KOLKATA,
    compute_effective_due_date,
    resolve_effective_policy,
)

DEMO_DATE = date(2026, 12, 29)

EXPECTED_VERSION_STATS: dict[str, dict[str, Any]] = {
    "V2": {
        "departments": 28,
        "categories": 40,
        "local_rules": 160,
        "fields": 4,
        "total": 8000,
        "new": 5990,
        "open": 2010,
        "local_overrides": 2000,
        "policy_review_required": 3602,
        "identity_protected": 2200,
        "with_missing_fields": 1581,
        "with_invalid_fields": 836,
        "requiring_follow_up": 2417,
        "open_due_before_demo": 1341,
        "fingerprint": "f0aafaba523cca6d1001261d37cc3b70df245b55367eb857a1dce7197125a27a",
    },
    "V3": {
        "departments": 28,
        "categories": 50,
        "local_rules": 200,
        "fields": 6,
        "total": 8000,
        "new": 6410,
        "open": 1590,
        "local_overrides": 2000,
        "policy_review_required": 4190,
        "identity_protected": 2720,
        "with_missing_fields": 2829,
        "with_invalid_fields": 1509,
        "requiring_follow_up": 4020,
        "open_due_before_demo": 1067,
        "fingerprint": "bb399e833448b2516fd72264a987868dac6513a150243820d97b3c76e4952926",
    },
    "V4": {
        "departments": 28,
        "categories": 60,
        "local_rules": 240,
        "fields": 8,
        "total": 8000,
        "new": 6660,
        "open": 1340,
        "local_overrides": 1990,
        "policy_review_required": 4210,
        "identity_protected": 2801,
        "with_missing_fields": 2816,
        "with_invalid_fields": 1570,
        "requiring_follow_up": 4094,
        "open_due_before_demo": 949,
        "fingerprint": "17e856456f25c2021ead8225b12e6257cb1ed4d1f0b946b98f361d9c503228f5",
    },
}

EXPECTED_INVALID_V3_CASES: dict[str, dict[str, Any]] = {
    "duplicate_id.csv": {"line": 52, "identifier": "C001", "code": "DUPLICATE_CATEGORY_ID"},
    "unknown_department.csv": {"line": 9, "identifier": "C008", "code": "UNKNOWN_DEPARTMENT"},
    "unknown_field.csv": {"line": 8, "identifier": "C007", "code": "UNKNOWN_FIELD"},
    "unsafe_closure.csv": {"line": 18, "identifier": "C017", "code": "UNSAFE_AUTO_RESOLUTION"},
}


@dataclass(frozen=True)
class VersionEvaluationSummary:
    version: str
    departments: int
    categories: int
    local_rules: int
    fields: int
    total: int
    new_count: int
    open_count: int
    local_overrides: int
    policy_review_required: int
    identity_protected: int
    with_missing_fields: int
    with_invalid_fields: int
    requiring_follow_up: int
    open_due_before_demo: int
    fingerprint: str
    sample_rows: tuple[dict[str, Any], ...]


def evaluate_version(
    dataset_dir: Path,
    version: str,
    *,
    demo_date: date = DEMO_DATE,
    report_path: Path | None = None,
) -> VersionEvaluationSummary:
    version_dir = dataset_dir / version
    loaded = load_policy_snapshot_from_dir(version_dir, policy_version=version)
    if not loaded.valid or loaded.snapshot is None:
        raise RuntimeError(f"Failed to load {version} snapshot: {loaded.errors}")
    snapshot = loaded.snapshot

    cases_path = version_dir / "policy_cases.csv"
    if not cases_path.is_file():
        raise FileNotFoundError(f"Missing evaluation file: {cases_path}")

    hasher = hashlib.sha256()
    total = 0
    new_count = 0
    open_count = 0
    local_overrides = 0
    policy_review_required = 0
    identity_protected = 0
    with_missing_fields = 0
    with_invalid_fields = 0
    requiring_follow_up = 0
    open_due_before_demo = 0
    sample_rows: list[dict[str, Any]] = []

    report_fp = report_path.open("w", encoding="utf-8", newline="\n") if report_path else None
    try:
        with cases_path.open("r", encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            for row in reader:
                total += 1
                test_id = (row["test_id"] or "").strip()
                state = (row["state"] or "").strip().upper()
                submitted_on = date.fromisoformat((row["submitted_on"] or "").strip())
                category_id = (row["category_id"] or "").strip()
                taluka = (row["taluka"] or "").strip()
                answers_json = row["answers_json"] or "{}"

                if state == "NEW":
                    new_count += 1
                elif state == "OPEN":
                    open_count += 1

                submitted_dt = datetime(
                    submitted_on.year,
                    submitted_on.month,
                    submitted_on.day,
                    0,
                    0,
                    0,
                    tzinfo=ASIA_KOLKATA,
                ).astimezone(UTC)

                eff = resolve_effective_policy(
                    snapshot,
                    category_id=category_id,
                    taluka_name=taluka,
                    submitted_at=submitted_dt,
                    answers=answers_json,
                )

                due_date = compute_effective_due_date(submitted_on, eff.effective_sla_days)
                due_iso = due_date.isoformat()

                if eff.local_rule_applied:
                    local_overrides += 1
                if eff.human_review_required:
                    policy_review_required += 1
                if eff.identity_protected:
                    identity_protected += 1
                if eff.missing_fields:
                    with_missing_fields += 1
                if eff.invalid_fields:
                    with_invalid_fields += 1
                if eff.requires_follow_up:
                    requiring_follow_up += 1
                if state == "OPEN" and due_date < demo_date:
                    open_due_before_demo += 1

                invalid_ids = [issue.field_id for issue in eff.invalid_fields]
                canonical_row = [
                    test_id,
                    eff.effective_department_id,
                    due_iso,
                    eff.human_review_required,
                    eff.identity_protected,
                    list(eff.missing_fields),
                    invalid_ids,
                    eff.evidence_mode.fingerprint_value,
                    eff.escalation_hours_str,
                ]
                line = json.dumps(canonical_row, separators=(",", ":"), ensure_ascii=False) + "\n"
                hasher.update(line.encode("utf-8"))

                anonymized = {
                    "test_id": test_id,
                    "state": state,
                    "category_id": category_id,
                    "taluka": taluka,
                    "effective_department_id": eff.effective_department_id,
                    "effective_sla_days": eff.effective_sla_days,
                    "effective_due_date": due_iso,
                    "human_review_required": eff.human_review_required,
                    "identity_protected": eff.identity_protected,
                    "missing_fields": list(eff.missing_fields),
                    "invalid_fields": invalid_ids,
                    "evidence_mode": eff.evidence_mode.fingerprint_value,
                    "escalation_hours": eff.escalation_hours_str,
                }
                if len(sample_rows) < 5:
                    sample_rows.append(anonymized)
                if report_fp is not None:
                    report_fp.write(json.dumps(anonymized, separators=(",", ":")) + "\n")
    finally:
        if report_fp is not None:
            report_fp.close()

    return VersionEvaluationSummary(
        version=version,
        departments=len(snapshot.departments),
        categories=len(snapshot.categories),
        local_rules=len(snapshot.local_rules),
        fields=len(snapshot.fields),
        total=total,
        new_count=new_count,
        open_count=open_count,
        local_overrides=local_overrides,
        policy_review_required=policy_review_required,
        identity_protected=identity_protected,
        with_missing_fields=with_missing_fields,
        with_invalid_fields=with_invalid_fields,
        requiring_follow_up=requiring_follow_up,
        open_due_before_demo=open_due_before_demo,
        fingerprint=hasher.hexdigest(),
        sample_rows=tuple(sample_rows),
    )


def evaluate_invalid_v3_cases(dataset_dir: Path) -> list[dict[str, Any]]:
    """Validate each official invalid_V3 master against an in-memory copy of V3."""
    v3_dir = dataset_dir / "V3"
    invalid_dir = dataset_dir / "invalid_V3"
    base_texts = {
        fname: (v3_dir / fname).read_text(encoding="utf-8-sig")
        for fname in REQUIRED_SNAPSHOT_FILES
    }
    results: list[dict[str, Any]] = []
    for filename, expected in EXPECTED_INVALID_V3_CASES.items():
        mutated = dict(base_texts)
        mutated["grievance_category_master.csv"] = (invalid_dir / filename).read_text(
            encoding="utf-8-sig"
        )
        res = load_policy_snapshot_from_csv_texts(
            policy_version="V3",
            csv_texts=mutated,
        )
        matched = any(
            err.file == "grievance_category_master.csv"
            and err.line == expected["line"]
            and err.identifier == expected["identifier"]
            and err.code == expected["code"]
            for err in res.errors
        )
        results.append(
            {
                "file": filename,
                "rejected": not res.valid,
                "matched_expected": matched,
                "expected": expected,
                "errors": [e.model_dump(mode="json") for e in res.errors],
            }
        )
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Evaluate official HackFusion 4.0 Live Policy Update datasets offline."
    )
    parser.add_argument(
        "--dataset-dir",
        type=Path,
        required=True,
        help="Path to HackFusion_Policy_Updates directory.",
    )
    parser.add_argument(
        "--version",
        choices=("V2", "V3", "V4"),
        help="Evaluate a single version.",
    )
    parser.add_argument(
        "--all-versions",
        action="store_true",
        help="Evaluate V2, V3, V4 and all four invalid_V3 snapshots.",
    )
    parser.add_argument(
        "--report-dir",
        type=Path,
        default=None,
        help="Optional directory to write anonymized JSONL evaluation reports.",
    )
    args = parser.parse_args(argv)

    versions = ("V2", "V3", "V4") if (args.all_versions or not args.version) else (args.version,)
    all_ok = True

    if args.report_dir is not None:
        args.report_dir.mkdir(parents=True, exist_ok=True)

    print("=== OFFICIAL INVALID V3 VALIDATION ===")
    invalid_results = evaluate_invalid_v3_cases(args.dataset_dir)
    for item in invalid_results:
        status = "PASS" if (item["rejected"] and item["matched_expected"]) else "FAIL"
        if status != "PASS":
            all_ok = False
        first_err = item["errors"][0] if item["errors"] else {}
        print(
            f"[{status}] {item['file']}: rejected={item['rejected']} "
            f"line={first_err.get('line')} id={first_err.get('identifier')} "
            f"code={first_err.get('code')} msg={first_err.get('message')}"
        )

    print("\n=== OFFICIAL 24,000-CASE EVALUATION ===")
    for ver in versions:
        rep_path = (args.report_dir / f"{ver.lower()}_anonymized_report.jsonl") if args.report_dir else None
        summary = evaluate_version(args.dataset_dir, ver, report_path=rep_path)
        exp = EXPECTED_VERSION_STATS[ver]
        checks = {
            "departments": (summary.departments, exp["departments"]),
            "categories": (summary.categories, exp["categories"]),
            "local_rules": (summary.local_rules, exp["local_rules"]),
            "fields": (summary.fields, exp["fields"]),
            "total": (summary.total, exp["total"]),
            "new": (summary.new_count, exp["new"]),
            "open": (summary.open_count, exp["open"]),
            "local_overrides": (summary.local_overrides, exp["local_overrides"]),
            "policy_review_required": (summary.policy_review_required, exp["policy_review_required"]),
            "identity_protected": (summary.identity_protected, exp["identity_protected"]),
            "with_missing_fields": (summary.with_missing_fields, exp["with_missing_fields"]),
            "with_invalid_fields": (summary.with_invalid_fields, exp["with_invalid_fields"]),
            "requiring_follow_up": (summary.requiring_follow_up, exp["requiring_follow_up"]),
            "open_due_before_demo": (summary.open_due_before_demo, exp["open_due_before_demo"]),
            "fingerprint": (summary.fingerprint, exp["fingerprint"]),
        }
        mismatches = {k: v for k, v in checks.items() if v[0] != v[1]}
        status = "PASS" if not mismatches else "FAIL"
        if mismatches:
            all_ok = False
        print(
            f"[{status}] {ver}: total={summary.total} NEW={summary.new_count} OPEN={summary.open_count} "
            f"overrides={summary.local_overrides} review={summary.policy_review_required} "
            f"protected={summary.identity_protected} missing={summary.with_missing_fields} "
            f"invalid={summary.with_invalid_fields} follow_up={summary.requiring_follow_up} "
            f"overdue_open={summary.open_due_before_demo}"
        )
        print(f"       fingerprint={summary.fingerprint}")
        if mismatches:
            print(f"       MISMATCHES: {json.dumps(mismatches, indent=2)}")

    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
