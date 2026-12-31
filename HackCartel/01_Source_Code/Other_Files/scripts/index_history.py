"""Profile, validate, redact, and split mock grievance history for retrieval (D01/D03).

Read-only with respect to data/raw/. Never embeds, writes to PostgreSQL, or modifies raw CSVs.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
RAW_DIR = REPO_ROOT / "data" / "raw"

RESOLVED_STATUSES = frozenset({"Resolved", "Closed"})
ACTIVE_STATUSES = frozenset({"Submitted", "In Progress"})

_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_AADHAAR_RE = re.compile(r"\b\d{4}[\s-]\d{4}[\s-]\d{4}\b")
_LONG_DIGITS_RE = re.compile(r"(?<!\w)(?:\+91[\s-]?)?\d{10,12}(?!\w)")
_PAN_RE = re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b")
_WHITESPACE_RE = re.compile(r"\s+")


def parse_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text == "true":
        return True
    if text == "false":
        return False
    raise ValueError(f"Expected boolean string, got {value!r}")


def redact_text(text: str) -> str:
    """Deterministically mask common personal identifiers in free text."""
    cleaned = _EMAIL_RE.sub("[REDACTED_EMAIL]", text)
    cleaned = _AADHAAR_RE.sub("[REDACTED_ID]", cleaned)
    cleaned = _PAN_RE.sub("[REDACTED_ID]", cleaned)
    cleaned = _LONG_DIGITS_RE.sub("[REDACTED_NUMBER]", cleaned)
    return _WHITESPACE_RE.sub(" ", cleaned).strip()


def compute_source_hash(*parts: str) -> str:
    payload = "\n".join(parts).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _read_csv_rows(path: Path, key_field: str) -> list[dict[str, str]]:
    seen: set[str] = set()
    rows: list[dict[str, str]] = []
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        for row in reader:
            identifier = (row.get(key_field) or "").strip()
            if not identifier or identifier in seen:
                raise ValueError(f"{path.name} line {reader.line_num}: missing or duplicate {key_field}")
            if None in row or None in row.values():
                raise ValueError(f"{path.name} line {reader.line_num}: malformed CSV columns")
            seen.add(identifier)
            rows.append({k: v.strip() for k, v in row.items()})
    if not rows:
        raise ValueError(f"{path.name}: no records")
    return rows


@dataclass(frozen=True)
class HistorySplit:
    eligible_evidence: list[dict[str, Any]]
    sensitive_resolved: list[dict[str, Any]]
    active_complaints: list[dict[str, Any]]
    excluded_unresolved_or_empty: list[dict[str, Any]]
    summary: dict[str, Any]


def _normalize_record(row: dict[str, str]) -> dict[str, Any]:
    complaint_redacted = redact_text(row["complaint_text"])
    resolution_redacted = redact_text(row["resolution_text"])
    sensitive = parse_bool(row["sensitive"])
    identity_hiding = parse_bool(row["identity_hiding"])
    ai_auto_closed = parse_bool(row["ai_auto_closed"])
    return {
        "grievance_id": row["grievance_id"],
        "category_id": row["category_id"],
        "category": row["category"],
        "subcategory": row["subcategory"],
        "department_id": row["department_id"],
        "broad_location_taluka": row["broad_location_taluka"],
        "broad_location_locality": row["broad_location_locality"],
        "submission_date": row["submission_date"],
        "resolution_date": row["resolution_date"],
        "status": row["status"],
        "priority": row["priority"],
        "sla_days": int(row["sla_days"]),
        "sensitive": sensitive,
        "identity_hiding": identity_hiding,
        "resolution_actor": row["resolution_actor"],
        "ai_auto_closed": ai_auto_closed,
        "data_origin": row["data_origin"],
        "complaint_text_redacted": complaint_redacted,
        "resolution_text_redacted": resolution_redacted,
        "source_hash": compute_source_hash(
            row["grievance_id"],
            row["category_id"],
            row["department_id"],
            row["broad_location_taluka"],
            complaint_redacted,
            resolution_redacted,
        ),
    }


def profile_and_split(raw_dir: Path = RAW_DIR) -> HistorySplit:
    departments = {
        r["department_id"]: r for r in _read_csv_rows(raw_dir / "department_directory.csv", "department_id")
    }
    categories = {
        r["category_id"]: r for r in _read_csv_rows(raw_dir / "grievance_category_master.csv", "category_id")
    }
    history_rows = _read_csv_rows(raw_dir / "mock_grievance_history.csv", "grievance_id")

    eligible_evidence: list[dict[str, Any]] = []
    sensitive_resolved: list[dict[str, Any]] = []
    active_complaints: list[dict[str, Any]] = []
    excluded_unresolved_or_empty: list[dict[str, Any]] = []

    status_counts: Counter[str] = Counter()
    actor_counts: Counter[str] = Counter()
    origin_counts: Counter[str] = Counter()
    talukas: set[str] = set()
    category_dept_mismatches = 0
    devanagari_rows = 0

    for raw in history_rows:
        cat_id = raw["category_id"]
        dept_id = raw["department_id"]
        if cat_id not in categories:
            raise ValueError(f"Unmapped category_id {cat_id!r} in {raw['grievance_id']}")
        if dept_id not in departments:
            raise ValueError(f"Unmapped department_id {dept_id!r} in {raw['grievance_id']}")
        if departments[dept_id]["is_real_contact"].lower() != "false":
            raise ValueError(f"Department {dept_id!r} is not marked as synthetic")
        if dept_id != categories[cat_id]["responsible_department_id"]:
            category_dept_mismatches += 1

        if re.search(r"[\u0900-\u097F]", raw["complaint_text"] + raw["resolution_text"]):
            devanagari_rows += 1

        record = _normalize_record(raw)
        # Re-evaluate against current category master privacy flags (fail closed).
        master_sensitive = parse_bool(categories[cat_id]["sensitive"])
        master_identity_hiding = parse_bool(categories[cat_id]["identity_hiding"])
        if master_sensitive and not record["sensitive"]:
            record["sensitive"] = True
        if master_identity_hiding and not record["identity_hiding"]:
            record["identity_hiding"] = True

        status_counts[record["status"]] += 1
        actor_counts[record["resolution_actor"]] += 1
        origin_counts[record["data_origin"]] += 1
        talukas.add(record["broad_location_taluka"])

        if record["status"] in RESOLVED_STATUSES:
            if not record["resolution_text_redacted"]:
                excluded_unresolved_or_empty.append(record)
            elif record["sensitive"] or record["identity_hiding"]:
                sensitive_resolved.append(record)
            else:
                eligible_evidence.append(record)
        elif record["status"] in ACTIVE_STATUSES:
            active_complaints.append(record)
        else:
            excluded_unresolved_or_empty.append(record)

    summary = {
        "total_history": len(history_rows),
        "departments": len(departments),
        "categories": len(categories),
        "talukas_count": len(talukas),
        "talukas": sorted(talukas),
        "category_dept_mismatches": category_dept_mismatches,
        "devanagari_rows": devanagari_rows,
        "status_counts": dict(status_counts),
        "resolution_actor_counts": dict(actor_counts),
        "data_origin_counts": dict(origin_counts),
        "splits": {
            "eligible_non_sensitive_evidence": len(eligible_evidence),
            "sensitive_resolved_restricted": len(sensitive_resolved),
            "active_complaints_for_incidents": len(active_complaints),
            "excluded_unresolved_or_empty": len(excluded_unresolved_or_empty),
        },
        "encoding": "utf-8-sig",
    }
    return HistorySplit(
        eligible_evidence=eligible_evidence,
        sensitive_resolved=sensitive_resolved,
        active_complaints=active_complaints,
        excluded_unresolved_or_empty=excluded_unresolved_or_empty,
        summary=summary,
    )


def write_jsonl(path: Path, records: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as stream:
        for record in records:
            stream.write(json.dumps(record, ensure_ascii=False) + "\n")


def main() -> None:
    parser = argparse.ArgumentParser(description="Profile and split mock grievance history (D01/D03).")
    parser.add_argument("--raw-dir", type=Path, default=RAW_DIR, help="Directory with read-only raw CSVs.")
    parser.add_argument(
        "--write-dir",
        type=Path,
        default=None,
        help="Optional output directory for redacted JSONL splits (e.g. data/processed/retrieval).",
    )
    args = parser.parse_args()

    result = profile_and_split(args.raw_dir)
    print(json.dumps(result.summary, indent=2, ensure_ascii=False))

    if args.write_dir is not None:
        write_jsonl(args.write_dir / "resolved_evidence_non_sensitive.jsonl", result.eligible_evidence)
        write_jsonl(args.write_dir / "resolved_sensitive_restricted.jsonl", result.sensitive_resolved)
        write_jsonl(args.write_dir / "active_complaints.jsonl", result.active_complaints)
        (args.write_dir / "profile_summary.json").write_text(
            json.dumps(result.summary, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )


if __name__ == "__main__":
    main()
