from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import OperationalError

import pytest

from backend.app.models import GrievanceCategory
from backend.app.repositories import (
    CategoryFilters,
    CategoryRepository,
    RepositoryDatabaseError,
    RepositoryValidationError,
)
from backend.tests.repository_fakes import FakeResult, FakeSession


def _compiled(statement):
    return statement.compile(dialect=postgresql.dialect())


def test_category_lookup_and_missing_behavior():
    item = object()
    found = CategoryRepository(
        FakeSession(execute_results=[FakeResult(scalar_value=item)])
    ).get_by_id(" C_DYNAMIC ")
    missing = CategoryRepository(
        FakeSession(execute_results=[FakeResult()])
    ).get_by_id("MISSING")
    assert found is item
    assert missing is None


def test_invalid_category_id_is_rejected():
    with pytest.raises(RepositoryValidationError):
        CategoryRepository(FakeSession()).get_by_id("  ")


def test_filtering_preserves_false_and_count_matches_paginated_filters():
    session = FakeSession(
        scalar_results=[1],
        scalars_results=[[object()]],
    )
    filters = CategoryFilters(
        sensitive=False,
        identity_hiding=False,
        auto_resolution_allowed=True,
    )
    result = CategoryRepository(session).list_all(filters)
    count_sql = _compiled(session.statements[0])
    data_sql = _compiled(session.statements[1])

    assert result.total == 1
    for sql in (str(count_sql).lower(), str(data_sql).lower()):
        assert "sensitive = false" in sql
        assert "identity_hiding = false" in sql
        assert "auto_resolution_allowed = true" in sql
    assert "order by app.grievance_category_master.category_id" in str(data_sql).lower()


def test_auto_resolution_candidate_filter_is_only_preliminary_eligibility():
    session = FakeSession(scalar_results=[0], scalars_results=[[]])
    CategoryRepository(session).get_auto_resolution_candidates()
    sql = str(_compiled(session.statements[0])).lower()
    assert "auto_resolution_allowed = true" in sql
    assert "sensitive = false" in sql
    assert "identity_hiding = false" in sql


def test_department_relationship_is_eager_and_projection_is_minimal():
    session = FakeSession(execute_results=[FakeResult()])
    CategoryRepository(session).get_with_department("C_DYNAMIC")
    sql = str(_compiled(session.statements[0])).lower()
    assert "join app.department_directory" in sql
    assert "app.department_directory.department_id" in sql
    assert "contact_email_demo" not in sql
    assert "mock_grievance_history" not in sql


def test_exists_and_filtered_count():
    session = FakeSession(scalar_results=[False, 0])
    repository = CategoryRepository(session)
    assert repository.exists("missing") is False
    assert repository.count(CategoryFilters(identity_hiding=False)) == 0


def test_operational_error_is_translated_without_sensitive_details():
    session = FakeSession(
        scalar_error=OperationalError(
            "SELECT",
            {"credential": "CANARY_SECRET"},
            RuntimeError("CANARY_COMPLAINT"),
        )
    )
    with pytest.raises(RepositoryDatabaseError) as error:
        CategoryRepository(session).count()
    assert "CANARY" not in str(error.value)

