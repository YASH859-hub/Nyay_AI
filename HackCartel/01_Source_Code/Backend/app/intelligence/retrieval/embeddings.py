"""Multilingual E5 embedding wrapper aligned with Phase 4A.1 storage contract (D05).

Uses Yash's canonical text formatting, SHA-256 hashing, and vector validation helpers from
``backend.app.schemas.embedding``. Loads ``intfloat/multilingual-e5-base`` lazily once per
worker and always returns L2-normalized 768-dimensional vectors.
"""
from __future__ import annotations

import math
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from backend.app.schemas.embedding import (
    DEFAULT_EMBEDDING_DIMENSION,
    DEFAULT_EMBEDDING_MODEL,
    DEFAULT_PREPROCESSING_VERSION,
    build_canonical_passage,
    compute_content_hash,
    format_query_input,
    sanitize_grievance_text,
    validate_embedding_vector,
)

DISALLOWED_MODEL_VERSIONS = frozenset({"latest", "default", "main", "master", "v1"})

EncoderFn = Callable[[list[str], int], Sequence[Sequence[float]]]


@dataclass(frozen=True)
class EncodedPassage:
    """Validated document embedding ready for ``EmbeddingCreate``."""

    canonical_passage: str
    content_hash: str
    vector: tuple[float, ...]
    embedding_model: str
    model_version: str
    preprocessing_version: str


def validate_model_version(version: str) -> str:
    """Require an explicit immutable model revision (never a mutable tag)."""
    if not isinstance(version, str):
        raise ValueError("model_version must be a string.")
    stripped = version.strip()
    if not stripped or stripped.lower() in DISALLOWED_MODEL_VERSIONS:
        raise ValueError(
            f"model_version must be an immutable revision identifier, got {version!r}."
        )
    return stripped


def cosine_similarity(vec_a: Sequence[float], vec_b: Sequence[float]) -> float:
    """Compute cosine similarity between two equal-length finite vectors."""
    if len(vec_a) != len(vec_b) or not vec_a:
        raise ValueError("Vectors must be non-empty and have equal length.")
    dot = sum(a * b for a, b in zip(vec_a, vec_b))
    norm_a = math.sqrt(sum(a * a for a in vec_a))
    norm_b = math.sqrt(sum(b * b for b in vec_b))
    if norm_a <= 0.0 or norm_b <= 0.0:
        raise ValueError("Vectors must have non-zero norm.")
    return dot / (norm_a * norm_b)


def _resolve_model_revision(model: Any, requested_revision: str | None) -> str:
    """Extract an immutable revision identifier from a loaded SentenceTransformer model."""
    if requested_revision:
        return validate_model_version(requested_revision)

    # Try locating HuggingFace snapshot commit SHA from the cached config path.
    first_module = model._first_module() if hasattr(model, "_first_module") else None
    auto_model = getattr(first_module, "auto_model", None)
    name_or_path = getattr(getattr(auto_model, "config", None), "_name_or_path", None)
    if name_or_path:
        path = Path(name_or_path)
        if path.parent.name == "snapshots" and path.name:
            return validate_model_version(path.name)

    raise ValueError(
        "Could not determine an immutable HuggingFace commit SHA for model_version. "
        "Pass revision=<pinned-commit-sha> explicitly."
    )


class E5Embedder:
    """Thread-safe, lazily loaded wrapper for ``intfloat/multilingual-e5-base``."""

    def __init__(
        self,
        *,
        model_name: str = DEFAULT_EMBEDDING_MODEL,
        revision: str | None = None,
        preprocessing_version: str = DEFAULT_PREPROCESSING_VERSION,
        expected_dimension: int = DEFAULT_EMBEDDING_DIMENSION,
        device: str = "cpu",
        encoder_fn: EncoderFn | None = None,
    ) -> None:
        self.model_name = model_name
        self.requested_revision = validate_model_version(revision) if revision is not None else None
        self.preprocessing_version = preprocessing_version
        self.expected_dimension = expected_dimension
        self.device = device
        self._encoder_fn = encoder_fn
        self._model: Any = None
        self._resolved_version: str | None = self.requested_revision
        self._lock = threading.Lock()

    @property
    def model_version(self) -> str:
        if self._resolved_version is None:
            self._ensure_loaded()
        assert self._resolved_version is not None
        return self._resolved_version

    def _ensure_loaded(self) -> None:
        if self._encoder_fn is not None:
            if self._resolved_version is None:
                raise ValueError("Injected encoder_fn requires an explicit immutable revision.")
            return
        if self._model is not None:
            return
        with self._lock:
            if self._model is not None:
                return
            from sentence_transformers import SentenceTransformer

            kwargs: dict[str, Any] = {"device": self.device}
            if self.requested_revision is not None:
                kwargs["revision"] = self.requested_revision
            model = SentenceTransformer(self.model_name, **kwargs)
            self._resolved_version = _resolve_model_revision(model, self.requested_revision)
            self._model = model

    def _encode_raw(self, texts: list[str], batch_size: int) -> list[tuple[float, ...]]:
        if not texts:
            return []
        self._ensure_loaded()
        if self._encoder_fn is not None:
            raw_vectors = self._encoder_fn(texts, batch_size)
        else:
            raw_vectors = self._model.encode(
                texts,
                batch_size=batch_size,
                normalize_embeddings=True,
                show_progress_bar=False,
            )
        if len(raw_vectors) != len(texts):
            raise ValueError("Encoder returned a different number of vectors than inputs.")

        validated: list[tuple[float, ...]] = []
        for raw in raw_vectors:
            values = raw.tolist() if hasattr(raw, "tolist") else list(raw)
            validated.append(
                validate_embedding_vector(
                    values,
                    expected_dimension=self.expected_dimension,
                    require_normalized=True,
                )
            )
        return validated

    def embed_passage(self, raw_text: str, *, sanitize: bool = True) -> EncodedPassage:
        """Format, hash, encode, and validate a single historical passage."""
        return self.embed_passages([raw_text], sanitize=sanitize, batch_size=1)[0]

    def embed_passages(
        self,
        raw_texts: Sequence[str],
        *,
        sanitize: bool = True,
        batch_size: int = 32,
    ) -> list[EncodedPassage]:
        """Format, hash, encode, and validate a batch of historical passages."""
        if batch_size < 1:
            raise ValueError("batch_size must be at least 1.")
        if not raw_texts:
            return []
        passages = [
            build_canonical_passage(
                text,
                sanitize=sanitize,
                preprocessing_version=self.preprocessing_version,
            )
            for text in raw_texts
        ]
        hashes = [compute_content_hash(p) for p in passages]
        vectors = self._encode_raw(passages, batch_size=batch_size)
        version = self.model_version
        return [
            EncodedPassage(
                canonical_passage=passage,
                content_hash=digest,
                vector=vec,
                embedding_model=self.model_name,
                model_version=version,
                preprocessing_version=self.preprocessing_version,
            )
            for passage, digest, vec in zip(passages, hashes, vectors)
        ]

    def embed_query(self, raw_query: str, *, sanitize: bool = True) -> tuple[float, ...]:
        """Sanitize, apply ``query: `` prefix, encode, and validate a live query."""
        prepared = sanitize_grievance_text(raw_query) if sanitize else raw_query
        formatted = format_query_input(
            prepared,
            preprocessing_version=self.preprocessing_version,
        )
        return self._encode_raw([formatted], batch_size=1)[0]


_DEFAULT_LOCK = threading.Lock()
_DEFAULT_EMBEDDER: E5Embedder | None = None


def get_default_embedder(*, revision: str | None = None, device: str = "cpu") -> E5Embedder:
    """Return a single shared ``E5Embedder`` instance per worker process."""
    global _DEFAULT_EMBEDDER
    with _DEFAULT_LOCK:
        if _DEFAULT_EMBEDDER is None:
            _DEFAULT_EMBEDDER = E5Embedder(revision=revision, device=device)
        return _DEFAULT_EMBEDDER
