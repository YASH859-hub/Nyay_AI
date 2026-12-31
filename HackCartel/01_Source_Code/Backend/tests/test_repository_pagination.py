import pytest
from sqlalchemy import select
from sqlalchemy.dialects import postgresql

from backend.app.models import Department
from backend.app.repositories.pagination import (
    PaginatedResult,
    PaginationRequest,
    RepositoryValidationError,
    build_page,
    execute_page,
)
from backend.tests.repository_fakes import FakeSession


@pytest.mark.parametrize(
    "values",
    [
        {"page": 0},
        {"page": -1},
        {"page": True},
        {"page_size": 0},
        {"page_size": -1},
        {"page_size": 101},
        {"page_size": False},
        {"page_size": 1.5},
    ],
)
def test_invalid_pagination_values_are_rejected(values):
    with pytest.raises(RepositoryValidationError):
        PaginationRequest(**values)


def test_default_and_offset_values():
    request = PaginationRequest()
    assert (request.page, request.page_size, request.offset) == (1, 20, 0)
    assert PaginationRequest(page=4, page_size=7).offset == 21


def test_last_page_beyond_last_page_and_zero_result_metadata():
    last = build_page(PaginationRequest(page=3, page_size=2), 5, ("x",))
    assert last.total_pages == 3
    assert last.has_previous and not last.has_next

    beyond = build_page(PaginationRequest(page=8, page_size=2), 5, ())
    assert beyond.items == ()
    assert beyond.has_previous and not beyond.has_next

    empty = build_page(PaginationRequest(), 0, ())
    assert empty.total_pages == 0
    assert not empty.has_next and not empty.has_previous
    assert isinstance(empty, PaginatedResult)


def test_execute_page_uses_database_limit_offset_and_propagates_empty_items():
    session = FakeSession(
        scalar_results=[3],
        scalars_results=[["D1", "D2"]],
    )
    statement = select(Department).order_by(Department.department_id)
    count_statement = select(Department.department_id)
    result = execute_page(
        session,
        statement,
        count_statement,
        PaginationRequest(page=2, page_size=2),
    )

    compiled = str(session.statements[1].compile(dialect=postgresql.dialect())).lower()
    assert "limit" in compiled and "offset" in compiled
    assert result.items == ("D1", "D2")
    assert result.total == 3
    assert result.offset == 2
    assert session.commit_count == 0

