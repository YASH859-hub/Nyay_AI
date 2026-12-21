from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from backend.app.main import app
from backend.app.api.dependencies import (
    get_category_service,
    get_department_service,
    get_taluka_service,
)
from backend.app.repositories.pagination import build_page, PaginationRequest
from backend.app.schemas.common import PaginatedResponse
from backend.app.services.exceptions import ResourceNotFoundError
from backend.app.services._support import repository_pagination


class FakeCategoryService:
    def list_categories(self, filters=None, pagination=None):
        request = repository_pagination(pagination) or PaginationRequest()
        item = SimpleNamespace(
            category_id="C1",
            category="Synthetic Category",
            subcategory="Synthetic Subcategory",
        )
        return build_page(request, 1, (item,))

    def get_category(self, category_id):
        if category_id == "missing":
            raise ResourceNotFoundError("missing")
        return SimpleNamespace(
            category_id=category_id,
            category="Synthetic Category",
            subcategory="Synthetic Subcategory",
            responsible_department_id="D1",
            responsible_department="Synthetic Department",
            sla_days=7,
        )

    def get_categories_by_department(self, department_id, pagination=None):
        request = repository_pagination(pagination) or PaginationRequest()
        item = SimpleNamespace(
            category_id="C1",
            category="Synthetic Category",
            subcategory="Synthetic Subcategory",
        )
        return build_page(request, 1, (item,))


class FakeDepartmentService:
    def list_departments(self, pagination=None):
        request = repository_pagination(pagination) or PaginationRequest()
        item = SimpleNamespace(
            department_id="D1",
            department_name="Synthetic Department",
            service_scope="District",
        )
        page = build_page(request, 1, (item,))
        return PaginatedResponse(
            page=page.page,
            page_size=page.page_size,
            total_items=page.total,
            total_pages=page.total_pages,
            has_next=page.has_next,
            has_previous=page.has_previous,
            items=(
                SimpleNamespace(
                    department_id="D1",
                    department_name="Synthetic Department",
                    service_scope="District",
                    jurisdiction_type="District-wide",
                    jurisdiction_mapping="All 16 talukas",
                ),
            ),
        )

    def get_departments_by_taluka(self, taluka_name, pagination=None):
        return self.list_departments(pagination)

    def get_department(self, department_id):
        if department_id == "missing":
            raise ResourceNotFoundError("missing")
        return SimpleNamespace(
            department_id=department_id,
            department_name="Synthetic Department",
            service_scope="District",
            jurisdiction_type="District-wide",
            jurisdiction_mapping="All 16 talukas",
        )


class FakeTalukaService:
    def list_talukas(self, pagination=None):
        request = repository_pagination(pagination) or PaginationRequest()
        item = SimpleNamespace(name="Mukhed")
        page = build_page(request, 1, (item,))
        return PaginatedResponse(
            page=page.page,
            page_size=page.page_size,
            total_items=page.total,
            total_pages=page.total_pages,
            has_next=page.has_next,
            has_previous=page.has_previous,
            items=(item,),
        )

    def validate_taluka(self, name):
        if name.strip().casefold() == "mukhed":
            return SimpleNamespace(
                name=name,
                valid=True,
                canonical_name="Mukhed",
            )
        return SimpleNamespace(
            name=name,
            valid=False,
            canonical_name=None,
        )


def test_reference_routes_are_database_free_and_expose_public_fields():
    app.dependency_overrides[get_category_service] = lambda: FakeCategoryService()
    app.dependency_overrides[get_department_service] = lambda: FakeDepartmentService()
    app.dependency_overrides[get_taluka_service] = lambda: FakeTalukaService()
    try:
        client = TestClient(app)
        categories = client.get("/api/v1/categories?page=1&page_size=10")
        assert categories.status_code == 200
        assert categories.json()["items"][0].keys() == {
            "category_id",
            "category",
            "subcategory",
        }
        detail = client.get("/api/v1/categories/C1")
        assert detail.status_code == 200
        assert "sensitive" not in detail.json()
        assert "policy_note" not in detail.json()

        departments = client.get("/api/v1/departments")
        assert departments.status_code == 200
        assert "contact_email_demo" not in departments.text

        talukas = client.get("/api/v1/talukas")
        assert talukas.status_code == 200
        validation = client.get("/api/v1/talukas/validate", params={"name": "Mukhed"})
        assert validation.status_code == 200
        assert validation.json()["canonical_name"] == "Mukhed"
    finally:
        app.dependency_overrides.clear()


def test_openapi_and_cors_smoke():
    client = TestClient(app)
    assert client.get("/docs").status_code == 200
    assert client.get("/redoc").status_code == 200
    openapi = client.get("/openapi.json")
    assert openapi.status_code == 200
    operation_ids = [
        operation["operationId"]
        for path in openapi.json()["paths"].values()
        for operation in path.values()
        if isinstance(operation, dict) and "operationId" in operation
    ]
    assert len(operation_ids) == len(set(operation_ids))

    response = client.get(
        "/health",
        headers={"Origin": "http://localhost:5173"},
    )
    assert response.headers.get("access-control-allow-origin") == "http://localhost:5173"

    preflight = client.options(
        "/api/v1/categories",
        headers={
            "Origin": "http://localhost:5173",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert preflight.status_code == 200

    for path in (
        "/api/v1/categories",
        "/api/v1/departments",
        "/api/v1/departments/{department_id}/categories",
        "/api/v1/talukas",
    ):
        parameters = openapi.json()["paths"][path]["get"]["parameters"]
        by_name = {parameter["name"]: parameter["schema"] for parameter in parameters}
        assert by_name["page"]["type"] == "integer"
        assert by_name["page"]["minimum"] == 1
        assert by_name["page"]["default"] == 1
        assert by_name["page_size"]["type"] == "integer"
        assert by_name["page_size"]["minimum"] == 1
        assert by_name["page_size"]["maximum"] == 100
        assert by_name["page_size"]["default"] == 20


def test_query_validation_rejects_unknown_repeated_and_invalid_pagination():
    client = TestClient(app)
    assert client.get("/api/v1/categories?page=0").status_code == 422
    assert client.get("/api/v1/categories?page=1.5").status_code == 422
    assert client.get("/api/v1/categories?page=true").status_code == 422
    assert client.get("/api/v1/categories?page=1&page=2").status_code == 422
    assert client.get("/api/v1/categories?policy_note=x").status_code == 422
    assert client.get("/api/v1/talukas/validate").status_code == 422
    assert client.get("/api/v1/talukas/validate?name=%20%20").status_code == 422


@pytest.mark.parametrize(
    "url",
    [
        "/api/v1/categories?department_id=%20",
        "/api/v1/categories?department_id=%20%20",
        "/api/v1/categories?department_id=%09",
        "/api/v1/categories?department_id=",
        "/api/v1/departments?taluka_name=%20",
        "/api/v1/talukas/validate?name=%20",
        "/api/v1/categories/%20",
        "/api/v1/departments/%20",
        "/api/v1/categories/C1?foo=x",
        "/api/v1/departments/D1?foo=x",
    ],
)
def test_whitespace_and_detail_query_parameters_are_validated(url):
    client = TestClient(app)
    assert client.get(url).status_code == 422


def test_allowed_filter_with_surrounding_whitespace_is_normalized():
    app.dependency_overrides[get_category_service] = lambda: FakeCategoryService()
    try:
        client = TestClient(app)
        response = client.get("/api/v1/categories?department_id=%20D010%20")
        assert response.status_code == 200
    finally:
        app.dependency_overrides.clear()


def test_cors_on_unexpected_error_and_denied_origin():
    class BrokenCategoryService:
        def list_categories(self, filters=None, pagination=None):
            raise RuntimeError("CANARY_INTERNAL")

    app.dependency_overrides[get_category_service] = lambda: BrokenCategoryService()
    try:
        client = TestClient(app, raise_server_exceptions=False)
        allowed = client.get(
            "/api/v1/categories",
            headers={"Origin": "http://localhost:5173"},
        )
        assert allowed.status_code == 500
        assert allowed.headers.get("access-control-allow-origin") == "http://localhost:5173"
        assert "CANARY_INTERNAL" not in allowed.text

        denied = client.get(
            "/api/v1/categories",
            headers={"Origin": "https://unapproved.example"},
        )
        assert denied.status_code == 500
        assert "access-control-allow-origin" not in denied.headers
    finally:
        app.dependency_overrides.clear()
