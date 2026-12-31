from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
MIGRATION = ROOT / "scripts" / "sql" / "migrations" / "004_identity_schema.sql"
ROLLBACK = ROOT / "scripts" / "sql" / "rollback" / "004_identity_schema.sql"
VERIFICATION = ROOT / "scripts" / "sql" / "verification" / "phase_4a_identity.sql"


def test_phase4a_artifacts_exist():
    assert MIGRATION.is_file()
    assert ROLLBACK.is_file()
    assert VERIFICATION.is_file()


def test_migration_has_expected_identity_controls():
    sql = MIGRATION.read_text(encoding="utf-8")
    assert "CREATE TABLE app.profiles" in sql
    assert "CREATE TABLE app.department_memberships" in sql
    assert "REFERENCES auth.users(id) ON DELETE RESTRICT" in sql
    assert "REFERENCES app.talukas(name)" in sql
    assert "UNIQUE (user_id, department_id)" in sql
    assert "ALTER TABLE app.profiles ENABLE ROW LEVEL SECURITY" in sql
    assert "ALTER TABLE app.department_memberships ENABLE ROW LEVEL SECURITY" in sql
    assert "SET search_path = ''" in sql
    assert "SECURITY DEFINER" in sql
    assert "NEW.id" in sql


def test_migration_does_not_trust_auth_metadata_or_create_ai_actor():
    sql = MIGRATION.read_text(encoding="utf-8")
    forbidden = (
        "NEW.raw_user_meta_data",
        "NEW.email",
        "NEW.phone",
        "AI_SYSTEM",
    )
    assert not any(token in sql for token in forbidden)


def test_rollback_requires_explicit_guard_and_has_no_cascade():
    sql = ROLLBACK.read_text(encoding="utf-8")
    assert "app.allow_identity_rollback" in sql
    assert "contains rows" in sql
    assert "DROP TABLE IF EXISTS app.department_memberships" in sql
    assert "DROP TABLE IF EXISTS app.profiles" in sql
    assert "CASCADE" not in sql.upper()


def test_verification_is_read_only_and_credential_safe():
    sql = VERIFICATION.read_text(encoding="utf-8")
    assert "BEGIN TRANSACTION READ ONLY;" in sql
    assert "ROLLBACK;" in sql
    assert "auth.users u" in sql
    assert "email" not in sql.casefold()
    assert "phone" not in sql.casefold()


def test_python_server_defaults_use_catalog_not_double_quoted_strings():
    verifier = (
        ROOT / "scripts" / "verify_identity.py"
    ).read_text(encoding="utf-8")
    assert "pg_catalog.pg_attrdef" in verifier
    assert "pg_get_expr(ad.adbin, ad.adrelid)" in verifier
    assert "column_default=\"'CITIZEN'::text\"" not in verifier


def test_fault_injection_has_no_hardcoded_local_url():
    fault_file = ROOT / "backend" / "tests" / "test_identity_fault_injection.py"
    source = fault_file.read_text(encoding="utf-8")
    assert "LOCAL_URL" not in source


def test_rollback_authorization_is_null_safe():
    sql = ROLLBACK.read_text(encoding="utf-8")
    assert "IS DISTINCT FROM 'true'" in sql
    assert "explicit authorization required" in sql
