from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from backend.app.repositories.embedding import HistoricalEmbeddingRepository
from backend.app.schemas.embedding import EmbeddingCreate
from backend.app.services.embedding import HistoricalEmbeddingService
from backend.tests.test_embedding_fault_injection import (
    test_fi06_disabled_rls as _run_fi06_disabled_rls,
    test_fi10_missing_required_index as _run_fi10_missing_required_index,
)
from backend.tests.test_embedding_integration import (
    test_cosine_similarity_ranking_filters_version_isolation_and_privacy as _run_cosine_similarity_test,
    test_metadata_eligibility_and_reclassification_privacy as _run_reclassification_privacy_test,
    test_storage_idempotent_upsert_changed_update_and_missing_candidates as _run_storage_upsert_test,
)
from backend.tests.vector_db_support import (
    EXPECTED_VECTOR_MARKER,
    ROOT,
    capture_vector_database_snapshot,
    cleanup_isolated_vector_database,
    clear_isolated_embeddings,
    isolated_vector_database_context,
    open_validated_disposable_vector_database,
    provision_isolated_vector_database,
    require_disposable_vector_database,
    verify_disposable_vector_infrastructure,
)


def _require_integration_bootstrap():
    if os.getenv("RUN_DB_INTEGRATION_TESTS", "").lower() != "true":
        pytest.skip(
            "Set RUN_DB_INTEGRATION_TESTS=true to run disposable isolation tests."
        )
    return open_validated_disposable_vector_database()


def _seed_embeddings(engine, *, model_version: str, count: int, preprocessing_version: str = "v1") -> int:
    vec = [1.0] + [0.0] * 767
    with Session(engine) as session:
        service = HistoricalEmbeddingService(HistoricalEmbeddingRepository(session))
        candidates = []
        offset = 0
        while len(candidates) < count:
            page = service.get_missing_candidates(
                model_version=model_version,
                preprocessing_version=preprocessing_version,
                limit=min(100, count - len(candidates)),
                offset=offset,
            )
            if not page:
                break
            candidates.extend(page)
            offset += len(page)
        for start in range(0, len(candidates), 100):
            chunk = candidates[start : start + 100]
            service.store_embedding_batch(
                [
                    EmbeddingCreate(
                        grievance_id=c.grievance_id,
                        embedding=vec,
                        model_version=model_version,
                        preprocessing_version=preprocessing_version,
                        content_hash=c.content_hash,
                    )
                    for c in chunk
                ]
            )
        return len(candidates)


def _run_child_lifecycle_test(synthetic_parent, test_fn) -> None:
    child = provision_isolated_vector_database(
        synthetic_parent.as_bootstrap_target(),
        purpose="session",
        apply_migration=True,
        verify_infrastructure=True,
    )
    try:
        clear_isolated_embeddings(child)
        test_fn(child.engine)
        clear_isolated_embeddings(child)
        verify_disposable_vector_infrastructure(child.engine)
    finally:
        cleanup_isolated_vector_database(child)


@pytest.mark.integration
def test_iso01_existing_single_embedding_preservation():
    bootstrap = _require_integration_bootstrap()
    try:
        with isolated_vector_database_context(
            bootstrap, purpose="parent", apply_migration=True
        ) as parent:
            assert _seed_embeddings(parent.engine, model_version="dev-single-v1", count=1) == 1
            before = capture_vector_database_snapshot(parent.engine)
            assert before["embedding_count"] == 1

            _run_child_lifecycle_test(
                parent,
                _run_storage_upsert_test,
            )

            after = capture_vector_database_snapshot(parent.engine)
            assert after == before
    finally:
        bootstrap.engine.dispose()


@pytest.mark.integration
def test_iso02_reproduce_541_row_preservation_under_reclassification():
    bootstrap = _require_integration_bootstrap()
    try:
        with isolated_vector_database_context(
            bootstrap, purpose="parent", apply_migration=True
        ) as parent:
            seeded_a = _seed_embeddings(parent.engine, model_version="dev-rev-a", count=540)
            seeded_b = _seed_embeddings(parent.engine, model_version="dev-rev-b", count=1)
            assert seeded_a == 540
            assert seeded_b == 1

            before = capture_vector_database_snapshot(parent.engine)
            assert before["embedding_count"] == 541

            _run_child_lifecycle_test(
                parent,
                _run_reclassification_privacy_test,
            )

            after = capture_vector_database_snapshot(parent.engine)
            assert after["embedding_count"] == 541
            assert after["record_ids"] == before["record_ids"]
            assert after["embedding_fingerprint"] == before["embedding_fingerprint"]
            assert after["policy_fingerprint"] == before["policy_fingerprint"]
    finally:
        bootstrap.engine.dispose()


@pytest.mark.integration
def test_iso03_full_suite_preservation_on_populated_synthetic_parent():
    bootstrap = _require_integration_bootstrap()
    try:
        with isolated_vector_database_context(
            bootstrap, purpose="parent", apply_migration=True
        ) as parent:
            _seed_embeddings(parent.engine, model_version="dev-rev-a", count=540)
            _seed_embeddings(parent.engine, model_version="dev-rev-b", count=1)
            before = capture_vector_database_snapshot(parent.engine)
            assert before["embedding_count"] == 541

            for fn in (
                _run_cosine_similarity_test,
                _run_fi06_disabled_rls,
                _run_fi10_missing_required_index,
            ):
                _run_child_lifecycle_test(parent, fn)

            after = capture_vector_database_snapshot(parent.engine)
            assert after == before
    finally:
        bootstrap.engine.dispose()


@pytest.mark.integration
def test_iso04_reusable_bootstrap_parent_preserved_across_nested_pytest_suite():
    bootstrap = _require_integration_bootstrap()
    try:
        before = capture_vector_database_snapshot(bootstrap.engine)
        env = os.environ.copy()
        # Exclude test_embedding_test_isolation.py to prevent recursive pytest runs.
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                "backend/tests/test_embedding_integration.py",
                "backend/tests/test_embedding_fault_injection.py",
                "-q",
                "-rs",
            ],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=240,
            check=False,
        )
        assert result.returncode == 0, result.stdout + "\n" + result.stderr
        after = capture_vector_database_snapshot(bootstrap.engine)
        assert after == before
    finally:
        bootstrap.engine.dispose()


@pytest.mark.integration
def test_iso05_unrelated_model_revisions_and_preprocessing_contracts_preserved():
    bootstrap = _require_integration_bootstrap()
    try:
        with isolated_vector_database_context(
            bootstrap, purpose="parent", apply_migration=True
        ) as parent:
            _seed_embeddings(parent.engine, model_version="rev-x", count=3, preprocessing_version="v1")
            _seed_embeddings(parent.engine, model_version="rev-y", count=2, preprocessing_version="v1")
            before = capture_vector_database_snapshot(parent.engine)
            assert before["embedding_count"] == 5

            _run_child_lifecycle_test(
                parent,
                _run_cosine_similarity_test,
            )

            after = capture_vector_database_snapshot(parent.engine)
            assert after == before
    finally:
        bootstrap.engine.dispose()


@pytest.mark.integration
def test_iso06_failure_path_preserves_parent_and_cleans_child():
    bootstrap = _require_integration_bootstrap()
    try:
        with isolated_vector_database_context(
            bootstrap, purpose="parent", apply_migration=True
        ) as parent:
            _seed_embeddings(parent.engine, model_version="rev-fail-safe", count=2)
            before = capture_vector_database_snapshot(parent.engine)
            child_name = None

            with pytest.raises(RuntimeError, match="Simulated child test failure"):
                with isolated_vector_database_context(
                    parent.as_bootstrap_target(),
                    purpose="session",
                    apply_migration=True,
                ) as child:
                    child_name = child.database_name
                    _seed_embeddings(child.engine, model_version="child-tmp", count=1)
                    raise RuntimeError("Simulated child test failure")

            assert child_name is not None
            with bootstrap.engine.connect() as conn:
                still_exists = conn.execute(
                    text("SELECT 1 FROM pg_catalog.pg_database WHERE datname = :n"),
                    {"n": child_name},
                ).scalar_one_or_none()
            assert still_exists is None
            assert capture_vector_database_snapshot(parent.engine) == before
    finally:
        bootstrap.engine.dispose()


@pytest.mark.integration
def test_iso07_database_creation_collision_retries_and_never_drops_existing():
    bootstrap = _require_integration_bootstrap()
    try:
        with isolated_vector_database_context(
            bootstrap, purpose="parent", apply_migration=True
        ) as existing:
            _seed_embeddings(existing.engine, model_version="colliding-keep", count=1)
            before_existing = capture_vector_database_snapshot(existing.engine)

            attempts = {"count": 0}

            def colliding_then_fresh() -> str:
                attempts["count"] += 1
                if attempts["count"] == 1:
                    return existing.database_name
                return f"nyay_vec_session_{attempts['count']}abcdef123456"

            child = provision_isolated_vector_database(
                bootstrap,
                purpose="session",
                apply_migration=False,
                verify_infrastructure=False,
                name_generator=colliding_then_fresh,
            )
            try:
                assert child.database_name != existing.database_name
                assert attempts["count"] == 2
            finally:
                cleanup_isolated_vector_database(child)

            # Exhausted collisions fail safely without dropping existing DB.
            with pytest.raises(RuntimeError, match="collision-free"):
                provision_isolated_vector_database(
                    bootstrap,
                    purpose="session",
                    apply_migration=False,
                    verify_infrastructure=False,
                    name_generator=lambda: existing.database_name,
                )

            assert capture_vector_database_snapshot(existing.engine) == before_existing
    finally:
        bootstrap.engine.dispose()


@pytest.mark.integration
def test_iso08_incorrect_ownership_marker_refuses_cleanup():
    bootstrap = _require_integration_bootstrap()
    try:
        isolated = provision_isolated_vector_database(
            bootstrap,
            purpose="session",
            apply_migration=False,
            verify_infrastructure=True,
        )
        original_marker = isolated.ownership_marker
        try:
            with isolated.engine.begin() as conn:
                conn.execute(
                    text("UPDATE app.test_session_ownership SET ownership_marker = 'tampered'")
                )
            with pytest.raises(RuntimeError, match="ownership marker mismatch"):
                cleanup_isolated_vector_database(isolated)
            assert isolated.cleaned_up is False
        finally:
            with isolated.engine.begin() as conn:
                conn.execute(
                    text("UPDATE app.test_session_ownership SET ownership_marker = :m"),
                    {"m": original_marker},
                )
            cleanup_isolated_vector_database(isolated)
    finally:
        bootstrap.engine.dispose()


@pytest.mark.integration
def test_iso09_incorrect_database_oid_refuses_cleanup():
    bootstrap = _require_integration_bootstrap()
    try:
        isolated = provision_isolated_vector_database(
            bootstrap,
            purpose="session",
            apply_migration=False,
            verify_infrastructure=True,
        )
        real_oid = isolated.database_oid
        try:
            isolated.database_oid = real_oid + 999999
            with pytest.raises(RuntimeError, match="database OID mismatch"):
                cleanup_isolated_vector_database(isolated)
            assert isolated.cleaned_up is False
        finally:
            isolated.database_oid = real_oid
            cleanup_isolated_vector_database(isolated)
    finally:
        bootstrap.engine.dispose()


@pytest.mark.integration
def test_iso10_distinct_concurrent_session_databases_are_isolated():
    bootstrap = _require_integration_bootstrap()
    try:
        before_parent = capture_vector_database_snapshot(bootstrap.engine)
        session_a = provision_isolated_vector_database(
            bootstrap, purpose="session", apply_migration=True
        )
        session_b = provision_isolated_vector_database(
            bootstrap, purpose="session", apply_migration=True
        )
        try:
            assert session_a.database_name != session_b.database_name
            assert session_a.ownership_marker != session_b.ownership_marker
            assert session_a.database_oid != session_b.database_oid

            assert _seed_embeddings(session_a.engine, model_version="only-a", count=1) == 1
            with session_b.engine.connect() as conn:
                count_b = conn.execute(
                    text("SELECT COUNT(*) FROM app.grievance_history_embeddings")
                ).scalar_one()
            assert count_b == 0

            cleanup_isolated_vector_database(session_a)
            assert session_a.cleaned_up is True

            # Session B remains operational after Session A cleanup.
            with session_b.engine.connect() as conn:
                assert conn.execute(text("SELECT current_database()")).scalar_one() == session_b.database_name
        finally:
            cleanup_isolated_vector_database(session_b)
            cleanup_isolated_vector_database(session_a)

        assert capture_vector_database_snapshot(bootstrap.engine) == before_parent
    finally:
        bootstrap.engine.dispose()


def test_iso11_missing_integration_opt_in_skips_fixture(monkeypatch):
    from backend.tests.conftest import vector_session_database

    monkeypatch.delenv("RUN_DB_INTEGRATION_TESTS", raising=False)
    gen = vector_session_database.__wrapped__()
    with pytest.raises(pytest.skip.Exception):
        next(gen)


def test_iso12_unsafe_targets_are_rejected(monkeypatch):
    monkeypatch.setenv("TEST_VECTOR_DATABASE_MARKER", EXPECTED_VECTOR_MARKER)
    monkeypatch.setenv("TEST_VECTOR_DISPOSABLE_MUTATION", "true")

    invalid_urls = (
        ("not-a-valid-url://???", "malformed"),
        ("postgresql+psycopg://nyay_vector_test:pw@192.0.2.10:54330/nyay_vector_test", "127.0.0.1"),
        ("postgresql+psycopg://nyay_vector_test:pw@localhost:54330/nyay_vector_test", "127.0.0.1"),
        ("postgresql+psycopg://nyay_vector_test:pw@127.0.0.1:5432/nyay_vector_test", "54330"),
        ("postgresql+psycopg://other_user:pw@127.0.0.1:54330/nyay_vector_test", "unexpected test user"),
        ("postgresql+psycopg://nyay_vector_test:pw@127.0.0.1:54330/nyay_vec_session_1234", "unexpected test database name"),
        ("postgresql+psycopg://nyay_vector_test:pw@127.0.0.1:54330/nyay_vector_test?sslmode=disable", "query"),
    )
    for bad_url, pattern in invalid_urls:
        monkeypatch.setenv("TEST_VECTOR_DATABASE_URL", bad_url)
        with pytest.raises(RuntimeError, match=pattern):
            require_disposable_vector_database(allow_skip=False)

    monkeypatch.setenv(
        "TEST_VECTOR_DATABASE_URL",
        "postgresql+psycopg://nyay_vector_test:pw@127.0.0.1:54330/nyay_vector_test",
    )
    monkeypatch.setenv("TEST_VECTOR_DATABASE_MARKER", "wrong_marker")
    with pytest.raises(RuntimeError, match=EXPECTED_VECTOR_MARKER):
        require_disposable_vector_database(allow_skip=False)

    monkeypatch.setenv("TEST_VECTOR_DATABASE_MARKER", EXPECTED_VECTOR_MARKER)
    monkeypatch.delenv("TEST_VECTOR_DISPOSABLE_MUTATION", raising=False)
    with pytest.raises(RuntimeError, match="TEST_VECTOR_DISPOSABLE_MUTATION"):
        require_disposable_vector_database(allow_skip=False)
