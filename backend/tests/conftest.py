from __future__ import annotations

import os

import pytest

from backend.tests.vector_db_support import (
    cleanup_isolated_vector_database,
    clear_isolated_embeddings,
    open_validated_disposable_vector_database,
    provision_isolated_vector_database,
    verify_disposable_vector_infrastructure,
)


@pytest.fixture(scope="session")
def vector_session_database():
    if os.getenv("RUN_DB_INTEGRATION_TESTS", "").lower() != "true":
        pytest.skip(
            "Set RUN_DB_INTEGRATION_TESTS=true to run disposable vector database tests."
        )
    bootstrap_target = open_validated_disposable_vector_database()
    isolated = provision_isolated_vector_database(
        bootstrap_target,
        purpose="session",
        apply_migration=True,
        verify_infrastructure=True,
    )
    try:
        yield isolated
    finally:
        try:
            cleanup_isolated_vector_database(isolated)
        finally:
            bootstrap_target.engine.dispose()


@pytest.fixture
def vector_database(vector_session_database):
    clear_isolated_embeddings(vector_session_database)
    try:
        yield vector_session_database.engine
    finally:
        clear_isolated_embeddings(vector_session_database)
        assert vector_session_database.engine.pool.checkedout() == 0


@pytest.fixture
def fault_vector_database(vector_session_database):
    clear_isolated_embeddings(vector_session_database)
    try:
        yield vector_session_database.engine
    finally:
        clear_isolated_embeddings(vector_session_database)
        verify_disposable_vector_infrastructure(vector_session_database.engine)
        assert vector_session_database.engine.pool.checkedout() == 0
