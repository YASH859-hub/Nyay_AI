from pydantic import BaseModel, ConfigDict, Field


class TalukaSummary(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    name: str = Field(min_length=1, max_length=200)


class TalukaLookupInput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=200)


class TalukaValidationResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    name: str = Field(min_length=1, max_length=200)
    canonical_name: str | None = Field(default=None, max_length=200)
    valid: bool
