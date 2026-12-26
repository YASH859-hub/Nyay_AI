from __future__ import annotations

import datetime
import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy.dialects import postgresql

from backend.app.models import Taluka
from backend.app.repositories.embedding import HistoricalEmbeddingRepository
from backend.app.repositories.pagination import RepositoryValidationError
from backend.app.schemas.embedding import (
    DEFAULT_EMBEDDING_MODEL,
    EmbeddingContract,
    EmbeddingCreate,
    EmbeddingSearchRequest,
    build_canonical_passage,
    compute_content_hash,
)
from backend.tests.repository_fakes import FakeResult, FakeSession


def _unit(idx: int = 0) -> list[float]:
    vec = [0.0] * 768
    vec[idx] = 1.0
    return vec


def _contract() -> EmbeddingContract:
    return EmbeddingContract(
        embedding_model=DEFAULT_EMBEDDING_MODEL,
        model_version="rev-1",
        preprocessing_version="v1",
    )


def test_metadata_lookup_omits_vector_column():
    now = datetime.datetime.now(datetime.timezone.utc)
    row = SimpleNamespace(
        id=uuid.uuid4(),
        grievance_id="H0001",
        embedding_model=DEFAULT_EMBEDDING_MODEL,
        model_version="rev-1",
        preprocessing_version="v1",
        embedding_dimension=768,
        content_hash="a" * 64,
        created_at=now,
        updated_at=now,
    )
    session = FakeSession(execute_results=[FakeResult(values=[row])])
    meta = HistoricalEmbeddingRepository(session).get_metadata_by_grievance_id(
        "H0001",
        _contract(),
    )
    assert meta is not None
    assert meta.grievance_id == "H0001"
    sql = str(session.statements[0].compile(dialect=postgresql.dialect())).lower()
    assert "grievance_history_embeddings.embedding," not in sql
    assert "grievance_history_embeddings.embedding " not in sql


def test_upsert_embedding_insert_update_and_unchanged():
    now = datetime.datetime.now(datetime.timezone.utc)
    later = now + datetime.timedelta(minutes=5)
    payload = EmbeddingCreate(
        grievance_id="H0001",
        embedding=_unit(0),
        model_version="rev-1",
        content_hash="a" * 64,
    )
    eligibility_row = SimpleNamespace(
        grievance_id="H0001",
        history_sensitive=False,
        history_identity_hiding=False,
        category_sensitive=False,
        category_identity_hiding=False,
    )

    # Insert
    insert_session = FakeSession(
        execute_results=[
            FakeResult(values=[eligibility_row]),
            FakeResult(
                values=[
                    SimpleNamespace(
                        id=uuid.uuid4(),
                        grievance_id="H0001",
                        embedding_model=DEFAULT_EMBEDDING_MODEL,
                        model_version="rev-1",
                        preprocessing_version="v1",
                        embedding_dimension=768,
                        content_hash="a" * 64,
                        created_at=now,
                        updated_at=now,
                        was_inserted=True,
                    )
                ]
            ),
        ]
    )
    _, status = HistoricalEmbeddingRepository(insert_session).upsert_embedding(payload)
    assert status == "inserted"
    assert insert_session.commit_count == 0

    # Update (changed content)
    update_session = FakeSession(
        execute_results=[
            FakeResult(values=[eligibility_row]),
            FakeResult(
                values=[
                    SimpleNamespace(
                        id=uuid.uuid4(),
                        grievance_id="H0001",
                        embedding_model=DEFAULT_EMBEDDING_MODEL,
                        model_version="rev-1",
                        preprocessing_version="v1",
                        embedding_dimension=768,
                        content_hash="b" * 64,
                        created_at=now,
                        updated_at=later,
                        was_inserted=False,
                    )
                ]
            ),
        ]
    )
    meta, status = HistoricalEmbeddingRepository(update_session).upsert_embedding(
        EmbeddingCreate(
            grievance_id="H0001",
            embedding=_unit(1),
            model_version="rev-1",
            content_hash="b" * 64,
        )
    )
    assert status == "updated"
    assert meta.created_at == now
    assert meta.updated_at == later

    # Unchanged (conflict suppressed by WHERE IS DISTINCT FROM)
    unchanged_row = SimpleNamespace(
        id=uuid.uuid4(),
        grievance_id="H0001",
        embedding_model=DEFAULT_EMBEDDING_MODEL,
        model_version="rev-1",
        preprocessing_version="v1",
        embedding_dimension=768,
        content_hash="a" * 64,
        created_at=now,
        updated_at=now,
    )
    unchanged_session = FakeSession(
        execute_results=[
            FakeResult(values=[eligibility_row]),
            FakeResult(values=[]),
            FakeResult(values=[unchanged_row]),
        ]
    )
    meta_u, status_u = HistoricalEmbeddingRepository(unchanged_session).upsert_embedding(payload)
    assert status_u == "unchanged"
    assert meta_u.updated_at == now


def test_upsert_rejects_unknown_grievance_id():
    payload = EmbeddingCreate(
        grievance_id="H9999",
        embedding=_unit(),
        model_version="rev-1",
        content_hash="a" * 64,
    )
    session = FakeSession(execute_results=[FakeResult(values=[])])
    with pytest.raises(RepositoryValidationError, match="Unknown"):
        HistoricalEmbeddingRepository(session).upsert_embedding(payload)


def test_batch_upsert_validates_duplicates_size_and_counts():
    repo = HistoricalEmbeddingRepository(FakeSession())
    with pytest.raises(RepositoryValidationError, match="empty"):
        repo.upsert_embeddings_batch([])

    item = EmbeddingCreate(
        grievance_id="H0001",
        embedding=_unit(),
        model_version="rev-1",
        content_hash="a" * 64,
    )
    with pytest.raises(RepositoryValidationError, match="Duplicate"):
        repo.upsert_embeddings_batch([item, item])

    items = [
        EmbeddingCreate(
            grievance_id=f"H{i:04d}",
            embedding=_unit(),
            model_version="rev-1",
            content_hash="a" * 64,
        )
        for i in range(1, 4)
    ]
    eligibility_rows = [
        SimpleNamespace(
            grievance_id=f"H{i:04d}",
            history_sensitive=False,
            history_identity_hiding=False,
            category_sensitive=False,
            category_identity_hiding=False,
        )
        for i in range(1, 4)
    ]
    session = FakeSession(
        execute_results=[
            FakeResult(values=eligibility_rows),
            FakeResult(
                values=[
                    SimpleNamespace(grievance_id="H0001", was_inserted=True),
                    SimpleNamespace(grievance_id="H0002", was_inserted=False),
                ]
            ),
        ]
    )
    result = HistoricalEmbeddingRepository(session).upsert_embeddings_batch(items)
    assert result.total_submitted == 3
    assert result.inserted_count == 1
    assert result.updated_count == 1
    assert result.unchanged_count == 1
    assert result.atomic is True
    assert session.commit_count == 0


def test_stale_detection_compares_authoritative_digest():
    passage = build_canonical_passage("Original water supply complaint")
    old_hash = compute_content_hash(passage)
    row = SimpleNamespace(
        grievance_id="H0001",
        category_id="C001",
        department_id="D001",
        broad_location_taluka="Nanded",
        submission_date=datetime.date(2026, 1, 1),
        resolution_date=datetime.date(2026, 1, 3),
        complaint_text="Updated water supply complaint",
        content_hash=old_hash,
    )
    session = FakeSession(execute_results=[FakeResult(values=[row])])
    stale = HistoricalEmbeddingRepository(session).get_stale_embedding_candidates(
        _contract()
    )
    assert len(stale) == 1
    assert stale[0].grievance_id == "H0001"
    assert stale[0].is_stale is True
    assert stale[0].existing_content_hash == old_hash
    assert stale[0].content_hash != old_hash


def test_search_similar_history_builds_filtered_cosine_query_and_tie_breaks():
    row_a = SimpleNamespace(
        grievance_id="H0001",
        category_id="C001",
        category="Water",
        subcategory="Supply",
        department_id="D001",
        broad_location_taluka="Nanded",
        submission_date=datetime.date(2026, 1, 1),
        resolution_date=datetime.date(2026, 1, 4),
        sla_days=5,
        priority="MEDIUM",
        has_resolution_evidence=True,
        cosine_distance=0.0,
    )
    row_b = SimpleNamespace(
        grievance_id="H0002",
        category_id="C001",
        category="Water",
        subcategory="Supply",
        department_id="D001",
        broad_location_taluka="Nanded",
        submission_date=datetime.date(2026, 1, 2),
        resolution_date=datetime.date(2026, 1, 5),
        sla_days=5,
        priority="MEDIUM",
        has_resolution_evidence=True,
        cosine_distance=0.2,
    )
    session = FakeSession(
        scalars_results=[[Taluka(name="Nanded")]],
        execute_results=[FakeResult(values=[row_a, row_b])],
    )
    req = EmbeddingSearchRequest(
        query_embedding=_unit(0),
        model_version="rev-1",
        top_k=5,
        category_id="C001",
        department_id="D001",
        taluka="nanded",
        min_similarity=0.5,
        completed_only=True,
    )
    results = HistoricalEmbeddingRepository(session).search_similar_history(req)
    assert len(results) == 2
    assert results[0].similarity_score == pytest.approx(1.0)
    assert results[1].similarity_score == pytest.approx(0.8)
    assert results[0].resolution_days == 3

    sql = str(session.statements[1].compile(dialect=postgresql.dialect())).lower()
    assert "<=>" in sql
    assert "order by" in sql
    assert "limit" in sql
    assert "grievance_category_master.sensitive is false" in sql
    assert "grievance_category_master.identity_hiding is false" in sql
    assert "complaint_text" not in sql
    assert "resolution_text," not in sql
