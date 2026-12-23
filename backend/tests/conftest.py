from __future__ import annotations

import os

import pytest
from sqlalchemy import text

from backend.tests.vector_db_support import (
    ensure_disposable_vector_infrastructure,
    open_validated_disposable_vector_database,
    verify_disposable_vector_infrastructure,
)


@pytest.fixture(scope="session")
def vector_session_database():
    if os.getenv("RUN_DB_INTEGRATION_TESTS", "").lower() != "true":
        pytest.skip(
            "Set RUN_DB_INTEGRATION_TESTS=true to run disposable vector database tests."
        )
    target = open_validated_disposable_vector_database()
    try:
        ensure_disposable_vector_infrastructure(target.engine)
        yield target
    finally:
        target.engine.dispose()


@pytest.fixture
def vector_database(vector_session_database):
    engine = vector_session_database.engine
    with engine.begin() as connection:
        connection.execute(text("DELETE FROM app.grievance_history_embeddings"))
    try:
        yield engine
    finally:
        with engine.begin() as connection:
            connection.execute(text("DELETE FROM app.grievance_history_embeddings"))
        assert engine.pool.checkedout() == 0


@pytest.fixture
def fault_vector_database(vector_session_database):
    engine = vector_session_database.engine
    with engine.begin() as connection:
        connection.execute(text("DELETE FROM app.grievance_history_embeddings"))
    try:
        yield engine
    finally:
        with engine.begin() as connection:
            connection.execute(text("DELETE FROM app.grievance_history_embeddings"))
        verify_disposable_vector_infrastructure(engine)
        assert engine.pool.checkedout() == 0
