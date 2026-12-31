from typing import Generic, TypeVar

from pydantic import BaseModel, ConfigDict, Field

T = TypeVar("T")


class PublicCategorySummary(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    category_id: str = Field(min_length=1, max_length=100)
    category: str = Field(min_length=1)
    subcategory: str = Field(min_length=1)


class PublicCategoryDetail(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    category_id: str = Field(min_length=1, max_length=100)
    category: str = Field(min_length=1)
    subcategory: str = Field(min_length=1)
    responsible_department_id: str = Field(min_length=1, max_length=100)
    responsible_department: str = Field(min_length=1)
    sla_days: int = Field(gt=0)


class PublicDepartmentSummary(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    department_id: str = Field(min_length=1, max_length=100)
    department_name: str = Field(min_length=1)
    service_scope: str = Field(min_length=1)


class PublicDepartmentDetail(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    department_id: str = Field(min_length=1, max_length=100)
    department_name: str = Field(min_length=1)
    service_scope: str = Field(min_length=1)
    jurisdiction_type: str = Field(min_length=1)
    jurisdiction_mapping: str = Field(min_length=1)


class PublicTalukaSummary(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    name: str = Field(min_length=1, max_length=200)


class TalukaValidationResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    name: str = Field(min_length=1, max_length=200)
    valid: bool
    canonical_name: str | None = Field(default=None, max_length=200)


class ApiFieldError(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    field: str = Field(min_length=1)
    message: str = Field(min_length=1)


class ApiErrorBody(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    code: str = Field(min_length=1)
    message: str = Field(min_length=1)
    fields: tuple[ApiFieldError, ...] | None = None


class ApiErrorResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    error: ApiErrorBody


class PaginatedApiResponse(BaseModel, Generic[T]):
    model_config = ConfigDict(extra="forbid", frozen=True)
    items: tuple[T, ...]
    page: int = Field(ge=1)
    page_size: int = Field(ge=1, le=100)
    total_items: int = Field(ge=0)
    total_pages: int = Field(ge=0)
    has_next: bool
    has_previous: bool
