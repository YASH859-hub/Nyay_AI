import csv
from shutil import copytree

import pytest

from scripts.validate_datasets import RAW, validate
from backend.app.automation.recipients import Channel, resolve_recipient


def test_pack_reconciles():
    reports = validate()
    assert [reports[k]["total"] for k in ("departments", "categories", "history")] == [20, 30, 800]
    for report in reports.values():
        assert report["accepted"] + report["quarantined"] == report["total"]
        assert report["quarantined"] == 0, report["diagnostics"][:5]
    assert validate() == reports  # read-only and repeatable


def test_invalid_fixture_is_quarantined(tmp_path):
    folder = copytree(RAW, tmp_path / "raw")
    path = folder / "mock_grievance_history.csv"
    with path.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        fields, rows = reader.fieldnames, list(reader)
    rows[0]["category_id"] = "bad"
    rows[1]["submission_date"] = "not-a-date"
    rows[2]["grievance_id"] = rows[3]["grievance_id"]
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    result = validate(folder)["history"]
    assert result["quarantined"] == 4
    assert result["accepted"] == 796
    assert "orphan_category" in result["diagnostics"][0]["errors"]


@pytest.mark.parametrize("alias", ["demo-pwd@example.invalid", "D001", "https://example.com", "", "MOCK-WEBHOOK-D001"])
def test_directory_destinations_rejected(alias):
    with pytest.raises(ValueError):
        resolve_recipient(alias, Channel.EMAIL)


def test_only_fixed_mock_routes():
    assert {resolve_recipient("citizen-demo", channel) for channel in Channel} == {
        "/internal/mock/email", "/internal/mock/sms", "/internal/mock/whatsapp"}
