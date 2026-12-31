"""Local Ollama (Qwen) structured JSON client using httpx."""

from __future__ import annotations

import json
import re
import threading
import time
from typing import TypeVar

import httpx
from pydantic import BaseModel, ValidationError

from ...core.config import Settings
from ..observability.base import ModelGenerationMetrics
from .base import LLMOutputValidationError, LLMUnavailableError, StructuredLLMClient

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
        self._metrics_local = threading.local()

    @property
    def model_name(self) -> str:
        return self._model

    def consume_last_metrics(self) -> ModelGenerationMetrics | None:
        """Return and clear the genuine metrics observed on the last call in this thread."""
        metrics = getattr(self._metrics_local, "last_metrics", None)
        self._metrics_local.last_metrics = None
        return metrics

    def extract_structured(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        schema: type[TModel],
    ) -> TModel:
        started = time.monotonic()
        self._metrics_local.last_metrics = None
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
            elapsed_ms = max(0, int((time.monotonic() - started) * 1000))
            self._metrics_local.last_metrics = ModelGenerationMetrics(
                model_name=self._model,
                duration_ms=elapsed_ms,
                input_token_count=None,
                output_token_count=None,
                fallback_used=True,
                reason_code="OLLAMA_UNREACHABLE",
            )
            raise LLMUnavailableError("Local LLM service is unreachable.") from exc

        elapsed_ms = max(0, int((time.monotonic() - started) * 1000))
        if response.status_code >= 500:
            self._metrics_local.last_metrics = ModelGenerationMetrics(
                model_name=self._model,
                duration_ms=elapsed_ms,
                input_token_count=None,
                output_token_count=None,
                fallback_used=True,
                reason_code=f"OLLAMA_HTTP_{response.status_code}",
            )
            raise LLMUnavailableError(
                f"Local LLM service returned server error HTTP {response.status_code}."
            )
        if response.status_code >= 400:
            self._metrics_local.last_metrics = ModelGenerationMetrics(
                model_name=self._model,
                duration_ms=elapsed_ms,
                input_token_count=None,
                output_token_count=None,
                fallback_used=True,
                reason_code=f"OLLAMA_HTTP_{response.status_code}",
            )
            raise LLMOutputValidationError(
                f"Local LLM rejected extraction request (HTTP {response.status_code})."
            )

        try:
            body = response.json()
            raw_in = body.get("prompt_eval_count") if isinstance(body, dict) else None
            raw_out = body.get("eval_count") if isinstance(body, dict) else None
            in_tok = (
                raw_in
                if isinstance(raw_in, int) and not isinstance(raw_in, bool) and raw_in >= 0
                else None
            )
            out_tok = (
                raw_out
                if isinstance(raw_out, int) and not isinstance(raw_out, bool) and raw_out >= 0
                else None
            )
            observed_model = (
                str(body.get("model")).strip()
                if isinstance(body, dict) and isinstance(body.get("model"), str) and body.get("model").strip()
                else self._model
            )
            raw_text = body["message"]["content"]
            if not isinstance(raw_text, str) or not raw_text.strip():
                raise ValueError("Empty LLM message content.")
            json_text = _extract_json_object(raw_text)
            parsed = schema.model_validate_json(json_text)
            self._metrics_local.last_metrics = ModelGenerationMetrics(
                model_name=observed_model,
                duration_ms=elapsed_ms,
                input_token_count=in_tok,
                output_token_count=out_tok,
                fallback_used=False,
                reason_code=None,
            )
            return parsed
        except (ValueError, KeyError, TypeError, json.JSONDecodeError, ValidationError) as exc:
            self._metrics_local.last_metrics = ModelGenerationMetrics(
                model_name=self._model,
                duration_ms=elapsed_ms,
                input_token_count=None,
                output_token_count=None,
                fallback_used=True,
                reason_code="OLLAMA_SCHEMA_VALIDATION_FAILED",
            )
            raise LLMOutputValidationError(
                "Local LLM response failed strict JSON schema validation."
            ) from exc


class DisabledLLMClient:
    """Explicitly disabled LLM client triggering safe offline fallback."""

    def __init__(self, reason: str = "llm_provider_disabled") -> None:
        self._reason = reason
        self._metrics_local = threading.local()

    @property
    def model_name(self) -> str:
        return "disabled"

    def consume_last_metrics(self) -> ModelGenerationMetrics | None:
        metrics = getattr(self._metrics_local, "last_metrics", None)
        self._metrics_local.last_metrics = None
        return metrics

    def extract_structured(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        schema: type[TModel],
    ) -> TModel:
        self._metrics_local.last_metrics = ModelGenerationMetrics(
            model_name="disabled",
            duration_ms=0,
            input_token_count=None,
            output_token_count=None,
            fallback_used=True,
            reason_code=self._reason,
        )
        raise LLMUnavailableError(f"Structured LLM disabled ({self._reason}).")


def build_llm_client(
    settings: Settings,
    *,
    transport: httpx.BaseTransport | None = None,
) -> StructuredLLMClient:
    if settings.llm_provider == "disabled":
        return DisabledLLMClient()
    if settings.llm_provider == "gemini":
        from .gemini import GeminiStructuredClient

        raw_key = (
            settings.gemini_api_key.get_secret_value().strip()
            if settings.gemini_api_key is not None
            else ""
        )
        if not raw_key:
            return DisabledLLMClient(reason="GEMINI_API_KEY_MISSING")
        return GeminiStructuredClient(
            api_key=raw_key,
            model=settings.gemini_model,
            base_url=settings.gemini_base_url,
            timeout_seconds=settings.gemini_timeout_seconds,
            thinking_budget=settings.gemini_thinking_budget,
            transport=transport,
        )
    return OllamaQwenClient(
        base_url=settings.ollama_base_url,
        model=settings.ollama_model,
        timeout_seconds=settings.ollama_timeout_seconds,
        transport=transport,
    )
