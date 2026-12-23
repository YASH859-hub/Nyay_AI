"""Offline unit tests for D06 incremental batch embedding generator."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pytest

from backend.app.intelligence.retrieval.embeddings import E5Embedder
from backend.app.schemas.embedding import (
    DEFAULT_EMBEDDING_DIMENSION,
    EmbeddingBatchResult,
    EmbeddingCreate,
    build_canonical_passage,
    compute_content_hash,
)
from scripts.generate_embeddings import run_db_ingestion, run_offline_ingestion

PINNED_SHA = "0123456789abcdef0123456789abcdef01234567"
OTHER_SHA = "fedcba9876543210fedcba9876543210fedcba98"


def _unit_vec(idx: int = 0) -> list[float]:
    vec = [0.0] * DEFAULT_EMBEDDING_DIMENSION
    vec[idx % DEFAULT_EMBEDDING_DIMENSION] = 1.0
    return vec


@dataclass(frozen=True)
class _FakeCandidate:
    grievance_id: str
    sanitized_complaint_text: str
    canonical_passage: str
    content_hash: str


class _FakeEmbeddingService:
    def __init__(self, missing: list[_FakeCandidate], stale: list[_FakeCandidate] | None = None):
        self.missing = list(missing)
        self.stale = list(stale or [])
        self.batches: list[list[EmbeddingCreate]] = []

    def get_missing_candidates(self, *, limit: int, offset: int, **kwargs):
        return tuple(self.missing[offset : offset + limit])

    def check_embedding_freshness(self, *, limit: int, offset: int, **kwargs):
        return tuple(self.stale[offset : offset + limit])

    def store_embedding_batch(self, items: list[EmbeddingCreate]) -> EmbeddingBatchResult:
        self.batches.append(list(items))
        missing_ids = {c.grievance_id for c in self.missing}
        stale_ids = {c.grievance_id for c in self.stale}
        inserted = sum(1 for item in items if item.grievance_id in missing_ids)
        updated = sum(1 for item in items if item.grievance_id in stale_ids and item.grievance_id not in missing_ids)
        return EmbeddingBatchResult(
            total_submitted=len(items),
            inserted_count=inserted,
            updated_count=updated,
            unchanged_count=0,
            embedding_model=items[0].embedding_model,
            model_version=items[0].model_version,
            preprocessing_version=items[0].preprocessing_version,
        )


def _cand(gid: str, text: str) -> _FakeCandidate:
    passage = build_canonical_passage(text)
    return _FakeCandidate(gid, text, passage, compute_content_hash(passage))


def test_db_ingestion_deduplicates_and_batches_missing_and_stale():
    c1 = _cand("GRV-00001", "Water supply disruption in Ward 3")
    c2 = _cand("GRV-00002", "Ration distribution delayed in Hadgaon")
    service = _FakeEmbeddingService(missing=[c1], stale=[c1, c2])

    encoded_calls = 0

    def fake_encoder(texts: list[str], batch_size: int):
        nonlocal encoded_calls
        encoded_calls += len(texts)
        return [_unit_vec(i) for i in range(len(texts))]

    embedder = E5Embedder(revision=PINNED_SHA, encoder_fn=fake_encoder)
    summary = run_db_ingestion(
        service=service,
        embedder=embedder,
        model_version=PINNED_SHA,
        batch_size=10,
    )

    assert summary.candidate_count == 2
    assert summary.encoded_count == 2
    assert encoded_calls == 2
    assert summary.inserted_count == 1
    assert summary.updated_count == 1
    assert len(service.batches) == 1
    assert {item.grievance_id for item in service.batches[0]} == {"GRV-00001", "GRV-00002"}


def test_db_ingestion_dry_run_skips_encoding_and_writes():
    c1 = _cand("GRV-00001", "Water supply disruption in Ward 3")
    service = _FakeEmbeddingService(missing=[c1])

    def fail_encoder(texts: list[str], batch_size: int):
        raise AssertionError("Encoder should not be called during dry run")

    embedder = E5Embedder(revision=PINNED_SHA, encoder_fn=fail_encoder)
    summary = run_db_ingestion(
        service=service,
        embedder=embedder,
        model_version=PINNED_SHA,
        dry_run=True,
    )

    assert summary.dry_run is True
    assert summary.candidate_count == 1
    assert summary.encoded_count == 0
    assert service.batches == []


def test_offline_ingestion_skips_unchanged_rows_on_repeat_run(tmp_path: Path):
    cache_file = tmp_path / "embeddings_cache.jsonl"
    calls = 0

    def fake_encoder(texts: list[str], batch_size: int):
        nonlocal calls
        calls += len(texts)
        return [_unit_vec(i) for i in range(len(texts))]

    embedder = E5Embedder(revision=PINNED_SHA, encoder_fn=fake_encoder)

    first = run_offline_ingestion(
        output_path=cache_file,
        embedder=embedder,
        model_version=PINNED_SHA,
        limit=5,
    )
    assert first.inserted_count == 5
    assert first.encoded_count == 5
    assert first.unchanged_count == 0
    assert cache_file.exists()

    second = run_offline_ingestion(
        output_path=cache_file,
        embedder=embedder,
        model_version=PINNED_SHA,
        limit=5,
    )
    assert second.candidate_count == 0
    assert second.encoded_count == 0
    assert second.unchanged_count == 5
    assert calls == 5  # repeat run skipped all unchanged rows

    # Changing model_version triggers re-embedding under the new contract key.
    other_embedder = E5Embedder(revision=OTHER_SHA, encoder_fn=fake_encoder)
    third = run_offline_ingestion(
        output_path=cache_file,
        embedder=other_embedder,
        model_version=OTHER_SHA,
        limit=5,
    )
    assert third.inserted_count == 5
    assert third.encoded_count == 5
    assert calls == 10


def test_rejects_batch_size_over_contract_limit():
    service = _FakeEmbeddingService(missing=[])
    embedder = E5Embedder(revision=PINNED_SHA, encoder_fn=lambda texts, _: [])
    with pytest.raises(ValueError, match="between 1 and 100"):
        run_db_ingestion(
            service=service,
            embedder=embedder,
            model_version=PINNED_SHA,
            batch_size=101,
        )
