"""Local Ollama (Qwen) structured JSON client using httpx."""

from __future__ import annotations

import json
import re
from typing import TypeVar

import httpx
from pydantic import BaseModel, ValidationError

from ...core.config import Settings
from .base import LLMOutputValidationError, LLMUnavailableError

TModel = TypeVar("TModel", bound=BaseModel)

_THINK_BLOCK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_JSON_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


def _extract_json_object(raw_content: str) -> str:
    """Strip Qwen thinking tags or Markdown code fences around a JSON response."""
    cleaned = _THINK_BLOCK_RE.sub("", raw_content).strip()
    cleaned = _JSON_FENCE_RE.sub("", cleaned).strip()
    if cleaned.startswith("{") and cleaned.endswith("}"):
        return cleaned
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end > start:
        return cleaned[start : end + 1]
    return cleaned


class OllamaQwenClient:
    """Structured JSON client targeting local or private Ollama `/api/chat`."""

    def __init__(
        self,
        *,
        base_url: str = "http://127.0.0.1:11434",
        model: str = "qwen3:8b",
        timeout_seconds: float = 30.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._model = model.strip()
        self._timeout_seconds = float(timeout_seconds)
        self._transport = transport

    @property
    def model_name(self) -> str:
        return self._model

    def extract_structured(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        schema: type[TModel],
    ) -> TModel:
        payload = {
            "model": self._model,
            "stream": False,
            "think": False,
            "format": schema.model_json_schema(),
            "options": {
                "temperature": 0,
            },
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        try:
            with httpx.Client(
                base_url=self._base_url,
                timeout=self._timeout_seconds,
                transport=self._transport,
            ) as client:
                response = client.post("/api/chat", json=payload)
        except httpx.HTTPError as exc:
            raise LLMUnavailableError("Local LLM service is unreachable.") from exc

        if response.status_code >= 500:
            raise LLMUnavailableError(
                f"Local LLM service returned server error HTTP {response.status_code}."
            )
        if response.status_code >= 400:
            raise LLMOutputValidationError(
                f"Local LLM rejected extraction request (HTTP {response.status_code})."
            )

        try:
            body = response.json()
            raw_text = body["message"]["content"]
            if not isinstance(raw_text, str) or not raw_text.strip():
                raise ValueError("Empty LLM message content.")
            json_text = _extract_json_object(raw_text)
            return schema.model_validate_json(json_text)
        except (ValueError, KeyError, TypeError, json.JSONDecodeError, ValidationError) as exc:
            raise LLMOutputValidationError(
                "Local LLM response failed strict JSON schema validation."
            ) from exc


class DisabledLLMClient:
    """Explicitly disabled LLM client triggering safe offline fallback."""

    def __init__(self, reason: str = "llm_provider_disabled") -> None:
        self._reason = reason

    @property
    def model_name(self) -> str:
        return "disabled"

    def extract_structured(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        schema: type[TModel],
    ) -> TModel:
        raise LLMUnavailableError(f"Structured LLM disabled ({self._reason}).")


def build_llm_client(
    settings: Settings,
    *,
    transport: httpx.BaseTransport | None = None,
) -> OllamaQwenClient | DisabledLLMClient:
    if settings.llm_provider == "disabled":
        return DisabledLLMClient()
    return OllamaQwenClient(
        base_url=settings.ollama_base_url,
        model=settings.ollama_model,
        timeout_seconds=settings.ollama_timeout_seconds,
        transport=transport,
    )
