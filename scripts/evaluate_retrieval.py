"""Stage-ablation retrieval benchmark script (FIX-06 / D11).

Supports explicit stages: ``lexical_only``, ``dense_only``, ``hybrid_rrf``, ``hybrid_reranked``.
- Missing explicit input files return a nonzero exit code.
- Never silently drops an explicitly requested stage.
- Never overrides authoritative sensitivity/eligibility flags with cache metadata.
- Never mislabels an RRF fallback as a successful reranked run.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from backend.app.intelligence.retrieval.dense_search import search_dense_local
from backend.app.intelligence.retrieval.grounding import (
    DEFAULT_ABSTENTION_SIMILARITY,
    PINNED_E5_BASE_SHA,
)
from backend.app.intelligence.retrieval.hybrid_search import fuse_and_rerank
from backend.app.intelligence.retrieval.reranker import (
    DEFAULT_RERANKER_MODEL,
    CrossEncoderReranker,
)
from backend.app.intelligence.retrieval.scope import RetrievalScope
from backend.app.intelligence.retrieval.sparse_search import search_sparse_local
from backend.app.schemas.embedding import (
    DEFAULT_EMBEDDING_DIMENSION,
    DEFAULT_EMBEDDING_MODEL,
    DEFAULT_PREPROCESSING_VERSION,
    validate_embedding_vector,
)
from scripts.index_history import RAW_DIR, profile_and_split

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_EVAL_FILE = REPO_ROOT / "data" / "evaluation" / "retrieval_queries.jsonl"
SUPPORTED_STAGES = ("lexical_only", "dense_only", "hybrid_rrf", "hybrid_reranked")
_ALLOWED_CACHE_EMBED_FIELDS = frozenset({
    "embedding",
    "embedding_model",
    "model_version",
    "preprocessing_version",
    "embedding_dimension",
    "content_hash",
})


def load_eval_queries(path: Path = DEFAULT_EVAL_FILE) -> list[dict[str, Any]]:
    """Load and validate held-out JSONL evaluation queries (reject duplicates)."""
    if not path.exists():
        raise FileNotFoundError(f"Evaluation query file not found: {path}")
    queries: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for line_num, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        item = json.loads(line)
        qid = str(item.get("query_id", "")).strip()
        if not qid:
            raise ValueError(f"Line {line_num}: missing query_id")
        if qid in seen_ids:
            raise ValueError(f"Duplicate query_id: {qid!r}")
        if not str(item.get("query_text", "")).strip():
            raise ValueError(f"Query {qid!r}: blank query_text")
        seen_ids.add(qid)
        queries.append(item)
    if not queries:
        raise ValueError("Evaluation query file contains no queries.")
    return queries


def _load_query_embeddings(path: Path | None) -> dict[str, tuple[float, ...]] | None:
    if path is None:
        return None
    if not path.exists():
        raise FileNotFoundError(f"Query embeddings file not found: {path}")
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("Query embeddings file must be a JSON object mapping query_id -> vector.")
    validated: dict[str, tuple[float, ...]] = {}
    for k, v in raw.items():
        validated[str(k)] = validate_embedding_vector(
            v,
            expected_dimension=DEFAULT_EMBEDDING_DIMENSION,
            require_normalized=True,
        )
    return validated


def _validate_stages(requested: Sequence[str] | None, *, has_query_embeddings: bool, has_reranker: bool) -> list[str]:
    if requested is None:
        stages = ["lexical_only"]
        if has_query_embeddings:
            stages.extend(["dense_only", "hybrid_rrf"])
            if has_reranker:
                stages.append("hybrid_reranked")
        return stages

    if not requested:
        raise ValueError("Stage selection must not be empty.")
    seen: set[str] = set()
    cleaned: list[str] = []
    for stage in requested:
        name = str(stage).strip()
        if name not in SUPPORTED_STAGES:
            raise ValueError(f"Unknown evaluation stage: {name!r}")
        if name in seen:
            raise ValueError(f"Duplicate evaluation stage: {name!r}")
        seen.add(name)
        cleaned.append(name)
    return cleaned


def _merge_cache_with_metadata(
    cache_path: Path,
    raw_dir: Path,
    *,
    expected_model: str = DEFAULT_EMBEDDING_MODEL,
    expected_version: str = PINNED_E5_BASE_SHA,
    expected_preprocessing: str = DEFAULT_PREPROCESSING_VERSION,
) -> tuple[list[dict[str, Any]], int, int]:
    """Merge ONLY validated embedding fields from cache onto authoritative eligible rows.

    Never lets cache data override sensitivity, identity_hiding, status, category, or taluka.
    Returns ``(merged_records, authoritative_eligible_count, valid_embedding_count)``.
    """
    if not cache_path.exists():
        raise FileNotFoundError(f"Document embedding cache not found: {cache_path}")
    split = profile_and_split(raw_dir)
    meta_by_id = {r["grievance_id"]: r for r in split.eligible_evidence}
    merged: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    valid_embeddings = 0

    with cache_path.open(encoding="utf-8") as stream:
        for line in stream:
            if not line.strip():
                continue
            row = json.loads(line)
            gid = row.get("grievance_id")
            if not isinstance(gid, str) or gid in seen_ids:
                if isinstance(gid, str) and gid in seen_ids:
                    raise ValueError(f"Duplicate grievance_id in document cache: {gid!r}")
                continue
            if gid not in meta_by_id:
                continue
            if (
                row.get("embedding_model") != expected_model
                or row.get("model_version") != expected_version
                or row.get("preprocessing_version") != expected_preprocessing
            ):
                continue
            vec = validate_embedding_vector(
                row.get("embedding"),
                expected_dimension=DEFAULT_EMBEDDING_DIMENSION,
                require_normalized=True,
            )
            seen_ids.add(gid)
            base = dict(meta_by_id[gid])
            for field in _ALLOWED_CACHE_EMBED_FIELDS:
                if field in row:
                    base[field] = row[field]
            base["embedding"] = list(vec)
            valid_embeddings += 1
            merged.append(base)

    return merged, len(meta_by_id), valid_embeddings


def evaluate_stages(
    *,
    queries: Sequence[Mapping[str, Any]],
    records: Sequence[Mapping[str, Any]],
    query_embeddings: Mapping[str, Sequence[float]] | None = None,
    model_version: str = PINNED_E5_BASE_SHA,
    embedding_model: str = DEFAULT_EMBEDDING_MODEL,
    preprocessing_version: str = DEFAULT_PREPROCESSING_VERSION,
    reranker: CrossEncoderReranker | None = None,
    reranker_model: str | None = None,
    allow_degraded: bool = False,
    top_k: int = 3,
    candidate_k: int = 15,
    min_dense_similarity: float = DEFAULT_ABSTENTION_SIMILARITY,
    min_lexical_score: float | None = 0.5,
    stages: Sequence[str] | None = None,
    authoritative_eligible_count: int | None = None,
    valid_embedding_count: int | None = None,
) -> dict[str, Any]:
    """Run offline stage-ablation metrics without leaking expected labels into retrieval."""
    if not queries:
        raise ValueError("Cannot run evaluation with zero queries.")
    if top_k < 1 or candidate_k < top_k:
        raise ValueError("Require 1 <= top_k <= candidate_k.")

    active_stages = _validate_stages(
        stages,
        has_query_embeddings=query_embeddings is not None,
        has_reranker=reranker is not None,
    )

    unavailable_stages: dict[str, str] = {}
    executed_stages: list[str] = []

    if any(s in active_stages for s in ("dense_only", "hybrid_rrf", "hybrid_reranked")):
        if query_embeddings is None:
            raise ValueError("Dense/hybrid evaluation requires query embeddings.")
        missing_q = [q["query_id"] for q in queries if q["query_id"] not in query_embeddings]
        if missing_q and not allow_degraded:
            raise ValueError(f"Missing query embeddings for: {', '.join(missing_q)}")

    if "hybrid_reranked" in active_stages and reranker is None:
        if not allow_degraded:
            raise ValueError("hybrid_reranked requires a configured reranker (or pass allow_degraded=True).")
        unavailable_stages["hybrid_reranked"] = "reranker_unavailable"

    doc_texts = {
        str(r["grievance_id"]): str(r.get("complaint_text_redacted", ""))
        for r in records
        if "grievance_id" in r
    }

    stage_reports: dict[str, Any] = {}
    for stage in active_stages:
        if stage in unavailable_stages:
            continue
        executed_stages.append(stage)

        match_queries = 0
        hits_at_k = 0
        abstain_queries = 0
        correct_abstentions = 0
        reranked_count = 0
        fallback_count = 0
        fallback_reasons: dict[str, int] = {}
        per_locale: dict[str, dict[str, int]] = {}
        latencies_ms: list[float] = []
        per_query: list[dict[str, Any]] = []

        for q in queries:
            qid = str(q["query_id"])
            locale = str(q.get("locale", "en"))
            query_text = str(q["query_text"])
            scope_cfg = q.get("scope") or {}
            scope = RetrievalScope(
                category_id=scope_cfg.get("category_id"),
                taluka=scope_cfg.get("taluka"),
                include_sensitive=False,
                completed_only=True,
            )
            expected_behavior = str(q.get("expected_behavior", "match"))
            expected_ids = set(q.get("expected_grievance_ids") or [])

            t0 = time.perf_counter()
            returned_ids: list[str] = []
            fallback_used = False
            fallback_reason: str | None = None
            candidate_count = 0

            if stage == "lexical_only":
                lex = search_sparse_local(
                    query=query_text,
                    records=records,
                    scope=scope,
                    top_k=top_k,
                )
                candidate_count = len(lex)
                if min_lexical_score is not None:
                    lex = [c for c in lex if c.lexical_score >= min_lexical_score and c.meaningful_terms]
                returned_ids = [c.grievance_id for c in lex]
            elif stage == "dense_only":
                qvec = (query_embeddings or {}).get(qid)
                if qvec is not None:
                    dense = search_dense_local(
                        query_embedding=qvec,
                        records=records,
                        model_version=model_version,
                        embedding_model=embedding_model,
                        preprocessing_version=preprocessing_version,
                        scope=scope,
                        top_k=top_k,
                        min_similarity=min_dense_similarity,
                    )
                    candidate_count = len(dense)
                    returned_ids = [c.grievance_id for c in dense]
            elif stage in ("hybrid_rrf", "hybrid_reranked"):
                qvec = (query_embeddings or {}).get(qid)
                dense = (
                    search_dense_local(
                        query_embedding=qvec,
                        records=records,
                        model_version=model_version,
                        embedding_model=embedding_model,
                        preprocessing_version=preprocessing_version,
                        scope=scope,
                        top_k=candidate_k,
                        min_similarity=min_dense_similarity,
                    )
                    if qvec is not None
                    else []
                )
                lex = search_sparse_local(
                    query=query_text,
                    records=records,
                    scope=scope,
                    top_k=candidate_k,
                )
                candidate_count = len(dense) + len(lex)
                hybrid = fuse_and_rerank(
                    query=query_text,
                    dense_candidates=dense,
                    lexical_candidates=lex,
                    document_texts=doc_texts,
                    reranker=reranker if stage == "hybrid_reranked" else None,
                    enable_rerank=(stage == "hybrid_reranked"),
                    top_k=top_k,
                    min_lexical_score=min_lexical_score,
                    require_meaningful_lexical=True,
                )
                returned_ids = [c.grievance_id for c in hybrid.items]
                fallback_used = hybrid.fallback_used
                fallback_reason = hybrid.fallback_reason
                if stage == "hybrid_reranked" and not hybrid.abstained and not hybrid.fallback_used:
                    reranked_count += 1
                if hybrid.fallback_used:
                    fallback_count += 1
                    key = hybrid.fallback_reason or "unknown"
                    fallback_reasons[key] = fallback_reasons.get(key, 0) + 1

            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
            latencies_ms.append(elapsed_ms)

            is_abstained = len(returned_ids) == 0
            hit = False
            loc_bucket = per_locale.setdefault(locale, {"match_queries": 0, "hits_at_k": 0, "abstain_queries": 0, "correct_abstentions": 0})
            if expected_behavior == "match":
                match_queries += 1
                loc_bucket["match_queries"] += 1
                hit = bool(set(returned_ids) & expected_ids)
                if hit:
                    hits_at_k += 1
                    loc_bucket["hits_at_k"] += 1
            else:
                abstain_queries += 1
                loc_bucket["abstain_queries"] += 1
                if is_abstained:
                    correct_abstentions += 1
                    loc_bucket["correct_abstentions"] += 1

            per_query.append(
                {
                    "query_id": qid,
                    "locale": locale,
                    "expected_behavior": expected_behavior,
                    "returned_ids": returned_ids,
                    "candidate_count": candidate_count,
                    "abstained": is_abstained,
                    "hit_at_k": hit if expected_behavior == "match" else None,
                    "fallback_used": fallback_used,
                    "fallback_reason": fallback_reason,
                    "elapsed_ms": elapsed_ms,
                }
            )

        stage_reports[stage] = {
            "match_queries": match_queries,
            "hits_at_k": hits_at_k,
            f"hit_at_{top_k}": round(hits_at_k / match_queries, 4) if match_queries else None,
            "abstain_queries": abstain_queries,
            "correct_abstentions": correct_abstentions,
            "abstention_accuracy": (
                round(correct_abstentions / abstain_queries, 4) if abstain_queries else None
            ),
            "reranked_count": reranked_count,
            "fallback_count": fallback_count,
            "fallback_reasons": fallback_reasons,
            "avg_elapsed_ms": round(sum(latencies_ms) / len(latencies_ms), 3) if latencies_ms else 0.0,
            "per_locale": per_locale,
            "results": per_query,
        }

    return {
        "embedding_model": embedding_model,
        "model_version": model_version,
        "preprocessing_version": preprocessing_version,
        "reranker_model": reranker_model or (reranker.model_name if reranker is not None else None),
        "requested_stages": active_stages,
        "executed_stages": executed_stages,
        "unavailable_stages": unavailable_stages,
        "corpus_size": len(records),
        "eligible_record_count": authoritative_eligible_count if authoritative_eligible_count is not None else len(records),
        "valid_embedding_count": valid_embedding_count if valid_embedding_count is not None else 0,
        "query_count": len(queries),
        "query_embedding_coverage": (
            sum(1 for q in queries if q["query_id"] in query_embeddings) if query_embeddings is not None else 0
        ),
        "top_k": top_k,
        "min_dense_similarity": min_dense_similarity,
        "stages": stage_reports,
    }


def _build_reranker(mode: str, model_name: str) -> CrossEncoderReranker | None:
    if mode == "none":
        return None
    if mode == "synthetic":
        # Deterministic lexical-overlap scorer for offline CI verification (never real-model quality!).
        def _synthetic_score(pairs: list[tuple[str, str]]) -> list[float]:
            scores: list[float] = []
            for q, doc in pairs:
                q_words = set(q.casefold().split())
                d_words = set(doc.casefold().split())
                scores.append(len(q_words & d_words) / max(1, len(q_words)))
            return scores

        return CrossEncoderReranker(model_name="synthetic-offline-scorer", scorer_fn=_synthetic_score)
    if mode == "real":
        return CrossEncoderReranker(model_name=model_name)
    raise ValueError(f"Unsupported reranker_mode: {mode!r}")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Stage-ablation retrieval evaluator (FIX-06 / D11).")
    parser.add_argument("--eval-file", type=Path, default=DEFAULT_EVAL_FILE)
    parser.add_argument("--raw-dir", type=Path, default=RAW_DIR)
    parser.add_argument("--cache", type=Path, default=None, help="JSONL with precomputed 768-d document embeddings.")
    parser.add_argument("--query-embeddings", type=Path, default=None, help="JSON mapping query_id -> 768-d vector.")
    parser.add_argument("--stages", nargs="*", default=None, help="Stages: lexical_only dense_only hybrid_rrf hybrid_reranked.")
    parser.add_argument("--reranker-mode", choices=("none", "synthetic", "real"), default="none")
    parser.add_argument("--reranker-model", default=DEFAULT_RERANKER_MODEL)
    parser.add_argument("--allow-degraded", action="store_true")
    parser.add_argument("--model-version", default=PINNED_E5_BASE_SHA)
    parser.add_argument("--top-k", type=int, default=3)
    parser.add_argument("--min-dense-similarity", type=float, default=DEFAULT_ABSTENTION_SIMILARITY)
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args(argv)

    try:
        queries = load_eval_queries(args.eval_file)
        query_embeddings = _load_query_embeddings(args.query_embeddings)
        if args.cache is not None:
            records, eligible_count, valid_emb_count = _merge_cache_with_metadata(
                args.cache,
                args.raw_dir,
                expected_version=args.model_version,
            )
            if not records:
                raise ValueError("Document embedding cache yielded zero valid eligible records.")
        else:
            split = profile_and_split(args.raw_dir)
            records = split.eligible_evidence
            eligible_count = len(records)
            valid_emb_count = 0

        reranker = _build_reranker(args.reranker_mode, args.reranker_model)
        report = evaluate_stages(
            queries=queries,
            records=records,
            query_embeddings=query_embeddings,
            model_version=args.model_version,
            reranker=reranker,
            allow_degraded=args.allow_degraded,
            top_k=args.top_k,
            min_dense_similarity=args.min_dense_similarity,
            stages=args.stages,
            authoritative_eligible_count=eligible_count,
            valid_embedding_count=valid_emb_count,
        )
        if not report["executed_stages"]:
            raise ValueError("No evaluation stages were executed.")
    except Exception as exc:
        print(json.dumps({"status": "error", "error": str(exc)}, indent=2), file=sys.stderr)
        return 1

    rendered = json.dumps(report, indent=2, ensure_ascii=False)
    print(rendered)
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
