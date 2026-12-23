from __future__ import annotations

import pytest
from pydantic import ValidationError
from sqlalchemy.dialects import postgresql

from backend.app.repositories.embedding import HistoricalEmbeddingRepository
from backend.app.schemas.embedding import (
    EmbeddingSearchRequest,
    EmbeddingSearchResult,
    sanitize_grievance_text,
)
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
