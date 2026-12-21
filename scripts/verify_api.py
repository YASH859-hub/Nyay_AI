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
    for route in application.routes:
        if hasattr(route, "path") and hasattr(route, "methods"):
            for method in route.methods:
                pairs.add((method, route.path))
        elif hasattr(route, "original_router"):
            for child in route.original_router.routes:
                path = getattr(child, "path", "")
                methods = getattr(child, "methods", set())
                prefix = getattr(route, "include_context", None)
                del prefix
                for method in methods:
                    pairs.add((method, path))
    return pairs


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
        and all(
            len([
                route
                for route in app.routes
                if getattr(route, "path", None) == path
            ]) <= 1
            for path in (
                "/health",
                "/api/v1/policy/preview",
            )
        ),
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
        results.record(
            "category_listing",
            category_response.status_code == 200
            and category_response.json()["total_items"] == category_count,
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
            second_category.status_code == 200
            and second_category.json()["page"] == 2
            and second_category.json()["page_size"] == 5
            and second_category.json()["total_items"] == category_count
            and second_category.json()["total_pages"]
            == (category_count + 4) // 5
            and second_category.json()["has_next"]
            == (2 < (category_count + 4) // 5)
            and second_category.json()["has_previous"] is True
            and [
                item["category_id"] for item in second_category.json()["items"]
            ] == independent_second_categories,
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
        results.record(
            "department_listing",
            department_response.status_code == 200
            and department_response.json()["total_items"] == department_count,
        )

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
            independent_department_category_ids = session.execute(
                select(GrievanceCategory.category_id)
                .where(
                    GrievanceCategory.responsible_department_id == department_id
                )
                .order_by(GrievanceCategory.category_id)
            ).scalars().all()
            department_category_ids = [
                item["category_id"]
                for item in department_categories.json().get("items", [])
            ]
            results.record(
                "department_detail",
                department_detail.status_code == 200
                and department_detail.json()["department_id"] == department_id,
            )
            results.record(
                "department_categories",
                department_categories.status_code == 200
                and department_category_ids
                == independent_department_category_ids,
            )
        else:
            results.record("department_detail", None)
            results.record("department_categories", None)

        taluka_count = session.scalar(select(func.count()).select_from(Taluka))
        taluka_response = client.get("/api/v1/talukas?page=1&page_size=20")
        results.record(
            "taluka_listing",
            taluka_response.status_code == 200
            and taluka_response.json()["total_items"] == taluka_count,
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
