from fastapi import FastAPI

from scripts.verify_api import (
    MANDATORY_CHECKS,
    VerificationResults,
    _assert_paginated_response,
    _verify_reference_route_registration,
)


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


class _Response:
    def __init__(self, status_code, body):
        self.status_code = status_code
        self._body = body

    def json(self):
        return self._body


def _paginated_body(items, page=1, page_size=20, total_items=1):
    total_pages = (total_items + page_size - 1) // page_size
    return {
        "items": items,
        "page": page,
        "page_size": page_size,
        "total_items": total_items,
        "total_pages": total_pages,
        "has_next": page < total_pages,
        "has_previous": page > 1,
    }


def test_empty_category_page_is_not_auto_passed():
    response = _Response(200, _paginated_body([], total_items=1))
    assert not _assert_paginated_response(
        response,
        page=1,
        page_size=20,
        total_items=1,
        independent_ids=["C1"],
        item_allowlist={"category_id", "category", "subcategory"},
        id_key="category_id",
    )


def test_empty_department_page_is_not_auto_passed():
    response = _Response(200, _paginated_body([], total_items=1))
    assert not _assert_paginated_response(
        response,
        page=1,
        page_size=20,
        total_items=1,
        independent_ids=["D1"],
        item_allowlist={"department_id", "department_name", "service_scope"},
        id_key="department_id",
    )


def test_empty_taluka_page_is_not_auto_passed():
    response = _Response(200, _paginated_body([], total_items=1))
    assert not _assert_paginated_response(
        response,
        page=1,
        page_size=20,
        total_items=1,
        independent_ids=["Mukhed"],
        item_allowlist={"name"},
        id_key="name",
    )


def test_incorrect_navigation_metadata_fails():
    body = _paginated_body([
        {"category_id": "C1", "category": "C", "subcategory": "S"}
    ])
    body["has_previous"] = True
    assert not _assert_paginated_response(
        _Response(200, body),
        page=1,
        page_size=20,
        total_items=1,
        independent_ids=["C1"],
        item_allowlist={"category_id", "category", "subcategory"},
        id_key="category_id",
    )


def test_department_category_membership_mismatch_fails():
    body = _paginated_body([
        {"category_id": "C2", "category": "C", "subcategory": "S"}
    ])
    assert not _assert_paginated_response(
        _Response(200, body),
        page=1,
        page_size=20,
        total_items=1,
        independent_ids=["C1"],
        item_allowlist={"category_id", "category", "subcategory"},
        id_key="category_id",
    )


def test_department_category_pagination_supports_more_than_twenty():
    independent_ids = [f"C{i:03}" for i in range(1, 26)]
    first_items = [
        {"category_id": category_id, "category": "C", "subcategory": "S"}
        for category_id in independent_ids[:20]
    ]
    second_items = [
        {"category_id": category_id, "category": "C", "subcategory": "S"}
        for category_id in independent_ids[20:]
    ]
    allowlist = {"category_id", "category", "subcategory"}
    assert _assert_paginated_response(
        _Response(200, _paginated_body(
            first_items,
            page=1,
            page_size=20,
            total_items=25,
        )),
        page=1,
        page_size=20,
        total_items=25,
        independent_ids=independent_ids[:20],
        item_allowlist=allowlist,
        id_key="category_id",
    )
    assert _assert_paginated_response(
        _Response(200, _paginated_body(
            second_items,
            page=2,
            page_size=20,
            total_items=25,
        )),
        page=2,
        page_size=20,
        total_items=25,
        independent_ids=independent_ids[20:],
        item_allowlist=allowlist,
        id_key="category_id",
    )


def test_duplicate_registered_reference_routes_are_detected():
    application = FastAPI()
    for path in (
        "/api/v1/categories",
        "/api/v1/categories/{category_id}",
        "/api/v1/departments",
        "/api/v1/departments/{department_id}",
        "/api/v1/departments/{department_id}/categories",
        "/api/v1/talukas",
        "/api/v1/talukas/validate",
    ):
        application.add_api_route(path, lambda: None, methods=["GET"])
        application.add_api_route(path, lambda: None, methods=["GET"])
    openapi = application.openapi()
    assert not _verify_reference_route_registration(application, openapi)
