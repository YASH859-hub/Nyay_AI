"""FIX-02 regression tests: strict completed-only status & meaningful lexical abstention."""
from __future__ import annotations

import pytest

from backend.app.intelligence.agents.retrieval import retrieve_similar_grievances
from backend.app.intelligence.retrieval.embeddings import E5Embedder
from backend.app.intelligence.retrieval.grounding import PINNED_E5_BASE_SHA
from backend.app.intelligence.retrieval.scope import RetrievalScope, is_record_in_scope
from backend.app.schemas.embedding import (
    DEFAULT_EMBEDDING_DIMENSION,
    DEFAULT_EMBEDDING_MODEL,
    DEFAULT_PREPROCESSING_VERSION,
)


def _basis(idx: int) -> list[float]:
    vec = [0.0] * DEFAULT_EMBEDDING_DIMENSION
    vec[idx] = 1.0
    return vec


def _rec(
    gid: str,
    text: str,
    *,
    status: object = "Closed",
    taluka: str = "Nanded",
    category_id: str = "C015",
    department_id: str = "D007",
    sensitive: bool = False,
    identity_hiding: bool = False,
    embedding: list[float] | None = None,
) -> dict:
    rec: dict = {
        "grievance_id": gid,
        "category_id": category_id,
        "department_id": department_id,
        "broad_location_taluka": taluka,
        "complaint_text_redacted": text,
        "sensitive": sensitive,
        "identity_hiding": identity_hiding,
        "embedding_model": DEFAULT_EMBEDDING_MODEL,
        "model_version": PINNED_E5_BASE_SHA,
        "preprocessing_version": DEFAULT_PREPROCESSING_VERSION,
        "embedding": embedding or _basis(0),
    }
    if status is not _OMIT:
        rec["status"] = status
    return rec


_OMIT = object()


@pytest.mark.parametrize(
    "status,expected",
    [
        (_OMIT, False),
        (None, False),
        ("", False),
        ("UNKNOWN", False),
        ("SUBMITTED", False),
        ("ASSIGNED", False),
        ("IN_PROGRESS", False),
        ("REOPENED", False),
        ("Cancelled", False),
        ("RESOLVED", True),
        ("CLOSED", True),
        ("Resolved", True),
        ("Closed", True),
    ],
)
def test_completed_only_requires_explicit_completed_status(status, expected):
    scope = RetrievalScope(completed_only=True, include_sensitive=False)
    assert is_record_in_scope(_rec("G1", "Water pipeline leakage", status=status), scope) is expected


def test_location_only_overlap_abstains_with_production_defaults():
    # Multi-doc corpus so rare location 'Nanded' easily produces BM25 > 0.5.
    records = [
        _rec("G-LIGHT", "Streetlight is not functioning in Nanded", taluka="Nanded", category_id="C005", department_id="D002"),
        *[_rec(f"G-FILL-{i}", f"Drainage repair completed in Hadgaon ward {i}", taluka="Hadgaon") for i in range(12)],
    ]
    # Orthogonal dense query so dense similarity is 0.0 (below 0.83).
    embedder = E5Embedder(revision=PINNED_E5_BASE_SHA, encoder_fn=lambda texts, _: [_basis(1)])

    out = retrieve_similar_grievances(
        "Water pipeline leakage in Nanded",
        embedder=embedder,
        records=records,
        enable_rerank=False,
    )
    assert out["retrieval_available"] is True
    assert out["abstained"] is True
    assert out["reason"] == "insufficient_evidence"
    assert out["blocker_status"] == "unknown"
    assert out["matches"] == []


def test_generic_shared_word_only_abstains_with_production_defaults():
    records = [
        _rec("G-GENERIC", "Please resolve urgent issue in Kinwat", taluka="Kinwat"),
        *[_rec(f"G-OTHER-{i}", f"Road pothole repair in Mukhed sector {i}", taluka="Mukhed") for i in range(10)],
    ]
    embedder = E5Embedder(revision=PINNED_E5_BASE_SHA, encoder_fn=lambda texts, _: [_basis(1)])

    out = retrieve_similar_grievances(
        "urgent issue please help",
        embedder=embedder,
        records=records,
        enable_rerank=False,
    )
    assert out["abstained"] is True
    assert out["reason"] == "insufficient_evidence"
    assert out["matches"] == []


def test_meaningful_lexical_match_and_cross_language_dense_match_succeed():
    records = [
        _rec("G-RATION", "Ration distribution delayed in Hadgaon", taluka="Hadgaon", category_id="C025", department_id="D015", embedding=_basis(0)),
        *[_rec(f"G-FILL-{i}", f"Road pothole repair in Mukhed sector {i}", taluka="Mukhed", embedding=_basis(2)) for i in range(8)],
    ]
    # Lexical-only meaningful issue match succeeds even when dense is orthogonal.
    lex_embedder = E5Embedder(revision=PINNED_E5_BASE_SHA, encoder_fn=lambda texts, _: [_basis(1)])
    lex_out = retrieve_similar_grievances(
        "ration distribution problem",
        embedder=lex_embedder,
        records=records,
        enable_rerank=False,
    )
    assert lex_out["abstained"] is False
    assert lex_out["matches"][0]["reference_id"] == "G-RATION"

    # Cross-language Hindi dense match succeeds even with zero shared English tokens.
    dense_embedder = E5Embedder(revision=PINNED_E5_BASE_SHA, encoder_fn=lambda texts, _: [_basis(0)])
    dense_out = retrieve_similar_grievances(
        "राशन वितरण में समस्या आ रही है",
        locale="hi",
        embedder=dense_embedder,
        records=records,
        enable_rerank=False,
    )
    assert dense_out["abstained"] is False
    assert dense_out["matches"][0]["reference_id"] == "G-RATION"
