"""LLM provider interfaces and structured clients (Ollama, Gemini) for Nyay Saathi."""

from .base import LLMOutputValidationError, LLMUnavailableError, StructuredLLMClient
from .gemini import GeminiStructuredClient
from .ollama import DisabledLLMClient, OllamaQwenClient, build_llm_client

__all__ = [
    "DisabledLLMClient",
    "GeminiStructuredClient",
    "LLMOutputValidationError",
    "LLMUnavailableError",
    "OllamaQwenClient",
    "StructuredLLMClient",
    "build_llm_client",
]
