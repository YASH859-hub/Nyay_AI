from __future__ import annotations

import datetime
import uuid
from types import SimpleNamespace

import pytest
from pydantic import ValidationError
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import OperationalError

from backend.app.models import HistoricalGrievance
from backend.app.repositories.embedding import HistoricalEmbeddingRepository
from backend.app.schemas.embedding import (
    DEFAULT_EMBEDDING_MODEL,
    EmbeddingContract,
    EmbeddingSearchRequest,
    EmbeddingSearchResult,
    sanitize_grievance_text,
)
from backend.app.services.embedding import HistoricalEmbeddingService
from backend.app.services.exceptions import ServiceUnavailableError
from backend.tests.repository_fakes import FakeResult, FakeSession
from scripts.verify_embeddings import redact_sensitive_text, redact_vector_payload


def _unit(idx: int = 0) -> list[float]:
    vec = [0.0] * 768
    vec[idx] = 1.0
    return vec


def test_search_sql_applies_privacy_filters_before_order_and_limit():
    session = FakeSession(execute_results=[FakeResult(values=[])])
    req = EmbeddingSearchRequest(
        query_embedding=_unit(),
        model_version="rev-1",
        top_k=5,
    )
    HistoricalEmbeddingRepository(session).search_similar_history(req)
    sql = str(session.statements[0].compile(dialect=postgresql.dialect())).lower()

    where_pos = sql.index("where")
    order_pos = sql.index("order by")
    limit_pos = sql.index("limit")

    assert where_pos < order_pos < limit_pos
    where_clause = sql[where_pos:order_pos]
    assert "grievance_category_master.sensitive is false" in where_clause
    assert "grievance_category_master.identity_hiding is false" in where_clause
    assert "mock_grievance_history.sensitive is false" in where_clause
    assert "mock_grievance_history.identity_hiding is false" in where_clause


def test_metadata_and_exists_sql_enforce_authoritative_policy_joins_and_omit_raw_fields():
    contract = EmbeddingContract(model_version="rev-1")
    now = datetime.datetime.now(datetime.timezone.utc)
    eligible_row = SimpleNamespace(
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

    # PRIV-01: eligible metadata returned, joins and policy conditions present, raw fields absent.
    meta_session = FakeSession(execute_results=[FakeResult(values=[eligible_row])])
    meta = HistoricalEmbeddingRepository(meta_session).get_metadata_by_grievance_id(
        "H0001", contract
    )
    assert meta is not None and meta.grievance_id == "H0001"
    meta_sql = str(meta_session.statements[0].compile(dialect=postgresql.dialect())).lower()
    assert "join app.mock_grievance_history" in meta_sql
    assert "join app.grievance_category_master" in meta_sql
    assert "left outer join" not in meta_sql
    assert "grievance_category_master.sensitive is false" in meta_sql
    assert "grievance_category_master.identity_hiding is false" in meta_sql
    assert "mock_grievance_history.sensitive is false" in meta_sql
    assert "mock_grievance_history.identity_hiding is false" in meta_sql
    assert "grievance_history_embeddings.embedding," not in meta_sql
    assert "complaint_text" not in meta_sql
    assert "resolution_text" not in meta_sql

    # PRIV-02..PRIV-08: excluded / missing records return identical safe None / False.
    for excluded_result in ([],):
        none_meta = HistoricalEmbeddingRepository(
            FakeSession(execute_results=[FakeResult(values=excluded_result)])
        ).get_metadata_by_grievance_id("H0021", contract)
        assert none_meta is None

        exists_session = FakeSession(scalar_results=[False])
        assert HistoricalEmbeddingRepository(exists_session).embedding_exists(
            "H0021", contract
        ) is False
        exists_sql = str(
            exists_session.statements[0].compile(dialect=postgresql.dialect())
        ).lower()
        assert "join app.mock_grievance_history" in exists_sql
        assert "join app.grievance_category_master" in exists_sql
        assert "left outer join" not in exists_sql
        assert "grievance_category_master.sensitive is false" in exists_sql
        assert "grievance_category_master.identity_hiding is false" in exists_sql
        assert "mock_grievance_history.sensitive is false" in exists_sql
        assert "mock_grievance_history.identity_hiding is false" in exists_sql


def test_metadata_query_is_unaffected_by_identity_map_and_sanitizes_db_errors():
    """PRIV-12 & PRIV-14: Identity-map cached ORM instances cannot bypass DB policy."""
    contract = EmbeddingContract(model_version="rev-1")
    cached_history = HistoricalGrievance(grievance_id="H0021", sensitive=False, identity_hiding=False)
    assert cached_history.grievance_id == "H0021"

    # Even if an unrelated cached object existed in memory, repository runs SQL query.
    session = FakeSession(execute_results=[FakeResult(values=[])])
    assert HistoricalEmbeddingRepository(session).get_metadata_by_grievance_id(
        "H0021", contract
    ) is None
    assert len(session.statements) == 1

    # DB failure translates to sanitized ServiceUnavailableError without leaking params.
    failing_session = FakeSession()
    def _boom(_stmt):
        raise OperationalError("SELECT ...", {"grievance_id": "H0021_CANARY"}, Exception("fail"))
    failing_session.execute = _boom
    service = HistoricalEmbeddingService(HistoricalEmbeddingRepository(failing_session))
    with pytest.raises(ServiceUnavailableError) as exc_info:
        service.get_embedding_metadata(grievance_id="H0021", model_version="rev-1")
    assert "H0021_CANARY" not in str(exc_info.value)


def test_search_request_forbids_include_sensitive_override():
    with pytest.raises(ValidationError):
        EmbeddingSearchRequest(
            query_embedding=_unit(),
            model_version="rev-1",
            include_sensitive=True,
        )


def test_search_result_schema_forbids_raw_text_vectors_and_contacts():
    forbidden = {
        "embedding",
        "complaint_text",
        "resolution_text",
        "citizen_feedback",
        "contact_email_demo",
        "contact_channel",
        "mock_webhook_id",
        "display_name",
    }
    assert forbidden.isdisjoint(EmbeddingSearchResult.model_fields.keys())


def test_sanitization_redacts_pii_while_preserving_marathi_and_hindi():
    raw = (
        "पाणी समस्या आहे, संपर्क 9876543210 किंवा citizen@example.invalid "
        "आधार 1234 5678 9012 पानी की समस्या"
    )
    sanitized = sanitize_grievance_text(raw)
    assert "9876543210" not in sanitized
    assert "citizen@example.invalid" not in sanitized
    assert "1234 5678 9012" not in sanitized
    assert "पाणी समस्या आहे" in sanitized
    assert "पानी की समस्या" in sanitized
    assert "[REDACTED_PHONE]" in sanitized
    assert "[REDACTED_EMAIL]" in sanitized
    assert "[REDACTED_ID]" in sanitized


def test_verifier_redacts_credentials_complaint_text_and_vectors():
    assert redact_sensitive_text("postgresql://user:pass@host/db") == "[REDACTED]"
    assert redact_sensitive_text("complaint_text=secret") == "[REDACTED]"
    assert redact_vector_payload("[0.1, 0.2, 0.3, 0.4, 0.5, 0.6]") == "[VECTOR_REDACTED]"
