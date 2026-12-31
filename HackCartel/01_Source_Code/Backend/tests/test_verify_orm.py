from io import StringIO

from scripts.verify_orm import (
    MANDATORY_CHECKS,
    _all_mandatory_passed,
    _compare_check_constraints,
    _compare_indexes,
    _redact_report,
    _report_is_redacted,
    _rls_check,
    _zero_count_check,
)
from backend.app.models import Department, HistoricalGrievance


def _passing_results():
    return {name: True for name in MANDATORY_CHECKS}


def test_failed_required_constraint_fails_overall_verification():
    mapped_checks = [
        {"sqltext": "resolution_date IS NULL OR resolution_date >= submission_date"},
        {"sqltext": "data_origin = 'SYNTHETIC_DEMO'::text"},
        {"sqltext": "sla_days > 0"},
    ]
    assert _compare_check_constraints(HistoricalGrievance, mapped_checks)
    assert not _compare_check_constraints(HistoricalGrievance, mapped_checks[:-1])

    results = _passing_results()
    results["check_constraints"] = False
    assert not _all_mandatory_passed(results)


def test_missing_required_index_is_detected():
    passed, missing = _compare_indexes(HistoricalGrievance, [])
    assert passed is False
    assert set(missing) == {"history_category_date", "history_department"}


def test_incorrect_indexed_columns_are_detected():
    indexes = [
        {
            "name": "history_category_date",
            "column_names": ["category_id", "resolution_date"],
            "expressions": [],
            "unique": False,
            "dialect_options": {"postgresql_using": "btree"},
        },
        {
            "name": "history_department",
            "column_names": ["category_id"],
            "expressions": [],
            "unique": False,
            "dialect_options": {"postgresql_using": "btree"},
        },
    ]
    passed, missing = _compare_indexes(HistoricalGrievance, indexes)
    assert passed is False
    assert "history_department" in missing


def test_index_column_order_and_method_are_part_of_comparison():
    indexes = [
        {
            "name": "history_category_date",
            "column_names": ["resolution_date", "category_id"],
            "expressions": [],
            "unique": False,
            "dialect_options": {"postgresql_using": "hash"},
        },
        {
            "name": "history_department",
            "column_names": ["department_id"],
            "expressions": [],
            "unique": False,
            "dialect_options": {"postgresql_using": "btree"},
        },
    ]
    assert not _compare_indexes(HistoricalGrievance, indexes)[0]


def test_mock_contact_constraint_is_required():
    assert not _compare_check_constraints(Department, [])


def test_invalid_sla_and_date_checks_fail_mandatory_results():
    results = _passing_results()
    results["category_invalid_sla"] = _zero_count_check(1)
    results["history_invalid_sla"] = _zero_count_check(0)
    results["invalid_date_ordering"] = _zero_count_check(1)
    assert not _all_mandatory_passed(results)


def test_disabled_rls_fails_mandatory_result():
    flags = {
        "department_directory": True,
        "grievance_category_master": True,
        "mock_grievance_history": False,
        "talukas": True,
    }
    results = _passing_results()
    results["rls_enabled"] = _rls_check(flags)
    assert not _all_mandatory_passed(results)


def test_skipped_mandatory_check_cannot_pass():
    results = _passing_results()
    results["required_indexes"] = None
    assert not _all_mandatory_passed(results)


def test_cli_output_redacts_synthetic_sensitive_canaries():
    canaries = (
        "postgresql://test-user:test-password@db.example.invalid/private",
        "CANARY_COMPLAINT_TEXT",
        "CANARY_RESOLUTION_TEXT",
        "CANARY_CITIZEN_FEEDBACK",
        "canary-contact@example.invalid",
        "CANARY_WEBHOOK_TOKEN",
    )
    report = "Verification output: " + " | ".join(canaries)
    stdout = StringIO()
    print(_redact_report(report, canaries), file=stdout)
    captured = stdout.getvalue()
    assert _report_is_redacted(captured, canaries)
    assert captured.count("[REDACTED]") == len(canaries)


def test_department_contact_unique_index_matches_constraint_managed_index():
    indexes = [{
        "name": "department_directory_department_name_key",
        "column_names": ["department_name"],
        "expressions": [],
        "unique": True,
        "dialect_options": {"postgresql_using": "btree"},
    }]
    assert _compare_indexes(Department, indexes)[0]
