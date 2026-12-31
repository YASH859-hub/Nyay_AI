"""FIX-03 regression tests: authoritative DB hash validation & stale pagination."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from backend.app.intelligence.retrieval.embeddings import E5Embedder
from backend.app.intelligence.retrieval.grounding import PINNED_E5_BASE_SHA
from backend.app.schemas.embedding import (
    DEFAULT_EMBEDDING_DIMENSION,
    AuthoritativeEmbeddingSource,
    EmbeddingBatchResult,
    EmbeddingIngestionCandidate,
    build_canonical_passage,
    compute_content_hash,
)
from scripts.generate_embeddings import (
    _collect_db_candidates,
    run_db_import_from_cache,
    run_offline_ingestion,
)

import datetime


def _unit_vec(idx: int = 0) -> list[float]:
    vec = [0.0] * DEFAULT_EMBEDDING_DIMENSION
    vec[idx % DEFAULT_EMBEDDING_DIMENSION] = 1.0
    return vec


class _StalePagedService:
    """Simulates 120 embedded rows with stale entries only in pages 2 and 3."""

    def __init__(self, total: int, stale_indices: set[int]):
        self.rows: list[EmbeddingIngestionCandidate] = []
        self.stale_indices = set(stale_indices)
        for i in range(total):
            gid = f"GRV-{i:05d}"
            passage = build_canonical_passage(f"Complaint text {i}")
            self.rows.append(
                EmbeddingIngestionCandidate(
                    grievance_id=gid,
                    category_id="C001",
                    department_id="D001",
                    taluka="Nanded",
                    submission_date=datetime.date(2026, 12, 1),
                    resolution_date=datetime.date(2026, 12, 3),
                    sanitized_complaint_text=f"Complaint text {i}",
                    canonical_passage=passage,
                    content_hash=compute_content_hash(passage),
                    existing_content_hash=("0" * 64) if i in stale_indices else None,
                    is_stale=(i in stale_indices),
                )
            )
        self.scan_calls: list[tuple[int, int]] = []

    def get_missing_candidates(self, **kwargs):
        return ()

    def scan_embedding_freshness(self, *, limit: int, offset: int, **kwargs):
        self.scan_calls.append((offset, limit))
        window = self.rows[offset : offset + limit]
        stale = tuple(r for r in window if r.is_stale)
        return stale, len(window)


def test_stale_pagination_scans_120_records_and_finds_pages_2_and_3():
    svc = _StalePagedService(total=120, stale_indices={65, 110})
    collected = _collect_db_candidates(
        svc,
        embedding_model="intfloat/multilingual-e5-base",
        model_version=PINNED_E5_BASE_SHA,
        preprocessing_version="v1",
        page_size=50,
        include_stale=True,
        limit=None,
    )
    assert [c.grievance_id for c in collected] == ["GRV-00065", "GRV-00110"]
    # Must scan all 3 pages (0, 50, 100) even though page 1 returned 0 stale rows!
    assert svc.scan_calls == [(0, 50), (50, 50), (100, 50)]


def test_stale_pagination_empty_and_all_current_stop_cleanly():
    empty_svc = _StalePagedService(total=0, stale_indices=set())
    assert _collect_db_candidates(
        empty_svc,
        embedding_model="intfloat/multilingual-e5-base",
        model_version=PINNED_E5_BASE_SHA,
        preprocessing_version="v1",
        page_size=50,
        include_stale=True,
        limit=None,
    ) == []
    assert len(empty_svc.scan_calls) == 1

    clean_svc = _StalePagedService(total=100, stale_indices=set())
    assert _collect_db_candidates(
        clean_svc,
        embedding_model="intfloat/multilingual-e5-base",
        model_version=PINNED_E5_BASE_SHA,
        preprocessing_version="v1",
        page_size=50,
        include_stale=True,
        limit=None,
    ) == []
    assert len(clean_svc.scan_calls) == 3  # 0 (50), 50 (50), 100 (0)


class _StrictImportService:
    def __init__(self, auth_map: dict[str, AuthoritativeEmbeddingSource]):
        self.auth_map = auth_map
        self.batches = []
        self.lookup_calls = 0

    def get_authoritative_embedding_sources(self, grievance_ids, **kwargs):
        self.lookup_calls += 1
        return {gid: self.auth_map[gid] for gid in grievance_ids if gid in self.auth_map}

    def store_embedding_batch(self, items):
        self.batches.append(list(items))
        return EmbeddingBatchResult(
            total_submitted=len(items),
            inserted_count=len(items),
            updated_count=0,
            unchanged_count=0,
            embedding_model=items[0].embedding_model,
            model_version=items[0].model_version,
            preprocessing_version=items[0].preprocessing_version,
        )


def test_import_rejects_missing_auth_capability_and_conflicts_and_stale_fresh_db(tmp_path: Path):
    cache_file = tmp_path / "cache.jsonl"
    embedder = E5Embedder(
        revision=PINNED_E5_BASE_SHA,
        encoder_fn=lambda texts, _: [_unit_vec(i) for i in range(len(texts))],
    )
    run_offline_ingestion(output_path=cache_file, embedder=embedder, model_version=PINNED_E5_BASE_SHA, limit=4)
    rows = sorted(
        [json.loads(line) for line in cache_file.read_text(encoding="utf-8").splitlines() if line.strip()],
        key=lambda r: r["grievance_id"],
    )

    # 1. Service without authoritative lookup fails closed (never downgrades to CSV-only).
    with pytest.raises(RuntimeError, match="get_authoritative_embedding_sources"):
        run_db_import_from_cache(
            service=object(),
            cache_path=cache_file,
            model_version=PINNED_E5_BASE_SHA,
        )

    # 2. Row 0: fresh DB hash mismatch (outdated cache must NOT overwrite fresh DB row!).
    #    Row 1: sensitive/ineligible in DB.
    #    Row 2: missing resolution evidence in DB.
    #    Row 3: valid eligible match.
    auth_map = {
        rows[0]["grievance_id"]: AuthoritativeEmbeddingSource(
            grievance_id=rows[0]["grievance_id"],
            is_eligible=True,
            is_completed=True,
            has_resolution_evidence=True,
            content_hash="f" * 64,
        ),
        rows[1]["grievance_id"]: AuthoritativeEmbeddingSource(
            grievance_id=rows[1]["grievance_id"],
            is_eligible=False,
            is_completed=True,
            has_resolution_evidence=True,
            content_hash=None,
        ),
        rows[2]["grievance_id"]: AuthoritativeEmbeddingSource(
            grievance_id=rows[2]["grievance_id"],
            is_eligible=True,
            is_completed=False,
            has_resolution_evidence=False,
            content_hash=rows[2]["content_hash"],
        ),
        rows[3]["grievance_id"]: AuthoritativeEmbeddingSource(
            grievance_id=rows[3]["grievance_id"],
            is_eligible=True,
            is_completed=True,
            has_resolution_evidence=True,
            content_hash=rows[3]["content_hash"],
        ),
    }
    svc = _StrictImportService(auth_map)
    summary = run_db_import_from_cache(
        service=svc,
        cache_path=cache_file,
        model_version=PINNED_E5_BASE_SHA,
    )
    assert svc.lookup_calls == 1  # single bounded batch query, never 1 per row
    assert summary.pruned_count == 3
    assert summary.candidate_count == 1
    assert summary.inserted_count == 1
    assert svc.batches[0][0].grievance_id == rows[3]["grievance_id"]

    # 3. Conflicting duplicate cache entry is rejected deterministically.
    conflict_file = tmp_path / "conflict.jsonl"
    conflict_copy = dict(rows[3], content_hash="a" * 64)
    conflict_file.write_text(
        json.dumps(rows[3]) + "\n" + json.dumps(conflict_copy) + "\n",
        encoding="utf-8",
    )
    svc2 = _StrictImportService(auth_map)
    summary2 = run_db_import_from_cache(
        service=svc2,
        cache_path=conflict_file,
        model_version=PINNED_E5_BASE_SHA,
    )
    assert summary2.candidate_count == 0
    assert svc2.batches == []

    # 4. Invalid limits are rejected cleanly.
    for bad_limit in (0, -5):
        with pytest.raises(ValueError, match="positive integer"):
            run_db_import_from_cache(
                service=svc2,
                cache_path=cache_file,
                model_version=PINNED_E5_BASE_SHA,
                limit=bad_limit,
            )
