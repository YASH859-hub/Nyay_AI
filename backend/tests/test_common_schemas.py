import pytest
from pydantic import ValidationError

from backend.app.schemas.common import PaginatedResponse, PaginationParams


@pytest.mark.parametrize(
    "values",
    [
        {"page": 0},
        {"page": -1},
        {"page": True},
        {"page_size": 0},
        {"page_size": 101},
        {"page_size": False},
        {"page_size": 1.5},
    ],
)
def test_pagination_rejects_invalid_values(values):
    with pytest.raises(ValidationError):
        PaginationParams(**values)


def test_pagination_numeric_strings_and_empty_response():
    params = PaginationParams(page="2", page_size="7")
    assert (params.page, params.page_size) == (2, 7)
    response = PaginatedResponse[str](
        page=1,
        page_size=20,
        total_items=0,
        total_pages=0,
        has_next=False,
        has_previous=False,
        items=(),
    )
    assert response.model_dump()["items"] == ()
