import pytest
from sqlalchemy.dialects import postgresql

from backend.app.repositories import (
    RepositoryValidationError,
    TalukaRepository,
)
from backend.tests.repository_fakes import FakeResult, FakeSession


def test_name_lookup_normalizes_case_and_whitespace():
    item = object()
    session = FakeSession(scalars_results=[[item]])
    assert TalukaRepository(session).get_by_name("  mUkHeD  ") is item
    compiled = session.statements[0].compile(dialect=postgresql.dialect())
    assert "lower(btrim(app.talukas.name))" in str(compiled).lower()
    assert "mukhed" in compiled.params.values()


def test_missing_and_ambiguous_names():
    assert TalukaRepository(FakeSession(scalars_results=[[]])).get_by_name("Unknown") is None
    with pytest.raises(RepositoryValidationError):
        TalukaRepository(FakeSession(scalars_results=[[object(), object()]])).get_by_name("name")


@pytest.mark.parametrize("name", ["", "  "])
def test_blank_location_rejected(name):
    with pytest.raises(RepositoryValidationError):
        TalukaRepository(FakeSession()).get_by_name(name)


def test_ordered_list_count_and_exists():
    session = FakeSession(
        scalar_results=[2, True, 2],
        scalars_results=[["Ardhapur", "Mukhed"]],
    )
    repository = TalukaRepository(session)
    page = repository.list_all()
    assert [item for item in page.items] == ["Ardhapur", "Mukhed"]
    assert page.total == 2
    assert repository.exists(" mukhed ")
    assert repository.count() == 2


def test_exists_uses_normalized_exact_match_not_fuzzy_lookup():
    session = FakeSession(scalar_results=[False])
    assert TalukaRepository(session).exists("Mudkhed") is False
    sql = str(session.statements[0].compile(dialect=postgresql.dialect())).lower()
    assert "lower(btrim(app.talukas.name))" in sql
    assert "like" not in sql
