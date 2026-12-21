import datetime
from decimal import Decimal

import pytest
from pydantic import ValidationError

from backend.app.schemas.history import (
    HistoricalGrievanceFilterParams,
    ResolutionStatisticsResponse,
    SLAStatisticsResponse,
)


def test_history_date_range_validation():
    params = HistoricalGrievanceFilterParams(
        submission_date_from=datetime.date(2026, 1, 1),
        submission_date_to=datetime.date(2026, 1, 31),
    )
    assert params.submission_date_from == datetime.date(2026, 1, 1)
    with pytest.raises(ValidationError):
        HistoricalGrievanceFilterParams(
            submission_date_from=datetime.date(2026, 2, 1),
            submission_date_to=datetime.date(2026, 1, 31),
        )
    with pytest.raises(ValidationError):
        HistoricalGrievanceFilterParams(
            submission_date_from=datetime.datetime(2026, 1, 1),
        )


def test_statistics_validation_and_decimal_precision():
    resolution = ResolutionStatisticsResponse(
        total_cases=10,
        completed_cases=6,
        incomplete_cases=4,
        average_resolution_days=Decimal("12.34"),
        median_resolution_days=Decimal("11.50"),
        minimum_resolution_days=1,
        maximum_resolution_days=30,
    )
    assert resolution.average_resolution_days == Decimal("12.34")
    sla = SLAStatisticsResponse(
        completed_cases=6,
        late_cases=4,
        within_sla_cases=2,
        historical_breach_percentage=Decimal("66.67"),
        average_delay_days_for_late_cases=Decimal("3.25"),
    )
    assert sla.historical_breach_percentage == Decimal("66.67")


def test_statistics_reject_inconsistent_counts():
    with pytest.raises(ValidationError):
        ResolutionStatisticsResponse(
            total_cases=10,
            completed_cases=5,
            incomplete_cases=4,
        )
    with pytest.raises(ValidationError):
        SLAStatisticsResponse(
            completed_cases=5,
            late_cases=2,
            within_sla_cases=2,
        )
