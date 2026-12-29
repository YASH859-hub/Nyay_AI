"""Stage-ablation retrieval benchmark script (D11).

Compares ``lexical_only``, ``dense_only``, ``hybrid_rrf`` (fallback), and optional
``hybrid_reranked`` stages on ``data/evaluation/retrieval_queries.jsonl``.
Measures ``hit@k``, abstention accuracy, candidate count, and latency (ms).
Never exposes expected labels to queries or prompts. Pure Python at import time (CI-safe).
"""
from __future__ import annotations

import argparse
import json
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from backend.app.intelligence.retrieval.dense_search import search_dense_local
from backend.app.intelligence.retrieval.grounding import (
    DEFAULT_ABSTENTION_SIMILARITY,
    PINNED_E5_BASE_SHA,
)
from backend.app.intelligence.retrieval.hybrid_search import fuse_and_rerank
from backend.app.intelligence.retrieval.reranker import CrossEncoderReranker
from backend.app.intelligence.retrieval.scope import RetrievalScope
from backend.app.intelligence.retrieval.sparse_search import search_sparse_local
from backend.app.schemas.embedding import (
    DEFAULT_EMBEDDING_MODEL,
    DEFAULT_PREPROCESSING_VERSION,
)
from scripts.index_history import RAW_DIR, profile_and_split

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_EVAL_FILE = REPO_ROOT / "data" / "evaluation" / "retrieval_queries.jsonl"


def load_eval_queries(path: Path = DEFAULT_EVAL_FILE) -> list[dict[str, Any]]:
    """Load held-out JSONL evaluation queries."""
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def evaluate_stages(
    *,
    queries: Sequence[Mapping[str, Any]],
    records: Sequence[Mapping[str, Any]],
    query_embeddings: Mapping[str, Sequence[float]] | None = None,
    model_version: str = PINNED_E5_BASE_SHA,
    embedding_model: str = DEFAULT_EMBEDDING_MODEL,
    preprocessing_version: str = DEFAULT_PREPROCESSING_VERSION,
    reranker: CrossEncoderReranker | None = None,
    top_k: int = 3,
    candidate_k: int = 15,
    min_dense_similarity: float = DEFAULT_ABSTENTION_SIMILARITY,
    min_lexical_score: float | None = 0.5,
    stages: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Run offline stage-ablation metrics without leaking expected labels into retrieval."""
    active_stages = list(stages) if stages is not None else (
        ["lexical_only", "dense_only", "hybrid_rrf"]
        + (["hybrid_reranked"] if reranker is not None else [])
    )
    if query_embeddings is None:
        active_stages = [s for s in active_stages if s == "lexical_only"]

    doc_texts = {
        str(r["grievance_id"]): str(r.get("complaint_text_redacted", ""))
        for r in records
        if "grievance_id" in r
    }

    stage_reports: dict[str, Any] = {}
    for stage in active_stages:
        match_queries = 0
        hits_at_k = 0
        abstain_queries = 0
        correct_abstentions = 0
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

            if stage == "lexical_only":
                lex = search_sparse_local(
                    query=query_text,
                    records=records,
                    scope=scope,
                    top_k=top_k,
                )
                if min_lexical_score is not None:
                    lex = [c for c in lex if c.lexical_score >= min_lexical_score]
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
                hybrid = fuse_and_rerank(
                    query=query_text,
                    dense_candidates=dense,
                    lexical_candidates=lex,
                    document_texts=doc_texts,
                    reranker=reranker if stage == "hybrid_reranked" else None,
                    enable_rerank=(stage == "hybrid_reranked"),
                    top_k=top_k,
                    min_lexical_score=min_lexical_score,
                )
                returned_ids = [c.grievance_id for c in hybrid.items]
                fallback_used = hybrid.fallback_used
            else:
                raise ValueError(f"Unsupported stage: {stage!r}")

            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
            latencies_ms.append(elapsed_ms)

            is_abstained = len(returned_ids) == 0
            hit = False
            if expected_behavior == "match":
                match_queries += 1
                hit = bool(set(returned_ids) & expected_ids)
                if hit:
                    hits_at_k += 1
            else:
                abstain_queries += 1
                if is_abstained:
                    correct_abstentions += 1

            per_query.append(
                {
                    "query_id": qid,
                    "locale": locale,
                    "expected_behavior": expected_behavior,
                    "returned_ids": returned_ids,
                    "abstained": is_abstained,
                    "hit_at_k": hit if expected_behavior == "match" else None,
                    "fallback_used": fallback_used,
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
            "avg_elapsed_ms": round(sum(latencies_ms) / len(latencies_ms), 3) if latencies_ms else 0.0,
            "results": per_query,
        }

    return {
        "embedding_model": embedding_model,
        "model_version": model_version,
        "preprocessing_version": preprocessing_version,
        "corpus_count": len(records),
        "query_count": len(queries),
        "top_k": top_k,
        "min_dense_similarity": min_dense_similarity,
        "stages": stage_reports,
    }


def _merge_cache_with_metadata(cache_path: Path, raw_dir: Path) -> list[dict[str, Any]]:
    split = profile_and_split(raw_dir)
    meta_by_id = {r["grievance_id"]: r for r in split.eligible_evidence}
    merged: list[dict[str, Any]] = []
    with cache_path.open(encoding="utf-8") as stream:
        for line in stream:
            if not line.strip():
                continue
            row = json.loads(line)
            gid = row.get("grievance_id")
            if gid not in meta_by_id:
                continue
            base = dict(meta_by_id[gid])
            base.update(row)
            # Fail closed: force eligibility metadata from current master+history.
            base["sensitive"] = False
            base["identity_hiding"] = False
            merged.append(base)
    return merged


def _load_query_embeddings(path: Path | None) -> dict[str, list[float]] | None:
    if path is None or not path.exists():
        return None
    raw = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(raw, dict):
        return {str(k): list(v) for k, v in raw.items()}
    raise ValueError("query embeddings file must be a JSON object mapping query_id -> vector.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Stage-ablation retrieval evaluator (D11).")
    parser.add_argument("--eval-file", type=Path, default=DEFAULT_EVAL_FILE)
    parser.add_argument("--raw-dir", type=Path, default=RAW_DIR)
    parser.add_argument("--cache", type=Path, default=None, help="Optional JSONL with precomputed document embeddings.")
    parser.add_argument("--query-embeddings", type=Path, default=None, help="Optional JSON mapping query_id -> 768-d vector.")
    parser.add_argument("--stages", nargs="*", default=None, help="Optional stage subset: lexical_only dense_only hybrid_rrf hybrid_reranked.")
    parser.add_argument("--model-version", default=PINNED_E5_BASE_SHA)
    parser.add_argument("--top-k", type=int, default=3)
    parser.add_argument("--min-dense-similarity", type=float, default=DEFAULT_ABSTENTION_SIMILARITY)
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args()

    queries = load_eval_queries(args.eval_file)
    if args.cache is not None and args.cache.exists():
        records = _merge_cache_with_metadata(args.cache, args.raw_dir)
    else:
        records = profile_and_split(args.raw_dir).eligible_evidence

    query_embeddings = _load_query_embeddings(args.query_embeddings)
    report = evaluate_stages(
        queries=queries,
        records=records,
        query_embeddings=query_embeddings,
        model_version=args.model_version,
        top_k=args.top_k,
        min_dense_similarity=args.min_dense_similarity,
        stages=args.stages,
    )
    rendered = json.dumps(report, indent=2, ensure_ascii=False)
    print(rendered)
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
