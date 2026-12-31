"""Offline unit tests for D01/D03 history profiling, redaction, and evaluation fixtures."""
from __future__ import annotations

import json
from pathlib import Path

from scripts.index_history import profile_and_split, redact_text

REPO_ROOT = Path(__file__).resolve().parents[2]
EVAL_FIXTURE = REPO_ROOT / "data" / "evaluation" / "retrieval_queries.jsonl"


def test_history_profile_and_splits():
    result = profile_and_split()
    summary = result.summary

    assert summary["departments"] == 20
    assert summary["categories"] == 30
    assert summary["total_history"] == 800
    assert summary["talukas_count"] == 16
    assert summary["category_dept_mismatches"] == 0

    splits = summary["splits"]
    assert splits["eligible_non_sensitive_evidence"] == 435
    assert splits["sensitive_resolved_restricted"] == 61
    assert splits["active_complaints_for_incidents"] == 304
    assert splits["excluded_unresolved_or_empty"] == 0
    assert sum(splits.values()) == 800


def test_unresolved_and_sensitive_excluded_from_eligible_pool():
    result = profile_and_split()
    for row in result.eligible_evidence:
        assert row["status"] in {"Resolved", "Closed"}
        assert row["sensitive"] is False
        assert row["identity_hiding"] is False
        assert row["resolution_text_redacted"]
        assert len(row["source_hash"]) == 64

    for row in result.active_complaints:
        assert row["status"] in {"Submitted", "In Progress"}


def test_redact_text_masks_identifiers():
    raw = "Call +91 9876543210 or email citizen@example.com, Aadhaar 1234 5678 9012, PAN ABCDE1234F."
    redacted = redact_text(raw)
    assert "9876543210" not in redacted
    assert "citizen@example.com" not in redacted
    assert "1234 5678 9012" not in redacted
    assert "ABCDE1234F" not in redacted
    assert "[REDACTED_NUMBER]" in redacted
    assert "[REDACTED_EMAIL]" in redacted
    assert "[REDACTED_ID]" in redacted


def test_retrieval_eval_fixture_coverage():
    result = profile_and_split()
    eligible_ids = {row["grievance_id"] for row in result.eligible_evidence}

    records = [
        json.loads(line)
        for line in EVAL_FIXTURE.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert len(records) >= 5

    query_types = {r["query_type"] for r in records}
    assert {"positive_match", "cross_language_paraphrase", "weak_no_match"}.issubset(query_types)

    locales = {r["locale"] for r in records}
    assert {"en", "hi", "mr"}.issubset(locales)

    for rec in records:
        if rec["expected_behavior"] == "match":
            assert rec["expected_grievance_ids"]
            assert set(rec["expected_grievance_ids"]).issubset(eligible_ids)
        else:
            assert rec["expected_behavior"] == "abstain"
            assert rec["expected_grievance_ids"] == []
