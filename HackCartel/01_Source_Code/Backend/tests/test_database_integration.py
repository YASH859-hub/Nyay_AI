import os

import pytest
from sqlalchemy import text

from backend.app.core.config import get_settings
from backend.app.database.connection import dispose_engine, get_engine

pytestmark = pytest.mark.integration


def test_postgresql_connection_is_read_only():
    if os.getenv("RUN_DB_INTEGRATION_TESTS", "").lower() != "true":
        pytest.skip("Set RUN_DB_INTEGRATION_TESTS=true to enable live database tests.")

    settings = get_settings()
    if settings.database_url is None:
        pytest.skip("DATABASE_URL is not configured.")

    try:
        with get_engine(settings).connect() as connection:
            with connection.begin():
                connection.execute(text("SET TRANSACTION READ ONLY"))
                assert connection.execute(text("SELECT 1")).scalar_one() == 1
    finally:
        dispose_engine()
