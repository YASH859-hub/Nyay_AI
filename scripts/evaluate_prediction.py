"""Evaluate a historical-rate baseline with a chronological holdout."""
import argparse
import csv
import json
from datetime import date
from pathlib import Path

from backend.app.intelligence.prediction.predict import fit, estimate

ROOT = Path(__file__).resolve().parents[1]


def metrics(pairs):
    tp = sum(p and y for p, y in pairs)
    fp = sum(p and not y for p, y in pairs)
    fn = sum(not p and y for p, y in pairs)
    tn = len(pairs) - tp - fp - fn
    precision = tp / (tp + fp) if tp + fp else 0
    recall = tp / (tp + fn) if tp + fn else 0
    return {"tp": tp, "fp": fp, "fn": fn, "tn": tn, "missed_breaches": fn,
            "precision": precision, "recall": recall,
            "f1": 2 * precision * recall / (precision + recall) if precision + recall else 0}


def evaluate(path):
    with Path(path).open(encoding="utf-8-sig", newline="") as stream:
        raw = list(csv.DictReader(stream))
    rows = []
    for r in raw:
        try:
            start = date.fromisoformat(r["submission_date"])
            end = date.fromisoformat(r["resolution_date"])
            sla = int(r["sla_days"])
            if end < start or sla <= 0:
                continue
            rows.append((start, end, r["category_id"], (end-start).days > sla))
        except (ValueError, KeyError):
            continue
    rows.sort()
    if len(rows) < 5:
        raise ValueError("Insufficient completed records")
    cutoff = rows[int(len(rows) * .8)][0]
    # Training outcomes must already have been known at the cutoff.
    train = [(cat, late) for start, end, cat, late in rows if start < cutoff and end < cutoff]
    test = [(cat, late) for start, end, cat, late in rows if start >= cutoff]
    model = fit(train)
    predictions = []
    for cat, late in test:
        rate = estimate(cat, model)["late_fraction"]
        predictions.append((rate is not None and rate >= .5, late))
    return {"completed": len(rows), "excluded": len(raw)-len(rows), "cutoff": str(cutoff),
            "training": len(train), "holdout": len(test), "experimental": True,
            "label": "elapsed calendar days > configured SLA",
            "features": ["category_id"], "threshold": .5,
            "historical_rate": metrics(predictions),
            "sla_arithmetic_at_deadline": metrics([(True, late) for _, late in test]),
            "note": "Deadline comparator flags every case at deadline; it is not an early prediction."}


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--csv", type=Path, default=ROOT / "data/raw/mock_grievance_history.csv")
    p.add_argument("--output", type=Path)
    args = p.parse_args()
    result = json.dumps(evaluate(args.csv), indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(result + "\n")
    print(result)
