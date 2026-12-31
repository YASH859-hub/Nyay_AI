import os

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, func, select, text

from backend.app.core.config import get_settings
from backend.app.database.connection import dispose_engine, get_engine
from backend.app.database.session import get_session_factory
from backend.app.main import app
from backend.app.models import Department, GrievanceCategory, Taluka


pytestmark = pytest.mark.integration


@pytest.fixture
def api_read_only_session():
    if os.getenv("RUN_DB_INTEGRATION_TESTS", "").lower() != "true":
        pytest.skip("Set RUN_DB_INTEGRATION_TESTS=true to enable live API tests.")
    settings = get_settings()
    if settings.database_url is None:
        pytest.skip("DATABASE_URL is not configured.")
    session = get_session_factory(settings)()
    engine = get_engine(settings)
    statements = []

    def capture(connection, cursor, statement, parameters, context, executemany):
        del connection, cursor, parameters, context, executemany
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", capture)
    try:
        connection = session.connection()
        connection.execute(text("SET TRANSACTION READ ONLY"))
        assert connection.execute(text("SHOW transaction_read_only")).scalar_one() == "on"
        yield session
        assert all(
            statement.lstrip().upper().startswith(("SELECT", "SET", "SHOW"))
            for statement in statements
        )
    finally:
        event.remove(engine, "before_cursor_execute", capture)
        session.close()
        dispose_engine()


def test_category_and_department_http_routes_match_sql(api_read_only_session):
    session = api_read_only_session
    client = TestClient(app)

    category_count = session.scalar(
        select(func.count()).select_from(GrievanceCategory)
    )
    categories = client.get("/api/v1/categories?page=1&page_size=20")
    assert categories.status_code == 200
    assert categories.json()["total_items"] == category_count

    department_count = session.scalar(
        select(func.count()).select_from(Department)
    )
    departments = client.get("/api/v1/departments?page=1&page_size=20")
    assert departments.status_code == 200
    assert departments.json()["total_items"] == department_count


def test_dynamic_details_and_taluka_validation(api_read_only_session):
    session = api_read_only_session
    client = TestClient(app)

    category_id = session.scalar(
        select(GrievanceCategory.category_id).order_by(
            GrievanceCategory.category_id
        ).limit(1)
    )
    department_id = session.scalar(
        select(Department.department_id).order_by(
            Department.department_id
        ).limit(1)
    )
    taluka_name = session.scalar(
        select(Taluka.name).order_by(Taluka.name).limit(1)
    )
    assert category_id and department_id and taluka_name

    category = client.get(f"/api/v1/categories/{category_id}")
    department = client.get(f"/api/v1/departments/{department_id}")
    validation = client.get(
        "/api/v1/talukas/validate",
        params={"name": taluka_name},
    )
    assert category.status_code == 200
    assert department.status_code == 200
    assert validation.status_code == 200
    assert validation.json()["valid"] is True
    assert not any(
        forbidden in client.get("/api/v1/categories").text
        for forbidden in (
            "policy_note",
            "identity_hiding",
            "contact_email_demo",
        )
    )
