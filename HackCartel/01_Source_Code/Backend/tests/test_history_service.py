import datetime
from decimal import Decimal
from types import SimpleNamespace

from backend.app.repositories.pagination import build_page, PaginationRequest
from backend.app.schemas.history import HistoricalGrievanceFilterParams
from backend.app.services.history import HistoricalGrievanceService


class FakeHistoryRepository:
    def __init__(self):
        self.summary = SimpleNamespace(
            grievance_id="G1",
            category_id="C1",
            category="Category",
            subcategory="Subcategory",
            department_id="D1",
            broad_location_taluka="Mukhed",
            submission_date=datetime.date(2026, 1, 1),
            resolution_date=datetime.date(2026, 1, 4),
            status="Resolved",
            priority="LOW",
            sla_days=3,
            sensitive=False,
            identity_hiding=False,
            ai_auto_closed=False,
            data_origin="SYNTHETIC_DEMO",
        )

    def list_paginated(self, filters=None, pagination=None):
        request = pagination or PaginationRequest()
        return build_page(request, 1, (self.summary,))

    def count(self, filters=None):
        return 1

    def get_resolution_statistics(self, filters=None):
        return SimpleNamespace(
            total_cases=1,
            completed_cases=1,
            incomplete_cases=0,
            average_resolution_days=Decimal("3.00"),
            median_resolution_days=Decimal("3.00"),
            minimum_resolution_days=3,
            maximum_resolution_days=3,
        )

    def get_sla_statistics(self, filters=None):
        return SimpleNamespace(
            completed_cases=1,
            late_cases=0,
            within_sla_cases=1,
            historical_breach_percentage=Decimal("0.00"),
            average_delay_days_for_late_cases=None,
        )

    def list_evidence_metadata(self, filters=None, limit=20):
        return (
            SimpleNamespace(
                grievance_id="G1",
                category_id="C1",
                category="Category",
                subcategory="Subcategory",
                broad_location_taluka="Mukhed",
                submission_date=datetime.date(2026, 1, 1),
                resolution_date=datetime.date(2026, 1, 4),
                sla_days=3,
                priority="LOW",
            ),
        )


def test_history_summary_and_evidence_metadata_exclude_raw_text():
    service = HistoricalGrievanceService(FakeHistoryRepository())
    page = service.list_history_summaries()
    dumped = page.model_dump()
    assert dumped["items"][0]["grievance_id"] == "G1"
    assert "complaint_text" not in dumped["items"][0]
    assert "resolution_text" not in dumped["items"][0]
    evidence = service.get_evidence_metadata(limit=5)
    evidence_dump = evidence[0].model_dump()
    assert "complaint_text" not in evidence_dump
    assert "resolution_text" not in evidence_dump


def test_history_statistics_and_filters():
    service = HistoricalGrievanceService(FakeHistoryRepository())
    resolution = service.get_resolution_statistics(
        HistoricalGrievanceFilterParams(resolved=True)
    )
    assert resolution.completed_cases == 1
    sla = service.get_sla_statistics()
    assert sla.historical_breach_percentage == Decimal("0.00")
