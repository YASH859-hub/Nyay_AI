from __future__ import annotations

import io
from typing import TextIO

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from backend.app.core.exceptions import DatabaseConfigurationError
from backend.app.database.connection import dispose_engine, get_engine
from backend.app.database.session import get_session_factory


MANDATORY_CHECKS = frozenset({
    "database_connection",
    "database_read_only",
    "auth_users_available",
    "profiles_table",
    "memberships_table",
    "profile_columns",
    "membership_columns",
    "profile_primary_key",
    "membership_primary_key",
    "profile_auth_foreign_key",
    "profile_taluka_foreign_key",
    "membership_user_foreign_key",
    "membership_department_foreign_key",
    "membership_uniqueness",
    "platform_role_constraint",
    "department_role_constraint",
    "language_constraint",
    "server_defaults",
    "timestamp_triggers",
    "eligibility_trigger",
    "profile_transition_trigger",
    "profile_provisioning_trigger",
    "trigger_function_security",
    "required_indexes",
    "profiles_rls",
    "memberships_rls",
    "restricted_client_privileges",
    "profile_integrity",
    "membership_integrity",
    "reference_data_integrity",
    "credential_redaction",
    "session_cleanup",
})


class VerificationResults:
    def __init__(self) -> None:
        self.checks: dict[str, bool | None] = {}

    def record(self, name: str, result: bool | None) -> None:
        self.checks[name] = result

    def complete(self) -> bool:
        return all(
            self.checks.get(name) is True
            for name in MANDATORY_CHECKS
        )


def redact_sensitive_text(text_value: str) -> str:
    lowered = text_value.casefold()
    canaries = (
        "password", "secret", "database_url", "postgresql://",
        "supabase_secret", "access_token", "refresh_token", "refresh",
        "aadhaar", "email", "phone", "bearer", "authorization",
        "api_key", "identity_metadata", "complaint",
        "api-key", "identity", "metadata", "key", "@",
    )
    for canary in canaries:
        if canary in lowered:
            return "[REDACTED]"
    return text_value


def sanitized_exception_diagnostic(stage: str, exc: BaseException) -> str:
    sqlstate = None
    orig = getattr(exc, "orig", None)
    if orig is not None:
        sqlstate = getattr(orig, "pgcode", None) or getattr(orig, "sqlstate", None)
    exception_type = type(exc).__name__
    if sqlstate:
        return f"Verification stage: {stage}; Exception type: {exception_type}; SQLSTATE: {sqlstate}"
    return f"Verification stage: {stage}; Exception type: {exception_type}"


def aggregate_check_status(values: list[bool | None]) -> bool | None:
    if any(value is False for value in values):
        return False
    if any(value is None for value in values):
        return None
    return all(value is True for value in values)


def _status(output: TextIO, label: str, result: bool | None) -> None:
    state = "SKIPPED" if result is None else "PASS" if result else "FAIL"
    print(f"{label:<35} {state}", file=output)


def verify_identity_schema(session) -> dict[str, bool | None]:
    checks: dict[str, bool | None] = {}

    checks["auth_users_available"] = bool(session.scalar(text("""
        SELECT EXISTS (
            SELECT 1
            FROM information_schema.tables
            WHERE table_schema='auth' AND table_name='users'
        )
    """)))

    table_names = set(session.scalars(text("""
        SELECT table_name
        FROM information_schema.tables
        WHERE table_schema='app'
          AND table_name IN ('profiles','department_memberships')
    """)).all())
    checks["profiles_table"] = "profiles" in table_names
    checks["memberships_table"] = "department_memberships" in table_names

    if "profiles" not in table_names:
        checks.update({
            "profile_columns": None,
            "profile_primary_key": None,
            "profile_auth_foreign_key": None,
            "profile_taluka_foreign_key": None,
            "platform_role_constraint": None,
            "language_constraint": None,
            "server_defaults": None,
            "profiles_rls": None,
            "profile_integrity": None,
        })
    else:
        profile_columns = set(session.scalars(text("""
            SELECT column_name
            FROM information_schema.columns
            WHERE table_schema='app' AND table_name='profiles'
        """)).all())
        expected_profile_columns = {
            "id", "display_name", "platform_role", "preferred_language",
            "taluka_name", "is_active", "created_at", "updated_at",
        }
        checks["profile_columns"] = expected_profile_columns.issubset(profile_columns)

        checks["profile_primary_key"] = bool(session.scalar(text("""
            SELECT EXISTS (
                SELECT 1
                FROM pg_catalog.pg_constraint
                WHERE conrelid='app.profiles'::regclass
                  AND contype='p'
                  AND array_to_string(conkey::smallint[], ',') =
                      (SELECT array_to_string(
                          ARRAY(
                              SELECT attnum::smallint
                              FROM pg_catalog.pg_attribute
                              WHERE attrelid='app.profiles'::regclass
                                AND attname='id'
                          ), ','
                      ))
            )
        """)))

        foreign_keys = session.execute(text("""
            SELECT conname, pg_get_constraintdef(oid, true)
            FROM pg_catalog.pg_constraint
            WHERE conrelid='app.profiles'::regclass
              AND contype='f'
        """)).fetchall()
        checks["profile_auth_foreign_key"] = any(
            "auth.users(id)" in definition
            and "ON DELETE RESTRICT" in definition
            for _, definition in foreign_keys
        )
        checks["profile_taluka_foreign_key"] = any(
            "app.talukas(name)" in definition
            and "ON DELETE RESTRICT" in definition
            for _, definition in foreign_keys
        )

        checks["platform_role_constraint"] = bool(session.scalar(text("""
            SELECT EXISTS (
                SELECT 1
                FROM pg_catalog.pg_constraint
                WHERE conrelid='app.profiles'::regclass
                  AND contype='c'
                  AND pg_get_constraintdef(oid, true) ~
                      'CITIZEN.*STAFF.*ADMIN'
            )
        """)))
        checks["language_constraint"] = bool(session.scalar(text("""
            SELECT EXISTS (
                SELECT 1
                FROM pg_catalog.pg_constraint
                WHERE conrelid='app.profiles'::regclass
                  AND contype='c'
                  AND pg_get_constraintdef(oid, true) ~
                      'mr.*hi.*en'
            )
        """)))
        checks["profiles_rls"] = bool(session.scalar(text("""
            SELECT relrowsecurity
            FROM pg_catalog.pg_class
            WHERE oid='app.profiles'::regclass
        """)))

        checks["profile_integrity"] = bool(session.scalar(text("""
            SELECT NOT EXISTS (
                SELECT 1
                FROM app.profiles p
                LEFT JOIN auth.users u ON u.id=p.id
                WHERE u.id IS NULL
            )
            AND NOT EXISTS (
                SELECT 1 FROM app.profiles
                WHERE platform_role NOT IN ('CITIZEN','STAFF','ADMIN')
                   OR preferred_language NOT IN ('mr','hi','en')
            )
        """)))

    if "department_memberships" not in table_names:
        checks.update({
            "membership_columns": None,
            "membership_primary_key": None,
            "membership_user_foreign_key": None,
            "membership_department_foreign_key": None,
            "membership_uniqueness": None,
            "department_role_constraint": None,
            "memberships_rls": None,
            "membership_integrity": None,
        })
    else:
        membership_columns = set(session.scalars(text("""
            SELECT column_name
            FROM information_schema.columns
            WHERE table_schema='app'
              AND table_name='department_memberships'
        """)).all())
        expected_membership_columns = {
            "id", "user_id", "department_id", "department_role",
            "is_active", "created_at", "updated_at",
        }
        checks["membership_columns"] = expected_membership_columns.issubset(
            membership_columns
        )

        checks["membership_primary_key"] = bool(session.scalar(text("""
            SELECT EXISTS (
                SELECT 1
                FROM pg_catalog.pg_constraint
                WHERE conrelid='app.department_memberships'::regclass
                  AND contype='p'
            )
        """)))

        foreign_keys = session.execute(text("""
            SELECT conname, pg_get_constraintdef(oid, true)
            FROM pg_catalog.pg_constraint
            WHERE conrelid='app.department_memberships'::regclass
              AND contype='f'
        """)).fetchall()
        checks["membership_user_foreign_key"] = any(
            "app.profiles(id)" in definition
            and "ON DELETE RESTRICT" in definition
            for _, definition in foreign_keys
        )
        checks["membership_department_foreign_key"] = any(
            "app.department_directory(department_id)" in definition
            and "ON DELETE RESTRICT" in definition
            for _, definition in foreign_keys
        )

        checks["membership_uniqueness"] = bool(session.scalar(text("""
            SELECT EXISTS (
                SELECT 1
                FROM pg_catalog.pg_constraint
                WHERE conrelid='app.department_memberships'::regclass
                  AND contype='u'
                  AND pg_get_constraintdef(oid, true) ILIKE
                      '%(user_id, department_id)%'
            )
        """)))
        checks["department_role_constraint"] = bool(session.scalar(text("""
            SELECT EXISTS (
                SELECT 1
                FROM pg_catalog.pg_constraint
                WHERE conrelid='app.department_memberships'::regclass
                  AND contype='c'
                  AND pg_get_constraintdef(oid, true) ~
                      'OFFICER.*SUPERVISOR'
            )
        """)))
        checks["memberships_rls"] = bool(session.scalar(text("""
            SELECT relrowsecurity
            FROM pg_catalog.pg_class
            WHERE oid='app.department_memberships'::regclass
        """)))

        checks["membership_integrity"] = bool(session.scalar(text("""
            SELECT NOT EXISTS (
                SELECT 1
                FROM app.department_memberships m
                LEFT JOIN app.profiles p ON p.id=m.user_id
                LEFT JOIN app.department_directory d
                  ON d.department_id=m.department_id
                WHERE p.id IS NULL OR d.department_id IS NULL
            )
            AND NOT EXISTS (
                SELECT 1
                FROM app.department_memberships
                WHERE department_role NOT IN ('OFFICER','SUPERVISOR')
            )
            AND NOT EXISTS (
                SELECT 1
                FROM (
                    SELECT user_id, department_id
                    FROM app.department_memberships
                    GROUP BY user_id, department_id
                    HAVING COUNT(*) > 1
                ) duplicates
            )
        """)))

    if "profiles" in table_names or "department_memberships" in table_names:
        checks["server_defaults"] = bool(session.scalar(text("""
            SELECT
                EXISTS (
                    SELECT 1
                    FROM pg_catalog.pg_attrdef ad
                    JOIN pg_catalog.pg_attribute a
                      ON a.attrelid=ad.adrelid
                     AND a.attnum=ad.adnum
                    WHERE ad.adrelid='app.profiles'::regclass
                      AND a.attname='platform_role'
                      AND pg_get_expr(ad.adbin, ad.adrelid) ILIKE '%CITIZEN%'
                )
                AND EXISTS (
                    SELECT 1
                    FROM pg_catalog.pg_attrdef ad
                    JOIN pg_catalog.pg_attribute a
                      ON a.attrelid=ad.adrelid
                     AND a.attnum=ad.adnum
                    WHERE ad.adrelid='app.profiles'::regclass
                      AND a.attname='preferred_language'
                      AND pg_get_expr(ad.adbin, ad.adrelid) ILIKE '%mr%'
                )
                AND EXISTS (
                    SELECT 1
                    FROM pg_catalog.pg_attrdef ad
                    JOIN pg_catalog.pg_attribute a
                      ON a.attrelid=ad.adrelid
                     AND a.attnum=ad.adnum
                    WHERE ad.adrelid='app.profiles'::regclass
                      AND a.attname='is_active'
                      AND pg_get_expr(ad.adbin, ad.adrelid) ILIKE '%true%'
                )
                AND EXISTS (
                    SELECT 1
                    FROM pg_catalog.pg_attrdef ad
                    JOIN pg_catalog.pg_attribute a
                      ON a.attrelid=ad.adrelid
                     AND a.attnum=ad.adnum
                    WHERE ad.adrelid='app.department_memberships'::regclass
                      AND a.attname='is_active'
                      AND pg_get_expr(ad.adbin, ad.adrelid) ILIKE '%true%'
                )
        """)))
    else:
        checks["server_defaults"] = None

    trigger_names = set(session.scalars(text("""
        SELECT t.tgname
        FROM pg_catalog.pg_trigger t
        JOIN pg_catalog.pg_class c ON c.oid=t.tgrelid
        JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
        WHERE NOT t.tgisinternal
          AND (
              (n.nspname='auth' AND c.relname='users')
              OR
              (n.nspname='app' AND c.relname IN ('profiles','department_memberships'))
          )
    """)).all())

    checks["profile_provisioning_trigger"] = (
        "provision_app_profile_after_auth_user" in trigger_names
    )
    trigger_rows = session.execute(text("""
        SELECT n.nspname,
               c.relname,
               t.tgname,
               t.tgenabled,
               t.tgtype,
               p.proname,
               pn.nspname
        FROM pg_catalog.pg_trigger t
        JOIN pg_catalog.pg_class c ON c.oid=t.tgrelid
        JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
        JOIN pg_catalog.pg_proc p ON p.oid=t.tgfoid
        JOIN pg_catalog.pg_namespace pn ON pn.oid=p.pronamespace
        WHERE NOT t.tgisinternal
          AND t.tgname IN (
              'provision_app_profile_after_auth_user',
              'profiles_set_updated_at',
              'department_memberships_set_updated_at',
              'department_memberships_eligibility_check',
              'profiles_incompatible_change_check'
          )
    """)).fetchall()
    trigger_by_name = {row[2]: row for row in trigger_rows}

    provisioning = trigger_by_name.get("provision_app_profile_after_auth_user")
    checks["profile_provisioning_trigger"] = bool(
        provisioning
        and provisioning[0] == "auth"
        and provisioning[1] == "users"
        and provisioning[3] in {"O", "A"}
        and provisioning[5] == "provision_auth_profile"
        and provisioning[6] == "app"
    )
    checks["timestamp_triggers"] = (
        "profiles_set_updated_at" in trigger_names
        and "department_memberships_set_updated_at" in trigger_names
    )
    eligibility = trigger_by_name.get("department_memberships_eligibility_check")
    incompatible = trigger_by_name.get("profiles_incompatible_change_check")
    checks["eligibility_trigger"] = bool(
        eligibility
        and eligibility[0] == "app"
        and eligibility[1] == "department_memberships"
        and eligibility[3] in {"O", "A"}
        and eligibility[5] == "ensure_department_membership_eligible"
        and eligibility[6] == "app"
    )
    checks["profile_transition_trigger"] = bool(
        incompatible
        and incompatible[0] == "app"
        and incompatible[1] == "profiles"
        and incompatible[3] in {"O", "A"}
        and incompatible[5] == "prevent_incompatible_profile_changes"
        and incompatible[6] == "app"
    )

    function_security = session.execute(text("""
        SELECT p.proname, p.prosecdef, p.proconfig
        FROM pg_catalog.pg_proc p
        JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='app'
          AND p.proname IN (
              'provision_auth_profile',
              'ensure_department_membership_eligible',
              'prevent_incompatible_profile_changes'
          )
    """)).fetchall()
    function_security_by_name = {
        name: (security_definer, config)
        for name, security_definer, config in function_security
    }
    provision = function_security_by_name.get("provision_auth_profile")
    provision_config = provision[1] if provision else None
    provision_search_path_safe = bool(
        provision_config
        and isinstance(provision_config, (list, tuple))
        and any(
            value.replace(" ", "") == 'search_path=""'
            for value in provision_config
        )
    )
    checks["trigger_function_security"] = bool(
        provision
        and provision[0]
        and provision_search_path_safe
    )

    index_names = set(session.scalars(text("""
        SELECT pg_get_indexdef(indexrelid)
        FROM pg_catalog.pg_index
        WHERE indrelid IN (
            'app.profiles'::regclass,
            'app.department_memberships'::regclass
        )
          AND indisvalid
          AND indisready
    """)).all())
    index_definitions = "\n".join(index_names)
    checks["required_indexes"] = bool(
        "profiles_platform_role_active_idx" in index_definitions
        and " (platform_role)" in index_definitions
        and "WHERE is_active" in index_definitions
        and "profiles_taluka_name_idx" in index_definitions
        and " (taluka_name)" in index_definitions
        and "WHERE (taluka_name IS NOT NULL)" in index_definitions
        and "department_memberships_active_department_role_idx" in index_definitions
        and " (department_id, department_role, user_id)" in index_definitions
        and "department_memberships_active_user_idx" in index_definitions
        and " (user_id, department_id)" in index_definitions
        and "department_memberships_pkey" in index_definitions
        and "department_memberships_user_department_key" in index_definitions
        and "UNIQUE" in index_definitions
    )

    privilege_state = session.scalar(text("""
        WITH roles_present AS (
            SELECT
                EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname='anon') AS anon_present,
                EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname='authenticated') AS authenticated_present
        ),
        effective AS (
            SELECT r.role_name, r.object_name,
                   pg_catalog.has_table_privilege(r.role_name, r.object_name, 'SELECT') AS can_select,
                   pg_catalog.has_table_privilege(r.role_name, r.object_name, 'INSERT') AS can_insert,
                   pg_catalog.has_table_privilege(r.role_name, r.object_name, 'UPDATE') AS can_update,
                   pg_catalog.has_table_privilege(r.role_name, r.object_name, 'DELETE') AS can_delete,
                   pg_catalog.has_table_privilege(r.role_name, r.object_name, 'TRUNCATE') AS can_truncate,
                   pg_catalog.has_table_privilege(r.role_name, r.object_name, 'REFERENCES') AS can_references,
                   pg_catalog.has_table_privilege(r.role_name, r.object_name, 'TRIGGER') AS can_trigger
            FROM (VALUES
                ('anon','app.profiles'),
                ('anon','app.department_memberships'),
                ('authenticated','app.profiles'),
                ('authenticated','app.department_memberships')
            ) AS r(role_name, object_name)
        )
        SELECT rp.anon_present
               AND rp.authenticated_present
               AND NOT EXISTS (
                   SELECT 1 FROM effective
                   WHERE can_select OR can_insert OR can_update OR can_delete
                      OR can_truncate OR can_references OR can_trigger
               )
        FROM roles_present rp
    """))
    sensitive_column_grants = session.scalar(text("""
        SELECT NOT EXISTS (
            SELECT 1
            FROM (VALUES
                ('anon','app.profiles','id'),
                ('anon','app.profiles','platform_role'),
                ('anon','app.profiles','is_active'),
                ('anon','app.department_memberships','user_id'),
                ('anon','app.department_memberships','department_id'),
                ('anon','app.department_memberships','department_role'),
                ('anon','app.department_memberships','is_active'),
                ('authenticated','app.profiles','id'),
                ('authenticated','app.profiles','platform_role'),
                ('authenticated','app.profiles','is_active'),
                ('authenticated','app.department_memberships','user_id'),
                ('authenticated','app.department_memberships','department_id'),
                ('authenticated','app.department_memberships','department_role'),
                ('authenticated','app.department_memberships','is_active')
            ) AS c(role_name, table_name, column_name)
            WHERE pg_catalog.has_column_privilege(
                      c.role_name,
                      c.table_name,
                      c.column_name,
                      'SELECT'
                  )
               OR pg_catalog.has_column_privilege(
                      c.role_name,
                      c.table_name,
                      c.column_name,
                      'INSERT'
                  )
               OR pg_catalog.has_column_privilege(
                      c.role_name,
                      c.table_name,
                      c.column_name,
                      'UPDATE'
                  )
               OR pg_catalog.has_column_privilege(
                      c.role_name,
                      c.table_name,
                      c.column_name,
                      'REFERENCES'
                  )
        )
    """))
    checks["restricted_client_privileges"] = bool(
        privilege_state and sensitive_column_grants
    )

    checks["reference_data_integrity"] = bool(session.scalar(text("""
        SELECT
            (SELECT COUNT(*) FROM app.department_directory)=20
            AND (SELECT COUNT(*) FROM app.grievance_category_master)=30
            AND (SELECT COUNT(*) FROM app.mock_grievance_history)=800
            AND (SELECT COUNT(*) FROM app.talukas)=16
    """)))

    synthetic_canaries = (
        "postgresql://user:password@localhost/test",
        "synthetic-password",
        "synthetic@example.invalid",
        "synthetic-phone",
        "Bearer synthetic-access-token",
        "synthetic-refresh-token",
        "synthetic-supabase-api-key",
        "synthetic-identity-metadata",
    )
    checks["credential_redaction"] = all(
        redact_sensitive_text(canary) == "[REDACTED]"
        for canary in synthetic_canaries
    )

    return checks


def verify_identity() -> int:
    output = io.StringIO()
    results = VerificationResults()
    diagnostic_message: str | None = None

    session = None
    pool = None
    stage = "configuration"
    transaction_initialized = False
    try:
        stage = "engine_initialization"
        session = get_session_factory()()
        pool = get_engine().pool
        results.record("database_connection", True)
        stage = "read_only_transaction"
        connection = session.connection()
        connection.execute(text("SET TRANSACTION READ ONLY"))
        read_only = connection.execute(
            text("SHOW transaction_read_only")
        ).scalar_one() == "on"
        transaction_initialized = read_only
        results.record("database_connection", True)
        results.record("database_read_only", read_only)

        if not read_only:
            raise DatabaseConfigurationError(
                "Identity verification requires a read-only transaction."
            )

        stage = "identity_schema_inspection"
        for name, result in verify_identity_schema(session).items():
            results.record(name, result)

        for name in MANDATORY_CHECKS:
            if name not in results.checks:
                results.record(name, None)
    except DatabaseConfigurationError as exc:
        if session is not None:
            results.record("database_connection", True)
            results.record(
                "database_read_only",
                False if stage == "read_only_transaction" else None,
            )
        else:
            results.record("database_connection", False)
            results.record("database_read_only", None)
        diagnostic_message = sanitized_exception_diagnostic(stage, exc)
        for name in MANDATORY_CHECKS:
            if name not in results.checks:
                results.record(name, None)
    except SQLAlchemyError as exc:
        if session is not None:
            results.record("database_connection", True)
            results.record(
                "database_read_only",
                True if transaction_initialized else None,
            )
        else:
            results.record("database_connection", False)
            results.record("database_read_only", None)
        diagnostic_message = sanitized_exception_diagnostic(stage, exc)
        for name in MANDATORY_CHECKS:
            if name not in results.checks:
                results.record(name, None)
    finally:
        if session is not None:
            if stage != "configuration":
                try:
                    session.rollback()
                except SQLAlchemyError:
                    pass
            session.close()
            if pool is not None:
                results.record(
                    "session_cleanup",
                    pool.checkedout() == 0,
                )
        dispose_engine()

    print("NYAY SAATHI - PHASE 4A IDENTITY VERIFICATION", file=output)
    print("\nDATABASE", file=output)
    _status(output, "Connection", results.checks.get("database_connection"))
    _status(output, "Read-only transaction", results.checks.get("database_read_only"))
    _status(output, "Supabase Auth schema", results.checks.get("auth_users_available"))

    print("\nIDENTITY SCHEMA", file=output)
    _status(output, "Profiles table", results.checks.get("profiles_table"))
    _status(output, "Memberships table", results.checks.get("memberships_table"))
    _status(output, "Primary keys", aggregate_check_status([
        results.checks.get("profile_primary_key"),
        results.checks.get("membership_primary_key"),
    ]))
    _status(output, "Foreign keys", aggregate_check_status([
        results.checks.get("profile_auth_foreign_key"),
        results.checks.get("profile_taluka_foreign_key"),
        results.checks.get("membership_user_foreign_key"),
        results.checks.get("membership_department_foreign_key"),
    ]))
    _status(output, "Constraints", aggregate_check_status([
        results.checks.get("membership_uniqueness"),
        results.checks.get("platform_role_constraint"),
        results.checks.get("department_role_constraint"),
        results.checks.get("language_constraint"),
    ]))
    _status(output, "Indexes", results.checks.get("required_indexes"))

    print("\nPROVISIONING", file=output)
    _status(output, "Profile signup trigger", results.checks.get("profile_provisioning_trigger"))
    _status(output, "Trigger function security", results.checks.get("trigger_function_security"))
    _status(output, "Timestamp maintenance", results.checks.get("timestamp_triggers"))

    print("\nSECURITY", file=output)
    _status(output, "Profiles RLS", results.checks.get("profiles_rls"))
    _status(output, "Memberships RLS", results.checks.get("memberships_rls"))
    _status(output, "Restricted client privileges", results.checks.get("restricted_client_privileges"))

    print("\nINTEGRITY", file=output)
    _status(output, "Profile integrity", results.checks.get("profile_integrity"))
    _status(output, "Membership integrity", results.checks.get("membership_integrity"))
    _status(output, "Credential redaction", results.checks.get("credential_redaction"))

    print("\nREFERENCE DATA", file=output)
    _status(output, "Reference data integrity", results.checks.get("reference_data_integrity"))

    if diagnostic_message is not None:
        print(f"\nDIAGNOSTIC {diagnostic_message}", file=output)

    passed = results.complete()
    print(
        "\nFINAL RESULT                        "
        + ("PASS" if passed else "FAIL"),
        file=output,
    )
    print(output.getvalue(), end="")
    return 0 if passed else 1


def main() -> int:
    return verify_identity()


if __name__ == "__main__":
    raise SystemExit(main())
