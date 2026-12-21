from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, model_validator

from .department import DepartmentSummary


class CategorySummary(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    category_id: str = Field(min_length=1, max_length=100)
    category: str = Field(min_length=1)
    subcategory: str = Field(min_length=1)


class CategoryDetail(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    category_id: str = Field(min_length=1, max_length=100)
    category: str = Field(min_length=1)
    subcategory: str = Field(min_length=1)
    responsible_department_id: str = Field(min_length=1, max_length=100)
    responsible_department: str = Field(min_length=1)
    sla_days: StrictInt = Field(gt=0)
    default_priority: str = Field(min_length=1)
    sensitive: StrictBool
    identity_hiding: StrictBool
    auto_resolution_allowed: StrictBool


class CategoryFilterParams(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)
    responsible_department_id: str | None = Field(default=None, min_length=1, max_length=100)
    sensitive: bool | None = None
    identity_hiding: bool | None = None
    auto_resolution_allowed: bool | None = None
    default_priority: str | None = Field(default=None, min_length=1)


class CategoryPolicyContext(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    category_id: str = Field(min_length=1, max_length=100)
    responsible_department_id: str = Field(min_length=1, max_length=100)
    sla_days: StrictInt = Field(gt=0)
    default_priority: str = Field(min_length=1)
    sensitive: StrictBool
    identity_hiding: StrictBool
    auto_resolution_allowed: StrictBool
    policy_note: str = Field(min_length=1)
    is_auto_resolution_candidate: bool

    @model_validator(mode="after")
    def validate_candidate(self):
        expected = (
            self.auto_resolution_allowed
            and not self.sensitive
            and not self.identity_hiding
        )
        if self.is_auto_resolution_candidate != expected:
            raise ValueError("Inconsistent automatic-resolution candidate metadata.")
        return self


class CategoryRoutingContext(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    category_id: str = Field(min_length=1, max_length=100)
    responsible_department_id: str = Field(min_length=1, max_length=100)
    responsible_department: str = Field(min_length=1)
    department: DepartmentSummary


class CategoryWithDepartmentResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    category_id: str = Field(min_length=1, max_length=100)
    category: str = Field(min_length=1)
    subcategory: str = Field(min_length=1)
    responsible_department_id: str = Field(min_length=1, max_length=100)
    responsible_department: str = Field(min_length=1)
    sla_days: StrictInt = Field(gt=0)
    default_priority: str = Field(min_length=1)
    sensitive: StrictBool
    identity_hiding: StrictBool
    auto_resolution_allowed: StrictBool
    department: DepartmentSummary
