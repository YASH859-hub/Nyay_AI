"""Category and taluka read-only MCP tools (A01 / A02)."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from mcp_server.auth import CallerScope


def get_categories(
    scope: CallerScope,
    arguments: Mapping[str, Any],
    *,
    categories: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    return {
        "categories": [
            {
                "category_id": c["category_id"],
                "category": c["category"],
                "subcategory": c["subcategory"],
                "responsible_department_id": c["responsible_department_id"],
                "sla_days": c["sla_days"],
                "default_priority": c["default_priority"],
            }
            for c in categories
        ]
    }


def list_talukas(
    scope: CallerScope,
    arguments: Mapping[str, Any],
    *,
    talukas: Sequence[str],
) -> dict[str, Any]:
    return {"talukas": sorted(talukas)}


def get_category_policy(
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
        "responsible_department_id": policy["responsible_department_id"],
        "default_assignee": policy["default_assignee"],
        "sla_days": policy["sla_days"],
        "sensitive": bool(policy["sensitive"]),
        "identity_hiding": bool(policy["identity_hiding"]),
        "auto_resolution_allowed": bool(policy["auto_resolution_allowed"]),
        "default_priority": policy["default_priority"],
        "policy_note": policy["policy_note"],
    }
