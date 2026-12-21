import os

import pytest
from sqlalchemy import event, func, select, text

from backend.app.core.config import get_settings
from backend.app.database.connection import dispose_engine, get_engine
from backend.app.database.session import get_session_factory
from backend.app.models import Department, GrievanceCategory, HistoricalGrievance, Taluka
from backend.app.repositories import (
    CategoryRepository,
    DepartmentRepository,
    HistoricalGrievanceRepository,
    TalukaRepository,
)
from backend.app.services import (
    CategoryService,
    DepartmentService,
    HistoricalGrievanceService,
    TalukaService,
)


pytestmark = pytest.mark.integration


@pytest.fixture
def service_session():
    if os.getenv("RUN_DB_INTEGRATION_TESTS", "").lower() != "true":
        pytest.skip("Set RUN_DB_INTEGRATION_TESTS=true to enable live service tests.")
    settings = get_settings()
    if settings.database_url is None:
        pytest.skip("DATABASE_URL is not configured.")
    session = get_session_factory(settings)()
    engine = get_engine(settings)
    statements = []

    def capture(connection, cursor, statement, parameters, context, executemany):
        del connection, cursor, parameters, context, executemany
        statements.append(statement.lstrip().split(None, 1)[0].upper())

    event.listen(engine, "before_cursor_execute", capture)
    try:
        connection = session.connection()
        connection.execute(text("SET TRANSACTION READ ONLY"))
        assert connection.execute(text("SHOW transaction_read_only")).scalar_one() == "on"
        yield session
        assert all(verb in {"SELECT", "SET", "SHOW"} for verb in statements)
    finally:
        event.remove(engine, "before_cursor_execute", capture)
        session.close()
        dispose_engine()


def test_services_match_live_reference_counts(service_session):
    session = service_session
    categories = CategoryService(
        CategoryRepository(session),
        DepartmentRepository(session),
    )
    departments = DepartmentService(DepartmentRepository(session))
    talukas = TalukaService(TalukaRepository(session))
    history = HistoricalGrievanceService(HistoricalGrievanceRepository(session))

    assert categories.list_categories().total_items == session.scalar(
        select(func.count()).select_from(GrievanceCategory)
    )
    assert departments.list_departments().total_items == session.scalar(
        select(func.count()).select_from(Department)
    )
    assert talukas.count_talukas() == session.scalar(
        select(func.count()).select_from(Taluka)
    )
    assert history.count_history() == session.scalar(
        select(func.count()).select_from(HistoricalGrievance)
    )


def test_live_policy_and_identity_map_protection(service_session):
    session = service_session
    category_id = session.scalar(select(GrievanceCategory.category_id).limit(1))
    assert category_id
    category_service = CategoryService(
        CategoryRepository(session),
        DepartmentRepository(session),
    )
    policy = category_service.get_policy_context(category_id)
    assert policy.is_auto_resolution_candidate == (
        policy.auto_resolution_allowed
        and not policy.sensitive
        and not policy.identity_hiding
    )

    grievance_id = session.scalar(
        select(HistoricalGrievance.grievance_id).limit(1)
    )
    assert grievance_id
    repository = HistoricalGrievanceRepository(session)
    full = repository.get_by_id(grievance_id)
    page = HistoricalGrievanceService(repository).list_history_summaries()
    assert full is not None
    assert all(
        "complaint_text" not in item.model_dump_json()
        and "resolution_text" not in item.model_dump_json()
        and "citizen_feedback" not in item.model_dump_json()
        for item in page.items
    )
