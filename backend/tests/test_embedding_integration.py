from __future__ import annotations

import datetime
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session

from backend.app.schemas.embedding import (
    DEFAULT_EMBEDDING_MODEL,
    DEFAULT_PREPROCESSING_VERSION,
    EmbeddingCreate,
    build_canonical_passage,
    compute_content_hash,
)
from backend.app.repositories.embedding import HistoricalEmbeddingRepository
from backend.app.services.embedding import HistoricalEmbeddingService
from backend.app.services.exceptions import ServiceValidationError
from backend.tests.vector_db_support import (
    open_validated_disposable_vector_database,
    require_disposable_vector_database,
)

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[2]
MIGRATION = ROOT / "scripts" / "sql" / "migrations" / "005_history_embeddings.sql"
ROLLBACK_SQL = ROOT / "scripts" / "sql" / "rollback" / "005_history_embeddings.sql"
VERIFICATION_SQL = ROOT / "scripts" / "sql" / "verification" / "phase_4a1_embeddings.sql"


def _basis_vector(*pairs: tuple[int, float]) -> list[float]:
    vec = [0.0] * 768
    for idx, value in pairs:
        vec[idx] = value
    return vec


@pytest.fixture
def vector_database():
    if os.getenv("RUN_DB_INTEGRATION_TESTS", "").lower() != "true":
        pytest.skip(
            "Set RUN_DB_INTEGRATION_TESTS=true to run disposable vector database tests."
        )
    target = open_validated_disposable_vector_database()
    engine = target.engine
    try:
        migration_sql = MIGRATION.read_text(encoding="utf-8")
        with engine.begin() as connection:
            connection.exec_driver_sql(
                migration_sql,
                execution_options={"no_parameters": True},
            )
            # Verify safe migration reapplication as well.
            connection.exec_driver_sql(
                migration_sql,
                execution_options={"no_parameters": True},
            )
            connection.execute(text("DELETE FROM app.grievance_history_embeddings"))
        yield engine
        with engine.begin() as connection:
            connection.execute(text("DELETE FROM app.grievance_history_embeddings"))
    finally:
        engine.dispose()


def test_vector_migration_schema_constraints_rls_and_empty_behavior(vector_database):
    with vector_database.connect() as conn:
        col_type = conn.execute(text("""
            SELECT pg_catalog.format_type(a.atttypid, a.atttypmod)
            FROM pg_catalog.pg_attribute a
            WHERE a.attrelid = 'app.grievance_history_embeddings'::regclass
              AND a.attname = 'embedding'
        """)).scalar_one()
        assert col_type.endswith("vector(768)")

        rls = conn.execute(text("""
            SELECT relrowsecurity
            FROM pg_catalog.pg_class
            WHERE oid = 'app.grievance_history_embeddings'::regclass
        """)).scalar_one()
        assert rls is True

        for role in ("anon", "authenticated"):
            assert not conn.execute(text("""
                SELECT pg_catalog.has_table_privilege(:role, 'app.grievance_history_embeddings', 'SELECT')
            """), {"role": role}).scalar_one()

    with Session(vector_database) as session:
        service = HistoricalEmbeddingService(HistoricalEmbeddingRepository(session))
        resp = service.search_similar_cases(
            query_embedding=_basis_vector((0, 1.0)),
            model_version="rev-empty",
        )
        assert resp.returned_count == 0
        assert resp.items == ()

        cov = service.get_embedding_coverage(model_version="rev-empty")
        assert cov.total_historical_grievances == 800
        assert cov.eligible_historical_grievances == 540
        assert cov.excluded_historical_grievances == 260
        assert cov.embedded_eligible_grievances == 0
        assert cov.missing_eligible_grievances == 540
    assert vector_database.pool.checkedout() == 0


def test_verifier_coverage_keeps_model_revisions_separate(vector_database):
    vector_literal = "[" + ",".join(["1"] + ["0"] * 767) + "]"
    with vector_database.begin() as conn:
        conn.execute(text("""
            INSERT INTO app.grievance_history_embeddings (
                grievance_id, embedding, embedding_model, model_version,
                preprocessing_version, embedding_dimension, content_hash
            ) VALUES
                ('H0001', CAST(:vector AS extensions.vector(768)), :model, 'rev-a', 'v1', 768, :digest),
                ('H0002', CAST(:vector AS extensions.vector(768)), :model, 'rev-b', 'v1', 768, :digest)
        """), {
            "vector": vector_literal,
            "model": DEFAULT_EMBEDDING_MODEL,
            "digest": "a" * 64,
        })

    verification_sql = VERIFICATION_SQL.read_text(encoding="utf-8")
    coverage_sql = verification_sql.split(
        "-- SQL-21. Embedding coverage calculation.", 1
    )[1].split("-- SQL-22.", 1)[0]
    summary_sql = verification_sql.split(
        "-- SQL-25. Final consolidated verification summary.", 1
    )[1].split("ROLLBACK;", 1)[0]
    with vector_database.connect() as conn:
        sql_coverage = conn.execute(text(coverage_sql)).one()
        sql_summary = conn.execute(text(summary_sql)).one()
    assert sql_coverage.embedded_eligible_count == 1
    assert sql_coverage.missing_eligible_count == 539
    assert float(sql_coverage.coverage_percentage) == pytest.approx(0.19)
    assert sql_summary.data_readiness == "PARTIAL"

    env = os.environ.copy()
    env["DATABASE_URL"] = vector_database.url.render_as_string(hide_password=False)
    for name in tuple(env):
        if name.startswith("PG"):
            env.pop(name)
    result = subprocess.run(
        [sys.executable, "-m", "scripts.verify_embeddings"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stdout
    assert "Embedding count                     2" in result.stdout
    assert "Missing eligible embeddings         539" in result.stdout
    assert "Coverage percentage                 0.19%" in result.stdout
    assert "Embedding data readiness            PARTIAL" in result.stdout


def test_database_rejects_fk_violation_duplicate_contract_and_bad_vectors(vector_database):
    digest = "a" * 64
    vec_a = "[" + ",".join(["1"] + ["0"] * 767) + "]"
    zero_vec = "[" + ",".join(["0"] * 768) + "]"
    wrong_dim = "[" + ",".join(["1"] + ["0"] * 766) + "]"

    with pytest.raises(IntegrityError) as fk_exc:
        with vector_database.begin() as conn:
            conn.execute(text("""
                INSERT INTO app.grievance_history_embeddings (
                    grievance_id, embedding, embedding_model, model_version,
                    preprocessing_version, embedding_dimension, content_hash
                )
                VALUES (
                    'NONEXISTENT_ID',
                    CAST(:vec AS extensions.vector(768)),
                    'intfloat/multilingual-e5-base',
                    'rev-fk',
                    'v1',
                    768,
                    :digest
                )
            """), {"vec": vec_a, "digest": digest})
    assert getattr(fk_exc.value.orig, "sqlstate", None) == "23503"

    with pytest.raises(IntegrityError):
        with vector_database.begin() as conn:
            conn.execute(text("""
                INSERT INTO app.grievance_history_embeddings (
                    grievance_id, embedding, embedding_model, model_version,
                    preprocessing_version, embedding_dimension, content_hash
                )
                VALUES (
                    'H0001',
                    CAST(:vec AS extensions.vector(768)),
                    'intfloat/multilingual-e5-base',
                    'rev-zero',
                    'v1',
                    768,
                    :digest
                )
            """), {"vec": zero_vec, "digest": digest})

    with pytest.raises(DBAPIError):
        with vector_database.begin() as conn:
            conn.execute(text("""
                INSERT INTO app.grievance_history_embeddings (
                    grievance_id, embedding, embedding_model, model_version,
                    preprocessing_version, embedding_dimension, content_hash
                )
                VALUES (
                    'H0001',
                    CAST(:vec AS extensions.vector(768)),
                    'intfloat/multilingual-e5-base',
                    'rev-dim',
                    'v1',
                    768,
                    :digest
                )
            """), {"vec": wrong_dim, "digest": digest})

    with vector_database.begin() as conn:
        conn.execute(text("""
            INSERT INTO app.grievance_history_embeddings (
                grievance_id, embedding, embedding_model, model_version,
                preprocessing_version, embedding_dimension, content_hash
            )
            VALUES (
                'H0001',
                CAST(:vec AS extensions.vector(768)),
                'intfloat/multilingual-e5-base',
                'rev-uniq',
                'v1',
                768,
                :digest
            )
        """), {"vec": vec_a, "digest": digest})

    with pytest.raises(IntegrityError) as uniq_exc:
        with vector_database.begin() as conn:
            conn.execute(text("""
                INSERT INTO app.grievance_history_embeddings (
                    grievance_id, embedding, embedding_model, model_version,
                    preprocessing_version, embedding_dimension, content_hash
                )
                VALUES (
                    'H0001',
                    CAST(:vec AS extensions.vector(768)),
                    'intfloat/multilingual-e5-base',
                    'rev-uniq',
                    'v1',
                    768,
                    :digest
                )
            """), {"vec": vec_a, "digest": digest})
    assert getattr(uniq_exc.value.orig, "sqlstate", None) == "23505"


def test_storage_idempotent_upsert_changed_update_and_missing_candidates(vector_database):
    vec_a = _basis_vector((0, 1.0))
    vec_b = _basis_vector((0, 0.8), (1, 0.6))
    model_ver = "rev-upsert"

    with Session(vector_database) as session:
        repo = HistoricalEmbeddingRepository(session)
        service = HistoricalEmbeddingService(repo)

        missing = service.get_missing_candidates(model_version=model_ver, limit=5)
        assert len(missing) == 5
        first_id = missing[0].grievance_id
        first_hash = missing[0].content_hash

        stored = service.store_embedding(
            grievance_id=first_id,
            embedding=vec_a,
            model_version=model_ver,
            content_hash=first_hash,
        )
        assert stored.grievance_id == first_id
        created_at_1 = stored.created_at
        updated_at_1 = stored.updated_at

        # Idempotent identical upsert must not alter updated_at or created_at.
        time.sleep(0.02)
        with session.begin():
            meta_same, status = repo.upsert_embedding(
                EmbeddingCreate(
                    grievance_id=first_id,
                    embedding=vec_a,
                    model_version=model_ver,
                    content_hash=first_hash,
                )
            )
        assert status == "unchanged"
        assert meta_same.created_at == created_at_1
        assert meta_same.updated_at == updated_at_1

        # Changed content updates updated_at while preserving created_at.
        time.sleep(0.02)
        new_hash = compute_content_hash(build_canonical_passage("Updated complaint text"))
        updated = service.store_embedding(
            grievance_id=first_id,
            embedding=vec_b,
            model_version=model_ver,
            content_hash=new_hash,
        )
        assert updated.created_at == created_at_1
        assert updated.updated_at > updated_at_1
        assert updated.content_hash == new_hash

        # Metadata-only projection never returns vector.
        fetched_meta = service.get_embedding_metadata(
            grievance_id=first_id,
            model_version=model_ver,
        )
        assert fetched_meta is not None
        assert not hasattr(fetched_meta, "embedding")

        # Freshness check detects the modified hash vs authoritative DB text.
        stale = service.check_embedding_freshness(model_version=model_ver, limit=10)
        assert any(item.grievance_id == first_id and item.is_stale for item in stale)


def test_cosine_similarity_ranking_filters_version_isolation_and_privacy(vector_database):
    # Pick 4 eligible completed grievances + 1 eligible incomplete + 1 sensitive completed:
    # In init_vector_test.sql:
    # H0001 -> C001 (eligible, completed)
    # H0002 -> C002 (eligible, completed)
    # H0003 -> C003 (eligible, completed)
    # H0004 -> C004 (eligible, completed)
    # H0021 -> C021 (sensitive=true, completed!)
    # H0026 -> C026 (identity_hiding=true, completed!)
    # H0501 -> C021? Wait: ((501-1)%30)+1 = 21. Let's query eligible incomplete dynamically!
    with Session(vector_database) as session:
        incomplete_id = session.execute(text("""
            SELECT h.grievance_id
            FROM app.mock_grievance_history h
            JOIN app.grievance_category_master c ON c.category_id = h.category_id
            WHERE c.sensitive IS FALSE
              AND c.identity_hiding IS FALSE
              AND h.resolution_date IS NULL
            ORDER BY h.grievance_id
            LIMIT 1
        """)).scalar_one()

        service = HistoricalEmbeddingService(HistoricalEmbeddingRepository(session))
        vec_a = _basis_vector((0, 1.0))
        vec_b = _basis_vector((0, 0.8), (1, 0.6))
        vec_c = _basis_vector((1, 1.0))
        vec_d = _basis_vector((0, -1.0))

        batch = [
            EmbeddingCreate(
                grievance_id="H0001",
                embedding=vec_a,
                model_version="rev-search",
                content_hash="1" * 64,
            ),
            EmbeddingCreate(
                grievance_id="H0002",
                embedding=vec_b,
                model_version="rev-search",
                content_hash="2" * 64,
            ),
            EmbeddingCreate(
                grievance_id="H0003",
                embedding=vec_c,
                model_version="rev-search",
                content_hash="3" * 64,
            ),
            EmbeddingCreate(
                grievance_id="H0004",
                embedding=vec_d,
                model_version="rev-search",
                content_hash="4" * 64,
            ),
            EmbeddingCreate(
                grievance_id=incomplete_id,
                embedding=vec_a,
                model_version="rev-search",
                content_hash="5" * 64,
            ),
        ]
        batch_result = service.store_embedding_batch(batch)
        assert batch_result.inserted_count == 5

        # Different model version must remain isolated.
        service.store_embedding(
            grievance_id="H0005",
            embedding=vec_a,
            model_version="rev-other",
            content_hash="6" * 64,
        )

        # Service rejects direct storage of sensitive/identity-hidden grievances.
        with pytest.raises(ServiceValidationError):
            service.store_embedding(
                grievance_id="H0021",
                embedding=vec_a,
                model_version="rev-search",
                content_hash="7" * 64,
            )

    # Even if sensitive/identity-hidden rows exist in the DB (e.g. legacy or flipped flag),
    # retrieval MUST exclude them BEFORE LIMIT and retain eligible rows.
    vec_a_literal = "[" + ",".join(["1"] + ["0"] * 767) + "]"
    with vector_database.begin() as conn:
        conn.execute(text("""
            INSERT INTO app.grievance_history_embeddings (
                grievance_id, embedding, embedding_model, model_version,
                preprocessing_version, embedding_dimension, content_hash
            )
            VALUES
                ('H0021', CAST(:va AS extensions.vector(768)), :model, 'rev-search', 'v1', 768, :h7),
                ('H0026', CAST(:va AS extensions.vector(768)), :model, 'rev-search', 'v1', 768, :h8)
        """), {
            "va": vec_a_literal,
            "model": DEFAULT_EMBEDDING_MODEL,
            "h7": "7" * 64,
            "h8": "8" * 64,
        })

    with Session(vector_database) as session:
        service = HistoricalEmbeddingService(HistoricalEmbeddingRepository(session))

        # Completed-only retrieval returns A, B, C, D in exact cosine order (excludes H0021, H0026, H0005, incomplete_id).
        res = service.search_similar_cases(
            query_embedding=vec_a,
            model_version="rev-search",
            top_k=4,
            completed_only=True,
        )
        assert [item.grievance_id for item in res.items] == ["H0001", "H0002", "H0003", "H0004"]
        assert res.items[0].similarity_score == pytest.approx(1.0, abs=1e-5)
        assert res.items[1].similarity_score == pytest.approx(0.8, abs=1e-5)
        assert res.items[2].similarity_score == pytest.approx(0.0, abs=1e-5)
        assert res.items[3].similarity_score == pytest.approx(-1.0, abs=1e-5)
        assert all(item.resolution_status == "COMPLETED" for item in res.items)

        # Minimum similarity threshold filters out C and D.
        thresh = service.search_similar_cases(
            query_embedding=vec_a,
            model_version="rev-search",
            top_k=10,
            min_similarity=0.5,
            completed_only=True,
        )
        assert [item.grievance_id for item in thresh.items] == ["H0001", "H0002"]

        # Category, department, and taluka filters work.
        filtered = service.search_similar_cases(
            query_embedding=vec_a,
            model_version="rev-search",
            top_k=5,
            category_id="C002",
            department_id="D002",
            taluka="Synthetic Taluka 2",
        )
        assert [item.grievance_id for item in filtered.items] == ["H0002"]

        # Including incomplete cases marks them INCOMPLETE with deterministic tie-breaker (H0001 < incomplete_id).
        with_incomplete = service.search_similar_cases(
            query_embedding=vec_a,
            model_version="rev-search",
            top_k=2,
            completed_only=False,
        )
        assert [item.grievance_id for item in with_incomplete.items] == ["H0001", incomplete_id]
        assert with_incomplete.items[1].resolution_status == "INCOMPLETE"
        assert with_incomplete.items[1].has_resolution_evidence is False

    assert vector_database.pool.checkedout() == 0


def test_rollback_script_fails_closed_without_authorization(vector_database):
    rollback = ROLLBACK_SQL.read_text(encoding="utf-8")
    with pytest.raises(DBAPIError, match="Rollback blocked"):
        with vector_database.begin() as conn:
            conn.exec_driver_sql(rollback, execution_options={"no_parameters": True})


def test_vector_mutation_safety_guards(monkeypatch):
    monkeypatch.setenv(
        "TEST_VECTOR_DATABASE_URL",
        "postgresql+psycopg://user:synthetic@example.supabase.co:5432/postgres",
    )
    with pytest.raises(RuntimeError, match="127.0.0.1"):
        require_disposable_vector_database(allow_skip=False)

    monkeypatch.setenv(
        "TEST_VECTOR_DATABASE_URL",
        "postgresql://nyay_vector_test:synthetic@127.0.0.1:54330/nyay_vector_test",
    )
    with pytest.raises(RuntimeError, match="Psycopg 3"):
        require_disposable_vector_database(allow_skip=False)

    monkeypatch.setenv(
        "TEST_VECTOR_DATABASE_URL",
        "postgresql+psycopg://nyay_vector_test:pw@127.0.0.1:54330/nyay_vector_test",
    )
    monkeypatch.setenv("TEST_VECTOR_DISPOSABLE_MUTATION", "true")
    monkeypatch.setenv("TEST_VECTOR_DATABASE_MARKER", "wrong_marker")
    with pytest.raises(RuntimeError, match="nyay_vector_test_v1"):
        require_disposable_vector_database(allow_skip=False)
