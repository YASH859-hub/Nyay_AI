"""Internal Streamable HTTP & REST MCP read-only server (FIX-01 / FIX-03 / FIX-07).

Exposes:
- ``GET /health`` — process liveness
- ``GET /ready`` — actual JWT & dependency readiness
- ``GET /mcp/tools`` — 14 read-only tool descriptors with input schemas
- ``POST /mcp/call`` — REST compatibility endpoint (uses module-level ``ToolCallPayload``)
- ``POST /mcp`` — Standard MCP JSON-RPC 2.0 Streamable HTTP endpoint (``initialize``,
  ``tools/list``, ``tools/call``) delegating to the exact same authorization & dispatch path.
"""
from __future__ import annotations

import datetime
import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from mcp_server.auth import CallerScope, ScopeDeniedError, verify_caller_scope_jwt
from mcp_server.schemas import (
    HealthResponse,
    JsonRpcRequest,
    McpErrorDetail,
    McpToolResponse,
    ReadinessResponse,
    ToolCallPayload,
)
from mcp_server.tools import (
    category_tools,
    department_tools,
    grievance_tools,
    incident_tools,
    retrieval_tools,
    sla_tools,
)

MCP_PROTOCOL_VERSION = "2025-03-26"
_DEFAULT_CITIZEN_ALLOWED_TOOLS = frozenset({
    "get_categories",
    "list_talukas",
    "get_department",
    "get_category_policy",
    "get_sla_policy",
    "get_case_timeline",
    "get_resolution_proposal",
    "get_grievance_status",
})


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    consumers: tuple[str, ...]
    read_only: bool = True
    input_schema: dict[str, Any] = field(default_factory=lambda: {"type": "object", "properties": {}})


TOOL_SPECS: tuple[ToolSpec, ...] = (
    ToolSpec("get_categories", "List grievance categories and defaults.", ("A01",)),
    ToolSpec("list_talukas", "List district taluka names.", ("A01",)),
    ToolSpec(
        "get_department",
        "Fetch department name/scope without contact fields.",
        ("A01",),
        input_schema={"type": "object", "properties": {"department_id": {"type": "string"}}, "required": ["department_id"]},
    ),
    ToolSpec(
        "get_category_policy",
        "Read current master policy flags and SLA.",
        ("A01", "A02"),
        input_schema={"type": "object", "properties": {"category_id": {"type": "string"}}, "required": ["category_id"]},
    ),
    ToolSpec(
        "semantic_search",
        "Scoped historical vector search (completed_only=true).",
        ("A03",),
        input_schema={
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "locale": {"type": "string"},
                "category_id": {"type": "string"},
                "taluka": {"type": "string"},
                "k": {"type": "integer", "minimum": 1, "maximum": 15},
            },
            "required": ["query"],
        },
    ),
    ToolSpec(
        "lexical_search",
        "Scoped multilingual BM25 lexical search.",
        ("A03",),
        input_schema={
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "category_id": {"type": "string"},
                "taluka": {"type": "string"},
                "k": {"type": "integer", "minimum": 1, "maximum": 15},
            },
            "required": ["query"],
        },
    ),
    ToolSpec(
        "get_historical_case",
        "Fetch one authorized completed redacted history record.",
        ("A03",),
        input_schema={"type": "object", "properties": {"history_id": {"type": "string"}}, "required": ["history_id"]},
    ),
    ToolSpec(
        "search_active_cases",
        "Scoped active grievance search (directional 14-day UTC window).",
        ("A04",),
        input_schema={
            "type": "object",
            "properties": {
                "category_id": {"type": "string"},
                "taluka": {"type": "string"},
                "days_window": {"type": "integer", "minimum": 0, "maximum": 90},
                "k": {"type": "integer", "minimum": 1, "maximum": 15},
            },
        },
    ),
    ToolSpec(
        "get_incident_candidates",
        "Reviewable active incident candidates.",
        ("A04",),
        input_schema={
            "type": "object",
            "properties": {
                "grievance_id": {"type": "string"},
                "days_window": {"type": "integer", "minimum": 0, "maximum": 90},
            },
            "required": ["grievance_id"],
        },
    ),
    ToolSpec(
        "get_open_grievances",
        "Jurisdiction-scoped open grievances list.",
        ("A05",),
        input_schema={
            "type": "object",
            "properties": {
                "department_id": {"type": "string"},
                "taluka": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
            },
        },
    ),
    ToolSpec(
        "get_sla_policy",
        "Read category SLA policy.",
        ("A05",),
        input_schema={"type": "object", "properties": {"category_id": {"type": "string"}}, "required": ["category_id"]},
    ),
    ToolSpec(
        "get_case_timeline",
        "Read CitizenTimelineEvent-aligned sanitized case timeline.",
        ("A05", "A06"),
        input_schema={"type": "object", "properties": {"grievance_id": {"type": "string"}}, "required": ["grievance_id"]},
    ),
    ToolSpec(
        "get_resolution_proposal",
        "Read CitizenResolutionCycleItem-aligned proposal.",
        ("A06",),
        input_schema={"type": "object", "properties": {"grievance_id": {"type": "string"}}, "required": ["grievance_id"]},
    ),
    ToolSpec(
        "get_grievance_status",
        "Read authorized grievance status.",
        ("A01", "A06"),
        input_schema={"type": "object", "properties": {"grievance_id": {"type": "string"}}, "required": ["grievance_id"]},
    ),
)

_HTTP_STATUS_BY_CODE = {
    "SCOPE_DENIED": 403,
    "AUTH_REQUIRED": 401,
    "NOT_FOUND": 404,
    "INVALID_ARGUMENTS": 422,
    "TOOL_UNAVAILABLE": 503,
    "DEPENDENCY_UNCONFIGURED": 503,
}


def _default_clock() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def _envelope_error(
    tool_name: str,
    code: str,
    message: str,
    *,
    trace_id: str | None = None,
) -> dict[str, Any]:
    return McpToolResponse(
        tool=tool_name,
        status="error",
        trace_id=trace_id,
        data=None,
        error=McpErrorDetail(code=code, message=message),
    ).model_dump(mode="json")


class McpReadServer:
    """Authorizing dispatcher for the 14 read-only Nyay Saathi MCP tools."""

    def __init__(
        self,
        *,
        jwt_secret: str | None = None,
        categories: Sequence[Mapping[str, Any]] | None = None,
        talukas: Sequence[str] | None = None,
        departments: Sequence[Mapping[str, Any]] | None = None,
        history_records: Sequence[Mapping[str, Any]] | None = None,
        active_records: Sequence[Mapping[str, Any]] | None = None,
        timelines_by_id: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
        proposals_by_id: Mapping[str, Mapping[str, Any]] | None = None,
        embedder: Any = None,
        embedding_service: Any = None,
        clock_fn: Callable[[], datetime.datetime] = _default_clock,
        configured: bool = True,
    ) -> None:
        self._jwt_secret = jwt_secret.strip() if isinstance(jwt_secret, str) and jwt_secret.strip() else None
        self._configured = configured
        self._clock_fn = clock_fn
        self._categories = list(categories or ())
        self._categories_by_id = {c["category_id"]: c for c in self._categories}
        self._talukas = list(talukas or ())
        self._departments_by_id = {d["department_id"]: d for d in (departments or ())}
        self._history_records = list(history_records or ())
        self._history_by_id = {r["grievance_id"]: r for r in self._history_records}
        self._active_records = list(active_records or ())
        self._grievances_by_id = {
            str(r.get("grievance_id") or r.get("id")): r for r in self._active_records
        }
        self._timelines_by_id = dict(timelines_by_id or {})
        self._proposals_by_id = dict(proposals_by_id or {})
        self._embedder = embedder
        self._embedding_service = embedding_service
        self._specs_by_name = {spec.name: spec for spec in TOOL_SPECS}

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
            "search_active_cases": lambda s, a: incident_tools.search_active_cases(
                s, a, active_records=self._active_records, clock_fn=self._clock_fn
            ),
            "get_incident_candidates": lambda s, a: incident_tools.get_incident_candidates(
                s, a, active_records=self._active_records
            ),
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

    def readiness(self) -> dict[str, Any]:
        missing: list[str] = []
        jwt_ok = self._jwt_secret is not None and len(self._jwt_secret) >= 16
        if not jwt_ok:
            missing.append("MCP_JWT_SECRET")
        if not self._configured:
            missing.append("data_adapters")
        ready = jwt_ok and self._configured
        return ReadinessResponse(
            status="ready" if ready else "not_ready",
            jwt_configured=jwt_ok,
            adapters_ready=self._configured,
            missing_dependencies=missing,
        ).model_dump(mode="json")

    def list_tools(self) -> list[dict[str, Any]]:
        return [
            {
                "name": spec.name,
                "description": spec.description,
                "consumers": list(spec.consumers),
                "read_only": spec.read_only,
                "inputSchema": spec.input_schema,
                "annotations": {"readOnlyHint": True},
            }
            for spec in TOOL_SPECS
        ]

    def _authorize_tool(self, scope: CallerScope, spec: ToolSpec) -> None:
        # Agent-consumer restriction applies to EVERY role when agent_id is present (FIX-03).
        if scope.role == "SYSTEM_AGENT":
            if not scope.agent_id or scope.agent_id not in spec.consumers:
                raise ScopeDeniedError("SYSTEM_AGENT is not authorized for this tool.")
        elif scope.agent_id is not None and scope.agent_id not in spec.consumers:
            raise ScopeDeniedError("Agent consumer is not authorized for this tool.")

        # Citizen role may only access approved citizen-safe tools.
        if scope.role == "CITIZEN" and spec.name not in _DEFAULT_CITIZEN_ALLOWED_TOOLS:
            raise ScopeDeniedError("Citizens are not authorized to invoke this tool.")

    def call_tool_with_status(
        self,
        tool_name: str,
        arguments: Mapping[str, Any] | None = None,
        *,
        auth_token: str | None = None,
    ) -> tuple[int, dict[str, Any]]:
        if not self._jwt_secret or len(self._jwt_secret) < 16:
            return 503, _envelope_error(
                tool_name, "DEPENDENCY_UNCONFIGURED", "MCP signing secret is not configured."
            )

        try:
            scope = verify_caller_scope_jwt(auth_token, secret=self._jwt_secret)
        except ScopeDeniedError as exc:
            return exc.http_status, _envelope_error(tool_name, exc.error_code, str(exc))

        if not self._configured:
            return 503, _envelope_error(
                tool_name,
                "DEPENDENCY_UNCONFIGURED",
                "MCP data adapters are not configured.",
                trace_id=scope.trace_id,
            )

        handler = self._handlers.get(tool_name)
        spec = self._specs_by_name.get(tool_name)
        if handler is None or spec is None:
            return 404, _envelope_error(
                tool_name,
                "NOT_FOUND",
                "Unknown or unsupported MCP tool.",
                trace_id=scope.trace_id,
            )

        try:
            self._authorize_tool(scope, spec)
            result = handler(scope, arguments or {})
        except ScopeDeniedError as exc:
            return exc.http_status, _envelope_error(
                tool_name, exc.error_code, str(exc), trace_id=scope.trace_id
            )
        except ValueError as exc:
            return 422, _envelope_error(
                tool_name, "INVALID_ARGUMENTS", str(exc), trace_id=scope.trace_id
            )
        except LookupError as exc:
            return 404, _envelope_error(
                tool_name, "NOT_FOUND", str(exc), trace_id=scope.trace_id
            )
        except Exception:
            return 503, _envelope_error(
                tool_name,
                "TOOL_UNAVAILABLE",
                "MCP tool is temporarily unavailable.",
                trace_id=scope.trace_id,
            )

        # FIX-07: Legacy dict error converted into strict envelope; business status stays in data.
        if isinstance(result, Mapping) and result.get("status") == "error":
            err_code = str(result.get("error_code") or "TOOL_UNAVAILABLE")
            err_msg = str(result.get("message") or "Tool request failed.")
            return _HTTP_STATUS_BY_CODE.get(err_code, 503), _envelope_error(
                tool_name, err_code, err_msg, trace_id=scope.trace_id
            )

        envelope = McpToolResponse(
            tool=tool_name,
            status="ok",
            trace_id=scope.trace_id,
            data=dict(result),
            error=None,
        ).model_dump(mode="json")
        return 200, envelope

    def call_tool(
        self,
        tool_name: str,
        arguments: Mapping[str, Any] | None = None,
        *,
        auth_token: str | None = None,
    ) -> dict[str, Any]:
        _, payload = self.call_tool_with_status(tool_name, arguments, auth_token=auth_token)
        return payload


def create_mcp_http_app(server: McpReadServer | None = None):
    """Create the FastAPI ASGI application for REST + MCP JSON-RPC Streamable HTTP."""
    from fastapi import FastAPI, Header
    from fastapi.responses import JSONResponse

    active_server = server or McpReadServer(
        jwt_secret=os.getenv("MCP_JWT_SECRET"),
        configured=False,
    )

    mcp_app = FastAPI(
        title="Nyay Saathi • Scoped Read-Only MCP Server",
        version="0.2.0",
        description="Internal read-only MCP endpoint requiring short-lived server-signed JWTs.",
    )

    @mcp_app.get("/health", response_model=HealthResponse)
    def health():
        return HealthResponse(status="ok", tool_count=len(TOOL_SPECS), read_only=True)

    @mcp_app.get("/ready", response_model=ReadinessResponse)
    def ready():
        state = active_server.readiness()
        status_code = 200 if state["status"] == "ready" else 503
        return JSONResponse(status_code=status_code, content=state)

    @mcp_app.get("/mcp/tools")
    def list_tools():
        return {"tools": active_server.list_tools()}

    @mcp_app.post("/mcp/call", response_model=McpToolResponse)
    def call_tool(
        payload: ToolCallPayload,
        authorization: str | None = Header(default=None),
    ):
        http_status, body = active_server.call_tool_with_status(
            payload.tool,
            payload.arguments,
            auth_token=authorization,
        )
        return JSONResponse(status_code=http_status, content=body)

    @mcp_app.post("/mcp")
    def mcp_jsonrpc(
        rpc: JsonRpcRequest,
        authorization: str | None = Header(default=None),
    ):
        """Standard MCP JSON-RPC 2.0 endpoint delegating to the same auth/dispatch path."""
        if rpc.method == "initialize":
            return {
                "jsonrpc": "2.0",
                "id": rpc.id,
                "result": {
                    "protocolVersion": MCP_PROTOCOL_VERSION,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": "nyay-saathi-mcp", "version": "0.2.0"},
                },
            }
        if rpc.method == "tools/list":
            return {
                "jsonrpc": "2.0",
                "id": rpc.id,
                "result": {"tools": active_server.list_tools()},
            }
        if rpc.method == "tools/call":
            tool_name = rpc.params.get("name")
            arguments = rpc.params.get("arguments") or {}
            if not isinstance(tool_name, str) or not tool_name.strip() or not isinstance(arguments, dict):
                return JSONResponse(
                    status_code=422,
                    content={
                        "jsonrpc": "2.0",
                        "id": rpc.id,
                        "error": {"code": -32602, "message": "Invalid tools/call params."},
                    },
                )
            http_status, body = active_server.call_tool_with_status(
                tool_name.strip(),
                arguments,
                auth_token=authorization,
            )
            if body["status"] == "error":
                return JSONResponse(
                    status_code=http_status,
                    content={
                        "jsonrpc": "2.0",
                        "id": rpc.id,
                        "result": {"isError": True, "structuredContent": body},
                    },
                )
            return {
                "jsonrpc": "2.0",
                "id": rpc.id,
                "result": {"isError": False, "structuredContent": body},
            }
        return JSONResponse(
            status_code=404,
            content={
                "jsonrpc": "2.0",
                "id": rpc.id,
                "error": {"code": -32601, "message": f"Method not found: {rpc.method}"},
            },
        )

    return mcp_app


try:
    app = create_mcp_http_app()
except ImportError:  # pragma: no cover - stdlib-only usage without FastAPI
    app = None
