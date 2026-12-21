from ..repositories import (
    PaginationRequest,
    RepositoryDatabaseError,
    RepositoryValidationError,
    TalukaRepository,
)
from ..schemas.common import PaginatedResponse
from ..schemas.common import PaginationParams
from pydantic import ValidationError
from ..schemas.taluka import TalukaLookupInput, TalukaSummary, TalukaValidationResult
from .exceptions import (
    ResourceNotFoundError,
    ServiceUnavailableError,
    ServiceValidationError,
)
from ._support import repository_pagination


class TalukaService:
    def __init__(self, taluka_repository: TalukaRepository) -> None:
        self._talukas = taluka_repository

    def _input(self, name: str) -> TalukaLookupInput:
        if not isinstance(name, str) or not name.strip():
            raise ServiceValidationError("Taluka name must not be blank.")
        try:
            return TalukaLookupInput(name=name)
        except ValidationError:
            raise ServiceValidationError("Taluka name is invalid.") from None

    def list_talukas(
        self,
        pagination: PaginationParams | PaginationRequest | None = None,
    ) -> PaginatedResponse[TalukaSummary]:
        try:
            page = self._talukas.list_all(repository_pagination(pagination))
        except RepositoryValidationError as exc:
            raise ServiceValidationError("Taluka pagination is invalid.") from None
        except RepositoryDatabaseError:
            raise ServiceUnavailableError("Taluka service is unavailable.") from None
        items = tuple(TalukaSummary(name=item.name) for item in page.items)
        return PaginatedResponse(
            page=page.page,
            page_size=page.page_size,
            total_items=page.total,
            total_pages=page.total_pages,
            has_next=page.has_next,
            has_previous=page.has_previous,
            items=items,
        )

    def get_taluka_by_name(self, name: str) -> TalukaSummary:
        lookup = self._input(name)
        try:
            item = self._talukas.get_by_name(lookup.name)
        except RepositoryValidationError as exc:
            raise ServiceValidationError("Taluka name is ambiguous.") from None
        except RepositoryDatabaseError:
            raise ServiceUnavailableError("Taluka service is unavailable.") from None
        if item is None:
            raise ResourceNotFoundError("Taluka was not found.")
        return TalukaSummary(name=item.name)

    def normalize_taluka(self, name: str) -> TalukaSummary:
        return self.get_taluka_by_name(name)

    def validate_taluka(self, name: str) -> TalukaValidationResult:
        lookup = self._input(name)
        try:
            item = self._talukas.get_by_name(lookup.name)
        except RepositoryValidationError as exc:
            raise ServiceValidationError("Taluka name is ambiguous.") from None
        except RepositoryDatabaseError:
            raise ServiceUnavailableError("Taluka service is unavailable.") from None
        return TalukaValidationResult(
            name=lookup.name,
            canonical_name=item.name if item is not None else None,
            valid=item is not None,
        )

    def taluka_exists(self, name: str) -> bool:
        lookup = self._input(name)
        try:
            return self._talukas.exists(lookup.name)
        except RepositoryValidationError as exc:
            raise ServiceValidationError("Taluka name is invalid.") from None
        except RepositoryDatabaseError:
            raise ServiceUnavailableError("Taluka service is unavailable.") from None

    def count_talukas(self) -> int:
        try:
            return self._talukas.count()
        except RepositoryDatabaseError:
            raise ServiceUnavailableError("Taluka service is unavailable.") from None
