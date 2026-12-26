from pydantic import ValidationError

from ..repositories.pagination import (
    MAX_PAGE_SIZE,
    PaginationRequest,
    RepositoryDatabaseError,
    RepositoryValidationError,
)
from ..schemas.common import PaginationParams
from .exceptions import (
    ServiceUnavailableError,
    ServiceValidationError,
)


def repository_pagination(
    pagination: PaginationParams | PaginationRequest | None,
) -> PaginationRequest | None:
    if pagination is None:
        return None
    if isinstance(pagination, PaginationRequest):
        return pagination
    if not isinstance(pagination, PaginationParams):
        raise ServiceValidationError("Pagination input is invalid.")
    try:
        return PaginationRequest(
            page=pagination.page,
            page_size=pagination.page_size,
        )
    except RepositoryValidationError:
        raise ServiceValidationError("Pagination input is invalid.") from None


def translate_repository_call_error(exc: Exception) -> Exception:
    if isinstance(exc, RepositoryValidationError):
        return ServiceValidationError("Repository input is invalid.")
    if isinstance(exc, RepositoryDatabaseError):
        return ServiceUnavailableError("The requested service is unavailable.")
    if isinstance(exc, ValidationError):
        return ServiceValidationError("Repository result is invalid.")
    return exc
