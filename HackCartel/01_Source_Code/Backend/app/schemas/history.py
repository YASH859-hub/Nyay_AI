import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class HistoricalGrievanceSummaryResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    grievance_id: str = Field(min_length=1)
    category_id: str = Field(min_length=1)
    category: str = Field(min_length=1)
    subcategory: str = Field(min_length=1)
    department_id: str = Field(min_length=1)
    broad_location_taluka: str = Field(min_length=1)
    submission_date: datetime.date
    resolution_date: datetime.date | None = None
    status: str = Field(min_length=1)
    priority: str = Field(min_length=1)
    sla_days: int = Field(gt=0)
    sensitive: bool
    identity_hiding: bool
    ai_auto_closed: bool
    data_origin: str = Field(min_length=1)


class HistoricalGrievanceFilterParams(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)
    category_id: str | None = Field(default=None, min_length=1)
    department_id: str | None = Field(default=None, min_length=1)
    taluka: str | None = Field(default=None, min_length=1)
    status: str | None = Field(default=None, min_length=1)
    priority: str | None = Field(default=None, min_length=1)
    sensitive: bool | None = None
    identity_hiding: bool | None = None
    resolved: bool | None = None
    submission_date_from: datetime.date | None = None
    submission_date_to: datetime.date | None = None
    resolution_date_from: datetime.date | None = None
    resolution_date_to: datetime.date | None = None

    @field_validator(
        "submission_date_from",
        "submission_date_to",
        "resolution_date_from",
        "resolution_date_to",
        mode="before",
    )
    @classmethod
    def reject_datetime(cls, value):
        if isinstance(value, datetime.datetime):
            raise ValueError("Datetime values are not valid; use a date.")
        return value

    @model_validator(mode="after")
    def validate_ranges(self):
        if (
            self.submission_date_from is not None
            and self.submission_date_to is not None
            and self.submission_date_from > self.submission_date_to
        ):
            raise ValueError("submission_date_from must not be after submission_date_to.")
        if (
            self.resolution_date_from is not None
            and self.resolution_date_to is not None
            and self.resolution_date_from > self.resolution_date_to
        ):
            raise ValueError("resolution_date_from must not be after resolution_date_to.")
        return self


class ResolutionStatisticsResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    total_cases: int = Field(ge=0)
    completed_cases: int = Field(ge=0)
    incomplete_cases: int = Field(ge=0)
    average_resolution_days: Decimal | None = None
    median_resolution_days: Decimal | None = None
    minimum_resolution_days: int | None = Field(default=None, ge=0)
    maximum_resolution_days: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def validate_counts_and_durations(self):
        if self.completed_cases + self.incomplete_cases != self.total_cases:
            raise ValueError("Resolution counts are inconsistent.")
        if (
            self.minimum_resolution_days is not None
            and self.maximum_resolution_days is not None
            and self.minimum_resolution_days > self.maximum_resolution_days
        ):
            raise ValueError("Minimum resolution duration exceeds maximum.")
        if self.completed_cases == 0:
            if any(
                value is not None
                for value in (
                    self.average_resolution_days,
                    self.median_resolution_days,
                    self.minimum_resolution_days,
                    self.maximum_resolution_days,
                )
            ):
                raise ValueError("Completed-case duration metrics must be null.")
        return self


class SLAStatisticsResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    completed_cases: int = Field(ge=0)
    late_cases: int = Field(ge=0)
    within_sla_cases: int = Field(ge=0)
    historical_breach_percentage: Decimal | None = Field(default=None, ge=0, le=100)
    average_delay_days_for_late_cases: Decimal | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def validate_counts(self):
        if self.late_cases + self.within_sla_cases != self.completed_cases:
            raise ValueError("SLA counts are inconsistent.")
        if self.completed_cases == 0:
            if self.historical_breach_percentage is not None:
                raise ValueError("Historical breach percentage must be null.")
        if self.late_cases == 0 and self.average_delay_days_for_late_cases is not None:
            raise ValueError("Late-case average delay must be null.")
        return self


class HistoricalPerformanceSummary(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    resolution: ResolutionStatisticsResponse
    sla: SLAStatisticsResponse
    count: int = Field(ge=0)
    historical_descriptive: bool = True


class EvidenceMetadataResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    grievance_id: str = Field(min_length=1)
    category_id: str = Field(min_length=1)
    category: str = Field(min_length=1)
    subcategory: str = Field(min_length=1)
    broad_location_taluka: str = Field(min_length=1)
    submission_date: datetime.date
    resolution_date: datetime.date
    sla_days: int = Field(gt=0)
    priority: str = Field(min_length=1)
