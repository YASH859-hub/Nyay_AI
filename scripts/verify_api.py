from __future__ import annotations

import io
from typing import TextIO

from fastapi.testclient import TestClient
from sqlalchemy import func, select, text
from sqlalchemy.exc import SQLAlchemyError

from backend.app.core.exceptions import DatabaseConfigurationError
from backend.app.database.connection import dispose_engine, get_engine
from backend.app.database.session import get_session_factory
from backend.app.main import app
from backend.app.models import Department, GrievanceCategory, Taluka


MANDATORY_CHECKS = frozenset({
    "application_import",
    "swagger",
    "redoc",
    "openapi",
    "unique_routes",
    "unique_operation_ids",
    "category_listing",
    "category_detail",
    "category_pagination",
    "department_listing",
    "department_detail",
    "department_categories",
    "taluka_listing",
    "taluka_validation",
    "public_projections",
    "read_only",
    "session_cleanup",
})


class VerificationResults:
    def __init__(self) -> None:
        self.checks: dict[str, bool | None] = {}

    def record(self, name: str, result: bool | None) -> None:
        self.checks[name] = result

    def complete(self) -> bool:
        return all(self.checks.get(name) is True for name in MANDATORY_CHECKS)


def _status(output: TextIO, label: str, result: bool | None) -> None:
    state = "SKIPPED" if result is None else "PASS" if result else "FAIL"
    print(f"{label:<35} {state}", file=output)


def _registered_method_path_pairs(application) -> set[tuple[str, str]]:
    pairs: set[tuple[str, str]] = set()

    def visit(routes, prefix: str = "") -> None:
        for route in routes:
            path = getattr(route, "path", None)
            methods = getattr(route, "methods", None)
            if path is not None and methods:
                for method in methods:
                    pairs.add((method, prefix + path))
            original_router = getattr(route, "original_router", None)
            if original_router is not None:
                context = getattr(route, "include_context", None)
                nested_prefix = getattr(context, "prefix", None) or ""
                visit(getattr(original_router, "routes", ()), prefix + nested_prefix)

    visit(application.routes)
    return pairs


def _count_registered_pairs(application, method: str, path: str) -> int:
    count = 0

    def visit(routes, prefix: str = "") -> None:
        nonlocal count
        for route in routes:
            route_path = getattr(route, "path", None)
            if route_path is not None and prefix + route_path == path:
                count += method in getattr(route, "methods", set())
            original_router = getattr(route, "original_router", None)
            if original_router is not None:
                context = getattr(route, "include_context", None)
                nested_prefix = getattr(context, "prefix", None) or ""
                visit(getattr(original_router, "routes", ()), prefix + nested_prefix)

    visit(application.routes)
    return count


def _verify_reference_route_registration(application, openapi: dict) -> bool:
    expected = {
        ("GET", "/api/v1/categories"),
        ("GET", "/api/v1/categories/{category_id}"),
        ("GET", "/api/v1/departments"),
        ("GET", "/api/v1/departments/{department_id}"),
        ("GET", "/api/v1/departments/{department_id}/categories"),
        ("GET", "/api/v1/talukas"),
        ("GET", "/api/v1/talukas/validate"),
    }
    return (
        all(
            _count_registered_pairs(application, method, path) == 1
            for method, path in expected
        )
        and all(path in openapi["paths"] for _, path in expected)
        and all(
            "get" in openapi["paths"][path]
            for _, path in expected
        )
    )


def _assert_paginated_response(
    response,
    *,
    page: int,
    page_size: int,
    total_items: int,
    independent_ids: list[str],
    item_allowlist: set[str],
    id_key: str,
) -> bool:
    if response.status_code != 200:
        return False
    body = response.json()
    required = {
        "items",
        "page",
        "page_size",
        "total_items",
        "total_pages",
        "has_next",
        "has_previous",
    }
    if set(body) != required:
        return False
    total_pages = (total_items + page_size - 1) // page_size
    if body["page"] != page:
        return False
    if body["page_size"] != page_size:
        return False
    if body["total_items"] != total_items:
        return False
    if body["total_pages"] != total_pages:
        return False
    if body["has_next"] != (page < total_pages):
        return False
    if body["has_previous"] != (page > 1):
        return False
    items = body["items"]
    if not isinstance(items, list) or len(items) != len(independent_ids):
        return False
    if any(set(item) != item_allowlist for item in items):
        return False
    return [item[id_key] for item in items] == independent_ids


def verify_api() -> int:
    output = io.StringIO()
    results = VerificationResults()
    results.record("application_import", app is not None)
    client = TestClient(app)
    results.record("swagger", client.get("/docs").status_code == 200)
    results.record("redoc", client.get("/redoc").status_code == 200)

    openapi_response = client.get("/openapi.json")
    results.record("openapi", openapi_response.status_code == 200)
    openapi = openapi_response.json()
    required_paths = {
        "/api/v1/categories",
        "/api/v1/categories/{category_id}",
        "/api/v1/departments",
        "/api/v1/departments/{department_id}",
        "/api/v1/departments/{department_id}/categories",
        "/api/v1/talukas",
        "/api/v1/talukas/validate",
    }
    results.record(
        "unique_routes",
        required_paths.issubset(openapi["paths"].keys())
        and _verify_reference_route_registration(app, openapi)
        and all(
            _count_registered_pairs(app, "GET", path) == 1
            for path in (
                "/health",
            )
        )
        and _count_registered_pairs(app, "POST", "/api/v1/policy/preview") == 1,
    )
    operation_ids = []
    for path_item in openapi["paths"].values():
        for method, operation in path_item.items():
            if method in {"get", "post", "put", "patch", "delete", "options"}:
                if isinstance(operation, dict) and "operationId" in operation:
                    operation_ids.append(operation["operationId"])
    results.record(
        "unique_operation_ids",
        len(operation_ids) == len(set(operation_ids)),
    )

    session = None
    pool = None
    try:
        session = get_session_factory()()
        pool = get_engine().pool
        connection = session.connection()
        connection.execute(text("SET TRANSACTION READ ONLY"))
        read_only = connection.execute(
            text("SHOW transaction_read_only")
        ).scalar_one() == "on"
        results.record("read_only", read_only)

        category_count = session.scalar(
            select(func.count()).select_from(GrievanceCategory)
        )
        category_response = client.get("/api/v1/categories?page=1&page_size=20")
        independent_first_categories = session.execute(text("""
            SELECT category_id
            FROM app.grievance_category_master
            ORDER BY category_id
            LIMIT 20 OFFSET 0
        """)).scalars().all()
        results.record(
            "category_listing",
            _assert_paginated_response(
                category_response,
                page=1,
                page_size=20,
                total_items=category_count,
                independent_ids=independent_first_categories,
                item_allowlist={"category_id", "category", "subcategory"},
                id_key="category_id",
            ),
        )

        second_category = client.get("/api/v1/categories?page=2&page_size=5")
        independent_second_categories = session.execute(text("""
            SELECT category_id
            FROM app.grievance_category_master
            ORDER BY category_id
            LIMIT 5 OFFSET 5
        """)).scalars().all()
        results.record(
            "category_pagination",
            _assert_paginated_response(
                second_category,
                page=2,
                page_size=5,
                total_items=category_count,
                independent_ids=independent_second_categories,
                item_allowlist={"category_id", "category", "subcategory"},
                id_key="category_id",
            ),
        )

        category_id = session.scalar(
            select(GrievanceCategory.category_id).order_by(
                GrievanceCategory.category_id
            ).limit(1)
        )
        if category_id:
            detail = client.get(f"/api/v1/categories/{category_id}")
            results.record(
                "category_detail",
                detail.status_code == 200
                and detail.json()["category_id"] == category_id,
            )
        else:
            results.record("category_detail", None)

        department_count = session.scalar(
            select(func.count()).select_from(Department)
        )
        department_response = client.get("/api/v1/departments?page=1&page_size=20")
        independent_first_departments = session.execute(text("""
            SELECT department_id
            FROM app.department_directory
            ORDER BY department_id
            LIMIT 20 OFFSET 0
        """)).scalars().all()
        results.record(
            "department_listing",
            _assert_paginated_response(
                department_response,
                page=1,
                page_size=20,
                total_items=department_count,
                independent_ids=independent_first_departments,
                item_allowlist={
                    "department_id",
                    "department_name",
                    "service_scope",
                },
                id_key="department_id",
            ),
        )

        department_id = session.execute(text("""
            SELECT responsible_department_id
            FROM app.grievance_category_master
            WHERE responsible_department_id IS NOT NULL
            GROUP BY responsible_department_id
            HAVING COUNT(*) > 0
            ORDER BY responsible_department_id
            LIMIT 1
        """)).scalar_one_or_none()
        if department_id is None:
            department_id = session.scalar(
                select(Department.department_id).order_by(
                    Department.department_id
                ).limit(1)
            )
        if department_id:
            department_detail = client.get(
                f"/api/v1/departments/{department_id}"
            )
            department_categories = client.get(
                f"/api/v1/departments/{department_id}/categories"
            )
            independent_department_count = session.execute(
                text("""
                    SELECT COUNT(*)
                    FROM app.grievance_category_master
                    WHERE responsible_department_id = :department_id
                """),
                {"department_id": department_id},
            ).scalar_one()
            independent_department_category_ids = session.execute(
                text("""
                    SELECT category_id
                    FROM app.grievance_category_master
                    WHERE responsible_department_id = :department_id
                    ORDER BY category_id
                    LIMIT 20 OFFSET 0
                """),
                {"department_id": department_id},
            ).scalars().all()
            results.record(
                "department_detail",
                department_detail.status_code == 200
                and department_detail.json()["department_id"] == department_id,
            )
            results.record(
                "department_categories",
                _assert_paginated_response(
                    department_categories,
                    page=1,
                    page_size=20,
                    total_items=independent_department_count,
                    independent_ids=independent_department_category_ids,
                    item_allowlist={"category_id", "category", "subcategory"},
                    id_key="category_id",
                )
                and (
                    lambda: (
                        lambda total_pages: all(
                            _assert_paginated_response(
                                client.get(
                                    f"/api/v1/departments/{department_id}/categories"
                                    f"?page={page}&page_size=20"
                                ),
                                page=page,
                                page_size=20,
                                total_items=independent_department_count,
                                independent_ids=session.execute(
                                    text("""
                                        SELECT category_id
                                        FROM app.grievance_category_master
                                        WHERE responsible_department_id = :department_id
                                        ORDER BY category_id
                                        LIMIT 20 OFFSET :offset
                                    """),
                                    {
                                        "department_id": department_id,
                                        "offset": (page - 1) * 20,
                                    },
                                ).scalars().all(),
                                item_allowlist={
                                    "category_id",
                                    "category",
                                    "subcategory",
                                },
                                id_key="category_id",
                            )
                            for page in range(1, total_pages + 1)
                        )
                    )(
                        (independent_department_count + 19) // 20
                    )
                )(),
            )
        else:
            results.record("department_detail", None)
            results.record("department_categories", None)

        taluka_count = session.scalar(select(func.count()).select_from(Taluka))
        taluka_response = client.get("/api/v1/talukas?page=1&page_size=20")
        independent_first_talukas = session.execute(text("""
            SELECT name
            FROM app.talukas
            ORDER BY name
            LIMIT 20 OFFSET 0
        """)).scalars().all()
        results.record(
            "taluka_listing",
            _assert_paginated_response(
                taluka_response,
                page=1,
                page_size=20,
                total_items=taluka_count,
                independent_ids=independent_first_talukas,
                item_allowlist={"name"},
                id_key="name",
            ),
        )
        taluka_name = session.scalar(
            select(Taluka.name).order_by(Taluka.name).limit(1)
        )
        if taluka_name:
            validation = client.get(
                "/api/v1/talukas/validate",
                params={"name": taluka_name},
            )
            results.record(
                "taluka_validation",
                validation.status_code == 200
                and validation.json()["valid"] is True,
            )
        else:
            results.record("taluka_validation", None)

        public_text = " ".join((
            category_response.text,
            department_response.text,
            taluka_response.text,
        ))
        category_detail_keys = set(detail.json().keys()) if category_id else set()
        department_detail_keys = (
            set(department_detail.json().keys()) if department_id else set()
        )
        results.record(
            "public_projections",
            not any(
                forbidden in public_text
                for forbidden in (
                    "contact_email_demo",
                    "contact_channel",
                    "mock_webhook_id",
                    "policy_note",
                    "identity_hiding",
                    "complaint_text",
                )
            )
            and (
                category_detail_keys
                == {
                    "category_id",
                    "category",
                    "subcategory",
                    "responsible_department_id",
                    "responsible_department",
                    "sla_days",
                }
                if category_id
                else True
            )
            and (
                department_detail_keys
                == {
                    "department_id",
                    "department_name",
                    "service_scope",
                    "jurisdiction_type",
                    "jurisdiction_mapping",
                }
                if department_id
                else True
            ),
        )
    except DatabaseConfigurationError:
        print("\nDATABASE                          SKIPPED (configuration unavailable)", file=output)
        print("\nFINAL RESULT                       SKIPPED", file=output)
        print(output.getvalue(), end="")
        return 2
    except SQLAlchemyError:
        print("\nAPI verification failed safely", file=output)
        print("FINAL RESULT                       FAIL", file=output)
        print(output.getvalue(), end="")
        return 1
    finally:
        if session is not None:
            session.close()
            if pool is not None:
                results.record(
                    "session_cleanup",
                    pool.checkedout() == 0,
                )
        dispose_engine()

    print("NYAY SAATHI - PHASE 3 API VERIFICATION", file=output)
    print("\nMANDATORY CHECKS", file=output)
    for name in sorted(MANDATORY_CHECKS):
        _status(output, name.replace("_", " ").title(), results.checks.get(name))
    passed = results.complete()
    print(
        "\nFINAL RESULT                       "
        + ("PASS" if passed else "FAIL"),
        file=output,
    )
    print(output.getvalue(), end="")
    return 0 if passed else 1


def main() -> int:
    return verify_api()


if __name__ == "__main__":
    raise SystemExit(main())
