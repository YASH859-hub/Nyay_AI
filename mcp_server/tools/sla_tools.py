"""SLA policy read-only MCP tool (A05)."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from mcp_server.auth import CallerScope


def get_sla_policy(
    scope: CallerScope,
    arguments: Mapping[str, Any],
    *,
    categories_by_id: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    category_id = str(arguments.get("category_id", "")).strip()
    policy = categories_by_id.get(category_id)
    if policy is None:
        return {"status": "error", "error_code": "NOT_FOUND", "message": "Unknown category_id."}
    return {
        "category_id": policy["category_id"],
        "sla_days": policy["sla_days"],
        "default_priority": policy["default_priority"],
        "sensitive": bool(policy["sensitive"]),
        "policy_note": policy["policy_note"],
    }
