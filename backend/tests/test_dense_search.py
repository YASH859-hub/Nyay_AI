"""Offline unit tests for D07 dense cosine-distance ordering and scoping."""
from __future__ import annotations

from dataclasses import dataclass

import pytest

from backend.app.intelligence.retrieval.dense_search import search_dense_db, search_dense_local
from backend.app.schemas.embedding import (
    DEFAULT_EMBEDDING_DIMENSION,
    DEFAULT_EMBEDDING_MODEL,
    DEFAULT_PREPROCESSING_VERSION,
)

PINNED_SHA = "0123456789abcdef0123456789abcdef01234567"
OTHER_SHA = "fedcba9876543210fedcba9876543210fedcba98"


def _basis(dim_idx: int) -> list[float]:
    vec = [0.0] * DEFAULT_EMBEDDING_DIMENSION
    vec[dim_idx] = 1.0
    return vec


def _mix(a: float, b: float) -> list[float]:
    vec = [0.0] * DEFAULT_EMBEDDING_DIMENSION
    vec[0] = a
    vec[1] = b
    return vec


def _record(
    gid: str,
    embedding: list[float],
    *,
    category_id: str = "C025",
    department_id: str = "D015",
    taluka: str = "Hadgaon",
    model_version: str = PINNED_SHA,
    sensitive: bool = False,
    identity_hiding: bool = False,
) -> dict:
    return {
        "grievance_id": gid,
        "category_id": category_id,
        "department_id": department_id,
        "broad_location_taluka": taluka,
        "embedding_model": DEFAULT_EMBEDDING_MODEL,
        "model_version": model_version,
        "preprocessing_version": DEFAULT_PREPROCESSING_VERSION,
        "sensitive": sensitive,
        "identity_hiding": identity_hiding,
        "embedding": embedding,
    }


def test_nearest_neighbor_ranks_before_partial_and_unrelated():
    query = _basis(0)
    records = [
        _record("GRV-UNRELATED", _basis(1)),
        _record("GRV-EXACT", _basis(0)),
        _record("GRV-PARTIAL", _mix(0.8, 0.6)),
        _record("GRV-OPPOSITE", [-1.0] + [0.0] * (DEFAULT_EMBEDDING_DIMENSION - 1)),
    ]
    results = search_dense_local(
        query_embedding=query,
        records=records,
        model_version=PINNED_SHA,
        top_k=4,
    )
    assert [r.grievance_id for r in results] == [
        "GRV-EXACT",
        "GRV-PARTIAL",
        "GRV-UNRELATED",
        "GRV-OPPOSITE",
    ]
    assert results[0].cosine_distance == pytest.approx(0.0)
    assert results[1].cosine_distance == pytest.approx(0.2)
    assert results[2].cosine_distance == pytest.approx(1.0)
    assert results[3].cosine_distance == pytest.approx(2.0)
    assert results[0].evidence_reference == "history:GRV-EXACT"


def test_scope_privacy_and_contract_filters_apply_before_top_k():
    query = _basis(0)
    records = [
        _record("GRV-SENSITIVE", _basis(0), sensitive=True),
        _record("GRV-HIDDEN", _basis(0), identity_hiding=True),
        _record("GRV-OTHER-TALUKA", _basis(0), taluka="Kinwat"),
        _record("GRV-OTHER-MODEL", _basis(0), model_version=OTHER_SHA),
        _record("GRV-VALID", _mix(0.8, 0.6), taluka="Hadgaon"),
    ]
    results = search_dense_local(
        query_embedding=query,
        records=records,
        model_version=PINNED_SHA,
        taluka="Hadgaon",
        top_k=1,
    )
    assert [r.grievance_id for r in results] == ["GRV-VALID"]


def test_min_similarity_returns_empty_on_weak_matches():
    results = search_dense_local(
        query_embedding=_basis(0),
        records=[_record("GRV-UNRELATED", _basis(1))],
        model_version=PINNED_SHA,
        min_similarity=0.5,
    )
    assert results == []


@pytest.mark.parametrize(
    "privacy_override",
    [
        {"drop": "sensitive"},
        {"drop": "identity_hiding"},
        {"sensitive": None},
        {"identity_hiding": None},
        {"sensitive": "false"},
        {"identity_hiding": "false"},
        {"sensitive": 0},
        {"identity_hiding": 0},
    ],
)
def test_missing_or_non_boolean_privacy_flags_fail_closed(privacy_override: dict):
    bad = _record("GRV-UNKNOWN-PRIVACY", _basis(0))
    if "drop" in privacy_override:
        bad.pop(privacy_override["drop"])
    else:
        bad.update(privacy_override)

    safe = _record("GRV-SAFE", _mix(0.8, 0.6))
    results = search_dense_local(
        query_embedding=_basis(0),
        records=[bad, safe],
        model_version=PINNED_SHA,
        top_k=5,
        include_sensitive=False,
    )
    assert [r.grievance_id for r in results] == ["GRV-SAFE"]


@dataclass(frozen=True)
class _FakeSearchItem:
    grievance_id: str
    category_id: str
    department_id: str
    taluka: str
    cosine_distance: float
    similarity_score: float
    evidence_reference: str


@dataclass(frozen=True)
class _FakeSearchResponse:
    items: tuple[_FakeSearchItem, ...]


class _FakeService:
    def __init__(self, items):
        self._items = items
        self.last_kwargs = None

    def search_similar_cases(self, **kwargs):
        self.last_kwargs = kwargs
        return _FakeSearchResponse(items=tuple(self._items))


def test_search_dense_db_forwards_scope_and_orders_by_distance():
    service = _FakeService([
        _FakeSearchItem("GRV-FAR", "C025", "D015", "Hadgaon", 0.6, 0.4, "history:GRV-FAR"),
        _FakeSearchItem("GRV-NEAR", "C025", "D015", "Hadgaon", 0.1, 0.9, "history:GRV-NEAR"),
    ])
    results = search_dense_db(
        service=service,
        query_embedding=_basis(0),
        model_version=PINNED_SHA,
        category_id="C025",
        taluka="Hadgaon",
        top_k=3,
        min_similarity=0.3,
    )
    assert [r.grievance_id for r in results] == ["GRV-NEAR", "GRV-FAR"]
    assert service.last_kwargs["category_id"] == "C025"
    assert service.last_kwargs["taluka"] == "Hadgaon"
    assert service.last_kwargs["top_k"] == 3
    assert service.last_kwargs["completed_only"] is True
