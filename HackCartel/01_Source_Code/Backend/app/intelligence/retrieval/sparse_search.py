"""Pure-Python multilingual lexical (BM25) search with Devanagari support (D08/D09).

Applies ``RetrievalScope`` *before* building BM25 document-frequency statistics and
*before* ranking/top-k truncation so restricted records never leak via scores or IDs.
No heavy external dependencies required (CI-safe).
"""
from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from backend.app.intelligence.retrieval.scope import RetrievalScope, is_record_in_scope, record_taluka
from backend.app.schemas.embedding import MAX_TOP_K, MIN_TOP_K

DEFAULT_SPARSE_TOP_K = 15

# Matches ASCII/Latin words/digits and Devanagari words (preserving combining marks/matras).
_TOKEN_RE = re.compile(r"[\u0900-\u097F\u0980-\u09FF\w]+", flags=re.UNICODE)

_STOP_WORDS = frozenset({
    # English
    "a", "an", "the", "is", "are", "was", "were", "in", "on", "at", "to", "for",
    "of", "and", "or", "with", "not", "be", "has", "have", "had", "this", "that",
    "near", "around", "from", "by", "it", "as",
    # Hindi / Marathi (common particles/postpositions)
    "का", "की", "के", "में", "है", "हैं", "से", "को", "पर", "और", "या", "एक",
    "आहे", "आणि", "मध्ये", "चे", "ची", "च्या", "ला", "ना", "वर", "होते", "असून",
})

# Generic complaint terms insufficient on their own to establish issue relevance (FIX-02).
_GENERIC_COMPLAINT_TERMS = frozenset({
    # English
    "issue", "issues", "problem", "problems", "complaint", "complaints", "please",
    "urgent", "help", "delay", "delayed", "report", "reports", "reported", "service",
    "request", "area", "town", "city", "village", "functioning", "working", "needs",
    "need", "pending", "matter", "regarding", "facing", "beneficiary", "citizen",
    "regularly", "time", "today", "still", "very", "bad", "poor", "public",
    # Hindi
    "समस्या", "शिकायत", "कृपया", "तत्काल", "मदद", "देरी", "क्षेत्र", "शहर", "गांव", "आ रही",
    # Marathi
    "तक्रार", "तातडीचे", "मदत", "उशीर", "परिसरातील", "शहरात", "गावात", "गरज", "होत",
})


@dataclass(frozen=True)
class SparseCandidate:
    """Scoped lexical BM25 retrieval candidate without raw text."""

    grievance_id: str
    category_id: str
    department_id: str
    taluka: str
    lexical_score: float
    matched_terms: tuple[str, ...]
    evidence_reference: str
    score_type: str = "bm25"
    source: str = "lexical"
    meaningful_terms: tuple[str, ...] = ()


def _validate_top_k(top_k: int) -> int:
    if isinstance(top_k, bool) or not isinstance(top_k, int):
        raise ValueError("top_k must be an integer.")
    if top_k < MIN_TOP_K or top_k > MAX_TOP_K:
        raise ValueError(f"top_k must be between {MIN_TOP_K} and {MAX_TOP_K}, got {top_k}.")
    return top_k


def tokenize_multilingual(text: str, *, remove_stopwords: bool = True) -> list[str]:
    """Tokenize English, Hindi, and Marathi text preserving Devanagari matras and proper nouns."""
    if not isinstance(text, str) or not text.strip():
        return []
    normalized = unicodedata.normalize("NFC", text).casefold()
    tokens = _TOKEN_RE.findall(normalized)
    if remove_stopwords:
        return [tok for tok in tokens if tok not in _STOP_WORDS]
    return tokens


def _location_tokens(record: Mapping[str, Any]) -> set[str]:
    """Collect geographic/location tokens so location-only overlap cannot establish relevance."""
    parts: list[str] = []
    for key in ("taluka_name", "taluka", "broad_location_taluka", "broad_location_locality", "location_description"):
        val = record.get(key)
        if isinstance(val, str) and val.strip():
            parts.append(val)
    return set(tokenize_multilingual(" ".join(parts)))


def meaningful_issue_terms(
    matched_terms: Sequence[str],
    record: Mapping[str, Any],
) -> tuple[str, ...]:
    """Return matched terms that are neither generic complaint words nor pure location tokens."""
    loc_tokens = _location_tokens(record)
    return tuple(
        term
        for term in matched_terms
        if term not in _GENERIC_COMPLAINT_TERMS and term not in loc_tokens
    )


def _document_text(record: Mapping[str, Any]) -> str:
    """Compose safe searchable text from redacted complaint and location/category metadata."""
    parts: list[str] = []
    for key in (
        "complaint_text_redacted",
        "title",
        "description",
        "category",
        "subcategory",
        "broad_location_taluka",
        "taluka_name",
        "taluka",
        "broad_location_locality",
        "location_description",
    ):
        value = record.get(key)
        if isinstance(value, str) and value.strip():
            parts.append(value)
    return " ".join(parts)


def search_sparse_local(
    *,
    query: str,
    records: Sequence[Mapping[str, Any]],
    scope: RetrievalScope | None = None,
    top_k: int = DEFAULT_SPARSE_TOP_K,
    category_id: str | None = None,
    department_id: str | None = None,
    taluka: str | None = None,
    include_sensitive: bool = False,
    k1: float = 1.5,
    b: float = 0.75,
) -> list[SparseCandidate]:
    """Run scoped in-memory BM25 lexical search over authorized historical records."""
    validated_k = _validate_top_k(top_k)
    effective_scope = scope or RetrievalScope(
        category_id=category_id,
        department_id=department_id,
        taluka=taluka,
        include_sensitive=include_sensitive,
    )

    query_tokens = tokenize_multilingual(query)
    if not query_tokens:
        return []
    unique_query_terms = list(dict.fromkeys(query_tokens))

    # Filter strictly BEFORE building corpus DF / average length stats.
    eligible_docs: list[tuple[Mapping[str, Any], list[str], Counter[str]]] = []
    doc_freq: Counter[str] = Counter()
    total_len = 0

    for rec in records:
        if not is_record_in_scope(rec, effective_scope):
            continue
        tokens = tokenize_multilingual(_document_text(rec))
        if not tokens:
            continue
        tf = Counter(tokens)
        eligible_docs.append((rec, tokens, tf))
        total_len += len(tokens)
        for term in unique_query_terms:
            if term in tf:
                doc_freq[term] += 1

    num_docs = len(eligible_docs)
    if num_docs == 0:
        return []
    avg_doc_len = total_len / num_docs

    scored: list[SparseCandidate] = []
    for rec, tokens, tf in eligible_docs:
        doc_len = len(tokens)
        score = 0.0
        matched: list[str] = []

        for term in unique_query_terms:
            freq = tf.get(term, 0)
            if freq <= 0:
                continue
            matched.append(term)
            df = doc_freq[term]
            # Standard Okapi BM25 IDF with +1 floor so single-doc corpora still score > 0.
            idf = math.log(((num_docs - df + 0.5) / (df + 0.5)) + 1.0)
            denom = freq + k1 * (1.0 - b + b * (doc_len / avg_doc_len))
            score += idf * ((freq * (k1 + 1.0)) / denom)

        if score <= 0.0 or not matched:
            continue

        gid = str(rec["grievance_id"])
        meaningful = meaningful_issue_terms(matched, rec)
        scored.append(
            SparseCandidate(
                grievance_id=gid,
                category_id=str(rec["category_id"]),
                department_id=str(rec["department_id"]),
                taluka=str(record_taluka(rec) or ""),
                lexical_score=score,
                matched_terms=tuple(matched),
                evidence_reference=f"history:{gid}",
                meaningful_terms=meaningful,
            )
        )

    scored.sort(key=lambda c: (-c.lexical_score, c.grievance_id))
    return scored[:validated_k]
