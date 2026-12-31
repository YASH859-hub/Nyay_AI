"""Lightweight HTTPS Hugging Face Inference API encoder for multilingual-e5-base.

Plugged into Deven's ``E5Embedder(encoder_fn=...)`` so Azure/slim containers can
compute exact 768-dim L2-normalized ``intfloat/multilingual-e5-base`` vectors
without installing PyTorch or ``sentence-transformers``.
"""

from __future__ import annotations

import math
from typing import Sequence

import httpx

from ...schemas.embedding import DEFAULT_EMBEDDING_DIMENSION

_MAX_HF_EMBEDDING_RESPONSE_BYTES = 2_097_152


def _coerce_and_normalize_vector(
    raw_vector: object,
    *,
    expected_dimension: int,
) -> tuple[float, ...]:
    if not isinstance(raw_vector, list) or len(raw_vector) != expected_dimension:
        raise ValueError(
            f"Expected {expected_dimension}-dim embedding vector from Hugging Face API."
        )
    values: list[float] = []
    sq_norm = 0.0
    for item in raw_vector:
        if isinstance(item, bool) or not isinstance(item, (int, float)):
            raise ValueError("Embedding vector contains non-numeric element.")
        num = float(item)
        if not math.isfinite(num):
            raise ValueError("Embedding vector contains non-finite element.")
        values.append(num)
        sq_norm += num * num

    norm = math.sqrt(sq_norm)
    if norm <= 0.0 or not math.isfinite(norm):
        raise ValueError("Embedding vector has zero or non-finite norm.")
    return tuple(v / norm for v in values)


class HuggingFaceE5Encoder:
    """Callable ``EncoderFn`` backed by Hugging Face Inference Router feature-extraction."""

    def __init__(
        self,
        *,
        api_token: str,
        base_url: str = "https://router.huggingface.co/hf-inference/models/intfloat/multilingual-e5-base/pipeline/feature-extraction",
        timeout_seconds: float = 15.0,
        expected_dimension: int = DEFAULT_EMBEDDING_DIMENSION,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        cleaned_token = api_token.strip()
        if not cleaned_token:
            raise ValueError("Hugging Face API token must not be blank.")
        self._api_token = cleaned_token
        self._base_url = base_url.strip()
        self._timeout_seconds = float(timeout_seconds)
        self._expected_dimension = int(expected_dimension)
        self._transport = transport

    def __call__(
        self,
        texts: list[str],
        batch_size: int,
    ) -> Sequence[Sequence[float]]:
        if not texts:
            return []
        effective_batch = max(1, int(batch_size))
        headers = {
            "Authorization": f"Bearer {self._api_token}",
            "Content-Type": "application/json",
        }
        all_vectors: list[tuple[float, ...]] = []
        with httpx.Client(
            timeout=self._timeout_seconds,
            transport=self._transport,
        ) as client:
            for offset in range(0, len(texts), effective_batch):
                chunk = texts[offset : offset + effective_batch]
                try:
                    response = client.post(
                        self._base_url,
                        headers=headers,
                        json={"inputs": chunk},
                    )
                except httpx.TimeoutException as exc:
                    raise TimeoutError("Hugging Face embedding request timed out.") from exc
                except httpx.HTTPError as exc:
                    raise RuntimeError("Hugging Face embedding service is unreachable.") from exc

                if response.status_code != 200:
                    raise RuntimeError(
                        f"Hugging Face embedding service returned HTTP {response.status_code}."
                    )
                if len(response.content) > _MAX_HF_EMBEDDING_RESPONSE_BYTES:
                    raise RuntimeError("Hugging Face embedding response exceeded max size.")

                try:
                    body = response.json()
                except ValueError as exc:
                    raise RuntimeError("Hugging Face embedding response was not valid JSON.") from exc

                if (
                    len(chunk) == 1
                    and isinstance(body, list)
                    and len(body) == self._expected_dimension
                    and body
                    and isinstance(body[0], (int, float))
                    and not isinstance(body[0], bool)
                ):
                    raw_rows: list[object] = [body]
                elif isinstance(body, list) and len(body) == len(chunk):
                    raw_rows = body
                else:
                    raise RuntimeError(
                        "Hugging Face embedding response shape did not match input batch."
                    )

                for raw_row in raw_rows:
                    all_vectors.append(
                        _coerce_and_normalize_vector(
                            raw_row,
                            expected_dimension=self._expected_dimension,
                        )
                    )
        return all_vectors
