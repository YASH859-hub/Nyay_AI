"""LLM provider protocol and typed exceptions (never logs prompts or secrets)."""

from __future__ import annotations

from typing import Protocol, TypeVar, runtime_checkable

from pydantic import BaseModel

TModel = TypeVar("TModel", bound=BaseModel)


class LLMUnavailableError(RuntimeError):
    """Raised when the configured LLM provider is unavailable or disabled."""


class LLMOutputValidationError(RuntimeError):
    """Raised when an LLM response cannot be parsed into the target schema."""


@runtime_checkable
class StructuredLLMClient(Protocol):
    """Protocol for schema-constrained LLM extraction."""

    @property
    def model_name(self) -> str: ...

    def extract_structured(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        schema: type[TModel],
    ) -> TModel: ...
