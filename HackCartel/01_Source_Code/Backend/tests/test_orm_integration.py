import os

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.orm import load_only, selectinload

from backend.app.core.config import get_settings
from backend.app.database.connection import dispose_engine
from backend.app.database.session import get_session_factory
from backend.app.models import Department, GrievanceCategory, HistoricalGrievance, Taluka

pytestmark = pytest.mark.integration


def test_orm_queries_run_in_explicit_read_only_transaction():
    if os.getenv("RUN_DB_INTEGRATION_TESTS", "").lower() != "true":
        pytest.skip("Set RUN_DB_INTEGRATION_TESTS=true to enable live database tests.")
    settings = get_settings()
    if settings.database_url is None:
        pytest.skip("DATABASE_URL is not configured.")

    session = get_session_factory(settings)()
    try:
        connection = session.connection()
        connection.execute(text("SET TRANSACTION READ ONLY"))
        assert connection.execute(text("SHOW transaction_read_only")).scalar_one() == "on"
        counts = (
            session.scalar(select(func.count()).select_from(Department)),
            session.scalar(select(func.count()).select_from(GrievanceCategory)),
            session.scalar(select(func.count()).select_from(HistoricalGrievance)),
            session.scalar(select(func.count()).select_from(Taluka)),
        )
        assert counts == (20, 30, 800, 16)
    finally:
        session.close()
        dispose_engine()


def test_bounded_relationship_loading():
    if os.getenv("RUN_DB_INTEGRATION_TESTS", "").lower() != "true":
        pytest.skip("Set RUN_DB_INTEGRATION_TESTS=true to enable live database tests.")
    settings = get_settings()
    if settings.database_url is None:
        pytest.skip("DATABASE_URL is not configured.")

    session = get_session_factory(settings)()
    try:
        connection = session.connection()
        connection.execute(text("SET TRANSACTION READ ONLY"))
        category = session.execute(
            select(GrievanceCategory)
            .options(
                load_only(
                    GrievanceCategory.category_id,
                    GrievanceCategory.responsible_department_id,
                ),
                selectinload(GrievanceCategory.department).load_only(
                    Department.department_id
                ),
            )
            .limit(1)
        ).scalar_one()
        assert category.department is not None

        history = session.execute(
            select(HistoricalGrievance)
            .options(
                load_only(
                    HistoricalGrievance.grievance_id,
                    HistoricalGrievance.category_id,
                    HistoricalGrievance.department_id,
                    HistoricalGrievance.broad_location_taluka,
                ),
                selectinload(HistoricalGrievance.category_master).load_only(
                    GrievanceCategory.category_id
                ),
                selectinload(HistoricalGrievance.department).load_only(
                    Department.department_id
                ),
                selectinload(HistoricalGrievance.taluka).load_only(Taluka.name),
            )
            .limit(1)
        ).scalar_one()
        assert history.category_master is not None
        assert history.department is not None
        assert history.taluka is not None
    finally:
        session.close()
        dispose_engine()
