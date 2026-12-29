"""Google Gemini structured JSON client using httpx (zero extra SDK bloat)."""

from __future__ import annotations

import json
import threading
import time
from typing import TypeVar
from urllib.parse import quote

import httpx
from pydantic import BaseModel, ValidationError

from ..observability.base import ModelGenerationMetrics
from .base import LLMOutputValidationError, LLMUnavailableError
from .ollama import _extract_json_object

TModel = TypeVar("TModel", bound=BaseModel)

_MAX_GEMINI_RESPONSE_BYTES = 262_144


def _non_negative_int_or_none(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


class GeminiStructuredClient:
    """Structured JSON client targeting Google Gemini `v1beta/models/{model}:generateContent`."""

    def __init__(
        self,
        *,
        api_key: str,
        model: str = "gemini-2.5-flash",
        base_url: str = "https://generativelanguage.googleapis.com",
        timeout_seconds: float = 20.0,
        thinking_budget: int | None = 0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        cleaned_key = api_key.strip()
        if not cleaned_key:
            raise ValueError("Gemini API key must not be blank.")
        cleaned_model = model.strip()
        if not cleaned_model or "/" in cleaned_model or any(ch.isspace() for ch in cleaned_model):
            raise ValueError("Gemini model name must be a nonblank model identifier.")
        self._api_key = cleaned_key
        self._model = cleaned_model
        self._base_url = base_url.rstrip("/")
        self._timeout_seconds = float(timeout_seconds)
        self._thinking_budget = thinking_budget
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

        generation_config: dict[str, object] = {
            "temperature": 0,
            "responseMimeType": "application/json",
            "responseJsonSchema": schema.model_json_schema(),
        }
        if self._thinking_budget is not None and "2.5" in self._model:
            generation_config["thinkingConfig"] = {
                "thinkingBudget": int(self._thinking_budget),
            }

        payload = {
            "systemInstruction": {
                "parts": [{"text": system_prompt}],
            },
            "contents": [
                {
                    "role": "user",
                    "parts": [{"text": user_prompt}],
                }
            ],
            "generationConfig": generation_config,
        }
        endpoint = f"/v1beta/models/{quote(self._model, safe='.-_')}:generateContent"
        headers = {
            "x-goog-api-key": self._api_key,
            "Content-Type": "application/json",
        }

        try:
            with httpx.Client(
                base_url=self._base_url,
                timeout=self._timeout_seconds,
                transport=self._transport,
            ) as client:
                response = client.post(endpoint, headers=headers, json=payload)
        except httpx.TimeoutException as exc:
            elapsed_ms = max(0, int((time.monotonic() - started) * 1000))
            self._metrics_local.last_metrics = ModelGenerationMetrics(
                model_name=self._model,
                duration_ms=elapsed_ms,
                input_token_count=None,
                output_token_count=None,
                fallback_used=True,
                reason_code="GEMINI_TIMEOUT",
            )
            raise LLMUnavailableError("Cloud LLM request timed out.") from exc
        except httpx.HTTPError as exc:
            elapsed_ms = max(0, int((time.monotonic() - started) * 1000))
            self._metrics_local.last_metrics = ModelGenerationMetrics(
                model_name=self._model,
                duration_ms=elapsed_ms,
                input_token_count=None,
                output_token_count=None,
                fallback_used=True,
                reason_code="GEMINI_UNREACHABLE",
            )
            raise LLMUnavailableError("Cloud LLM service is unreachable.") from exc

        elapsed_ms = max(0, int((time.monotonic() - started) * 1000))
        if response.status_code == 429:
            self._metrics_local.last_metrics = ModelGenerationMetrics(
                model_name=self._model,
                duration_ms=elapsed_ms,
                input_token_count=None,
                output_token_count=None,
                fallback_used=True,
                reason_code="GEMINI_RATE_LIMITED",
            )
            raise LLMUnavailableError("Cloud LLM rate limit exceeded (HTTP 429).")
        if response.status_code in {401, 403} or response.status_code >= 500:
            self._metrics_local.last_metrics = ModelGenerationMetrics(
                model_name=self._model,
                duration_ms=elapsed_ms,
                input_token_count=None,
                output_token_count=None,
                fallback_used=True,
                reason_code=f"GEMINI_HTTP_{response.status_code}",
            )
            raise LLMUnavailableError(
                f"Cloud LLM service unavailable (HTTP {response.status_code})."
            )
        if response.status_code >= 400:
            self._metrics_local.last_metrics = ModelGenerationMetrics(
                model_name=self._model,
                duration_ms=elapsed_ms,
                input_token_count=None,
                output_token_count=None,
                fallback_used=True,
                reason_code=f"GEMINI_HTTP_{response.status_code}",
            )
            raise LLMOutputValidationError(
                f"Cloud LLM rejected extraction request (HTTP {response.status_code})."
            )

        if len(response.content) > _MAX_GEMINI_RESPONSE_BYTES:
            self._metrics_local.last_metrics = ModelGenerationMetrics(
                model_name=self._model,
                duration_ms=elapsed_ms,
                input_token_count=None,
                output_token_count=None,
                fallback_used=True,
                reason_code="GEMINI_RESPONSE_TOO_LARGE",
            )
            raise LLMOutputValidationError("Cloud LLM response exceeded maximum allowed size.")

        try:
            body = response.json()
            if not isinstance(body, dict):
                raise ValueError("Gemini response root must be a JSON object.")

            usage = body.get("usageMetadata") if isinstance(body.get("usageMetadata"), dict) else {}
            in_tok = _non_negative_int_or_none(usage.get("promptTokenCount"))
            out_tok = _non_negative_int_or_none(usage.get("candidatesTokenCount"))
            raw_version = body.get("modelVersion")
            model_version = (
                raw_version.strip()
                if isinstance(raw_version, str) and raw_version.strip()
                else None
            )

            candidates = body.get("candidates")
            if not isinstance(candidates, list) or not candidates:
                self._metrics_local.last_metrics = ModelGenerationMetrics(
                    model_name=self._model,
                    model_version=model_version,
                    duration_ms=elapsed_ms,
                    input_token_count=in_tok,
                    output_token_count=out_tok,
                    fallback_used=True,
                    reason_code="GEMINI_EMPTY_CANDIDATES",
                )
                raise LLMOutputValidationError("Cloud LLM returned no candidates.")

            first_candidate = candidates[0]
            content = first_candidate.get("content") if isinstance(first_candidate, dict) else None
            parts = content.get("parts") if isinstance(content, dict) else None
            if not isinstance(parts, list) or not parts:
                raise ValueError("Gemini candidate contains no content parts.")

            text_chunks = [
                part["text"]
                for part in parts
                if isinstance(part, dict)
                and part.get("thought") is not True
                and isinstance(part.get("text"), str)
                and part["text"].strip()
            ]
            raw_text = "\n".join(text_chunks).strip()
            if not raw_text:
                raise ValueError("Empty Gemini candidate text.")

            json_text = _extract_json_object(raw_text)
            parsed = schema.model_validate_json(json_text)
            self._metrics_local.last_metrics = ModelGenerationMetrics(
                model_name=self._model,
                model_version=model_version,
                duration_ms=elapsed_ms,
                input_token_count=in_tok,
                output_token_count=out_tok,
                fallback_used=False,
                reason_code=None,
            )
            return parsed
        except LLMOutputValidationError:
            raise
        except (ValueError, KeyError, TypeError, json.JSONDecodeError, ValidationError) as exc:
            self._metrics_local.last_metrics = ModelGenerationMetrics(
                model_name=self._model,
                duration_ms=elapsed_ms,
                input_token_count=None,
                output_token_count=None,
                fallback_used=True,
                reason_code="GEMINI_SCHEMA_VALIDATION_FAILED",
            )
            raise LLMOutputValidationError(
                "Cloud LLM response failed strict JSON schema validation."
            ) from exc
