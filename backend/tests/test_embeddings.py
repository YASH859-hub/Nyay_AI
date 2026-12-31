"""Offline unit tests for D05 E5Embedder wrapper and contract alignment."""
from __future__ import annotations

import math
import os

import pytest

from backend.app.intelligence.retrieval.embeddings import (
    E5Embedder,
    cosine_similarity,
    validate_model_version,
)
from backend.app.schemas.embedding import (
    DEFAULT_EMBEDDING_DIMENSION,
    DEFAULT_EMBEDDING_MODEL,
    DEFAULT_PREPROCESSING_VERSION,
    compute_content_hash,
)

PINNED_SHA = "0123456789abcdef0123456789abcdef01234567"


def _unit_vec(index: int, dim: int = DEFAULT_EMBEDDING_DIMENSION) -> list[float]:
    vec = [0.0] * dim
    vec[index] = 1.0
    return vec


def test_prefixes_and_content_hash_match_shared_contract():
    seen: list[str] = []

    def fake_encoder(texts: list[str], batch_size: int) -> list[list[float]]:
        seen.extend(texts)
        return [_unit_vec(i) for i in range(len(texts))]

    embedder = E5Embedder(revision=PINNED_SHA, encoder_fn=fake_encoder)
    encoded = embedder.embed_passage("Ration issue   for phone 9876543210")
    query_vec = embedder.embed_query("राशन वितरण समस्या user@example.com")

    assert encoded.embedding_model == DEFAULT_EMBEDDING_MODEL
    assert encoded.model_version == PINNED_SHA
    assert encoded.preprocessing_version == DEFAULT_PREPROCESSING_VERSION
    assert encoded.canonical_passage.startswith("passage: ")
    assert "9876543210" not in encoded.canonical_passage
    assert "[REDACTED_PHONE]" in encoded.canonical_passage
    assert encoded.content_hash == compute_content_hash(encoded.canonical_passage)
    assert len(encoded.vector) == DEFAULT_EMBEDDING_DIMENSION

    assert seen[1].startswith("query: ")
    assert "user@example.com" not in seen[1]
    assert "[REDACTED_EMAIL]" in seen[1]
    assert "राशन वितरण समस्या" in seen[1]
    assert len(query_vec) == DEFAULT_EMBEDDING_DIMENSION


@pytest.mark.parametrize("bad_version", ["", "  ", "latest", "default", "main", "master", "v1"])
def test_rejects_mutable_model_versions(bad_version: str):
    with pytest.raises(ValueError, match="immutable revision"):
        validate_model_version(bad_version)


def test_rejects_wrong_dimension_and_unnormalized_vectors():
    wrong_dim = E5Embedder(
        revision=PINNED_SHA,
        encoder_fn=lambda texts, _: [[1.0] + [0.0] * 383 for _ in texts],
    )
    with pytest.raises(ValueError, match="768 dimensions"):
        wrong_dim.embed_passage("Water point maintenance")

    unnorm = E5Embedder(
        revision=PINNED_SHA,
        encoder_fn=lambda texts, _: [[2.0] + [0.0] * 767 for _ in texts],
    )
    with pytest.raises(ValueError, match="L2-normalized"):
        unnorm.embed_passage("Water point maintenance")

    zero = E5Embedder(
        revision=PINNED_SHA,
        encoder_fn=lambda texts, _: [[0.0] * 768 for _ in texts],
    )
    with pytest.raises(ValueError, match="non-zero"):
        zero.embed_passage("Water point maintenance")

    nan_vec = E5Embedder(
        revision=PINNED_SHA,
        encoder_fn=lambda texts, _: [[math.nan] + [0.0] * 767 for _ in texts],
    )
    with pytest.raises(ValueError, match="finite"):
        nan_vec.embed_passage("Water point maintenance")


def test_cosine_similarity_orders_near_pair_above_unrelated():
    q = _unit_vec(0)
    near = [0.8, 0.6] + [0.0] * 766
    unrelated = _unit_vec(1)
    assert cosine_similarity(q, near) > cosine_similarity(q, unrelated)
    assert cosine_similarity(q, q) == pytest.approx(1.0)
    assert cosine_similarity(q, unrelated) == pytest.approx(0.0)


def test_empty_batch_returns_empty_without_calling_encoder():
    called = False

    def fake_encoder(texts: list[str], batch_size: int) -> list[list[float]]:
        nonlocal called
        called = True
        return []

    embedder = E5Embedder(revision=PINNED_SHA, encoder_fn=fake_encoder)
    assert embedder.embed_passages([]) == []
    assert not called


@pytest.mark.integration
@pytest.mark.skipif(
    os.getenv("RUN_REAL_EMBEDDING_TESTS", "").strip().lower() != "true",
    reason="Set RUN_REAL_EMBEDDING_TESTS=true to run live E5 model tests (requires ~1.11 GB download).",
)
def test_real_e5_base_pair_ordering():
    """Opt-in live model test (requires ~1.11 GB download and ~2-3 GB free RAM)."""
    embedder = E5Embedder()
    q = embedder.embed_query("राशन वितरण में समस्या आ रही है")
    near = embedder.embed_passage("A beneficiary reports an issue with ration distribution.")
    far = embedder.embed_passage("Refund for orbital satellite launch ticket cancellation.")
    assert len(q) == DEFAULT_EMBEDDING_DIMENSION
    assert cosine_similarity(q, near.vector) > cosine_similarity(q, far.vector)
