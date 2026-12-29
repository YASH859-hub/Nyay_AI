"""Offline CI-safe tests for D13/D17 scoped read-only MCP server and JWT auth."""
from __future__ import annotations

import pytest

from backend.app.intelligence.retrieval.embeddings import E5Embedder
from backend.app.intelligence.retrieval.grounding import PINNED_E5_BASE_SHA
from backend.app.schemas.embedding import (
    DEFAULT_EMBEDDING_DIMENSION,
    DEFAULT_EMBEDDING_MODEL,
    DEFAULT_PREPROCESSING_VERSION,
)
from mcp_server.auth import CallerScope, mint_caller_scope_jwt
from mcp_server.server import McpReadServer

SECRET = "test-signing-secret-must-be-at-least-32-chars"


def _basis(idx: int = 0) -> list[float]:
    vec = [0.0] * DEFAULT_EMBEDDING_DIMENSION
    vec[idx] = 1.0
    return vec


def _build_server() -> McpReadServer:
    embedder = E5Embedder(revision=PINNED_E5_BASE_SHA, encoder_fn=lambda texts, _: [_basis(0)])
    return McpReadServer(
        jwt_secret=SECRET,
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
                "id": "uuid-cat-sens",
                "tracking_number": "NYAY-2026-CAT000000002",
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
                "current_category_sensitive": True,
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
                    "metadata": {"channel": "WEB"},
                    "summary_redacted": "Complaint registered.",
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
                "evidence_refs": ["history:GRV-00008"],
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


def test_discovers_exactly_14_read_only_tools():
    server = _build_server()
    tools = server.list_tools()
    assert len(tools) == 14
    assert all(t["read_only"] is True for t in tools)
    names = {t["name"] for t in tools}
    assert "execute_sql" not in names
    assert "delete_grievance" not in names


def test_rejects_missing_tampered_and_expired_jwt_with_scope_denied():
    server = _build_server()
    for bad in (None, "", "unsigned-header-value", _token() + "x"):
        out = server.call_tool("get_categories", auth_token=bad)
        assert out["status"] == "error"
        assert out["error_code"] == "SCOPE_DENIED"

    # Expired token rejected.
    expired = mint_caller_scope_jwt(
        CallerScope("svc-test", "SYSTEM_AGENT", "A03", frozenset({"D015"}), frozenset({"Hadgaon"}), False, None, "t1"),
        secret=SECRET,
        ttl_seconds=1,
        now_epoch=100,
    )
    out = server.call_tool("get_categories", auth_token=expired)
    assert out["error_code"] == "SCOPE_DENIED"


def test_allowed_and_denied_tool_calls_and_privacy_shapes():
    server = _build_server()
    tok = _token()

    # get_department strips contact placeholders (A01 tool).
    a01_tok = _token(agent_id="A01")
    dept = server.call_tool("get_department", {"department_id": "D015"}, auth_token=a01_tok)
    assert dept["status"] == "ok"
    assert "contact_email_demo" not in dept
    assert "mock_webhook_id" not in dept

    # Agent-wise permission enforcement: A01 denied A03 tool; A03 denied A06 tool.
    assert server.call_tool("semantic_search", {"query": "ration"}, auth_token=a01_tok)["error_code"] == "SCOPE_DENIED"
    assert server.call_tool("get_resolution_proposal", {"grievance_id": "uuid-1"}, auth_token=tok)["error_code"] == "SCOPE_DENIED"

    # Allowed semantic_search returns GRV-00008 and excludes GRV-SENS.
    sem = server.call_tool("semantic_search", {"query": "ration distribution"}, auth_token=tok)
    assert sem["status"] == "ok"
    assert [m["reference_id"] for m in sem["matches"]] == ["GRV-00008"]

    # Denied sensitive historical case returns SCOPE_DENIED.
    denied = server.call_tool("get_historical_case", {"history_id": "GRV-SENS"}, auth_token=tok)
    assert denied["status"] == "error"
    assert denied["error_code"] == "SCOPE_DENIED"

    # Live A04 search_active_cases enforces days_window=14 and excludes current_category_sensitive=True.
    a04_tok = _token(agent_id="A04")
    active = server.call_tool("search_active_cases", {"reference_date": "2026-12-26"}, auth_token=a04_tok)
    assert active["days_window"] == 14
    assert [c["grievance_id"] for c in active["cases"]] == ["uuid-1"]

    # Records older than 14 days are filtered out.
    old_window = server.call_tool("search_active_cases", {"reference_date": "2027-02-01"}, auth_token=a04_tok)
    assert old_window["cases"] == []

    # Missing current-category privacy flags fail closed.
    missing_flag_rec = dict(server._active_records[0], id="uuid-missing-cat-flag")
    missing_flag_rec.pop("current_category_sensitive")
    server._active_records.append(missing_flag_rec)
    filtered = server.call_tool("search_active_cases", {"reference_date": "2026-12-26"}, auth_token=a04_tok)
    assert "uuid-missing-cat-flag" not in [c["grievance_id"] for c in filtered["cases"]]

    # A06 timeline & resolution proposal match Phase 5C shapes.
    a06_tok = _token(agent_id="A06")
    tl = server.call_tool("get_case_timeline", {"grievance_id": "uuid-1"}, auth_token=a06_tok)
    assert tl["events"][0]["event_type"] == "SUBMITTED"
    assert tl["events"][0]["status"] == "SUBMITTED"
    assert tl["events"][0]["summary_redacted"] == "Complaint registered."

    prop = server.call_tool("get_resolution_proposal", {"grievance_id": "uuid-1"}, auth_token=a06_tok)
    assert prop["resolution_id"] == "res-1"
    assert prop["resolution_cycle"] == 1
    assert prop["requires_citizen_confirmation"] is True
    assert prop["can_close"] is False
    assert prop["dispute_rights_preserved"] is True

    # Citizen role denied access to another citizen's case AND get_open_grievances only returns own case.
    other_cit = _token(role="CITIZEN", agent_id=None, dept=None, taluka=None, case_id="uuid-other")
    cit_denied = server.call_tool("get_grievance_status", {"grievance_id": "uuid-1"}, auth_token=other_cit)
    assert cit_denied["error_code"] == "SCOPE_DENIED"
    own_list = server.call_tool("get_open_grievances", {}, auth_token=_token(role="CITIZEN", agent_id=None, dept=None, taluka=None, case_id="uuid-1"))
    assert [g["grievance_id"] for g in own_list["grievances"]] == ["uuid-1"]
    other_list = server.call_tool("get_open_grievances", {}, auth_token=other_cit)
    assert other_list["grievances"] == []


def test_asgi_app_is_exposed_for_uvicorn():
    from mcp_server.server import app, create_mcp_http_app

    assert app is not None
    http_app = create_mcp_http_app(_build_server())
    paths = {route.path for route in http_app.routes}
    assert {"/health", "/mcp/tools", "/mcp/call"}.issubset(paths)
