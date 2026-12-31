from __future__ import annotations

from collections.abc import Iterable, Sequence
import copy
from datetime import UTC, datetime
import hashlib
import json
from pathlib import Path
import re
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

from backend.app.schemas.grievance import normalize_tracking_number
from backend.tests.grievance_workflow_db_support import (
    BootstrapGrievanceDatabase,
    IsolatedGrievanceDatabase,
    apply_migration_007,
    capture_workflow_db_fingerprint,
    cleanup_isolated_grievance_database,
    provision_isolated_workflow_database,
    strip_outer_transaction_wrapper,
    validate_disposable_grievance_bootstrap,
)

_REPO_ROOT = Path(__file__).resolve().parents[2]
MIGRATION_008_PATH = (
    _REPO_ROOT / "scripts" / "sql" / "migrations" / "008_grievance_feedback.sql"
)
ROLLBACK_008_PATH = (
    _REPO_ROOT / "scripts" / "sql" / "rollback" / "008_grievance_feedback.sql"
)
VERIFICATION_5C_SQL_PATH = (
    _REPO_ROOT / "scripts" / "sql" / "verification" / "phase_5c_grievance_feedback.sql"
)


def apply_migration_008(engine: Engine) -> None:
    sql_text = MIGRATION_008_PATH.read_text(encoding="utf-8")
    with engine.connect().execution_options(
        isolation_level="AUTOCOMMIT",
        no_parameters=True,
    ) as conn:
        conn.exec_driver_sql(sql_text)


def execute_migration_008_in_transaction(conn: Connection) -> None:
    """Execute static migration 008 body inside caller's active transaction using raw driver SQL."""
    raw_sql = MIGRATION_008_PATH.read_text(encoding="utf-8")
    migration_body = strip_outer_transaction_wrapper(raw_sql)
    conn.exec_driver_sql(
        migration_body,
        execution_options={"no_parameters": True},
    )


def provision_isolated_feedback_database(
    bootstrap: BootstrapGrievanceDatabase,
    *,
    apply_migration_008_flag: bool = True,
) -> IsolatedGrievanceDatabase:
    isolated = provision_isolated_workflow_database(
        bootstrap,
        apply_migration_007_flag=True,
    )
    if apply_migration_008_flag:
        try:
            apply_migration_008(isolated.engine)
        except BaseException:
            cleanup_isolated_grievance_database(bootstrap, isolated)
            raise
    return isolated


PHASE_5C_FINGERPRINT_COLUMNS: dict[str, tuple[str, ...]] = {
    "grievance_feedback": (
        "id",
        "grievance_id",
        "resolution_id",
        "resolution_cycle",
        "citizen_id",
        "decision",
        "confirmation_comment",
        "dispute_reason",
        "satisfaction_rating",
        "previous_status",
        "resulting_status",
        "resulting_version",
        "created_at",
    ),
    "grievance_reopenings": (
        "id",
        "grievance_id",
        "resolution_id",
        "resolution_cycle",
        "citizen_id",
        "related_feedback_id",
        "reopening_source",
        "reopen_reason",
        "previous_status",
        "resulting_status",
        "resulting_version",
        "reopened_at",
    ),
    "grievance_feedback_requests": (
        "id",
        "actor_user_id",
        "grievance_id",
        "resolution_id",
        "action_type",
        "idempotency_key",
        "request_fingerprint",
        "previous_status",
        "resulting_status",
        "resulting_version",
        "result_reference",
        "created_at",
    ),
}


def make_synthetic_tracking_number(
    prefix: str,
    index: int,
    *,
    year: int = 2026,
) -> str:
    """Build and validate a canonical synthetic tracking number (12-char alphanumeric suffix)."""
    clean_prefix = prefix.strip().upper()
    if not clean_prefix.isalnum():
        raise ValueError("Synthetic tracking prefix must be alphanumeric.")
    if index < 0:
        raise ValueError("Synthetic tracking index must be non-negative.")
    idx_str = str(index)
    pad_len = 12 - len(clean_prefix)
    if pad_len < len(idx_str):
        raise ValueError("Synthetic tracking prefix and index exceed 12-character suffix.")
    suffix = f"{clean_prefix}{index:0{pad_len}d}"
    return normalize_tracking_number(f"NYAY-{year}-{suffix}")


def _encode_fingerprint_cell(value: Any) -> Any:
    if value is None:
        return {"t": "null"}
    if isinstance(value, bool):
        return {"t": "bool", "v": value}
    if isinstance(value, int):
        return {"t": "int", "v": value}
    if isinstance(value, UUID):
        return {"t": "uuid", "v": str(value).lower()}
    if isinstance(value, datetime):
        utc_dt = value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
        return {"t": "dt", "v": utc_dt.isoformat()}
    if isinstance(value, str):
        return {"t": "str", "v": value}
    return {"t": type(value).__qualname__, "v": str(value)}


def compute_canonical_rows_digest(
    table_name: str,
    columns: Sequence[str],
    rows: Iterable[Sequence[Any]],
) -> tuple[int, str]:
    """Compute a deterministic SHA-256 digest over ordered rows and typed values."""
    hasher = hashlib.sha256()
    header = json.dumps(
        {"table": table_name, "columns": list(columns), "present": True},
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    hasher.update(header)
    hasher.update(b"\n")
    row_count = 0
    for row in rows:
        encoded = [_encode_fingerprint_cell(cell) for cell in row]
        line = json.dumps(encoded, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        hasher.update(line)
        hasher.update(b"\n")
        row_count += 1
    return row_count, hasher.hexdigest()


def collect_phase5c_table_fingerprints(
    conn: Connection,
    *,
    batch_size: int = 500,
) -> tuple[dict[str, int], dict[str, str]]:
    """Capture complete persisted-row counts and SHA-256 digests for Phase 5C tables."""
    counts: dict[str, int] = {}
    digests: dict[str, str] = {}
    for table_name in sorted(PHASE_5C_FINGERPRINT_COLUMNS):
        cols = PHASE_5C_FINGERPRINT_COLUMNS[table_name]
        present = bool(
            conn.execute(
                text("SELECT pg_catalog.to_regclass(:t) IS NOT NULL"),
                {"t": f"app.{table_name}"},
            ).scalar_one()
        )
        if not present:
            counts[table_name] = -1
            digests[table_name] = ""
            continue
        col_sql = ", ".join(cols)
        result = conn.execute(
            text(f"SELECT {col_sql} FROM app.{table_name} ORDER BY id ASC")
        )
        counts[table_name], digests[table_name] = compute_canonical_rows_digest(
            table_name,
            cols,
            (row for partition in result.partitions(batch_size) for row in partition),
        )
    return counts, digests


def capture_feedback_db_fingerprint(engine: Engine) -> dict[str, object]:
    """Capture aggregate Phase 5A/5B counts and complete Phase 5C row digests without exposing PII."""
    base = capture_workflow_db_fingerprint(engine)
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        extra_counts, extra_digests = collect_phase5c_table_fingerprints(conn)
        conn.rollback()
    counts = dict(base["counts"])  # type: ignore[arg-type]
    counts.update(extra_counts)
    return {
        "database": base["database"],
        "counts": counts,
        "phase5c_digests": extra_digests,
    }


_ACTIVE_CHILD_DB_PATTERN = re.compile(r"^nyay_grievance_session_[a-z0-9_]+$")


def _sanitize_db_label(value: Any) -> str:
    if isinstance(value, str) and (
        value == "nyay_grievance_test"
        or (len(value) <= 63 and _ACTIVE_CHILD_DB_PATTERN.fullmatch(value) is not None)
    ):
        return value
    return "<redacted>"


def compare_active_child_ci_fingerprints(
    baseline: dict[str, Any],
    current: dict[str, Any],
    isolated_db: IsolatedGrievanceDatabase,
    *,
    scope: str = "full",
) -> list[str]:
    """Compare CI fingerprints for an intentionally active, owned isolated child database.

    Validates that ``isolated_db`` represents a properly constructed isolated session
    database and that both snapshots belong exclusively to that database with exactly
    ``[isolated_db.database_name]`` in ``unexpected_child_dbs``. Without mutating the
    caller dictionaries, strips only the verified active child database on temporary
    deep copies and delegates remaining role, idle-session, row-count, content-digest,
    and schema-posture checks to ``compare_feedback_ci_fingerprints``.
    """
    if scope not in {"shared", "full"}:
        raise ValueError("scope must be 'shared' or 'full'")

    if not isinstance(isolated_db, IsolatedGrievanceDatabase):
        return ["invalid or missing isolated child database metadata"]

    expected_db = isolated_db.database_name
    database_oid = isolated_db.database_oid
    ownership_token = isolated_db.ownership_token
    if (
        not isinstance(expected_db, str)
        or expected_db != expected_db.strip()
        or len(expected_db) > 63
        or _ACTIVE_CHILD_DB_PATTERN.fullmatch(expected_db) is None
        or not isinstance(database_oid, int)
        or isinstance(database_oid, bool)
        or database_oid <= 0
        or not isinstance(ownership_token, str)
        or not ownership_token.strip()
    ):
        return ["invalid or missing isolated child database metadata"]

    if not isinstance(baseline, dict) or not isinstance(current, dict):
        return ["malformed fingerprint snapshot payload"]

    diffs: list[str] = []
    structurally_valid_lists = True
    for label, snap in (("baseline", baseline), ("current", current)):
        snap_db = snap.get("database")
        if not isinstance(snap_db, str) or not snap_db.strip():
            diffs.append(f"{label} snapshot missing valid database identity")
        elif snap_db != expected_db:
            diffs.append(
                f"{label} snapshot database identity mismatch: "
                f"expected '{expected_db}', got '{_sanitize_db_label(snap_db)}'"
            )

        if "unexpected_child_dbs" not in snap:
            diffs.append(f"{label} snapshot missing 'unexpected_child_dbs' metadata")
            structurally_valid_lists = False
            continue

        child_dbs = snap["unexpected_child_dbs"]
        if not isinstance(child_dbs, list) or any(
            not isinstance(item, str) or not item.strip() for item in child_dbs
        ):
            diffs.append(f"{label} snapshot has malformed 'unexpected_child_dbs' metadata")
            structurally_valid_lists = False
            continue

        if child_dbs == []:
            diffs.append(
                f"{label} snapshot missing expected active child database '{expected_db}'"
            )
        elif child_dbs != [expected_db]:
            extras = [_sanitize_db_label(item) for item in child_dbs if item != expected_db]
            if expected_db not in child_dbs:
                diffs.append(
                    f"{label} snapshot reports unrelated active child database(s): {extras}"
                )
            elif len(child_dbs) != 1:
                diffs.append(
                    f"{label} snapshot reports additional unexpected child database(s): {extras}"
                )
            else:
                diffs.append(f"{label} snapshot has duplicate child database entries")

    if not structurally_valid_lists:
        return diffs

    from scripts.ci.verify_phase_5c_postgres import compare_feedback_ci_fingerprints

    base_copy = copy.deepcopy(baseline)
    curr_copy = copy.deepcopy(current)
    # Database identity and child-DB leaks have already been validated and sanitized above.
    base_copy["database"] = expected_db
    curr_copy["database"] = expected_db
    base_copy["unexpected_child_dbs"] = [
        item for item in base_copy["unexpected_child_dbs"] if item != expected_db
    ]
    curr_copy["unexpected_child_dbs"] = [
        item for item in curr_copy["unexpected_child_dbs"] if item != expected_db
    ]

    delegated_diffs = compare_feedback_ci_fingerprints(base_copy, curr_copy, scope=scope)
    if diffs:
        for item in delegated_diffs:
            if item.startswith("leaked isolated child databases:"):
                continue
            diffs.append(item)
        return diffs
    return delegated_diffs


__all__ = [
    "BootstrapGrievanceDatabase",
    "IsolatedGrievanceDatabase",
    "MIGRATION_008_PATH",
    "PHASE_5C_FINGERPRINT_COLUMNS",
    "ROLLBACK_008_PATH",
    "VERIFICATION_5C_SQL_PATH",
    "apply_migration_007",
    "apply_migration_008",
    "capture_feedback_db_fingerprint",
    "capture_workflow_db_fingerprint",
    "cleanup_isolated_grievance_database",
    "collect_phase5c_table_fingerprints",
    "compare_active_child_ci_fingerprints",
    "compute_canonical_rows_digest",
    "execute_migration_008_in_transaction",
    "make_synthetic_tracking_number",
    "provision_isolated_feedback_database",
    "strip_outer_transaction_wrapper",
    "validate_disposable_grievance_bootstrap",
]
