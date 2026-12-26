"""Optional cross-encoder reranker with lazy loading and safe fallback (D10 / T25).

Default model: ``cross-encoder/mmarco-mMiniLMv2-L12-H384-v1``.
No heavy ML packages are imported at module load time (CI-safe).
"""
from __future__ import annotations

import math
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

DEFAULT_RERANKER_MODEL = "cross-encoder/mmarco-mMiniLMv2-L12-H384-v1"
DEFAULT_RERANK_TOP_N = 10

ScorerFn = Callable[[list[tuple[str, str]]], Sequence[float]]


@dataclass(frozen=True)
class RerankResult:
    """Pair of original candidate identifier and raw cross-encoder logit/score."""

    grievance_id: str
    score: float


class CrossEncoderReranker:
    """Lazily loaded, thread-safe cross-encoder reranker."""

    def __init__(
        self,
        *,
        model_name: str = DEFAULT_RERANKER_MODEL,
        device: str = "cpu",
        scorer_fn: ScorerFn | None = None,
    ) -> None:
        self.model_name = model_name
        self.device = device
        self._scorer_fn = scorer_fn
        self._model: Any = None
        self._lock = threading.Lock()

    def _ensure_loaded(self) -> None:
        if self._scorer_fn is not None or self._model is not None:
            return
        with self._lock:
            if self._model is not None:
                return
            from sentence_transformers import CrossEncoder

            self._model = CrossEncoder(self.model_name, device=self.device)

    def score_pairs(self, pairs: Sequence[tuple[str, str]]) -> list[float]:
        """Score ``(query, passage_text)`` pairs returning finite floats."""
        if not pairs:
            return []
        self._ensure_loaded()
        pair_list = [(str(q), str(d)) for q, d in pairs]
        if self._scorer_fn is not None:
            raw_scores = self._scorer_fn(pair_list)
        else:
            raw_scores = self._model.predict(pair_list, show_progress_bar=False)
        if len(raw_scores) != len(pair_list):
            raise ValueError("Reranker returned a different number of scores than input pairs.")
        scores: list[float] = []
        for val in raw_scores:
            fval = float(val)
            if not math.isfinite(fval):
                raise ValueError("Reranker returned a non-finite score.")
            scores.append(fval)
        return scores
