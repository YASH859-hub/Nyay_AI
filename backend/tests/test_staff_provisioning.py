from __future__ import annotations

from pathlib import Path
import re

ADMIN_SQL_DIR = Path(__file__).resolve().parents[2] / "scripts" / "sql" / "admin"
VERIFICATION_SQL = (
    Path(__file__).resolve().parents[2]
    / "scripts"
    / "sql"
    / "verification"
    / "phase_4c_profiles.sql"
)


def _active_sql(text: str) -> str:
    return "\n".join(
        line for line in text.splitlines() if not line.lstrip().startswith("--")
    )


def test_admin_sql_scripts_have_no_unsafe_operational_defaults_and_reset_stale_state():
    expected = (
        "phase_4c_preview_staff.sql",
        "phase_4c_provision_staff.sql",
        "phase_4c_change_department_role.sql",
        "phase_4c_deactivate_membership.sql",
        "phase_4c_reactivate_membership.sql",
    )
    for filename in expected:
        path = ADMIN_SQL_DIR / filename
        assert path.exists(), f"Missing admin SQL script: {filename}"
        sql = path.read_text(encoding="utf-8")
        assert "\\set" not in sql
        assert "\\prompt" not in sql
        assert "00000000-0000-0000-0000-000000000000" in sql

        active = _active_sql(sql)
        # Step 1 must reset target_user_id and target_department_id transaction-locally
        assert "SET LOCAL app.target_user_id = '';" in active
        assert "SET LOCAL app.target_department_id = '';" in active
        # Active SQL must NEVER fall back silently to D001, OFFICER, or SUPERVISOR in COALESCE
        assert not re.search(
            r"COALESCE\([^)]*'(D001|OFFICER|SUPERVISOR)'",
            active,
            flags=re.IGNORECASE,
        ), f"{filename} still contains an operational fallback default"

        # Active SQL must explicitly validate UUID regex before ::uuid cast
        assert "^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$" in active

        if filename == "phase_4c_preview_staff.sql":
            assert "BEGIN TRANSACTION READ ONLY;" in active
            assert "ROLLBACK;" in active
            assert "SET LOCAL app.target_department_role = '';" in active
            assert "REJECTED_MISSING_DEPARTMENT_ID" in active
            assert "REJECTED_MISSING_ROLE" in active
            assert "REJECTED_MALFORMED_UUID" in active
        else:
            assert "BEGIN;" in active
            assert "COMMIT;" in active
            assert "SET LOCAL app.allow_staff_provisioning = 'false';" in active
            assert "IS DISTINCT FROM 'true'" in active
            assert "FOR UPDATE" in active
            # Authorization must never be enabled by default
            assert not re.search(
                r"^\s*SET\s+(LOCAL\s+)?app\.allow_staff_provisioning\s*=\s*'true'",
                active,
                flags=re.IGNORECASE | re.MULTILINE,
            )
            assert "set_config('app.allow_staff_provisioning', 'true'" not in active


def test_provision_script_includes_controlled_display_name_guards():
    sql = (ADMIN_SQL_DIR / "phase_4c_provision_staff.sql").read_text(encoding="utf-8")
    active = _active_sql(sql)
    assert "SET LOCAL app.target_display_name = '';" in active
    assert "char_length(v_trimmed_display_name) < 2" in active
    assert "char_length(v_trimmed_display_name) > 120" in active
    assert "refusing silent overwrite" in active


def test_phase_4c_verification_sql_is_read_only_and_covers_12_queries():
    assert VERIFICATION_SQL.exists()
    sql = VERIFICATION_SQL.read_text(encoding="utf-8")
    assert "BEGIN TRANSACTION READ ONLY;" in sql
    assert sql.rstrip().endswith("ROLLBACK;")
    for idx in range(1, 13):
        assert f"-- Query {idx:02d}" in sql
    assert "INSERT " not in sql.upper()
    assert "UPDATE " not in sql.upper()
    assert "DELETE " not in sql.upper()
