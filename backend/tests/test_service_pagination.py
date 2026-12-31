import pytest

from backend.app.repositories.pagination import PaginationRequest
from backend.app.schemas.common import PaginationParams
from backend.app.services._support import repository_pagination
from backend.app.services.exceptions import ServiceValidationError


def test_pagination_params_convert_to_repository_request():
    repository_request = repository_pagination(PaginationParams(page=2, page_size=5))
    assert repository_request == PaginationRequest(page=2, page_size=5)


def test_pagination_request_remains_compatible():
    request = PaginationRequest(page=3, page_size=7)
    assert repository_pagination(request) is request


def test_invalid_pagination_object_is_rejected():
    with pytest.raises(ServiceValidationError):
        repository_pagination(object())
