"""Offline unit tests for D06 incremental batch embedding generator."""
from __future__ import annotations

import csv
import json
from dataclasses import dataclass
from pathlib import Path
from shutil import copytree

import pytest

from backend.app.intelligence.retrieval.embeddings import E5Embedder
from backend.app.schemas.embedding import (
    DEFAULT_EMBEDDING_DIMENSION,
    AuthoritativeEmbeddingSource,
    EmbeddingBatchResult,
    EmbeddingCreate,
    build_canonical_passage,
    compute_content_hash,
)
from scripts.generate_embeddings import (
    run_db_import_from_cache,
    run_db_ingestion,
    run_offline_ingestion,
)
from scripts.index_history import RAW_DIR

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

    def scan_embedding_freshness(self, *, limit: int, offset: int, **kwargs):
        window = self.stale[offset : offset + limit]
        return tuple(window), len(window)

    def get_authoritative_embedding_sources(self, grievance_ids, **kwargs):
        out = {}
        for c in list(self.missing) + list(self.stale):
            if c.grievance_id in grievance_ids:
                out[c.grievance_id] = AuthoritativeEmbeddingSource(
                    grievance_id=c.grievance_id,
                    is_eligible=True,
                    is_completed=True,
                    has_resolution_evidence=True,
                    content_hash=c.content_hash,
                )
        return out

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


def _rewrite_csv(path: Path, mutate_fn) -> None:
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        fieldnames = reader.fieldnames
        rows = list(reader)
    for row in rows:
        mutate_fn(row)
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def _read_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


@pytest.mark.parametrize("flag", ["sensitive", "identity_hiding"])
def test_offline_cache_prunes_history_reclassified_records(tmp_path: Path, flag: str):
    raw_copy = copytree(RAW_DIR, tmp_path / "raw")
    cache_file = tmp_path / "embeddings_cache.jsonl"
    embedder = E5Embedder(
        revision=PINNED_SHA,
        encoder_fn=lambda texts, _: [_unit_vec(i) for i in range(len(texts))],
    )

    first = run_offline_ingestion(
        raw_dir=raw_copy,
        output_path=cache_file,
        embedder=embedder,
        model_version=PINNED_SHA,
        limit=3,
    )
    assert first.inserted_count == 3
    cached_rows = _read_jsonl(cache_file)
    assert len(cached_rows) == 3
    assert all(r["sensitive"] is False and r["identity_hiding"] is False for r in cached_rows)

    victim_id = cached_rows[0]["grievance_id"]
    _rewrite_csv(
        raw_copy / "mock_grievance_history.csv",
        lambda r: r.__setitem__(flag, "True") if r["grievance_id"] == victim_id else None,
    )

    # Dry run reports pruned_count without modifying the cache on disk.
    dry = run_offline_ingestion(
        raw_dir=raw_copy,
        output_path=cache_file,
        embedder=embedder,
        model_version=PINNED_SHA,
        limit=2,
        dry_run=True,
    )
    assert dry.pruned_count == 1
    assert len(_read_jsonl(cache_file)) == 3

    # Real refresh prunes restricted record even when zero new rows need encoding.
    refreshed = run_offline_ingestion(
        raw_dir=raw_copy,
        output_path=cache_file,
        embedder=embedder,
        model_version=PINNED_SHA,
        limit=2,
    )
    assert refreshed.encoded_count == 0
    assert refreshed.pruned_count == 1
    remaining_ids = {r["grievance_id"] for r in _read_jsonl(cache_file)}
    assert victim_id not in remaining_ids
    assert len(remaining_ids) == 2


def test_offline_cache_prunes_category_master_reclassified_records(tmp_path: Path):
    raw_copy = copytree(RAW_DIR, tmp_path / "raw")
    cache_file = tmp_path / "embeddings_cache.jsonl"
    embedder = E5Embedder(
        revision=PINNED_SHA,
        encoder_fn=lambda texts, _: [_unit_vec(i) for i in range(len(texts))],
    )

    first = run_offline_ingestion(
        raw_dir=raw_copy,
        output_path=cache_file,
        embedder=embedder,
        model_version=PINNED_SHA,
        limit=5,
    )
    assert first.inserted_count == 5
    cached_rows = _read_jsonl(cache_file)
    victim_category = cached_rows[0]["category_id"]
    expected_pruned = sum(1 for r in cached_rows if r["category_id"] == victim_category)

    _rewrite_csv(
        raw_copy / "grievance_category_master.csv",
        lambda r: r.__setitem__("sensitive", "True") if r["category_id"] == victim_category else None,
    )

    refreshed = run_offline_ingestion(
        raw_dir=raw_copy,
        output_path=cache_file,
        embedder=embedder,
        model_version=PINNED_SHA,
        limit=5,
    )
    assert refreshed.pruned_count == expected_pruned
    assert all(r["category_id"] != victim_category for r in _read_jsonl(cache_file))


def _load_eligible_category(raw_dir: Path, exclude_category_id: str) -> dict[str, str]:
    with (raw_dir / "grievance_category_master.csv").open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            if (
                row["category_id"] != exclude_category_id
                and row["sensitive"].lower() == "false"
                and row["identity_hiding"].lower() == "false"
            ):
                return row
    raise AssertionError("No alternate eligible category found in test fixture")


def test_offline_cache_refreshes_department_without_reembedding(tmp_path: Path):
    raw_copy = copytree(RAW_DIR, tmp_path / "raw")
    cache_file = tmp_path / "embeddings_cache.jsonl"
    encode_calls = 0

    def counting_encoder(texts: list[str], batch_size: int):
        nonlocal encode_calls
        encode_calls += len(texts)
        return [_unit_vec(i) for i in range(len(texts))]

    embedder = E5Embedder(revision=PINNED_SHA, encoder_fn=counting_encoder)
    first = run_offline_ingestion(
        raw_dir=raw_copy,
        output_path=cache_file,
        embedder=embedder,
        model_version=PINNED_SHA,
        limit=3,
    )
    assert first.inserted_count == 3
    original_rows = {r["grievance_id"]: r for r in _read_jsonl(cache_file)}
    victim = next(iter(original_rows.values()))
    new_dept = "D002" if victim["department_id"] != "D002" else "D001"

    _rewrite_csv(
        raw_copy / "mock_grievance_history.csv",
        lambda r: r.__setitem__("department_id", new_dept) if r["grievance_id"] == victim["grievance_id"] else None,
    )

    dry = run_offline_ingestion(
        raw_dir=raw_copy,
        output_path=cache_file,
        embedder=embedder,
        model_version=PINNED_SHA,
        limit=3,
        dry_run=True,
    )
    assert dry.metadata_refreshed_count == 1
    assert dry.encoded_count == 0
    assert {r["grievance_id"]: r for r in _read_jsonl(cache_file)}[victim["grievance_id"]]["department_id"] == victim["department_id"]

    refreshed = run_offline_ingestion(
        raw_dir=raw_copy,
        output_path=cache_file,
        embedder=embedder,
        model_version=PINNED_SHA,
        limit=3,
    )
    assert refreshed.encoded_count == 0
    assert encode_calls == 3
    assert refreshed.metadata_refreshed_count == 1
    updated_victim = {r["grievance_id"]: r for r in _read_jsonl(cache_file)}[victim["grievance_id"]]
    assert updated_victim["department_id"] == new_dept
    assert updated_victim["embedding"] == victim["embedding"]
    assert updated_victim["content_hash"] == victim["content_hash"]


def test_offline_cache_refreshes_category_and_taluka_without_reembedding(tmp_path: Path):
    raw_copy = copytree(RAW_DIR, tmp_path / "raw")
    cache_file = tmp_path / "embeddings_cache.jsonl"
    encode_calls = 0

    def counting_encoder(texts: list[str], batch_size: int):
        nonlocal encode_calls
        encode_calls += len(texts)
        return [_unit_vec(i) for i in range(len(texts))]

    embedder = E5Embedder(revision=PINNED_SHA, encoder_fn=counting_encoder)
    run_offline_ingestion(
        raw_dir=raw_copy,
        output_path=cache_file,
        embedder=embedder,
        model_version=PINNED_SHA,
        limit=3,
    )
    original_rows = {r["grievance_id"]: r for r in _read_jsonl(cache_file)}
    victim = next(iter(original_rows.values()))
    alt_cat = _load_eligible_category(raw_copy, victim["category_id"])
    new_taluka = "Nanded" if victim["broad_location_taluka"] != "Nanded" else "Kinwat"

    def _mutate(row: dict[str, str]) -> None:
        if row["grievance_id"] == victim["grievance_id"]:
            row["category_id"] = alt_cat["category_id"]
            row["department_id"] = alt_cat["responsible_department_id"]
            row["broad_location_taluka"] = new_taluka

    _rewrite_csv(raw_copy / "mock_grievance_history.csv", _mutate)

    refreshed = run_offline_ingestion(
        raw_dir=raw_copy,
        output_path=cache_file,
        embedder=embedder,
        model_version=PINNED_SHA,
        limit=3,
    )
    assert refreshed.encoded_count == 0
    assert encode_calls == 3
    assert refreshed.metadata_refreshed_count == 1
    updated_victim = {r["grievance_id"]: r for r in _read_jsonl(cache_file)}[victim["grievance_id"]]
    assert updated_victim["category_id"] == alt_cat["category_id"]
    assert updated_victim["department_id"] == alt_cat["responsible_department_id"]
    assert updated_victim["broad_location_taluka"] == new_taluka
    assert updated_victim["embedding"] == victim["embedding"]
    assert updated_victim["content_hash"] == victim["content_hash"]

    # Repeat run with no further changes is completely unchanged.
    noop = run_offline_ingestion(
        raw_dir=raw_copy,
        output_path=cache_file,
        embedder=embedder,
        model_version=PINNED_SHA,
        limit=3,
    )
    assert noop.encoded_count == 0
    assert noop.metadata_refreshed_count == 0
    assert noop.unchanged_count == 3


def test_db_import_from_cache_filters_ineligible_and_stale_hashes(tmp_path: Path):
    cache_file = tmp_path / "colab_embeddings.jsonl"
    embedder = E5Embedder(
        revision=PINNED_SHA,
        encoder_fn=lambda texts, _: [_unit_vec(i) for i in range(len(texts))],
    )
    run_offline_ingestion(
        output_path=cache_file,
        embedder=embedder,
        model_version=PINNED_SHA,
        limit=2,
    )
    rows = _read_jsonl(cache_file)
    # Inject a restricted/unknown ID and a stale-hash copy to confirm fail-closed filtering.
    bad_id = dict(rows[0], grievance_id="GRV-UNKNOWN")
    bad_hash = dict(rows[1], content_hash="0" * 64)
    cache_file.write_text(
        "\n".join(json.dumps(r) for r in [rows[0], bad_id, bad_hash]) + "\n",
        encoding="utf-8",
    )

    service = _FakeEmbeddingService(missing=[_cand(rows[0]["grievance_id"], "placeholder")])
    # Ensure DB candidate hash matches rows[0] so authoritative DB check accepts it.
    service.missing = [_FakeCandidate(rows[0]["grievance_id"], "", "", rows[0]["content_hash"])]
    summary = run_db_import_from_cache(
        service=service,
        cache_path=cache_file,
        model_version=PINNED_SHA,
        batch_size=50,
    )
    assert summary.mode == "db-from-cache"
    assert summary.candidate_count == 1
    assert summary.pruned_count == 2
    assert summary.inserted_count == 1
    assert len(service.batches) == 1
    assert service.batches[0][0].grievance_id == rows[0]["grievance_id"]


def test_db_import_from_cache_rejects_db_hash_mismatch_and_honors_limit(tmp_path: Path):
    cache_file = tmp_path / "colab_embeddings.jsonl"
    embedder = E5Embedder(
        revision=PINNED_SHA,
        encoder_fn=lambda texts, _: [_unit_vec(i) for i in range(len(texts))],
    )
    run_offline_ingestion(
        output_path=cache_file,
        embedder=embedder,
        model_version=PINNED_SHA,
        limit=3,
    )
    rows = sorted(_read_jsonl(cache_file), key=lambda r: r["grievance_id"])
    # DB reports row 0 as hash-mismatched; rows 1 & 2 match. With limit=1 only row 1 should import.
    db_cands = [
        _FakeCandidate(rows[0]["grievance_id"], "", "", "f" * 64),
        _FakeCandidate(rows[1]["grievance_id"], "", "", rows[1]["content_hash"]),
        _FakeCandidate(rows[2]["grievance_id"], "", "", rows[2]["content_hash"]),
    ]
    service = _FakeEmbeddingService(missing=db_cands)
    summary = run_db_import_from_cache(
        service=service,
        cache_path=cache_file,
        model_version=PINNED_SHA,
        batch_size=50,
        limit=1,
    )
    assert summary.pruned_count == 1
    assert summary.candidate_count == 1
    assert summary.inserted_count == 1
    assert service.batches[0][0].grievance_id == rows[1]["grievance_id"]
