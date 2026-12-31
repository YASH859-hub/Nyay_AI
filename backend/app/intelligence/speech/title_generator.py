"""Deterministic, PII-safe title generation from citizen voice transcripts."""

from __future__ import annotations

import re

from ..orchestration.redaction import redact_text

_SENTENCE_SPLIT_RE = re.compile(r"[.!?\u0964\n]+")
_TRAILING_PUNCT_RE = re.compile(r"[\s,;:\-–—.!?\u0964]+$")
_DEFAULT_MAX_LENGTH = 120


def generate_title_from_transcript(
    transcript: str | None,
    *,
    max_length: int = _DEFAULT_MAX_LENGTH,
) -> str | None:
    """Return a concise, redacted title derived from a transcript, or ``None``.

    Never invents complaint facts and strips spoken PII via ``redact_text``
    before extracting the opening clause. Supports Marathi, Hindi (including
    Devanagari danda ``।``), and English transcripts.
    """
    if not isinstance(transcript, str):
        return None
    if max_length < 1:
        raise ValueError("max_length must be positive.")

    redacted = redact_text(transcript)
    normalized = re.sub(r"\s+", " ", redacted).strip()
    if not normalized:
        return None

    first_clause = _SENTENCE_SPLIT_RE.split(normalized, maxsplit=1)[0].strip()
    candidate = first_clause or normalized
    candidate = _TRAILING_PUNCT_RE.sub("", candidate).strip()
    if not candidate:
        return None

    if len(candidate) > max_length:
        budget = max(1, max_length - 3)
        truncated = candidate[:budget]
        if " " in truncated:
            truncated = truncated.rsplit(" ", 1)[0]
        truncated = _TRAILING_PUNCT_RE.sub("", truncated).strip()
        candidate = f"{truncated}..." if truncated else candidate[:max_length]

    if candidate[0].isascii() and candidate[0].isalpha():
        candidate = candidate[0].upper() + candidate[1:]
    return candidate
