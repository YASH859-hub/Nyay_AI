"""Internal Streamable HTTP MCP read-only server registry (D13 / D17).

Discovers and authorizes all 14 read-only tools. Enforces short-lived server-signed
JWT ``CallerScope`` verification on every single invocation — never exposes SQL,
write tools, or unsigned raw headers.
"""
from __future__ import annotations

import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from mcp_server.auth import CallerScope, ScopeDeniedError, verify_caller_scope_jwt
from mcp_server.tools import (
    category_tools,
    department_tools,
    grievance_tools,
    incident_tools,
    retrieval_tools,
    sla_tools,
)


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    consumers: tuple[str, ...]
    read_only: bool = True


TOOL_SPECS: tuple[ToolSpec, ...] = (
    ToolSpec("get_categories", "List grievance categories and defaults.", ("A01",)),
    ToolSpec("list_talukas", "List district taluka names.", ("A01",)),
    ToolSpec("get_department", "Fetch department name/scope without contact fields.", ("A01",)),
    ToolSpec("get_category_policy", "Read current master policy flags and SLA.", ("A01", "A02")),
    ToolSpec("semantic_search", "Scoped historical vector search (completed_only=true).", ("A03",)),
    ToolSpec("lexical_search", "Scoped multilingual BM25 lexical search.", ("A03",)),
    ToolSpec("get_historical_case", "Fetch one authorized completed redacted history record.", ("A03",)),
    ToolSpec("search_active_cases", "Scoped active grievance search (days_window=14).", ("A04",)),
    ToolSpec("get_incident_candidates", "Reviewable active incident candidates.", ("A04",)),
    ToolSpec("get_open_grievances", "Jurisdiction-scoped open grievances list.", ("A05",)),
    ToolSpec("get_sla_policy", "Read category SLA policy.", ("A05",)),
    ToolSpec("get_case_timeline", "Read CitizenTimelineEvent-aligned case timeline.", ("A05", "A06")),
    ToolSpec("get_resolution_proposal", "Read CitizenResolutionCycleItem-aligned proposal.", ("A06",)),
    ToolSpec("get_grievance_status", "Read authorized grievance status.", ("A01", "A06")),
)


class McpReadServer:
    """Authorizing dispatcher for the 14 read-only Nyay Saathi MCP tools."""

    def __init__(
        self,
        *,
        jwt_secret: str,
        categories: Sequence[Mapping[str, Any]] = (),
        talukas: Sequence[str] = (),
        departments: Sequence[Mapping[str, Any]] = (),
        history_records: Sequence[Mapping[str, Any]] = (),
        active_records: Sequence[Mapping[str, Any]] = (),
        timelines_by_id: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
        proposals_by_id: Mapping[str, Mapping[str, Any]] | None = None,
        embedder: Any = None,
        embedding_service: Any = None,
    ) -> None:
        self._jwt_secret = jwt_secret
        self._categories = list(categories)
        self._categories_by_id = {c["category_id"]: c for c in self._categories}
        self._talukas = list(talukas)
        self._departments_by_id = {d["department_id"]: d for d in departments}
        self._history_records = list(history_records)
        self._history_by_id = {r["grievance_id"]: r for r in self._history_records}
        self._active_records = list(active_records)
        self._grievances_by_id = {
            str(r.get("grievance_id") or r.get("id")): r for r in self._active_records
        }
        self._timelines_by_id = dict(timelines_by_id or {})
        self._proposals_by_id = dict(proposals_by_id or {})
        self._embedder = embedder
        self._embedding_service = embedding_service

        self._handlers: dict[str, Callable[[CallerScope, Mapping[str, Any]], dict[str, Any]]] = {
            "get_categories": lambda s, a: category_tools.get_categories(s, a, categories=self._categories),
            "list_talukas": lambda s, a: category_tools.list_talukas(s, a, talukas=self._talukas),
            "get_department": lambda s, a: department_tools.get_department(s, a, departments_by_id=self._departments_by_id),
            "get_category_policy": lambda s, a: category_tools.get_category_policy(s, a, categories_by_id=self._categories_by_id),
            "semantic_search": lambda s, a: retrieval_tools.semantic_search(
                s, a, embedder=self._embedder, embedding_service=self._embedding_service, records=self._history_records
            ),
            "lexical_search": lambda s, a: retrieval_tools.lexical_search(s, a, records=self._history_records),
            "get_historical_case": lambda s, a: retrieval_tools.get_historical_case(s, a, history_by_id=self._history_by_id),
            "search_active_cases": lambda s, a: incident_tools.search_active_cases(s, a, active_records=self._active_records),
            "get_incident_candidates": lambda s, a: incident_tools.get_incident_candidates(s, a, active_records=self._active_records),
            "get_open_grievances": lambda s, a: grievance_tools.get_open_grievances(s, a, grievances=self._active_records),
            "get_sla_policy": lambda s, a: sla_tools.get_sla_policy(s, a, categories_by_id=self._categories_by_id),
            "get_case_timeline": lambda s, a: grievance_tools.get_case_timeline(
                s, a, grievances_by_id=self._grievances_by_id, timelines_by_id=self._timelines_by_id
            ),
            "get_resolution_proposal": lambda s, a: grievance_tools.get_resolution_proposal(
                s, a, grievances_by_id=self._grievances_by_id, proposals_by_id=self._proposals_by_id
            ),
            "get_grievance_status": lambda s, a: grievance_tools.get_grievance_status(
                s, a, grievances_by_id=self._grievances_by_id
            ),
        }

        self._specs_by_name = {spec.name: spec for spec in TOOL_SPECS}

    def list_tools(self) -> list[dict[str, Any]]:
        return [
            {
                "name": spec.name,
                "description": spec.description,
                "consumers": list(spec.consumers),
                "read_only": spec.read_only,
            }
            for spec in TOOL_SPECS
        ]

    def call_tool(
        self,
        tool_name: str,
        arguments: Mapping[str, Any] | None = None,
        *,
        auth_token: str | None = None,
    ) -> dict[str, Any]:
        # Always verify short-lived server-signed JWT BEFORE tool lookup or execution.
        try:
            scope = verify_caller_scope_jwt(auth_token, secret=self._jwt_secret)
        except ScopeDeniedError as exc:
            return {
                "tool": tool_name,
                "status": "error",
                "error_code": exc.error_code,
                "message": str(exc),
            }

        handler = self._handlers.get(tool_name)
        spec = self._specs_by_name.get(tool_name)
        if handler is None or spec is None:
            return {
                "tool": tool_name,
                "status": "error",
                "error_code": "NOT_FOUND",
                "message": "Unknown or unsupported MCP tool.",
                "trace_id": scope.trace_id,
            }

        # Enforce agent-wise MCP tool permissions (fail closed for SYSTEM_AGENT).
        if scope.role == "SYSTEM_AGENT":
            if not scope.agent_id or scope.agent_id not in spec.consumers:
                return {
                    "tool": tool_name,
                    "status": "error",
                    "error_code": "SCOPE_DENIED",
                    "message": "Agent is not authorized to invoke this MCP tool.",
                    "trace_id": scope.trace_id,
                }

        try:
            result = handler(scope, arguments or {})
        except ScopeDeniedError as exc:
            return {
                "tool": tool_name,
                "status": "error",
                "error_code": exc.error_code,
                "message": str(exc),
                "trace_id": scope.trace_id,
            }
        except Exception:
            return {
                "tool": tool_name,
                "status": "error",
                "error_code": "TOOL_UNAVAILABLE",
                "message": "MCP tool is temporarily unavailable.",
                "trace_id": scope.trace_id,
            }

        if result.get("status") == "error":
            return {"tool": tool_name, "trace_id": scope.trace_id, **result}
        return {"tool": tool_name, "status": "ok", "trace_id": scope.trace_id, **result}


def create_mcp_http_app(server: McpReadServer | None = None):
    """Create the FastAPI ASGI application for the internal scoped MCP server."""
    from fastapi import FastAPI, Header
    from fastapi.responses import JSONResponse
    from pydantic import BaseModel, ConfigDict, Field

    class ToolCallPayload(BaseModel):
        model_config = ConfigDict(extra="forbid")
        tool: str = Field(min_length=1, max_length=100)
        arguments: dict[str, Any] = Field(default_factory=dict)

    active_server = server or McpReadServer(
        jwt_secret=os.getenv("MCP_JWT_SECRET", "unconfigured-placeholder-secret-32chars"),
    )
    jwt_configured = server is not None or bool(os.getenv("MCP_JWT_SECRET", "").strip())

    mcp_app = FastAPI(
        title="Nyay Saathi • Scoped Read-Only MCP Server",
        version="0.1.0",
        description="Internal read-only MCP endpoint requiring short-lived server-signed JWTs.",
    )

    @mcp_app.get("/health")
    def health():
        return {
            "status": "ok",
            "tool_count": len(TOOL_SPECS),
            "read_only": True,
            "jwt_configured": jwt_configured,
        }

    @mcp_app.get("/mcp/tools")
    def list_tools():
        return {"tools": active_server.list_tools()}

    @mcp_app.post("/mcp/call")
    def call_tool(
        payload: ToolCallPayload,
        authorization: str | None = Header(default=None),
    ):
        if not jwt_configured:
            return JSONResponse(
                status_code=403,
                content={
                    "tool": payload.tool,
                    "status": "error",
                    "error_code": "SCOPE_DENIED",
                    "message": "MCP signing secret is not configured.",
                },
            )
        out = active_server.call_tool(
            payload.tool,
            payload.arguments,
            auth_token=authorization,
        )
        if out.get("status") == "error":
            code = out.get("error_code")
            http_status = 403 if code == "SCOPE_DENIED" else (404 if code == "NOT_FOUND" else 503)
            return JSONResponse(status_code=http_status, content=out)
        return out

    return mcp_app


try:
    app = create_mcp_http_app()
except ImportError:  # pragma: no cover - allows stdlib-only usage without FastAPI
    app = None
