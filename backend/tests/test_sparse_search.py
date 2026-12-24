"""Offline unit tests for Day 3: sparse/lexical search (D08), shared scope (D09), and D21."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from backend.app.intelligence.retrieval.dense_search import search_dense_local
from backend.app.intelligence.retrieval.scope import RetrievalScope, is_record_in_scope
from backend.app.intelligence.retrieval.sparse_search import (
    search_sparse_local,
    tokenize_multilingual,
)
from backend.app.schemas.embedding import (
    DEFAULT_EMBEDDING_DIMENSION,
    DEFAULT_EMBEDDING_MODEL,
    DEFAULT_PREPROCESSING_VERSION,
)
from scripts.index_history import profile_and_split

REPO_ROOT = Path(__file__).resolve().parents[2]
EVAL_FIXTURE = REPO_ROOT / "data" / "evaluation" / "retrieval_queries.jsonl"
PINNED_SHA = "0123456789abcdef0123456789abcdef01234567"


def _basis(idx: int) -> list[float]:
    vec = [0.0] * DEFAULT_EMBEDDING_DIMENSION
    vec[idx] = 1.0
    return vec


def _make_record(
    gid: str,
    text: str,
    *,
    category_id: str = "C025",
    department_id: str = "D015",
    taluka: str = "Hadgaon",
    locality: str = "Hadgaon Town",
    status: str = "Closed",
    sensitive: bool | None = False,
    identity_hiding: bool | None = False,
    embedding: list[float] | None = None,
) -> dict:
    rec = {
        "grievance_id": gid,
        "category_id": category_id,
        "department_id": department_id,
        "broad_location_taluka": taluka,
        "broad_location_locality": locality,
        "status": status,
        "complaint_text_redacted": text,
        "embedding_model": DEFAULT_EMBEDDING_MODEL,
        "model_version": PINNED_SHA,
        "preprocessing_version": DEFAULT_PREPROCESSING_VERSION,
        "embedding": embedding or _basis(0),
    }
    if sensitive is not None:
        rec["sensitive"] = sensitive
    if identity_hiding is not None:
        rec["identity_hiding"] = identity_hiding
    return rec


def test_tokenize_multilingual_preserves_devanagari_and_proper_nouns():
    en = tokenize_multilingual("Community water point near Karkheli, Dharmabad.")
    assert "community" in en and "water" in en and "karkheli" in en and "dharmabad" in en
    assert "near" not in en

    hi = tokenize_multilingual("हदगांव शहर में राशन वितरण की समस्या है")
    assert "हदगांव" in hi and "राशन" in hi and "वितरण" in hi and "समस्या" in hi
    assert "में" not in hi and "की" not in hi and "है" not in hi

    mr = tokenize_multilingual("करखेली ग्रामपंचायत परिसरातील सार्वजनिक पाणवठा दुरुस्तीची गरज आहे")
    assert "करखेली" in mr and "ग्रामपंचायत" in mr and "पाणवठा" in mr
    assert "आहे" not in mr


def test_sparse_search_ranks_en_hi_mr_and_abstains_on_unrelated():
    records = [
        _make_record("R-RATION", "Ration distribution delayed in Hadgaon Town"),
        _make_record("R-WATER", "Community water point in Karkheli needs maintenance", category_id="C015", department_id="D007", taluka="Dharmabad", locality="Karkheli"),
        _make_record("R-HI", "हदगांव शहर में राशन वितरण समस्या आ रही है"),
        _make_record("R-MR", "किनवट शहरात सार्वजनिक ठिकाणी कचरा साचत आहे", category_id="C007", department_id="D003", taluka="Kinwat", locality="Kinwat Town"),
    ]

    en_hits = search_sparse_local(query="Karkheli water point", records=records, top_k=3)
    assert en_hits[0].grievance_id == "R-WATER"
    assert en_hits[0].score_type == "bm25"
    assert en_hits[0].evidence_reference == "history:R-WATER"

    hi_hits = search_sparse_local(query="राशन वितरण हदगांव", records=records, top_k=3)
    assert hi_hits[0].grievance_id == "R-HI"

    mr_hits = search_sparse_local(query="किनवट कचरा", records=records, top_k=3)
    assert mr_hits[0].grievance_id == "R-MR"

    unrelated = search_sparse_local(query="orbital satellite ticket refund", records=records, top_k=3)
    assert unrelated == []


def test_identical_scope_filters_dense_and_sparse_lists_equally():
    records = [
        _make_record("R-ALLOW", "Ration distribution issue in Hadgaon", department_id="D015", taluka="Hadgaon"),
        _make_record("R-WRONG-DEPT", "Ration distribution issue in Hadgaon", department_id="D007", taluka="Hadgaon"),
        _make_record("R-WRONG-TALUKA", "Ration distribution issue in Kinwat", department_id="D015", taluka="Kinwat"),
        _make_record("R-SENSITIVE", "Ration distribution issue in Hadgaon", department_id="D015", taluka="Hadgaon", sensitive=True),
        _make_record("R-MISSING-FLAG", "Ration distribution issue in Hadgaon", department_id="D015", taluka="Hadgaon", sensitive=None),
        _make_record("R-ACTIVE", "Ration distribution issue in Hadgaon", department_id="D015", taluka="Hadgaon", status="In Progress"),
    ]
    scope = RetrievalScope(
        allowed_departments=frozenset({"D015"}),
        allowed_talukas=frozenset({"Hadgaon"}),
        include_sensitive=False,
        completed_only=True,
    )

    dense_ids = {
        c.grievance_id
        for c in search_dense_local(
            query_embedding=_basis(0),
            records=records,
            model_version=PINNED_SHA,
            scope=scope,
            top_k=10,
        )
    }
    sparse_ids = {
        c.grievance_id
        for c in search_sparse_local(
            query="Ration distribution",
            records=records,
            scope=scope,
            top_k=10,
        )
    }
    assert dense_ids == {"R-ALLOW"}
    assert sparse_ids == {"R-ALLOW"}


def test_empty_allowlist_denies_all_records():
    rec = _make_record("R-1", "Water supply issue")
    scope = RetrievalScope(allowed_departments=frozenset())
    assert is_record_in_scope(rec, scope) is False
    assert search_sparse_local(query="Water supply", records=[rec], scope=scope) == []


def test_dynamic_csv_identifiers_and_eval_fixture_lexical_check():
    split = profile_and_split()
    eligible = split.eligible_evidence
    eligible_ids = {r["grievance_id"] for r in eligible}

    eval_rows = [
        json.loads(line)
        for line in EVAL_FIXTURE.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    for q in eval_rows:
        scope = RetrievalScope(
            category_id=q["scope"]["category_id"],
            taluka=q["scope"]["taluka"],
            include_sensitive=False,
            completed_only=True,
        )
        hits = search_sparse_local(query=q["query_text"], records=eligible, scope=scope, top_k=3)
        # Never return raw complaint text or restricted IDs.
        assert all(h.grievance_id in eligible_ids for h in hits)
        assert all(h.evidence_reference == f"history:{h.grievance_id}" for h in hits)
        if q["query_type"] == "positive_match":
            assert hits
            assert any(h.grievance_id in q["expected_grievance_ids"] for h in hits)
        elif q["query_type"] == "weak_no_match":
            assert hits == []
