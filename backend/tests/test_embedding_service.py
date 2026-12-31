from __future__ import annotations

import datetime
import uuid
from decimal import Decimal
from unittest.mock import Mock

import pytest
from sqlalchemy.exc import OperationalError

from backend.app.repositories.pagination import (
    RepositoryDatabaseError,
    RepositoryValidationError,
)
from backend.app.schemas.embedding import (
    DEFAULT_EMBEDDING_MODEL,
    EmbeddingBatchResult,
    EmbeddingCoverage,
    EmbeddingCreate,
    EmbeddingMetadata,
    EmbeddingSearchResult,
)
from backend.app.services.embedding import HistoricalEmbeddingService
from backend.app.services.exceptions import (
    ServiceUnavailableError,
    ServiceValidationError,
)


def _unit(idx: int = 0) -> list[float]:
    vec = [0.0] * 768
    vec[idx] = 1.0
    return vec


def test_service_prepare_passage_and_query():
    passage, digest = HistoricalEmbeddingService.prepare_passage(
        "  Streetlight broken near road  "
    )
    assert passage == "passage: Streetlight broken near road"
    assert len(digest) == 64

    query = HistoricalEmbeddingService.prepare_query("  Water leak in ward 4 ")
    assert query == "query: Water leak in ward 4"

    with pytest.raises(ServiceValidationError):
        HistoricalEmbeddingService.prepare_passage("   ")


def test_service_store_embedding_and_search_cases():
    now = datetime.datetime.now(datetime.timezone.utc)
    meta = EmbeddingMetadata(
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
    repo = Mock()
    repo._session = object()
    repo.upsert_embedding.return_value = (meta, "inserted")
    repo.search_similar_history.return_value = (
        EmbeddingSearchResult(
            grievance_id="H0001",
            category_id="C001",
            category="Water",
            subcategory="Supply",
            department_id="D001",
            taluka="Nanded",
            similarity_score=0.92,
            cosine_distance=0.08,
            submission_date=datetime.date(2026, 1, 1),
            resolution_date=datetime.date(2026, 1, 4),
            resolution_days=3,
            sla_days=5,
            resolution_status="COMPLETED",
            priority="MEDIUM",
            has_resolution_evidence=True,
            evidence_reference="history:H0001",
        ),
    )

    service = HistoricalEmbeddingService(repo)
    stored = service.store_embedding(
        grievance_id="H0001",
        embedding=_unit(),
        embedding_model=DEFAULT_EMBEDDING_MODEL,
        model_version="rev-1",
        preprocessing_version="v1",
        content_hash="a" * 64,
    )
    assert stored.grievance_id == "H0001"

    response = service.search_similar_cases(
        query_embedding=_unit(),
        embedding_model=DEFAULT_EMBEDDING_MODEL,
        model_version="rev-1",
        preprocessing_version="v1",
        top_k=5,
    )
    assert response.returned_count == 1
    assert response.requested_top_k == 5
    assert response.items[0].evidence_reference == "history:H0001"


def test_service_empty_results_and_coverage():
    repo = Mock()
    repo._session = object()
    repo.search_similar_history.return_value = ()
    repo.get_embedding_coverage.return_value = EmbeddingCoverage(
        total_historical_grievances=800,
        eligible_historical_grievances=540,
        excluded_historical_grievances=260,
        embedded_eligible_grievances=0,
        missing_eligible_grievances=540,
        coverage_percentage=Decimal("0.00"),
        stale_eligible_grievances=None,
        embedding_model=DEFAULT_EMBEDDING_MODEL,
        model_version="rev-1",
        preprocessing_version="v1",
    )
    service = HistoricalEmbeddingService(repo)
    empty = service.search_similar_cases(
        query_embedding=_unit(),
        model_version="rev-1",
    )
    assert empty.returned_count == 0
    assert empty.items == ()

    cov = service.get_embedding_coverage(model_version="rev-1")
    assert cov.stale_eligible_grievances is None
    assert cov.excluded_historical_grievances == 260


def test_service_batch_and_sanitized_errors_never_leak_vectors():
    repo = Mock()
    repo._session = object()
    repo.upsert_embeddings_batch.return_value = EmbeddingBatchResult(
        total_submitted=1,
        inserted_count=1,
        updated_count=0,
        unchanged_count=0,
        atomic=True,
        embedding_model=DEFAULT_EMBEDDING_MODEL,
        model_version="rev-1",
        preprocessing_version="v1",
    )
    service = HistoricalEmbeddingService(repo)
    batch_res = service.store_embedding_batch([
        EmbeddingCreate(
            grievance_id="H0001",
            embedding=_unit(),
            model_version="rev-1",
            content_hash="a" * 64,
        )
    ])
    assert batch_res.inserted_count == 1

    # Database error must not expose vector payload in exception text.
    secret_vector = [0.123456] + [0.0] * 767
    repo.upsert_embedding.side_effect = RepositoryDatabaseError(
        "Database failure"
    )
    with pytest.raises(ServiceUnavailableError) as exc_info:
        service.store_embedding(
            grievance_id="H0001",
            embedding=[1.0] + [0.0] * 767,
            model_version="rev-1",
            content_hash="a" * 64,
        )
    assert "0.123456" not in str(exc_info.value)

    # Validation error must not leak vector numbers either.
    with pytest.raises(ServiceValidationError) as val_exc:
        service.store_embedding(
            grievance_id="H0001",
            embedding=secret_vector,
            model_version="rev-1",
            content_hash="a" * 64,
        )
    assert "0.123456" not in str(val_exc.value)

    # Raw SQLAlchemy error translated safely.
    repo.search_similar_history.side_effect = OperationalError(
        "SELECT ...",
        {"query_embedding": str(secret_vector)},
        Exception("boom"),
    )
    with pytest.raises(ServiceUnavailableError) as sa_exc:
        service.search_similar_cases(
            query_embedding=[1.0] + [0.0] * 767,
            model_version="rev-1",
        )
    assert "0.123456" not in str(sa_exc.value)

    # Repository validation error translated to ServiceValidationError.
    repo.upsert_embedding.side_effect = RepositoryValidationError("Sensitive excluded")
    with pytest.raises(ServiceValidationError):
        service.store_embedding(
            grievance_id="H0001",
            embedding=[1.0] + [0.0] * 767,
            model_version="rev-1",
            content_hash="a" * 64,
        )
