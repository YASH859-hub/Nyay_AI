import pytest
from sqlalchemy.dialects import postgresql

from backend.app.models import Department
from backend.app.repositories import (
    DepartmentRepository,
    PaginationRequest,
    RepositoryValidationError,
)
from backend.app.repositories.department import _parse_mapping
from backend.tests.repository_fakes import FakeResult, FakeSession


def test_lookup_name_exact_and_trimmed():
    session = FakeSession(execute_results=[FakeResult(values=[(
        "D1", "Exact Name", "Scope", "Taluka", "Mukhed", False,
    )])])
    department = DepartmentRepository(session).get_by_name("  Exact Name ")
    assert department is not None
    assert department.department_name == "Exact Name"
    statement = session.statements[0]
    assert statement.whereclause.right.value == "Exact Name"


def test_missing_lookup_and_count():
    repository = DepartmentRepository(
        FakeSession(execute_results=[FakeResult()], scalar_results=[20])
    )
    assert repository.get_by_id("MISSING") is None
    assert repository.count() == 20


def test_jurisdiction_exact_tokens_do_not_confuse_similar_names():
    valid = ("Mukhed", "Mudkhed")
    district = "All 2 sample talukas: Mukhed; Mudkhed"
    assert _parse_mapping("District-wide", district, valid) == {"mukhed", "mudkhed"}
    assert _parse_mapping("Taluka-specific", "Mukhed", valid) == {"mukhed"}
    assert "mudkhed" not in _parse_mapping("Taluka-specific", "Mukhed", valid)


@pytest.mark.parametrize(
    "kind,mapping",
    [
        ("District-wide", "covers all places"),
        ("Taluka-specific", "Mukhed / Mudkhed"),
        ("Unknown type", "Mukhed"),
        ("Taluka-specific", "Unknown"),
    ],
)
def test_malformed_or_unknown_jurisdiction_fails_closed(kind, mapping):
    with pytest.raises(RepositoryValidationError):
        _parse_mapping(kind, mapping, ("Mukhed", "Mudkhed"))


def test_district_wide_mapping_must_match_current_master():
    with pytest.raises(RepositoryValidationError):
        _parse_mapping(
            "District-wide",
            "All 3 sample talukas: Mukhed; Mudkhed",
            ("Mukhed", "Mudkhed"),
        )


def test_get_by_taluka_uses_exact_master_and_returns_paged_matches():
    department_a = object()
    department_b = object()
    session = FakeSession(
        scalars_results=[
            ["Mukhed", "Mudkhed"],
        ],
        execute_results=[
            FakeResult(values=[
                ("D1", "District-wide", "All 2 sample talukas: Mukhed; Mudkhed"),
            ("D2", "Taluka-specific", "Mukhed"),
            ("D3", "Taluka-specific", "Mudkhed"),
            ]),
            FakeResult(values=[
                ("D1", "Department A", "Scope", "District-wide", "All 2 sample talukas: Mukhed; Mudkhed", False),
                ("D2", "Department B", "Scope", "Taluka-specific", "Mukhed", False),
            ]),
        ],
        scalar_results=[2],
    )
    result = DepartmentRepository(session).get_by_taluka(
        " mukhed ",
        PaginationRequest(page=1, page_size=2),
    )
    assert tuple(item.department_id for item in result.items) == ("D1", "D2")
    assert result.total == 2
    final_sql = str(session.statements[-1].compile(dialect=postgresql.dialect()))
    assert "D1" not in final_sql and "D2" not in final_sql


def test_unknown_taluka_and_bad_department_name_fail_safely():
    session = FakeSession(scalars_results=[["Mukhed"]])
    with pytest.raises(RepositoryValidationError):
        DepartmentRepository(session).get_by_taluka("Not a taluka")
    with pytest.raises(RepositoryValidationError):
        DepartmentRepository(FakeSession()).get_by_name(" ")


def test_get_with_categories_avoids_history_and_contact_columns():
    session = FakeSession(execute_results=[FakeResult()])
    DepartmentRepository(session).get_with_categories("D1")
    sql = str(session.statements[0].compile(dialect=postgresql.dialect())).lower()
    assert "contact_email_demo" not in sql
    assert "mock_grievance_history" not in sql


def test_department_list_is_deterministic_and_bounded():
    session = FakeSession(
        scalar_results=[3],
        execute_results=[FakeResult(values=[(
            "D1", "Department", "Scope", "Taluka", "Mukhed", False,
        )])],
    )
    result = DepartmentRepository(session).list_all(PaginationRequest(page=2, page_size=2))
    sql = str(session.statements[1].compile(dialect=postgresql.dialect())).lower()
    assert "order by app.department_directory.department_id" in sql
    assert "limit" in sql and "offset" in sql
    assert result.offset == 2
