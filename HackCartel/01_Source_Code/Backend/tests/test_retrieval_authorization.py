"""FIX-01 regression tests: pre-ranking DB authorization across the full retrieval stack."""
from __future__ import annotations

import datetime
from contextlib import nullcontext
from types import SimpleNamespace

import pytest
from sqlalchemy.dialects import postgresql

from backend.app.intelligence.agents.retrieval import retrieve_similar_grievances
from backend.app.intelligence.retrieval.embeddings import E5Embedder
from backend.app.intelligence.retrieval.grounding import PINNED_E5_BASE_SHA
from backend.app.repositories.embedding import HistoricalEmbeddingRepository
from backend.app.schemas.embedding import (
    DEFAULT_EMBEDDING_DIMENSION,
    DEFAULT_EMBEDDING_MODEL,
    DEFAULT_PREPROCESSING_VERSION,
    EmbeddingSearchRequest,
)
from backend.app.services.embedding import HistoricalEmbeddingService

PINNED_SHA = PINNED_E5_BASE_SHA


def _basis(idx: int = 0) -> list[float]:
    vec = [0.0] * DEFAULT_EMBEDDING_DIMENSION
    vec[idx] = 1.0
    return vec


class _FakeExecuteResult:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return self._rows

    def scalars(self):
        return SimpleNamespace(first=lambda: self._rows[0] if self._rows else None)

    def one_or_none(self):
        return self._rows[0] if self._rows else None


class _RecordingSession:
    """Offline fake SQLAlchemy session that records compiled SQL statements."""

    def __init__(self, history_rows=None, taluka_names=None):
        self.history_rows = list(history_rows or [])
        self.taluka_names = {t.casefold(): t for t in (taluka_names or [])}
        self.statements: list = []
        self.no_autoflush = nullcontext()

    def scalars(self, statement):
        self.statements.append(statement)
        compiled = statement.compile(dialect=postgresql.dialect())
        matches = []
        for val in compiled.params.values():
            if isinstance(val, str) and val.casefold() in self.taluka_names:
                matches.append(SimpleNamespace(name=self.taluka_names[val.casefold()]))
        return SimpleNamespace(all=lambda: matches)

    def execute(self, statement):
        self.statements.append(statement)
        sql = str(statement.compile(dialect=postgresql.dialect()))
        if "app.talukas" in sql:
            params = statement.compile(dialect=postgresql.dialect()).params
            for val in params.values():
                if isinstance(val, str) and val.casefold() in self.taluka_names:
                    canonical = self.taluka_names[val.casefold()]
                    return _FakeExecuteResult([SimpleNamespace(name=canonical)])
            return _FakeExecuteResult([])
        return _FakeExecuteResult(self.history_rows)


def _row(gid: str, dept: str, taluka: str, dist: float):
    return SimpleNamespace(
        grievance_id=gid,
        category_id="C001",
        category="Roads",
        subcategory="Pothole",
        department_id=dept,
        broad_location_taluka=taluka,
        submission_date=datetime.date(2026, 12, 1),
        resolution_date=datetime.date(2026, 12, 3),
        sla_days=7,
        priority="MEDIUM",
        has_resolution_evidence=True,
        cosine_distance=dist,
    )


def test_seven_record_displacement_pushes_auth_before_order_and_limit():
    # Global top 5 are D002..D006; authorized officer only has D001 (ranks 6 and 7).
    session = _RecordingSession(
        history_rows=[
            _row("G6", "D001", "Nanded", 0.08),
            _row("G7", "D001", "Nanded", 0.09),
        ],
        taluka_names=["Nanded", "Hadgaon"],
    )
    service = HistoricalEmbeddingService(HistoricalEmbeddingRepository(session))
    embedder = E5Embedder(revision=PINNED_SHA, encoder_fn=lambda texts, _: [_basis(0)])

    out = retrieve_similar_grievances(
        "Road pothole near school",
        top_k=5,
        allowed_departments=frozenset({"D001"}),
        allowed_talukas=frozenset({"Nanded"}),
        embedder=embedder,
        embedding_service=service,
    )

    assert out["retrieval_available"] is True
    assert [m["reference_id"] for m in out["matches"]] == ["G6", "G7"]

    # Confirm WHERE predicates for both allowlists appear BEFORE ORDER BY and LIMIT.
    search_stmt = session.statements[-1]
    compiled = search_stmt.compile(dialect=postgresql.dialect())
    sql = str(compiled)
    where_idx = sql.index("WHERE")
    order_idx = sql.index("ORDER BY")
    limit_idx = sql.index("LIMIT")
    assert where_idx < order_idx < limit_idx
    assert "department_id IN" in sql[where_idx:order_idx]
    assert "broad_location_taluka IN" in sql[where_idx:order_idx]
    assert ["D001"] in compiled.params.values() or ("D001",) in compiled.params.values()


def test_empty_and_disallowed_scopes_return_zero_without_querying_search():
    session = _RecordingSession(taluka_names=["Nanded", "Hadgaon"])
    repo = HistoricalEmbeddingRepository(session)

    empty_dept = EmbeddingSearchRequest(
        query_embedding=_basis(0),
        model_version=PINNED_SHA,
        allowed_departments=frozenset(),
    )
    assert repo.search_similar_history(empty_dept) == ()
    assert session.statements == []

    empty_taluka = EmbeddingSearchRequest(
        query_embedding=_basis(0),
        model_version=PINNED_SHA,
        allowed_talukas=frozenset(),
    )
    assert repo.search_similar_history(empty_taluka) == ()
    assert session.statements == []

    explicit_disallowed_dept = EmbeddingSearchRequest(
        query_embedding=_basis(0),
        model_version=PINNED_SHA,
        department_id="D099",
        allowed_departments=frozenset({"D001", "D002"}),
    )
    assert repo.search_similar_history(explicit_disallowed_dept) == ()
    assert session.statements == []

    explicit_disallowed_taluka = EmbeddingSearchRequest(
        query_embedding=_basis(0),
        model_version=PINNED_SHA,
        taluka="Hadgaon",
        allowed_talukas=frozenset({"Nanded"}),
    )
    assert repo.search_similar_history(explicit_disallowed_taluka) == ()


def test_invalid_allowlist_entries_fail_closed():
    with pytest.raises(ValueError):
        EmbeddingSearchRequest(
            query_embedding=_basis(0),
            model_version=PINNED_SHA,
            allowed_departments=frozenset({"   "}),
        )
    with pytest.raises(ValueError):
        EmbeddingSearchRequest(
            query_embedding=_basis(0),
            model_version=PINNED_SHA,
            allowed_talukas="Nanded",  # type: ignore[arg-type]
        )


def test_trusted_unrestricted_internal_search_remains_compatible():
    session = _RecordingSession(
        history_rows=[_row("G1", "D002", "Hadgaon", 0.05)],
    )
    repo = HistoricalEmbeddingRepository(session)
    req = EmbeddingSearchRequest(
        query_embedding=_basis(0),
        embedding_model=DEFAULT_EMBEDDING_MODEL,
        model_version=PINNED_SHA,
        preprocessing_version=DEFAULT_PREPROCESSING_VERSION,
        top_k=5,
    )
    results = repo.search_similar_history(req)
    assert [r.grievance_id for r in results] == ["G1"]
    sql = str(session.statements[-1].compile(dialect=postgresql.dialect()))
    assert "department_id IN" not in sql
    assert "broad_location_taluka IN" not in sql
