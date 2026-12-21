import os
from decimal import Decimal, ROUND_HALF_UP

import pytest
from sqlalchemy import event, func, select, text

from backend.app.core.config import get_settings
from backend.app.database.connection import dispose_engine, get_engine
from backend.app.database.session import get_session_factory
from backend.app.models import Department, GrievanceCategory, HistoricalGrievance, Taluka
from backend.app.repositories import (
    CategoryFilters,
    CategoryRepository,
    DepartmentRepository,
    HistoricalGrievanceFilters,
    HistoricalGrievanceRepository,
    PaginationRequest,
    TalukaRepository,
)

pytestmark = pytest.mark.integration


@pytest.fixture
def read_only_session():
    if os.getenv("RUN_DB_INTEGRATION_TESTS", "").lower() != "true":
        pytest.skip("Set RUN_DB_INTEGRATION_TESTS=true to enable live repository tests.")
    settings = get_settings()
    if settings.database_url is None:
        pytest.skip("DATABASE_URL is not configured.")

    session = get_session_factory(settings)()
    engine = get_engine(settings)
    statements = []
    captured_sql = []

    def capture_statement(
        connection,
        cursor,
        statement,
        parameters,
        context,
        executemany,
    ):
        del connection, cursor, parameters, context, executemany
        statements.append(statement.lstrip().split(None, 1)[0].upper())
        captured_sql.append(statement)

    session.info["captured_sql"] = captured_sql

    event.listen(engine, "before_cursor_execute", capture_statement)
    try:
        connection = session.connection()
        connection.execute(text("SET TRANSACTION READ ONLY"))
        assert connection.execute(text("SHOW transaction_read_only")).scalar_one() == "on"
        assert session.autoflush is False
        yield session
        assert all(verb in {"SELECT", "SET", "SHOW"} for verb in statements)
        assert session.in_transaction()
    finally:
        event.remove(engine, "before_cursor_execute", capture_statement)
        session.close()
        dispose_engine()


def test_department_category_and_taluka_repositories_use_dynamic_master_values(
    read_only_session,
):
    session = read_only_session
    departments = DepartmentRepository(session)
    categories = CategoryRepository(session)
    talukas = TalukaRepository(session)

    actual_department_count = session.scalar(
        select(func.count()).select_from(Department)
    )
    actual_category_count = session.scalar(
        select(func.count()).select_from(GrievanceCategory)
    )
    actual_taluka_count = session.scalar(select(func.count()).select_from(Taluka))
    assert departments.count() == actual_department_count
    assert categories.count() == actual_category_count
    assert talukas.count() == actual_taluka_count

    department_id = session.scalar(select(Department.department_id).limit(1))
    category_id = session.scalar(select(GrievanceCategory.category_id).limit(1))
    taluka_name = session.scalar(select(Taluka.name).order_by(Taluka.name).limit(1))
    assert department_id and category_id and taluka_name

    department = departments.get_by_id(department_id)
    assert department is not None
    assert departments.exists(department_id)
    assert departments.get_by_name(department.department_name) is not None
    assert departments.get_by_id("__missing_repository_id__") is None

    category = categories.get_with_department(category_id)
    assert category is not None and category.department is not None
    assert categories.get_by_id("__missing_repository_id__") is None
    with_categories = departments.get_with_categories(department_id)
    assert with_categories is not None and with_categories.categories is not None
    assert talukas.exists(taluka_name)
    assert talukas.get_by_name(f" {taluka_name.lower()} ") is not None
    assert talukas.get_by_name("__missing_taluka__") is None

    covered_departments = departments.get_by_taluka(
        taluka_name,
        PaginationRequest(page_size=10),
    )
    assert covered_departments.total >= len(covered_departments.items)
    assert all(item.jurisdiction_mapping for item in covered_departments.items)


def test_category_boolean_filters_and_filtered_pagination_match_database(
    read_only_session,
):
    session = read_only_session
    repository = CategoryRepository(session)
    sensitive_total = session.scalar(
        select(func.count()).select_from(GrievanceCategory).where(
            GrievanceCategory.sensitive.is_(True)
        )
    )
    hidden_total = session.scalar(
        select(func.count()).select_from(GrievanceCategory).where(
            GrievanceCategory.identity_hiding.is_(True)
        )
    )
    candidate_total = session.scalar(
        select(func.count()).select_from(GrievanceCategory).where(
            GrievanceCategory.auto_resolution_allowed.is_(True),
            GrievanceCategory.sensitive.is_(False),
            GrievanceCategory.identity_hiding.is_(False),
        )
    )

    assert repository.get_sensitive_categories().total == sensitive_total
    assert repository.get_identity_hidden_categories().total == hidden_total
    assert repository.get_auto_resolution_candidates().total == candidate_total
    filtered = repository.list_all(CategoryFilters(sensitive=False))
    assert filtered.total == repository.count(CategoryFilters(sensitive=False))

    first = repository.list_all(pagination=PaginationRequest(page=1, page_size=5))
    second = repository.list_all(pagination=PaginationRequest(page=2, page_size=5))
    assert set(item.category_id for item in first.items).isdisjoint(
        item.category_id for item in second.items
    )


def test_history_statistics_match_independent_postgresql_aggregates(read_only_session):
    session = read_only_session
    repository = HistoricalGrievanceRepository(session)
    independent = session.execute(
        text(
            """
            SELECT COUNT(*) AS total,
                   COUNT(*) FILTER (WHERE resolution_date IS NOT NULL) AS completed,
                   COUNT(*) FILTER (WHERE resolution_date IS NULL) AS incomplete,
                   CAST(AVG(resolution_date - submission_date) FILTER (
                       WHERE resolution_date IS NOT NULL
                   ) AS NUMERIC(12, 2)) AS average_days,
                   CAST(PERCENTILE_CONT(0.5) WITHIN GROUP (
                       ORDER BY resolution_date - submission_date
                   ) FILTER (WHERE resolution_date IS NOT NULL) AS NUMERIC(12, 2))
                       AS median_days,
                   COUNT(*) FILTER (
                       WHERE resolution_date IS NOT NULL
                         AND resolution_date - submission_date > sla_days
                   ) AS late,
                   COUNT(*) FILTER (
                       WHERE resolution_date IS NOT NULL
                         AND resolution_date - submission_date <= sla_days
                   ) AS within_sla,
                   CAST(
                       COUNT(*) FILTER (
                           WHERE resolution_date IS NOT NULL
                             AND resolution_date - submission_date > sla_days
                       ) * 100.00
                       / NULLIF(COUNT(*) FILTER (
                           WHERE resolution_date IS NOT NULL
                       ), 0) AS NUMERIC(5, 2)
                   ) AS breach_percentage,
                   CAST(AVG(
                       resolution_date - submission_date - sla_days
                   ) FILTER (
                       WHERE resolution_date IS NOT NULL
                         AND resolution_date - submission_date > sla_days
                   ) AS NUMERIC(12, 2)) AS average_delay
            FROM app.mock_grievance_history
            """
        )
    ).mappings().one()

    resolution = repository.get_resolution_statistics()
    sla = repository.get_sla_statistics()
    assert resolution.total_cases == independent["total"]
    assert resolution.completed_cases == independent["completed"]
    assert resolution.incomplete_cases == independent["incomplete"]
    assert resolution.average_resolution_days == independent["average_days"]
    assert resolution.median_resolution_days == independent["median_days"]
    assert sla.completed_cases == independent["completed"]
    assert sla.late_cases == independent["late"]
    assert sla.within_sla_cases == independent["within_sla"]
    assert sla.historical_breach_percentage == independent["breach_percentage"]
    assert sla.average_delay_days_for_late_cases == independent["average_delay"]
    if independent["completed"]:
        expected_percentage = (
            (
                Decimal(independent["late"]) * Decimal(100)
                / Decimal(independent["completed"])
            ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        )
        assert sla.historical_breach_percentage == expected_percentage

    category_id = session.scalar(select(GrievanceCategory.category_id).limit(1))
    filters = HistoricalGrievanceFilters(category_id=category_id)
    result_page = repository.list_paginated(
        filters,
        PaginationRequest(page=1, page_size=5),
    )
    assert result_page.total == repository.count(filters)
    assert all(item.category_id == category_id for item in result_page.items)


def test_evidence_candidates_enforce_history_and_current_master_restrictions(
    read_only_session,
):
    session = read_only_session
    repository = HistoricalGrievanceRepository(session)
    evidence = repository.list_evidence_candidates(limit=5)
    assert len(evidence) <= 5

    if evidence:
        ids = [item.grievance_id for item in evidence]
        checks = session.execute(
            select(
                HistoricalGrievance.sensitive,
                HistoricalGrievance.identity_hiding,
                GrievanceCategory.sensitive,
                GrievanceCategory.identity_hiding,
            )
            .join(
                GrievanceCategory,
                GrievanceCategory.category_id == HistoricalGrievance.category_id,
            )
            .where(HistoricalGrievance.grievance_id.in_(ids))
        ).all()
        assert all(not any(row) for row in checks)
        assert all(item.resolution_date is not None for item in evidence)


def test_directory_and_history_summary_projections_exclude_sensitive_columns(
    read_only_session,
):
    session = read_only_session
    captured_sql = session.info["captured_sql"]

    department_id = session.scalar(select(Department.department_id).limit(1))
    department_name = session.scalar(select(Taluka.name).order_by(Taluka.name).limit(1))
    assert department_id and department_name
    start = len(captured_sql)
    DepartmentRepository(session).get_by_id(department_id)
    DepartmentRepository(session).get_by_taluka(
        department_name,
        PaginationRequest(page_size=5),
    )
    department_sql = " ".join(captured_sql[start:]).lower()
    assert "contact_email_demo" not in department_sql
    assert "contact_channel" not in department_sql
    assert "mock_webhook_id" not in department_sql
    assert "notes" not in department_sql

    start = len(captured_sql)
    HistoricalGrievanceRepository(session).list_paginated(
        pagination=PaginationRequest(page_size=5)
    )
    history_sql = " ".join(captured_sql[start:]).lower()
    assert "complaint_text" not in history_sql
    assert "resolution_text" not in history_sql
    assert "citizen_feedback" not in history_sql


def test_identity_map_does_not_attach_full_history_to_summary(read_only_session):
    session = read_only_session
    grievance_id = session.scalar(
        select(HistoricalGrievance.grievance_id).limit(1)
    )
    assert grievance_id

    repository = HistoricalGrievanceRepository(session)
    full = repository.get_by_id(grievance_id)
    assert full is not None
    summary_first = repository.list_paginated(
        HistoricalGrievanceFilters(resolved=full.resolution_date is not None),
        PaginationRequest(page=1, page_size=5),
    )
    assert summary_first.items
    summary_again = repository.list_paginated(
        pagination=PaginationRequest(page=1, page_size=5),
    )
    assert all(
        hasattr(item, "grievance_id")
        and not hasattr(item, "complaint_text")
        and not hasattr(item, "resolution_text")
        and not hasattr(item, "citizen_feedback")
        for item in summary_again.items
    )


def test_department_identity_map_does_not_attach_contact_fields(read_only_session):
    session = read_only_session
    department_id = session.scalar(select(Department.department_id).limit(1))
    assert department_id

    full = session.get(Department, department_id)
    assert full is not None
    summary = DepartmentRepository(session).get_by_id(department_id)
    assert summary is not None
    assert not hasattr(summary, "contact_email_demo")
    assert not hasattr(summary, "contact_channel")
    assert not hasattr(summary, "mock_webhook_id")
    assert not hasattr(summary, "notes")

