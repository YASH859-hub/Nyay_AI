"""Shared fail-closed scope and privacy filter for dense and lexical retrieval (D09).

Single source of truth ensuring both dense vector search and sparse lexical search
apply identical role, geography, category, status, and privacy boundaries *before*
ranking, IDF calculation, or top-k truncation.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

COMPLETED_STATUSES = frozenset({"RESOLVED", "CLOSED"})


def _normalize_status(value: Any) -> str:
    """Normalize legacy CSV ('In Progress') and Phase 5C ('IN_PROGRESS') statuses."""
    if not isinstance(value, str):
        return ""
    return value.strip().upper().replace(" ", "_")


def is_privacy_safe_record(record: Mapping[str, Any], *, include_sensitive: bool = False) -> bool:
    """Fail-closed privacy check supporting both CSV ('sensitive') and Phase 5C ('is_sensitive').

    When ``include_sensitive`` is False:
    - ``identity_hiding`` must be strict boolean ``False``.
    - At least one of ``sensitive`` / ``is_sensitive`` must be present, and every
      present sensitivity flag must be strict boolean ``False``.
    - ``content_redacted`` must not be ``True``.
    """
    if include_sensitive is True:
        return True
    if record.get("content_redacted") is True:
        return False
    if record.get("identity_hiding") is not False:
        return False

    has_sens = "sensitive" in record
    has_is_sens = "is_sensitive" in record
    if not has_sens and not has_is_sens:
        return False
    if has_sens and record.get("sensitive") is not False:
        return False
    if has_is_sens and record.get("is_sensitive") is not False:
        return False
    return True


@dataclass(frozen=True)
class RetrievalScope:
    """Verified caller/query scope enforced identically across candidate lists.

    - ``allowed_departments=None`` means no department allowlist restriction.
    - ``allowed_departments=frozenset()`` denies all departments (fail closed).
    - Same semantics apply to ``allowed_talukas``.
    - ``include_sensitive=False`` requires strict boolean ``False`` on both
      ``sensitive``/``is_sensitive`` and ``identity_hiding`` flags (missing/None/non-bool fails closed).
    """

    category_id: str | None = None
    department_id: str | None = None
    taluka: str | None = None
    allowed_departments: frozenset[str] | None = None
    allowed_talukas: frozenset[str] | None = None
    include_sensitive: bool = False
    completed_only: bool = False


def record_taluka(record: Mapping[str, Any]) -> str | None:
    """Extract normalized taluka name from Phase 5C, DB, or offline record shape."""
    value = record.get("taluka_name") or record.get("taluka") or record.get("broad_location_taluka")
    return str(value) if value is not None else None


def is_record_in_scope(record: Mapping[str, Any], scope: RetrievalScope) -> bool:
    """Return True iff ``record`` satisfies every privacy, status, and scope rule."""
    if not is_privacy_safe_record(record, include_sensitive=scope.include_sensitive):
        return False

    # Optional completion filter (applies when record carries a status field).
    if scope.completed_only and "status" in record:
        if _normalize_status(record.get("status")) not in COMPLETED_STATUSES:
            return False

    rec_cat = record.get("category_id")
    rec_dept = record.get("department_id")
    rec_taluka = record_taluka(record)

    if scope.category_id is not None and rec_cat != scope.category_id:
        return False
    if scope.department_id is not None and rec_dept != scope.department_id:
        return False
    if scope.taluka is not None and rec_taluka != scope.taluka:
        return False

    if scope.allowed_departments is not None and rec_dept not in scope.allowed_departments:
        return False
    if scope.allowed_talukas is not None and rec_taluka not in scope.allowed_talukas:
        return False

    return True
