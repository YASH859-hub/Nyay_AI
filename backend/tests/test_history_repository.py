from dataclasses import asdict
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import OperationalError

from backend.app.models import Taluka
from backend.app.repositories import (
    HistoricalGrievanceSummary,
    HistoricalGrievanceFilters,
    HistoricalGrievanceRepository,
    RepositoryDatabaseError,
    RepositoryValidationError,
)
from backend.tests.repository_fakes import FakeResult, FakeSession


def test_missing_and_existing_full_internal_lookup():
    item = object()
    found = HistoricalGrievanceRepository(
        FakeSession(execute_results=[FakeResult(scalar_value=item)])
    ).get_by_id("G1")
    missing = HistoricalGrievanceRepository(
        FakeSession(execute_results=[FakeResult()])
    ).get_by_id("missing")
    assert found is item
    assert missing is None


def test_paginated_combined_filters_share_count_predicates_and_hide_text():
    filters = HistoricalGrievanceFilters(
        category_id="C1",
        department_id="D1",
        taluka="Mukhed",
        sensitive=False,
        identity_hiding=False,
        resolved=False,
        submission_date_from=date(2026, 1, 1),
        submission_date_to=date(2026, 1, 31),
    )
    # A taluka filter is resolved against the master before constructing the
    # matching result and count statements.
    session = FakeSession(
        scalar_results=[0],
        scalars_results=[[Taluka(name="Mukhed")], []],
        execute_results=[FakeResult(values=[])],
    )
    page = HistoricalGrievanceRepository(session).list_paginated(filters)
    count_sql = str(session.statements[1].compile(dialect=postgresql.dialect())).lower()
    data_sql = str(session.statements[2].compile(dialect=postgresql.dialect())).lower()
    assert page.total == 0 and page.items == ()
    for column in ("category_id", "department_id", "broad_location_taluka",
                   "sensitive", "identity_hiding", "resolution_date",
                   "submission_date"):
        assert column in count_sql and column in data_sql
    for private_column in ("complaint_text", "resolution_text", "citizen_feedback"):
        assert private_column not in data_sql


def test_resolved_and_unresolved_conditions():
    resolved_session = FakeSession(
        scalar_results=[1],
        execute_results=[FakeResult(values=[])],
    )
    HistoricalGrievanceRepository(resolved_session).get_resolved_cases()
    unresolved_session = FakeSession(
        scalar_results=[0],
        execute_results=[FakeResult(values=[])],
    )
    HistoricalGrievanceRepository(unresolved_session).get_unresolved_cases()
    resolved_sql = str(resolved_session.statements[0].compile(dialect=postgresql.dialect()))
    unresolved_sql = str(unresolved_session.statements[0].compile(dialect=postgresql.dialect()))
    assert "IS NOT NULL" in resolved_sql
    assert "IS NULL" in unresolved_sql


def test_date_range_is_inclusive_and_rejects_reversed_range():
    session = FakeSession(
        scalar_results=[0],
        execute_results=[FakeResult(values=[])],
    )
    HistoricalGrievanceRepository(session).get_by_date_range(
        date(2026, 1, 1),
        date(2026, 1, 31),
    )
    sql = str(session.statements[0].compile(dialect=postgresql.dialect()))
    assert ">=" in sql and "<=" in sql
    with pytest.raises(RepositoryValidationError):
        HistoricalGrievanceRepository(FakeSession()).get_by_date_range(
            date(2026, 2, 1),
            date(2026, 1, 1),
        )


def test_resolution_and_sla_statistics_use_postgresql_aggregates():
    resolution_session = FakeSession(execute_results=[
        FakeResult(one_value=(800, 496, 304, Decimal("14.20"), Decimal("12.00"), 1, 50))
    ])
    stats = HistoricalGrievanceRepository(resolution_session).get_resolution_statistics()
    statement = resolution_session.statements[0]
    compiled = str(statement.compile(dialect=postgresql.dialect())).lower()
    assert stats.completed_cases == 496
    assert stats.incomplete_cases == 304
    assert stats.average_resolution_days == Decimal("14.20")
    assert "percentile_cont" in compiled
    assert "resolution_date -" in compiled

    sla_session = FakeSession(execute_results=[
        FakeResult(one_value=(496, 324, 172, Decimal("65.32"), Decimal("8.40")))
    ])
    sla = HistoricalGrievanceRepository(sla_session).get_sla_statistics()
    assert (sla.late_cases, sla.within_sla_cases) == (324, 172)
    assert sla.historical_breach_percentage == Decimal("65.32")
    sla_sql = str(sla_session.statements[0].compile(dialect=postgresql.dialect())).lower()
    assert ">" in sla_sql and "<=" in sla_sql
    assert "nullif" in sla_sql


def test_zero_completed_cases_have_undefined_averages_and_percentages():
    resolution_session = FakeSession(execute_results=[
        FakeResult(one_value=(4, 0, 4, None, None, None, None))
    ])
    resolution = HistoricalGrievanceRepository(
        resolution_session
    ).get_resolution_statistics()
    sla_session = FakeSession(execute_results=[
        FakeResult(one_value=(0, 0, 0, None, None))
    ])
    sla = HistoricalGrievanceRepository(sla_session).get_sla_statistics()
    assert resolution.completed_cases == 0
    assert resolution.average_resolution_days is None
    assert resolution.median_resolution_days is None
    assert sla.historical_breach_percentage is None
    assert sla.average_delay_days_for_late_cases is None


def test_evidence_candidates_are_bounded_and_require_current_and_history_flags():
    row = (
        "G1", "C1", "category", "subcategory", "Mukhed",
        date(2026, 1, 1), date(2026, 1, 4), 3, "LOW",
        "CANARY_COMPLAINT", "CANARY_RESOLUTION",
    )
    session = FakeSession(execute_results=[FakeResult(values=[row])])
    evidence = HistoricalGrievanceRepository(session).list_evidence_candidates(limit=5)
    sql = str(session.statements[0].compile(dialect=postgresql.dialect())).lower()
    assert len(evidence) == 1
    assert "app.mock_grievance_history.sensitive is false" in sql
    assert "app.grievance_category_master.sensitive is false" in sql
    assert "app.mock_grievance_history.identity_hiding is false" in sql
    assert "app.grievance_category_master.identity_hiding is false" in sql
    assert "citizen_feedback" not in sql
    assert "limit" in sql
    assert "CANARY" not in repr(evidence[0])
    assert "resolution_text ~ '[^[:space:]]'" in sql
    with pytest.raises(RepositoryValidationError):
        HistoricalGrievanceRepository(FakeSession()).list_evidence_candidates(limit=True)


def test_database_failure_does_not_become_empty_result_or_leak_details():
    session = FakeSession(
        scalar_error=OperationalError(
            "SELECT",
            {"complaint_text": "CANARY_PRIVATE"},
            RuntimeError("CANARY_PASSWORD"),
        )
    )
    with pytest.raises(RepositoryDatabaseError) as error:
        HistoricalGrievanceRepository(session).count()
    assert "CANARY" not in str(error.value)


def test_historical_summary_is_immutable_and_excludes_free_text():
    summary = HistoricalGrievanceSummary(
        grievance_id="G1",
        category_id="C1",
        category="Category",
        subcategory="Subcategory",
        department_id="D1",
        broad_location_taluka="Mukhed",
        broad_location_locality=None,
        submission_date=date(2026, 1, 1),
        resolution_date=date(2026, 1, 2),
        status="Resolved",
        priority="LOW",
        sla_days=3,
        sensitive=False,
        identity_hiding=False,
        ai_auto_closed=False,
        data_origin="SYNTHETIC_DEMO",
    )
    serialized = asdict(summary)
    assert not hasattr(summary, "complaint_text")
    assert not hasattr(summary, "resolution_text")
    assert not hasattr(summary, "citizen_feedback")
    assert not any(
        name in serialized
        for name in ("complaint_text", "resolution_text", "citizen_feedback")
    )
    assert "G1" in repr(summary)
    with pytest.raises(Exception):
        summary.status = "Changed"


@pytest.mark.parametrize(
    ("value", "meaningful"),
    [
        (None, False),
        ("", False),
        ("   ", False),
        ("\t\t", False),
        ("\n\n", False),
        (" \t\n ", False),
        ("Resolved", True),
        ("निवेदन पूर्ण", True),
        ("तक्रार निवारली", True),
        ("  Resolved \n", True),
    ],
)
def test_resolution_whitespace_predicate_fixture_cases(value, meaningful):
    assert (bool(value and value.strip())) is meaningful

