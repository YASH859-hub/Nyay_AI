"""Validate the synthetic pack locally. Never emit complaint text or contacts."""
import argparse
import csv
import json
from collections import Counter
from datetime import date
from pathlib import Path

RAW = Path(__file__).resolve().parents[1] / "data" / "raw"
FILES = {
    "departments": ("department_directory.csv", "department_id",
                    {"department_id", "department_name", "is_real_contact"}),
    "categories": ("grievance_category_master.csv", "category_id",
                   {"category_id", "responsible_department_id", "sla_days"}),
    "history": ("mock_grievance_history.csv", "grievance_id",
                {"grievance_id", "category_id", "department_id", "broad_location_taluka",
                 "submission_date", "resolution_date"}),
}
TALUKAS = frozenset("Nanded;Ardhapur;Mudkhed;Bhokar;Biloli;Degloor;Kandhar;Loha;Naigaon;Hadgaon;Kinwat;Mahur;Dharmabad;Umri;Himayatnagar;Mukhed".split(";"))


def validate(folder=RAW):
    tables, reports = {}, {}
    for name, (filename, key, required) in FILES.items():
        with (Path(folder) / filename).open(encoding="utf-8-sig", newline="") as stream:
            reader = csv.DictReader(stream)
            headers = reader.fieldnames or []
            if not required.issubset(headers) or len(headers) != len(set(headers)):
                raise ValueError(f"{filename}: missing or duplicate headers")
            rows = list(reader)
        counts = Counter((r.get(key) or "").strip() for r in rows)
        tables[name] = rows
        reports[name] = {"total": len(rows), "accepted": 0, "quarantined": 0,
                         "duplicate_ids": sum(n - 1 for k, n in counts.items() if k and n > 1),
                         "null_required": sum(not (r.get(k) or "").strip()
                                              for r in rows for k in required
                                              if k != "resolution_date"),
                         "diagnostics": []}
        for index, row in enumerate(rows, 2):
            errors = []
            ident = (row.get(key) or "").strip()
            if None in row or any(v is None for v in row.values()):
                errors.append("malformed_columns")
            if not ident or counts[ident] != 1:
                errors.append("missing_or_duplicate_id")
            if any(not (row.get(k) or "").strip() for k in required if k != "resolution_date"):
                errors.append("missing_required")
            if name == "departments" and (row.get("is_real_contact") or "").lower() != "false":
                errors.append("non_synthetic_contact")
            if name == "categories":
                try:
                    if int(row.get("sla_days", "")) <= 0:
                        errors.append("invalid_sla")
                except (ValueError, TypeError):
                    errors.append("invalid_sla")
            if name == "history":
                try:
                    submitted = date.fromisoformat(row.get("submission_date") or "")
                    resolved = row.get("resolution_date")
                    if resolved and date.fromisoformat(resolved) < submitted:
                        errors.append("resolution_before_submission")
                except ValueError:
                    errors.append("invalid_date")
            row["_errors"] = errors
            row["_line"] = index

    valid_depts = {r["department_id"] for r in tables["departments"] if not r["_errors"]}
    for r in tables["categories"]:
        if r.get("responsible_department_id") not in valid_depts:
            r["_errors"].append("orphan_department")
    valid_cats = {r["category_id"]: r["responsible_department_id"]
                  for r in tables["categories"] if not r["_errors"]}
    for r in tables["history"]:
        if r.get("category_id") not in valid_cats:
            r["_errors"].append("orphan_category")
        if r.get("department_id") not in valid_depts:
            r["_errors"].append("orphan_department")
        if r.get("category_id") in valid_cats and valid_cats[r["category_id"]] != r.get("department_id"):
            r["_errors"].append("department_category_mismatch")
        if r.get("broad_location_taluka") not in TALUKAS:
            r["_errors"].append("unknown_taluka")
    for name, rows in tables.items():
        report = reports[name]
        for r in rows:
            if r["_errors"]:
                report["quarantined"] += 1
                # Line number is safe even when the ID contains untrusted text.
                report["diagnostics"].append({"line": r["_line"], "errors": sorted(set(r["_errors"]))})
            else:
                report["accepted"] += 1
    return reports


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--folder", type=Path, default=RAW)
    args = parser.parse_args()
    result = validate(args.folder)
    print(json.dumps(result, indent=2))
    raise SystemExit(int(any(r["quarantined"] for r in result.values())))
