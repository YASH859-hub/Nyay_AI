from pydantic import BaseModel, ConfigDict, Field


class DepartmentSummary(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    department_id: str = Field(min_length=1, max_length=100)
    department_name: str = Field(min_length=1)
    service_scope: str = Field(min_length=1)
    jurisdiction_type: str = Field(min_length=1)
    jurisdiction_mapping: str = Field(min_length=1)


class DepartmentDetail(DepartmentSummary):
    pass


class DepartmentFilterParams(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)
    taluka_name: str | None = Field(default=None, min_length=1, max_length=200)


class DepartmentWithCategoriesResponse(DepartmentSummary):
    category_ids: tuple[str, ...]


class JurisdictionValidationResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    department_id: str = Field(min_length=1, max_length=100)
    taluka_name: str = Field(min_length=1, max_length=200)
    canonical_taluka_name: str = Field(min_length=1, max_length=200)
    covers_taluka: bool
