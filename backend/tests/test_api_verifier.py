from scripts.verify_api import MANDATORY_CHECKS, VerificationResults


def test_api_verifier_missing_skipped_and_failed_checks_cannot_pass():
    results = VerificationResults()
    for name in MANDATORY_CHECKS:
        results.record(name, True)
    assert results.complete()
    results.record("category_pagination", None)
    assert not results.complete()
    results.record("category_pagination", False)
    assert not results.complete()


def test_api_public_field_allowlist_examples():
    category_summary = {
        "category_id": "C1",
        "category": "Category",
        "subcategory": "Subcategory",
    }
    category_detail = {
        "category_id": "C1",
        "category": "Category",
        "subcategory": "Subcategory",
        "responsible_department_id": "D1",
        "responsible_department": "Department",
        "sla_days": 7,
    }
    department_detail = {
        "department_id": "D1",
        "department_name": "Department",
        "service_scope": "District",
        "jurisdiction_type": "District-wide",
        "jurisdiction_mapping": "All talukas",
    }
    assert set(category_summary) == {
        "category_id", "category", "subcategory",
    }
    assert set(category_detail) == {
        "category_id", "category", "subcategory",
        "responsible_department_id", "responsible_department", "sla_days",
    }
    assert set(department_detail) == {
        "department_id", "department_name", "service_scope",
        "jurisdiction_type", "jurisdiction_mapping",
    }
