"""Incremental batch embedding generator aligned with Phase 4A.1 (D06).

Supports two modes:
- ``db``: Uses Yash's ``HistoricalEmbeddingService`` (``get_missing_candidates``,
  ``check_embedding_freshness``, ``store_embedding_batch``) against PostgreSQL/pgvector.
- ``offline``: Profiles ``data/raw/`` via ``scripts/index_history.py`` and tracks
  unchanged rows in a local JSONL cache by ``content_hash`` and ``model_version``.

Never modifies ``data/raw/`` and never embeds sensitive or identity-hidden rows.
"""
from __future__ import annotations

import argparse
import json
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from backend.app.intelligence.retrieval.embeddings import E5Embedder, validate_model_version
from backend.app.schemas.embedding import (
    DEFAULT_EMBEDDING_DIMENSION,
    DEFAULT_EMBEDDING_MODEL,
    DEFAULT_PREPROCESSING_VERSION,
    MAX_EMBEDDING_BATCH_SIZE,
    EmbeddingCreate,
    build_canonical_passage,
    compute_content_hash,
)
from scripts.index_history import RAW_DIR, profile_and_split

DEFAULT_OFFLINE_OUT = Path("data/processed/retrieval/embeddings_cache.jsonl")


@dataclass(frozen=True)
class IngestionSummary:
    mode: str
    dry_run: bool
    embedding_model: str
    model_version: str
    preprocessing_version: str
    candidate_count: int
    encoded_count: int
    inserted_count: int
    updated_count: int
    unchanged_count: int
    elapsed_seconds: float
    pruned_count: int = 0
    metadata_refreshed_count: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "dry_run": self.dry_run,
            "embedding_model": self.embedding_model,
            "model_version": self.model_version,
            "preprocessing_version": self.preprocessing_version,
            "candidate_count": self.candidate_count,
            "encoded_count": self.encoded_count,
            "inserted_count": self.inserted_count,
            "updated_count": self.updated_count,
            "unchanged_count": self.unchanged_count,
            "pruned_count": self.pruned_count,
            "metadata_refreshed_count": self.metadata_refreshed_count,
            "elapsed_seconds": round(self.elapsed_seconds, 4),
        }


def _validate_batch_size(batch_size: int) -> int:
    if batch_size < 1 or batch_size > MAX_EMBEDDING_BATCH_SIZE:
        raise ValueError(
            f"batch_size must be between 1 and {MAX_EMBEDDING_BATCH_SIZE}, got {batch_size}."
        )
    return batch_size


def _collect_db_candidates(
    service: Any,
    *,
    embedding_model: str,
    model_version: str,
    preprocessing_version: str,
    page_size: int,
    include_stale: bool,
    limit: int | None,
) -> list[Any]:
    """Fetch deduplicated missing (and optionally stale) eligible candidates."""
    seen: set[str] = set()
    collected: list[Any] = []

    def _fetch_missing() -> None:
        offset = 0
        while True:
            page = service.get_missing_candidates(
                embedding_model=embedding_model,
                model_version=model_version,
                preprocessing_version=preprocessing_version,
                limit=page_size,
                offset=offset,
            )
            if not page:
                break
            for cand in page:
                if cand.grievance_id in seen:
                    continue
                seen.add(cand.grievance_id)
                collected.append(cand)
                if limit is not None and len(collected) >= limit:
                    return
            if len(page) < page_size:
                break
            offset += len(page)

    def _fetch_stale() -> None:
        # Advance offset by underlying scanned rows, never by returned stale count (FIX-03).
        scan_fn = getattr(service, "scan_embedding_freshness", None)
        if not callable(scan_fn):
            raise RuntimeError(
                "Embedding service must implement scan_embedding_freshness() for complete pagination."
            )
        offset = 0
        while True:
            stale_page, scanned_count = scan_fn(
                embedding_model=embedding_model,
                model_version=model_version,
                preprocessing_version=preprocessing_version,
                limit=page_size,
                offset=offset,
            )
            for cand in stale_page:
                if cand.grievance_id in seen:
                    continue
                seen.add(cand.grievance_id)
                collected.append(cand)
                if limit is not None and len(collected) >= limit:
                    return
            if scanned_count < page_size:
                break
            offset += scanned_count

    _fetch_missing()
    if include_stale and (limit is None or len(collected) < limit):
        _fetch_stale()
    return collected


def run_db_ingestion(
    *,
    service: Any,
    embedder: E5Embedder,
    embedding_model: str = DEFAULT_EMBEDDING_MODEL,
    model_version: str,
    preprocessing_version: str = DEFAULT_PREPROCESSING_VERSION,
    batch_size: int = 50,
    include_stale: bool = True,
    limit: int | None = None,
    dry_run: bool = False,
) -> IngestionSummary:
    """Incrementally embed missing/stale eligible rows via HistoricalEmbeddingService."""
    t0 = time.perf_counter()
    pinned_version = validate_model_version(model_version)
    validated_batch = _validate_batch_size(batch_size)

    candidates = _collect_db_candidates(
        service,
        embedding_model=embedding_model,
        model_version=pinned_version,
        preprocessing_version=preprocessing_version,
        page_size=validated_batch,
        include_stale=include_stale,
        limit=limit,
    )

    if dry_run or not candidates:
        return IngestionSummary(
            mode="db",
            dry_run=dry_run,
            embedding_model=embedding_model,
            model_version=pinned_version,
            preprocessing_version=preprocessing_version,
            candidate_count=len(candidates),
            encoded_count=0,
            inserted_count=0,
            updated_count=0,
            unchanged_count=0,
            elapsed_seconds=time.perf_counter() - t0,
        )

    inserted = 0
    updated = 0
    unchanged = 0
    encoded = 0

    for start in range(0, len(candidates), validated_batch):
        chunk = candidates[start : start + validated_batch]
        # Candidate text is already sanitized; embed_passages re-applies NFC/whitespace + prefix.
        encoded_chunk = embedder.embed_passages(
            [c.sanitized_complaint_text for c in chunk],
            sanitize=True,
            batch_size=validated_batch,
        )
        encoded += len(encoded_chunk)

        payloads: list[EmbeddingCreate] = []
        for cand, enc in zip(chunk, encoded_chunk):
            payloads.append(
                EmbeddingCreate(
                    grievance_id=cand.grievance_id,
                    embedding=list(enc.vector),
                    embedding_model=embedding_model,
                    model_version=pinned_version,
                    preprocessing_version=preprocessing_version,
                    embedding_dimension=DEFAULT_EMBEDDING_DIMENSION,
                    content_hash=enc.content_hash,
                    require_normalized=True,
                )
            )

        result = service.store_embedding_batch(payloads)
        inserted += int(result.inserted_count)
        updated += int(result.updated_count)
        unchanged += int(result.unchanged_count)

    return IngestionSummary(
        mode="db",
        dry_run=False,
        embedding_model=embedding_model,
        model_version=pinned_version,
        preprocessing_version=preprocessing_version,
        candidate_count=len(candidates),
        encoded_count=encoded,
        inserted_count=inserted,
        updated_count=updated,
        unchanged_count=unchanged,
        elapsed_seconds=time.perf_counter() - t0,
    )


def _load_offline_cache(path: Path) -> dict[tuple[str, str, str, str], dict[str, Any]]:
    cache: dict[tuple[str, str, str, str], dict[str, Any]] = {}
    if not path.exists():
        return cache
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            if not line.strip():
                continue
            row = json.loads(line)
            key = (
                row["grievance_id"],
                row["embedding_model"],
                row["model_version"],
                row["preprocessing_version"],
            )
            cache[key] = row
    return cache


def _write_offline_cache(path: Path, rows: Sequence[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as stream:
        for row in rows:
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")


def _metadata_matches(cached: dict[str, Any], row: dict[str, Any]) -> bool:
    """Return True when all cached routing and privacy metadata match the current row."""
    return (
        cached.get("category_id") == row["category_id"]
        and cached.get("department_id") == row["department_id"]
        and cached.get("broad_location_taluka") == row["broad_location_taluka"]
        and cached.get("sensitive") is False
        and cached.get("identity_hiding") is False
    )


def _refresh_cached_metadata(cached: dict[str, Any], row: dict[str, Any]) -> dict[str, Any]:
    """Return a copy of the cached row with refreshed metadata and preserved vector."""
    refreshed = dict(cached)
    refreshed["category_id"] = row["category_id"]
    refreshed["department_id"] = row["department_id"]
    refreshed["broad_location_taluka"] = row["broad_location_taluka"]
    refreshed["sensitive"] = False
    refreshed["identity_hiding"] = False
    return refreshed


def run_offline_ingestion(
    *,
    raw_dir: Path = RAW_DIR,
    output_path: Path = DEFAULT_OFFLINE_OUT,
    embedder: E5Embedder | None = None,
    embedding_model: str = DEFAULT_EMBEDDING_MODEL,
    model_version: str,
    preprocessing_version: str = DEFAULT_PREPROCESSING_VERSION,
    batch_size: int = 50,
    limit: int | None = None,
    dry_run: bool = False,
) -> IngestionSummary:
    """Incrementally embed the 435 eligible CSV rows into a local JSONL cache."""
    t0 = time.perf_counter()
    pinned_version = validate_model_version(model_version)
    validated_batch = _validate_batch_size(batch_size)

    split = profile_and_split(raw_dir)
    # Revalidate cached rows against the FULL current eligible set (never truncated by limit).
    eligible_ids = {row["grievance_id"] for row in split.eligible_evidence}
    eligible = split.eligible_evidence[:limit] if limit is not None else split.eligible_evidence
    raw_existing = _load_offline_cache(output_path)
    existing = {
        key: rec for key, rec in raw_existing.items() if rec.get("grievance_id") in eligible_ids
    }
    pruned_count = len(raw_existing) - len(existing)

    to_embed: list[tuple[dict[str, Any], str, str, bool]] = []
    unchanged = 0
    metadata_refreshed_count = 0

    for row in eligible:
        passage = build_canonical_passage(
            row["complaint_text_redacted"],
            sanitize=True,
            preprocessing_version=preprocessing_version,
        )
        digest = compute_content_hash(passage)
        key = (row["grievance_id"], embedding_model, pinned_version, preprocessing_version)
        prev = existing.get(key)
        if prev is not None and prev.get("content_hash") == digest and "embedding" in prev:
            if _metadata_matches(prev, row):
                unchanged += 1
            else:
                existing[key] = _refresh_cached_metadata(prev, row)
                metadata_refreshed_count += 1
            continue
        to_embed.append((row, passage, digest, prev is not None))

    if dry_run:
        return IngestionSummary(
            mode="offline",
            dry_run=True,
            embedding_model=embedding_model,
            model_version=pinned_version,
            preprocessing_version=preprocessing_version,
            candidate_count=len(to_embed),
            encoded_count=0,
            inserted_count=0,
            updated_count=0,
            unchanged_count=unchanged,
            pruned_count=pruned_count,
            metadata_refreshed_count=metadata_refreshed_count,
            elapsed_seconds=time.perf_counter() - t0,
        )

    if not to_embed:
        if pruned_count > 0 or metadata_refreshed_count > 0:
            ordered = sorted(
                existing.values(),
                key=lambda r: (
                    r["grievance_id"],
                    r["embedding_model"],
                    r["model_version"],
                    r["preprocessing_version"],
                ),
            )
            _write_offline_cache(output_path, ordered)
        return IngestionSummary(
            mode="offline",
            dry_run=False,
            embedding_model=embedding_model,
            model_version=pinned_version,
            preprocessing_version=preprocessing_version,
            candidate_count=0,
            encoded_count=0,
            inserted_count=0,
            updated_count=0,
            unchanged_count=unchanged,
            pruned_count=pruned_count,
            metadata_refreshed_count=metadata_refreshed_count,
            elapsed_seconds=time.perf_counter() - t0,
        )

    active_embedder = embedder or E5Embedder(
        model_name=embedding_model,
        revision=pinned_version,
        preprocessing_version=preprocessing_version,
    )

    inserted = 0
    updated = 0
    encoded = 0

    for start in range(0, len(to_embed), validated_batch):
        chunk = to_embed[start : start + validated_batch]
        encoded_chunk = active_embedder.embed_passages(
            [item[0]["complaint_text_redacted"] for item in chunk],
            sanitize=True,
            batch_size=validated_batch,
        )
        encoded += len(encoded_chunk)

        for (row, _, _, was_existing), enc in zip(chunk, encoded_chunk):
            key = (row["grievance_id"], embedding_model, pinned_version, preprocessing_version)
            existing[key] = {
                "grievance_id": row["grievance_id"],
                "category_id": row["category_id"],
                "department_id": row["department_id"],
                "broad_location_taluka": row["broad_location_taluka"],
                "embedding_model": embedding_model,
                "model_version": pinned_version,
                "preprocessing_version": preprocessing_version,
                "embedding_dimension": DEFAULT_EMBEDDING_DIMENSION,
                "sensitive": False,
                "identity_hiding": False,
                "content_hash": enc.content_hash,
                "embedding": list(enc.vector),
            }
            if was_existing:
                updated += 1
            else:
                inserted += 1

    ordered = sorted(
        existing.values(),
        key=lambda r: (
            r["grievance_id"],
            r["embedding_model"],
            r["model_version"],
            r["preprocessing_version"],
        ),
    )
    _write_offline_cache(output_path, ordered)

    return IngestionSummary(
        mode="offline",
        dry_run=False,
        embedding_model=embedding_model,
        model_version=pinned_version,
        preprocessing_version=preprocessing_version,
        candidate_count=len(to_embed),
        encoded_count=encoded,
        inserted_count=inserted,
        updated_count=updated,
        unchanged_count=unchanged,
        pruned_count=pruned_count,
        metadata_refreshed_count=metadata_refreshed_count,
        elapsed_seconds=time.perf_counter() - t0,
    )


def _load_cache_rows_strict(
    path: Path,
) -> tuple[dict[tuple[str, str, str, str], dict[str, Any]], int]:
    """Load JSONL cache rows, rejecting conflicting duplicate contract keys."""
    cache: dict[tuple[str, str, str, str], dict[str, Any]] = {}
    conflicting_keys: set[tuple[str, str, str, str]] = set()
    pruned = 0
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            if not line.strip():
                continue
            row = json.loads(line)
            key = (
                row["grievance_id"],
                row["embedding_model"],
                row["model_version"],
                row["preprocessing_version"],
            )
            if key in conflicting_keys:
                pruned += 1
                continue
            if key in cache:
                prev = cache[key]
                if (
                    prev.get("content_hash") != row.get("content_hash")
                    or prev.get("embedding") != row.get("embedding")
                ):
                    del cache[key]
                    conflicting_keys.add(key)
                    pruned += 2
                else:
                    pruned += 1
                continue
            cache[key] = row
    return cache, pruned


def run_db_import_from_cache(
    *,
    service: Any,
    cache_path: Path,
    raw_dir: Path = RAW_DIR,
    embedding_model: str = DEFAULT_EMBEDDING_MODEL,
    model_version: str,
    preprocessing_version: str = DEFAULT_PREPROCESSING_VERSION,
    batch_size: int = 50,
    limit: int | None = None,
    dry_run: bool = False,
) -> IngestionSummary:
    """Validate a precomputed JSONL embedding file (e.g. from Colab) and store in DB.

    Fail-closed (FIX-03):
    - Requires ``service.get_authoritative_embedding_sources(...)``; never downgrades
      to CSV-only verification in database mode.
    - Rejects conflicting duplicate cache records deterministically.
    - Batches authoritative DB lookups across *all* candidate IDs (existing, fresh,
      missing, and stale) and verifies privacy, completion, resolution evidence, and
      exact ``content_hash`` before writing.
    """
    t0 = time.perf_counter()
    pinned_version = validate_model_version(model_version)
    validated_batch = _validate_batch_size(batch_size)
    if limit is not None and (isinstance(limit, bool) or limit < 1):
        raise ValueError(f"limit must be a positive integer, got {limit!r}.")

    if not cache_path.exists():
        raise FileNotFoundError(f"Cache file not found: {cache_path}")

    auth_lookup = getattr(service, "get_authoritative_embedding_sources", None)
    if not callable(auth_lookup):
        raise RuntimeError(
            "Embedding service must implement get_authoritative_embedding_sources() "
            "for fail-closed cache import."
        )

    split = profile_and_split(raw_dir)
    expected_hashes: dict[str, str] = {}
    for row in split.eligible_evidence:
        passage = build_canonical_passage(
            row["complaint_text_redacted"],
            sanitize=True,
            preprocessing_version=preprocessing_version,
        )
        expected_hashes[row["grievance_id"]] = compute_content_hash(passage)

    cached_rows, dup_pruned = _load_cache_rows_strict(cache_path)
    prevalidated: list[dict[str, Any]] = []
    pruned_count = dup_pruned

    for row in cached_rows.values():
        gid = row.get("grievance_id")
        if (
            gid not in expected_hashes
            or row.get("embedding_model") != embedding_model
            or row.get("model_version") != pinned_version
            or row.get("preprocessing_version") != preprocessing_version
            or row.get("content_hash") != expected_hashes[gid]
        ):
            pruned_count += 1
            continue
        prevalidated.append(row)

    prevalidated.sort(key=lambda r: r["grievance_id"])

    # Bounded batched authoritative DB verification for ALL candidate IDs (FIX-03).
    auth_by_id: dict[str, Any] = {}
    all_ids = [r["grievance_id"] for r in prevalidated]
    for start in range(0, len(all_ids), MAX_EMBEDDING_BATCH_SIZE):
        id_chunk = all_ids[start : start + MAX_EMBEDDING_BATCH_SIZE]
        batch_sources = auth_lookup(
            id_chunk,
            embedding_model=embedding_model,
            model_version=pinned_version,
            preprocessing_version=preprocessing_version,
        )
        auth_by_id.update(batch_sources)

    payloads: list[EmbeddingCreate] = []
    for row in prevalidated:
        gid = row["grievance_id"]
        auth = auth_by_id.get(gid)
        if (
            auth is None
            or auth.is_eligible is not True
            or auth.is_completed is not True
            or auth.has_resolution_evidence is not True
            or auth.content_hash is None
            or row.get("content_hash") != auth.content_hash
        ):
            pruned_count += 1
            continue
        payloads.append(
            EmbeddingCreate(
                grievance_id=gid,
                embedding=list(row["embedding"]),
                embedding_model=embedding_model,
                model_version=pinned_version,
                preprocessing_version=preprocessing_version,
                embedding_dimension=DEFAULT_EMBEDDING_DIMENSION,
                content_hash=auth.content_hash,
                require_normalized=True,
            )
        )

    payloads.sort(key=lambda p: p.grievance_id)
    if limit is not None:
        payloads = payloads[:limit]
    if dry_run or not payloads:
        return IngestionSummary(
            mode="db-from-cache",
            dry_run=dry_run,
            embedding_model=embedding_model,
            model_version=pinned_version,
            preprocessing_version=preprocessing_version,
            candidate_count=len(payloads),
            encoded_count=0,
            inserted_count=0,
            updated_count=0,
            unchanged_count=0,
            pruned_count=pruned_count,
            metadata_refreshed_count=0,
            elapsed_seconds=time.perf_counter() - t0,
        )

    inserted = 0
    updated = 0
    unchanged = 0
    for start in range(0, len(payloads), validated_batch):
        chunk = payloads[start : start + validated_batch]
        result = service.store_embedding_batch(chunk)
        inserted += int(result.inserted_count)
        updated += int(result.updated_count)
        unchanged += int(result.unchanged_count)

    return IngestionSummary(
        mode="db-from-cache",
        dry_run=False,
        embedding_model=embedding_model,
        model_version=pinned_version,
        preprocessing_version=preprocessing_version,
        candidate_count=len(payloads),
        encoded_count=0,
        inserted_count=inserted,
        updated_count=updated,
        unchanged_count=unchanged,
        pruned_count=pruned_count,
        metadata_refreshed_count=0,
        elapsed_seconds=time.perf_counter() - t0,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Incremental batch embedding generator (D06).")
    parser.add_argument("--mode", choices=("offline", "db"), default="offline")
    parser.add_argument("--model-version", required=True, help="Pinned immutable E5 commit SHA.")
    parser.add_argument("--embedding-model", default=DEFAULT_EMBEDDING_MODEL)
    parser.add_argument("--preprocessing-version", default=DEFAULT_PREPROCESSING_VERSION)
    parser.add_argument("--batch-size", type=int, default=50)
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--raw-dir", type=Path, default=RAW_DIR)
    parser.add_argument("--output", type=Path, default=DEFAULT_OFFLINE_OUT)
    parser.add_argument("--from-cache", type=Path, default=None, help="In db mode, import precomputed JSONL without loading E5 locally.")
    parser.add_argument("--device", default="cpu")
    parser.add_argument("--no-stale", action="store_true", help="In db mode, skip stale checks.")
    args = parser.parse_args()

    if args.mode == "offline":
        summary = run_offline_ingestion(
            raw_dir=args.raw_dir,
            output_path=args.output,
            embedding_model=args.embedding_model,
            model_version=args.model_version,
            preprocessing_version=args.preprocessing_version,
            batch_size=args.batch_size,
            limit=args.limit,
            dry_run=args.dry_run,
        )
    else:
        from backend.app.database.session import get_session_factory
        from backend.app.repositories import HistoricalEmbeddingRepository
        from backend.app.services import HistoricalEmbeddingService

        session_factory = get_session_factory()
        with session_factory() as session:
            service = HistoricalEmbeddingService(HistoricalEmbeddingRepository(session))
            if args.from_cache is not None:
                summary = run_db_import_from_cache(
                    service=service,
                    cache_path=args.from_cache,
                    raw_dir=args.raw_dir,
                    embedding_model=args.embedding_model,
                    model_version=args.model_version,
                    preprocessing_version=args.preprocessing_version,
                    batch_size=args.batch_size,
                    limit=args.limit,
                    dry_run=args.dry_run,
                )
            else:
                embedder = E5Embedder(
                    model_name=args.embedding_model,
                    revision=args.model_version,
                    preprocessing_version=args.preprocessing_version,
                    device=args.device,
                )
                summary = run_db_ingestion(
                    service=service,
                    embedder=embedder,
                    embedding_model=args.embedding_model,
                    model_version=args.model_version,
                    preprocessing_version=args.preprocessing_version,
                    batch_size=args.batch_size,
                    include_stale=not args.no_stale,
                    limit=args.limit,
                    dry_run=args.dry_run,
                )

    print(json.dumps(summary.to_dict(), indent=2))


if __name__ == "__main__":
    main()
