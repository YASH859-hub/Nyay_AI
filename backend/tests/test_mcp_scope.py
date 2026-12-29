"""Comprehensive offline regression tests for MCP FIX-01 through FIX-07."""
from __future__ import annotations

import datetime

import pytest
from fastapi.testclient import TestClient

from backend.app.intelligence.retrieval.embeddings import E5Embedder
from backend.app.intelligence.retrieval.grounding import PINNED_E5_BASE_SHA
from backend.app.schemas.embedding import (
    DEFAULT_EMBEDDING_DIMENSION,
    DEFAULT_EMBEDDING_MODEL,
    DEFAULT_PREPROCESSING_VERSION,
)
from mcp_server.auth import CallerScope, mint_caller_scope_jwt
from mcp_server.server import McpReadServer, app as default_app, create_mcp_http_app

SECRET = "test-signing-secret-must-be-at-least-32-chars"
FIXED_NOW = datetime.datetime(2026, 12, 29, 12, 0, tzinfo=datetime.timezone.utc)


def _basis(idx: int = 0) -> list[float]:
    vec = [0.0] * DEFAULT_EMBEDDING_DIMENSION
    vec[idx] = 1.0
    return vec


def _build_server(*, configured: bool = True, secret: str | None = SECRET) -> McpReadServer:
    embedder = E5Embedder(revision=PINNED_E5_BASE_SHA, encoder_fn=lambda texts, _: [_basis(0)])
    return McpReadServer(
        jwt_secret=secret,
        configured=configured,
        clock_fn=lambda: FIXED_NOW,
        categories=[
            {
                "category_id": "C025",
                "category": "PDS",
                "subcategory": "Ration",
                "responsible_department_id": "D015",
                "default_assignee": "Supply Officer",
                "sla_days": 7,
                "sensitive": False,
                "identity_hiding": False,
                "auto_resolution_allowed": False,
                "default_priority": "HIGH",
                "policy_note": "Verify stock.",
            }
        ],
        talukas=["Hadgaon", "Nanded"],
        departments=[
            {
                "department_id": "D015",
                "department_name": "Food & Civil Supplies",
                "service_scope": "Ration",
                "jurisdiction_type": "DISTRICT",
                "contact_email_demo": "demo@example.invalid",
                "mock_webhook_id": "WEBHOOK_SECRET_PLACEHOLDER",
            }
        ],
        history_records=[
            {
                "grievance_id": "GRV-00008",
                "category_id": "C025",
                "department_id": "D015",
                "broad_location_taluka": "Hadgaon",
                "status": "Closed",
                "sensitive": False,
                "identity_hiding": False,
                "complaint_text_redacted": "Ration distribution delayed in Hadgaon",
                "resolution_text_redacted": "Referred to supply queue.",
                "resolution_actor": "HUMAN_OFFICER",
                "data_origin": "SYNTHETIC_DEMO",
                "embedding_model": DEFAULT_EMBEDDING_MODEL,
                "model_version": PINNED_E5_BASE_SHA,
                "preprocessing_version": DEFAULT_PREPROCESSING_VERSION,
                "embedding": _basis(0),
            },
            {
                "grievance_id": "GRV-SENS",
                "category_id": "C030",
                "department_id": "D015",
                "broad_location_taluka": "Hadgaon",
                "status": "Closed",
                "sensitive": True,
                "identity_hiding": True,
                "complaint_text_redacted": "Protected case",
                "resolution_text_redacted": "Protected resolution",
                "embedding_model": DEFAULT_EMBEDDING_MODEL,
                "model_version": PINNED_E5_BASE_SHA,
                "preprocessing_version": DEFAULT_PREPROCESSING_VERSION,
                "embedding": _basis(0),
            },
        ],
        active_records=[
            {
                "id": "uuid-1",
                "tracking_number": "NYAY-2026-ACT000000001",
                "title": "Ration shop closed",
                "description": "Shop 12 closed in Hadgaon",
                "location_description": "Ration Shop 12",
                "original_language": "en",
                "category_id": "C025",
                "department_id": "D015",
                "taluka_name": "Hadgaon",
                "submitted_at": "2026-12-20T10:00:00+00:00",
                "status": "SUBMITTED",
                "priority": "HIGH",
                "sla_days": 7,
                "is_sensitive": False,
                "identity_hiding": False,
                "current_category_sensitive": False,
                "current_category_identity_hiding": False,
            },
            {
                "id": "uuid-boundary-14d",
                "tracking_number": "NYAY-2026-BND000000014",
                "title": "Boundary case",
                "description": "Exactly 14 days old",
                "category_id": "C025",
                "department_id": "D015",
                "taluka_name": "Hadgaon",
                "submitted_at": "2026-12-15T12:00:00+00:00",
                "status": "ASSIGNED",
                "priority": "MEDIUM",
                "sla_days": 7,
                "is_sensitive": False,
                "identity_hiding": False,
                "current_category_sensitive": False,
                "current_category_identity_hiding": False,
            },
            {
                "id": "uuid-old-15d",
                "tracking_number": "NYAY-2026-OLD000000015",
                "title": "Expired window case",
                "description": "15 days old",
                "category_id": "C025",
                "department_id": "D015",
                "taluka_name": "Hadgaon",
                "submitted_at": "2026-12-14T11:59:59+00:00",
                "status": "IN_PROGRESS",
                "priority": "LOW",
                "sla_days": 7,
                "is_sensitive": False,
                "identity_hiding": False,
                "current_category_sensitive": False,
                "current_category_identity_hiding": False,
            },
            {
                "id": "uuid-future",
                "tracking_number": "NYAY-2026-FUT000000099",
                "title": "Future record",
                "description": "Tomorrow timestamp",
                "category_id": "C025",
                "department_id": "D015",
                "taluka_name": "Hadgaon",
                "submitted_at": "2026-12-30T10:00:00+00:00",
                "status": "SUBMITTED",
                "priority": "LOW",
                "sla_days": 7,
                "is_sensitive": False,
                "identity_hiding": False,
                "current_category_sensitive": False,
                "current_category_identity_hiding": False,
            },
            {
                "id": "uuid-cat-sens",
                "tracking_number": "NYAY-2026-CAT000000002",
                "title": "Category sensitive case",
                "description": "Must stay identity_hidden=True",
                "category_id": "C030",
                "department_id": "D015",
                "taluka_name": "Hadgaon",
                "submitted_at": "2026-12-22T10:00:00+00:00",
                "status": "REOPENED",
                "priority": "CRITICAL",
                "sla_days": 1,
                "is_sensitive": False,
                "identity_hiding": False,
                "current_category_sensitive": True,
                "current_category_identity_hiding": False,
            },
            {
                "id": "uuid-other-dept",
                "tracking_number": "NYAY-2026-D02000000003",
                "title": "Other dept case",
                "description": "In D002",
                "category_id": "C025",
                "department_id": "D002",
                "taluka_name": "Nanded",
                "submitted_at": "2026-12-25T10:00:00+00:00",
                "status": "SUBMITTED",
                "priority": "MEDIUM",
                "sla_days": 7,
                "is_sensitive": False,
                "identity_hiding": False,
                "current_category_sensitive": False,
                "current_category_identity_hiding": False,
            },
        ],
        timelines_by_id={
            "uuid-1": [
                {
                    "occurred_at": "2026-12-20T10:00:00+00:00",
                    "event_type": "submitted",
                    "status": "SUBMITTED",
                    "actor_type": "CITIZEN",
                    "metadata": {
                        "channel": "WEB",
                        "internal_note": "PRIVATE_CANARY_NOTE",
                        "officer_id": "OFF-999",
                        "coords": "19.1538, 77.3100",
                        "nested": {"secret": "eyJFAKEJWT123456"},
                    },
                    "summary_redacted": "Complaint registered. Call 9876543210.",
                    "trace_id": "trace-1",
                }
            ]
        },
        proposals_by_id={
            "uuid-1": {
                "resolution_id": "res-1",
                "resolution_cycle": 1,
                "resolved_at": "2026-12-22T10:00:00+00:00",
                "resolved_within_sla": True,
                "proposal_status": "PENDING_CITIZEN_CONFIRMATION",
                "proposed_action_redacted": "Shop inspected and restocked.",
                "evidence_refs": ["history:GRV-00008", "s3://private-bucket/doc.pdf"],
                "requires_human_review": False,
                "veto_reasons": [],
            }
        },
        embedder=embedder,
    )


def _token(role="SYSTEM_AGENT", agent_id="A03", dept=("D015",), taluka=("Hadgaon",), include_sensitive=False, case_id=None, ttl=300):
    scope = CallerScope(
        caller_id="svc-test",
        role=role,
        agent_id=agent_id,
        allowed_departments=frozenset(dept) if dept is not None else None,
        allowed_talukas=frozenset(taluka) if taluka is not None else None,
        include_sensitive=include_sensitive,
        case_id=case_id,
        trace_id="trace-mcp-01",
    )
    return mint_caller_scope_jwt(scope, secret=SECRET, ttl_seconds=ttl)


def test_fix01_openapi_json_body_readiness_and_jsonrpc_protocol():
    assert default_app is not None
    client = TestClient(create_mcp_http_app(_build_server()))
    assert client.get("/health").status_code == 200
    assert client.get("/ready").status_code == 200
    openapi = client.get("/openapi.json")
    assert openapi.status_code == 200
    assert "/mcp/call" in openapi.json()["paths"]

    # Unconfigured app reports 503 on /ready and fails closed on tool calls.
    unconf = TestClient(create_mcp_http_app(McpReadServer(jwt_secret=None, configured=False)))
    assert unconf.get("/ready").status_code == 503
    assert unconf.post("/mcp/call", json={"tool": "get_categories", "arguments": {}}).status_code == 503

    # Valid JSON body succeeds with envelope status="ok" and business grievance_status in data (FIX-07).
    a06_hdr = {"Authorization": f"Bearer {_token(agent_id='A06')}"}
    res = client.post("/mcp/call", json={"tool": "get_grievance_status", "arguments": {"grievance_id": "uuid-1"}}, headers=a06_hdr)
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "ok"
    assert body["data"]["grievance_status"] == "SUBMITTED"
    assert "status" not in body["data"]

    # Extra fields rejected (422) — caller cannot inject caller_scope.
    bad_body = client.post(
        "/mcp/call",
        json={"tool": "get_categories", "arguments": {}, "caller_scope": {"role": "SUPERVISOR"}},
        headers=a06_hdr,
    )
    assert bad_body.status_code == 422

    # Missing / invalid auth return 401.
    assert client.post("/mcp/call", json={"tool": "get_categories", "arguments": {}}).status_code == 401
    assert client.post("/mcp/call", json={"tool": "get_categories", "arguments": {}}, headers={"Authorization": "Bearer bad.tok.sig"}).status_code == 401

    # Standard MCP JSON-RPC initialize / tools/list / tools/call
    assert client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}).status_code == 200
    tools_res = client.post("/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
    assert len(tools_res.json()["result"]["tools"]) == 14
    a01_hdr = {"Authorization": f"Bearer {_token(agent_id='A01')}"}
    call_res = client.post("/mcp", json={"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "get_department", "arguments": {"department_id": "D015"}}}, headers=a01_hdr)
    assert call_res.status_code == 200
    assert call_res.json()["result"]["isError"] is False
    assert call_res.json()["result"]["structuredContent"]["status"] == "ok"


def test_fix03_role_and_agent_consumer_isolation():
    server = _build_server()

    # OFFICER with agent_id=A03 MUST be denied A05's get_open_grievances.
    off_a03 = _token(role="OFFICER", agent_id="A03", dept=("D015",), taluka=("Hadgaon",))
    denied_off = server.call_tool("get_open_grievances", {}, auth_token=off_a03)
    assert denied_off["status"] == "error"
    assert denied_off["error"]["code"] == "SCOPE_DENIED"

    # CITIZEN denied search_active_cases, get_open_grievances, semantic_search, lexical_search, get_historical_case.
    cit = _token(role="CITIZEN", agent_id=None, dept=None, taluka=None, case_id="uuid-1")
    for tool_name in ("search_active_cases", "get_incident_candidates", "get_open_grievances", "semantic_search", "lexical_search", "get_historical_case"):
        res = server.call_tool(tool_name, {"grievance_id": "uuid-1", "query": "ration", "history_id": "GRV-00008"}, auth_token=cit)
        assert res["status"] == "error", tool_name
        assert res["error"]["code"] == "SCOPE_DENIED", tool_name

    # STAFF missing allowed_departments fails closed.
    off_no_dept = _token(role="OFFICER", agent_id=None, dept=None, taluka=None)
    assert server.call_tool("get_open_grievances", {}, auth_token=off_no_dept)["error"]["code"] == "SCOPE_DENIED"

    # D015 officer cannot see D002 grievance.
    off_d015 = _token(role="OFFICER", agent_id=None, dept=("D015",), taluka=None)
    assert server.call_tool("get_grievance_status", {"grievance_id": "uuid-other-dept"}, auth_token=off_d015)["error"]["code"] == "SCOPE_DENIED"


def test_fix04_privacy_flags_and_timeline_metadata_sanitization():
    server = _build_server()

    # Category-sensitive record in A05 queue MUST have identity_hidden=True.
    a05_tok = _token(agent_id="A05")
    q = server.call_tool("get_open_grievances", {}, auth_token=a05_tok)
    sens = [g for g in q["data"]["grievances"] if g["grievance_id"] == "uuid-cat-sens"]
    assert sens and sens[0]["identity_hidden"] is True

    # Timeline metadata allowlist strips private notes, officer_id, coords, nested JWTs, and redacts phone.
    cit_tok = _token(role="CITIZEN", agent_id=None, dept=None, taluka=None, case_id="uuid-1")
    tl = server.call_tool("get_case_timeline", {"grievance_id": "uuid-1"}, auth_token=cit_tok)
    serialized = str(tl)
    assert tl["status"] == "ok"
    assert tl["data"]["events"][0]["metadata"] == {"channel": "WEB"}
    for canary in ("PRIVATE_CANARY_NOTE", "OFF-999", "19.1538", "eyJFAKEJWT123456", "9876543210"):
        assert canary not in serialized

    # Missing category privacy flags fail closed even when include_sensitive=True!
    missing_rec = dict(server._active_records[0], id="uuid-missing-flags")
    missing_rec.pop("current_category_sensitive")
    server._active_records.append(missing_rec)
    a04_sens = _token(agent_id="A04", include_sensitive=True)
    active = server.call_tool("search_active_cases", {}, auth_token=a04_sens)
    assert "uuid-missing-flags" not in [c["grievance_id"] for c in active["data"]["cases"]]

    # Storage path redacted inside resolution proposal evidence_refs.
    a06_tok = _token(agent_id="A06")
    prop = server.call_tool("get_resolution_proposal", {"grievance_id": "uuid-1"}, auth_token=a06_tok)
    assert "s3://private-bucket" not in str(prop)
    assert prop["data"]["can_close"] is False
    assert prop["data"]["dispute_rights_preserved"] is True


def test_fix05_directional_14_day_window_and_no_caller_reference_date():
    server = _build_server()
    a04_tok = _token(agent_id="A04")
    res = server.call_tool("search_active_cases", {"days_window": 14}, auth_token=a04_tok)
    ids = [c["grievance_id"] for c in res["data"]["cases"]]
    assert "uuid-1" in ids
    assert "uuid-boundary-14d" in ids
    assert "uuid-old-15d" not in ids
    assert "uuid-future" not in ids

    # Caller-supplied reference_date rejected (422 / INVALID_ARGUMENTS).
    ref_bad = server.call_tool("search_active_cases", {"reference_date": "2026-12-29"}, auth_token=a04_tok)
    assert ref_bad["status"] == "error"
    assert ref_bad["error"]["code"] == "INVALID_ARGUMENTS"

    # Negative, bool, and oversized days_window rejected.
    for bad_win in (-1, 91, True):
        out = server.call_tool("search_active_cases", {"days_window": bad_win}, auth_token=a04_tok)
        assert out["error"]["code"] == "INVALID_ARGUMENTS"


def test_all_14_tools_and_jwt_lifetime_checks():
    server = _build_server()
    assert len(server.list_tools()) == 14

    # Oversized token lifetime rejected.
    with pytest.raises(ValueError, match="ttl_seconds"):
        mint_caller_scope_jwt(
            CallerScope("svc", "SYSTEM_AGENT", "A01", frozenset({"D015"}), frozenset({"Hadgaon"}), False, None, "t1"),
            secret=SECRET,
            ttl_seconds=9999,
        )
    # SYSTEM_AGENT missing agent_id rejected.
    with pytest.raises(ValueError, match="agent_id"):
        mint_caller_scope_jwt(
            CallerScope("svc", "SYSTEM_AGENT", None, frozenset({"D015"}), frozenset({"Hadgaon"}), False, None, "t1"),
            secret=SECRET,
        )
