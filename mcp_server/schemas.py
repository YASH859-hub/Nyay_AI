"""Module-level Pydantic v2 schemas for the scoped read-only MCP server (FIX-01 / FIX-07).

All request and response models live at importable module scope so FastAPI/Pydantic
resolve JSON request bodies and generate ``/openapi.json`` reliably.
"""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class ToolCallPayload(BaseModel):
    """Strict REST request body for ``POST /mcp/call`` (no caller_scope allowed)."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    tool: str = Field(min_length=1, max_length=100)
    arguments: dict[str, Any] = Field(default_factory=dict)

    @field_validator("tool")
    @classmethod
    def reject_blank_tool(cls, value: str) -> str:
        if not value or not value.strip():
            raise ValueError("tool name must not be blank.")
        return value.strip()


class McpErrorDetail(BaseModel):
    """Machine-readable sanitized error payload."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    code: str = Field(min_length=1)
    message: str = Field(min_length=1)


class McpToolResponse(BaseModel):
    """Common typed response envelope separating execution status from business status."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    tool: str = Field(min_length=1)
    status: Literal["ok", "error"]
    trace_id: str | None = None
    data: dict[str, Any] | None = None
    error: McpErrorDetail | None = None


class ToolSpecDescriptor(BaseModel):
    """Tool metadata exposed by ``GET /mcp/tools`` and MCP ``tools/list``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    description: str
    consumers: list[str]
    read_only: bool = True
    input_schema: dict[str, Any] = Field(default_factory=dict)


class HealthResponse(BaseModel):
    """Process liveness payload for ``GET /health``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    status: Literal["ok"]
    tool_count: int
    read_only: bool = True


class ReadinessResponse(BaseModel):
    """Runtime readiness payload for ``GET /ready``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    status: Literal["ready", "not_ready"]
    jwt_configured: bool
    adapters_ready: bool
    missing_dependencies: list[str] = Field(default_factory=list)


class JsonRpcRequest(BaseModel):
    """Minimal JSON-RPC 2.0 request envelope for standard MCP ``POST /mcp``."""

    model_config = ConfigDict(extra="forbid")

    jsonrpc: Literal["2.0"] = "2.0"
    id: str | int | None = None
    method: str = Field(min_length=1, max_length=100)
    params: dict[str, Any] = Field(default_factory=dict)
