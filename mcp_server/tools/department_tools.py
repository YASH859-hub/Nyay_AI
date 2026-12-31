"""Department directory read-only MCP tool (A01). Never returns contact fields/webhooks."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from mcp_server.auth import CallerScope


def get_department(
    scope: CallerScope,
    arguments: Mapping[str, Any],
    *,
    departments_by_id: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    department_id = str(arguments.get("department_id", "")).strip()
    dept = departments_by_id.get(department_id)
    if dept is None:
        return {"status": "error", "error_code": "NOT_FOUND", "message": "Unknown department_id."}
    # Strip contact_email_demo, contact_channel, and mock_webhook_id strictly.
    return {
        "department_id": dept["department_id"],
        "department_name": dept["department_name"],
        "service_scope": dept.get("service_scope", ""),
        "jurisdiction_type": dept.get("jurisdiction_type", ""),
    }
