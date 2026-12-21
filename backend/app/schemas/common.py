from typing import Generic, TypeVar

from pydantic import BaseModel, ConfigDict, Field, field_validator

T = TypeVar("T")


class PaginationParams(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=20, ge=1, le=100)

    @field_validator("page", "page_size", mode="before")
    @classmethod
    def accept_numeric_query_strings(cls, value):
        if type(value) is bool:
            raise ValueError("Pagination values must be integers.")
        if type(value) is int:
            return value
        if type(value) is str:
            stripped = value.strip()
            if stripped.isdigit():
                return int(stripped)
        raise ValueError("Pagination values must be integers.")


class PaginationMeta(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    page: int = Field(ge=1)
    page_size: int = Field(ge=1, le=100)
    total_items: int = Field(ge=0)
    total_pages: int = Field(ge=0)
    has_next: bool
    has_previous: bool


class PaginatedResponse(BaseModel, Generic[T]):
    model_config = ConfigDict(extra="forbid", frozen=True)
    page: int = Field(ge=1)
    page_size: int = Field(ge=1, le=100)
    total_items: int = Field(ge=0)
    total_pages: int = Field(ge=0)
    has_next: bool
    has_previous: bool
    items: tuple[T, ...]
