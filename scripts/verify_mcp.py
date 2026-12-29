"""Dedicated offline verifier for the scoped read-only MCP server (Section L).

Executes real FastAPI ASGI HTTP + JSON-RPC MCP requests against synthetic fixtures.
Requires zero hosted credentials, zero external network access, and zero model downloads.
"""
from __future__ import annotations

import datetime
import sys

from fastapi.testclient import TestClient

from backend.app.intelligence.retrieval.embeddings import E5Embedder
from backend.app.intelligence.retrieval.grounding import PINNED_E5_BASE_SHA
from backend.app.schemas.embedding import (
    DEFAULT_EMBEDDING_DIMENSION,
    DEFAULT_EMBEDDING_MODEL,
    DEFAULT_PREPROCESSING_VERSION,
)
from mcp_server.auth import CallerScope, mint_caller_scope_jwt
from mcp_server.server import TOOL_SPECS, create_mcp_http_app, McpReadServer

VERIFY_SECRET = "verify-mcp-ephemeral-offline-secret-32chars"
FIXED_NOW = datetime.datetime(2026, 12, 29, 12, 0, tzinfo=datetime.timezone.utc)


def _basis(idx: int = 0) -> list[float]:
    v = [0.0] * DEFAULT_EMBEDDING_DIMENSION
    v[idx] = 1.0
    return v


def _build_fixture_server() -> McpReadServer:
    embedder = E5Embedder(revision=PINNED_E5_BASE_SHA, encoder_fn=lambda texts, _: [_basis(0)])
    return McpReadServer(
        jwt_secret=VERIFY_SECRET,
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
                "contact_email_demo": "canary@example.invalid",
                "mock_webhook_id": "CANARY_WEBHOOK",
            }
        ],
        history_records=[
            {
                "grievance_id": "GRV-HIST-1",
                "category_id": "C025",
                "department_id": "D015",
                "broad_location_taluka": "Hadgaon",
                "status": "Closed",
                "sensitive": False,
                "identity_hiding": False,
                "complaint_text_redacted": "Ration distribution delayed in Hadgaon",
                "resolution_text_redacted": "Supply review queued.",
                "resolution_actor": "HUMAN_OFFICER",
                "data_origin": "SYNTHETIC_DEMO",
                "embedding_model": DEFAULT_EMBEDDING_MODEL,
                "model_version": PINNED_E5_BASE_SHA,
                "preprocessing_version": DEFAULT_PREPROCESSING_VERSION,
                "embedding": _basis(0),
            },
            {
                "grievance_id": "GRV-HIST-SENS",
                "category_id": "C030",
                "department_id": "D015",
                "broad_location_taluka": "Hadgaon",
                "status": "Closed",
                "sensitive": True,
                "identity_hiding": True,
                "complaint_text_redacted": "Protected canary",
                "resolution_text_redacted": "Protected",
                "embedding_model": DEFAULT_EMBEDDING_MODEL,
                "model_version": PINNED_E5_BASE_SHA,
                "preprocessing_version": DEFAULT_PREPROCESSING_VERSION,
                "embedding": _basis(0),
            },
        ],
        active_records=[
            {
                "id": "uuid-own",
                "tracking_number": "NYAY-2026-OWN000000001",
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
                "id": "uuid-future",
                "tracking_number": "NYAY-2027-FUT000000002",
                "title": "Future record",
                "description": "Should be excluded by directional clock",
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
                "tracking_number": "NYAY-2026-SEN000000003",
                "title": "Category sensitive case",
                "description": "Must stay identity_hidden=True",
                "category_id": "C030",
                "department_id": "D015",
                "taluka_name": "Hadgaon",
                "submitted_at": "2026-12-25T10:00:00+00:00",
                "status": "ASSIGNED",
                "priority": "CRITICAL",
                "sla_days": 1,
                "is_sensitive": False,
                "identity_hiding": False,
                "current_category_sensitive": True,
                "current_category_identity_hiding": False,
            },
        ],
        timelines_by_id={
            "uuid-own": [
                {
                    "occurred_at": "2026-12-20T10:00:00+00:00",
                    "event_type": "SUBMITTED",
                    "status": "SUBMITTED",
                    "actor_type": "CITIZEN",
                    "metadata": {
                        "channel": "WEB",
                        "internal_note": "PRIVATE_CANARY_NOTE",
                        "officer_email": "officer@example.invalid",
                    },
                    "summary_redacted": "Submitted cleanly.",
                    "trace_id": "trace-own-1",
                }
            ]
        },
        proposals_by_id={
            "uuid-own": {
                "resolution_id": "res-1",
                "resolution_cycle": 1,
                "resolved_at": "2026-12-22T10:00:00+00:00",
                "resolved_within_sla": True,
                "proposal_status": "PENDING_CITIZEN_CONFIRMATION",
                "proposed_action_redacted": "Shop inspected.",
                "evidence_refs": ["history:GRV-HIST-1"],
                "requires_human_review": False,
                "veto_reasons": [],
            }
        },
        embedder=embedder,
    )


def _tok(role: str, agent_id: str | None, depts=("D015",), talukas=("Hadgaon",), case_id=None) -> str:
    return mint_caller_scope_jwt(
        CallerScope(
            caller_id="verify-caller",
            role=role,
            agent_id=agent_id,
            allowed_departments=frozenset(depts) if depts is not None else None,
            allowed_talukas=frozenset(talukas) if talukas is not None else None,
            include_sensitive=False,
            case_id=case_id,
            trace_id="trace-verify-01",
        ),
        secret=VERIFY_SECRET,
    )


def run_checks() -> list[tuple[str, bool]]:
    server = _build_fixture_server()
    app = create_mcp_http_app(server)
    client = TestClient(app)
    checks: list[tuple[str, bool]] = []

    checks.append(("asgi_app_and_openapi", app is not None and client.get("/openapi.json").status_code == 200))
    checks.append(("health_200", client.get("/health").status_code == 200))
    checks.append(("ready_200", client.get("/ready").status_code == 200))
    unconf_client = TestClient(create_mcp_http_app(McpReadServer(jwt_secret=None, configured=False)))
    checks.append(("unconfigured_not_ready_503", unconf_client.get("/ready").status_code == 503))

    tools = client.get("/mcp/tools").json()["tools"]
    names = {t["name"] for t in tools}
    checks.append(("exactly_14_readonly_tools", len(tools) == 14 and all(t["read_only"] for t in tools) and len(TOOL_SPECS) == 14))
    checks.append(("no_sql_or_write_tools", not (names & {"execute_sql", "delete_grievance", "update_grievance"})))

    # Missing/invalid auth
    checks.append(("missing_auth_401", client.post("/mcp/call", json={"tool": "get_categories", "arguments": {}}).status_code == 401))
    checks.append(("invalid_auth_401", client.post("/mcp/call", json={"tool": "get_categories", "arguments": {}}, headers={"Authorization": "Bearer bad.token.val"}).status_code == 401))

    # Valid JSON body + envelope status separation
    a01_hdr = {"Authorization": f"Bearer {_tok('SYSTEM_AGENT', 'A01')}"}
    a06_hdr = {"Authorization": f"Bearer {_tok('SYSTEM_AGENT', 'A06')}"}
    dept_res = client.post("/mcp/call", json={"tool": "get_department", "arguments": {"department_id": "D015"}}, headers=a01_hdr)
    checks.append(("valid_rest_call_200_no_contacts", dept_res.status_code == 200 and "canary@example.invalid" not in dept_res.text and "CANARY_WEBHOOK" not in dept_res.text))

    status_res = client.post("/mcp/call", json={"tool": "get_grievance_status", "arguments": {"grievance_id": "uuid-own"}}, headers=a06_hdr)
    status_body = status_res.json()
    checks.append(("envelope_status_separation", status_res.status_code == 200 and status_body["status"] == "ok" and status_body["data"]["grievance_status"] == "SUBMITTED"))

    # Officer with A03 denied A05 queue
    off_a03 = {"Authorization": f"Bearer {_tok('OFFICER', 'A03')}"}
    checks.append(("officer_a03_denied_a05_tool", client.post("/mcp/call", json={"tool": "get_open_grievances", "arguments": {}}, headers=off_a03).status_code == 403))

    # Citizen isolation
    cit_hdr = {"Authorization": f"Bearer {_tok('CITIZEN', None, depts=None, talukas=None, case_id='uuid-own')}"}
    checks.append(("citizen_denied_search_active_cases", client.post("/mcp/call", json={"tool": "search_active_cases", "arguments": {}}, headers=cit_hdr).status_code == 403))
    tl_res = client.post("/mcp/call", json={"tool": "get_case_timeline", "arguments": {"grievance_id": "uuid-own"}}, headers=cit_hdr)
    checks.append(("timeline_metadata_sanitized", tl_res.status_code == 200 and "PRIVATE_CANARY_NOTE" not in tl_res.text and "officer@example.invalid" not in tl_res.text))

    # Category-sensitive record stays identity_hidden=True
    a05_hdr = {"Authorization": f"Bearer {_tok('SYSTEM_AGENT', 'A05')}"}
    queue_res = client.post("/mcp/call", json={"tool": "get_open_grievances", "arguments": {}}, headers=a05_hdr).json()
    sens_rows = [g for g in queue_res["data"]["grievances"] if g["grievance_id"] == "uuid-cat-sens"]
    checks.append(("category_sensitive_identity_hidden", bool(sens_rows) and sens_rows[0]["identity_hidden"] is True))

    # Directional clock excludes future record
    a04_hdr = {"Authorization": f"Bearer {_tok('SYSTEM_AGENT', 'A04')}"}
    active_res = client.post("/mcp/call", json={"tool": "search_active_cases", "arguments": {}}, headers=a04_hdr).json()
    active_ids = [c["grievance_id"] for c in active_res["data"]["cases"]]
    checks.append(("directional_window_excludes_future", "uuid-own" in active_ids and "uuid-future" not in active_ids))

    # Standard MCP JSON-RPC endpoint
    init_res = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    list_res = client.post("/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
    call_res = client.post("/mcp", json={"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "get_department", "arguments": {"department_id": "D015"}}}, headers=a01_hdr)
    checks.append(("mcp_jsonrpc_protocol", init_res.status_code == 200 and len(list_res.json()["result"]["tools"]) == 14 and call_res.status_code == 200))

    return checks


def main() -> int:
    checks = run_checks()
    failed = 0
    for name, ok in checks:
        print(f"{name:<40} {'PASS' if ok else 'FAIL'}")
        if not ok:
            failed += 1
    print(f"Summary: {len(checks) - failed}/{len(checks)} mandatory checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
