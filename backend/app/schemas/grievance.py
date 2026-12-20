from pydantic import BaseModel, ConfigDict, Field


class Preview(BaseModel):
    """Synthetic policy inputs only. Never trust caller-supplied scores for a write."""
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, strict=True)
    category_id: str = Field(min_length=1, max_length=100)
    confidence: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)
    survival_risk: bool | None = None
