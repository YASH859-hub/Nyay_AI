from __future__ import annotations

import io
import re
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
    "signup_trigger",
    "profile_timestamp_trigger",
    "membership_timestamp_trigger",
    "eligibility_trigger",
    "profile_transition_trigger",
    "profile_provisioning_trigger",
    "provisioning_function_security",
    "eligibility_function_security",
    "profile_transition_function_security",
    "timestamp_function_security",
    "protected_function_execute_privileges",
    "required_indexes",
    "profiles_pkey_index",
    "profiles_platform_role_active_index",
    "profiles_taluka_name_index",
    "memberships_pkey_index",
    "memberships_user_department_index",
    "memberships_active_department_role_index",
    "memberships_active_user_index",
    "profiles_rls",
    "memberships_rls",
    "restricted_client_privileges",
    "client_table_privileges",
    "client_column_privileges",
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


TRIGGER_BITS = {
    "row": 1,
    "before": 2,
    "insert": 4,
    "delete": 8,
    "update": 16,
    "truncate": 32,
    "instead": 64,
}


def _trigger_contract(
    row,
    *,
    parent_schema: str,
    parent_table: str,
    function_schema: str,
    function_name: str,
    timing: str,
    events: set[str],
) -> bool:
    if row is None:
        return False
    if getattr(row, "tgqual", None) is not None:
        return False
    if getattr(row, "tgargs", None):
        return False
    if row.enabled not in {"O", "A"}:
        return False
    if row.parent_schema != parent_schema or row.parent_table != parent_table:
        return False
    if row.function_schema != function_schema or row.function_name != function_name:
        return False
    tgtype = int(row.tgtype)
    if bool(tgtype & TRIGGER_BITS["row"]) is not True:
        return False
    if timing == "BEFORE" and not bool(tgtype & TRIGGER_BITS["before"]):
        return False
    if timing == "AFTER" and bool(tgtype & TRIGGER_BITS["before"]):
        return False
    if timing == "AFTER" and bool(tgtype & TRIGGER_BITS["instead"]):
        return False
    actual_events = {
        name for name, bit in (
            ("INSERT", TRIGGER_BITS["insert"]),
            ("DELETE", TRIGGER_BITS["delete"]),
            ("UPDATE", TRIGGER_BITS["update"]),
            ("TRUNCATE", TRIGGER_BITS["truncate"]),
        ) if tgtype & bit
    }
    return actual_events == events


def _decode_update_columns(row) -> set[str]:
    names = row.update_columns
    if not names:
        return set()
    return {name for name in names if name}


def _strip_outer_parentheses(expression: str) -> str:
    expression = re.sub(r"\s+", "", expression)
    while expression.startswith("(") and expression.endswith(")"):
        depth = 0
        encloses_all = True
        for index, char in enumerate(expression):
            if char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
                if depth == 0 and index != len(expression) - 1:
                    encloses_all = False
                    break
        if not encloses_all:
            break
        expression = expression[1:-1]
    return expression


def _exact_check_constraint(
    session,
    *,
    table: str,
    column: str,
    allowed: set[str],
) -> bool:
    rows = session.execute(text("""
        SELECT con.conname,
               con.convalidated,
               pg_catalog.pg_get_expr(con.conbin, con.conrelid) AS expression,
               ARRAY(
                   SELECT att.attname
                   FROM pg_catalog.pg_attribute att
                   WHERE att.attrelid=con.conrelid
                     AND att.attnum=ANY(con.conkey)
                   ORDER BY att.attnum
               ) AS constrained_columns
        FROM pg_catalog.pg_constraint con
        WHERE con.conrelid='app.{table}'::regclass
          AND con.contype='c'
    """.format(table=table))).fetchall()
    matches = []
    for row in rows:
        if list(row.constrained_columns or []) != [column]:
            continue
        if not row.convalidated:
            continue
        expression = _strip_outer_parentheses(
            str(row.expression or "").lower()
        )
        match = re.fullmatch(
            re.escape(column.lower())
            + r"=any\(array\[(.*?)\]\)",
            expression,
        )
        if match is None:
            continue
        values = set()
        for item in match.group(1).split(","):
            item = re.sub(r"::[a-z]+$", "", item)
            item = item.strip().strip("'")
            if item:
                values.add(item)
        if values:
            matches.append(values)
    expected = {value.lower() for value in allowed}
    return len(matches) == 1 and matches[0] == expected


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

        checks["platform_role_constraint"] = _exact_check_constraint(
            session,
            table="profiles",
            column="platform_role",
            allowed={"CITIZEN", "STAFF", "ADMIN"},
        )
        checks["language_constraint"] = _exact_check_constraint(
            session,
            table="profiles",
            column="preferred_language",
            allowed={"mr", "hi", "en"},
        )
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
        checks["department_role_constraint"] = _exact_check_constraint(
            session,
            table="department_memberships",
            column="department_role",
            allowed={"OFFICER", "SUPERVISOR"},
        )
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

    trigger_rows = session.execute(text("""
        SELECT n.nspname AS parent_schema,
               c.relname AS parent_table,
               t.tgname AS trigger_name,
               t.tgenabled AS enabled,
               t.tgtype AS tgtype,
               t.tgattr,
               t.tgqual,
               t.tgargs,
               ARRAY(
                   SELECT att.attname
                   FROM pg_catalog.pg_attribute att
                   WHERE att.attrelid=c.oid
                     AND att.attnum=ANY(t.tgattr::smallint[])
                   ORDER BY att.attnum
               ) AS update_columns,
               p.proname AS function_name,
               pn.nspname AS function_schema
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
    trigger_by_name = {row.trigger_name: row for row in trigger_rows}

    provisioning = trigger_by_name.get("provision_app_profile_after_auth_user")
    checks["signup_trigger"] = _trigger_contract(
        provisioning,
        parent_schema="auth",
        parent_table="users",
        function_schema="app",
        function_name="provision_auth_profile",
        timing="AFTER",
        events={"INSERT"},
    )
    checks["profile_provisioning_trigger"] = checks["signup_trigger"]

    profiles_timestamp = trigger_by_name.get("profiles_set_updated_at")
    membership_timestamp = trigger_by_name.get("department_memberships_set_updated_at")
    checks["profile_timestamp_trigger"] = _trigger_contract(
        profiles_timestamp,
        parent_schema="app",
        parent_table="profiles",
        function_schema="app",
        function_name="set_identity_updated_at",
        timing="BEFORE",
        events={"UPDATE"},
    )
    checks["membership_timestamp_trigger"] = _trigger_contract(
        membership_timestamp,
        parent_schema="app",
        parent_table="department_memberships",
        function_schema="app",
        function_name="set_identity_updated_at",
        timing="BEFORE",
        events={"UPDATE"},
    )
    checks["timestamp_triggers"] = bool(
        checks["profile_timestamp_trigger"] is True
        and checks["membership_timestamp_trigger"] is True
    )

    eligibility = trigger_by_name.get("department_memberships_eligibility_check")
    checks["eligibility_trigger"] = bool(
        _trigger_contract(
            eligibility,
            parent_schema="app",
            parent_table="department_memberships",
            function_schema="app",
            function_name="ensure_department_membership_eligible",
            timing="BEFORE",
            events={"INSERT", "UPDATE"},
        )
        and eligibility is not None
        and set(_decode_update_columns(eligibility)) == {"user_id", "is_active"}
    )

    incompatible = trigger_by_name.get("profiles_incompatible_change_check")
    checks["profile_transition_trigger"] = bool(
        _trigger_contract(
            incompatible,
            parent_schema="app",
            parent_table="profiles",
            function_schema="app",
            function_name="prevent_incompatible_profile_changes",
            timing="BEFORE",
            events={"UPDATE"},
        )
        and incompatible is not None
        and set(_decode_update_columns(incompatible)) == {"platform_role", "is_active"}
    )

    function_rows = session.execute(text("""
        SELECT pn.nspname AS function_schema,
               p.proname AS function_name,
               p.pronargs AS argument_count,
               p.prosecdef AS security_definer,
               p.proconfig AS proconfig,
               rt.typname AS return_type
        FROM pg_catalog.pg_proc p
        JOIN pg_catalog.pg_namespace pn ON pn.oid=p.pronamespace
        JOIN pg_catalog.pg_type rt ON rt.oid=p.prorettype
        WHERE pn.nspname='app'
          AND p.proname IN (
              'provision_auth_profile',
              'ensure_department_membership_eligible',
              'prevent_incompatible_profile_changes',
              'set_identity_updated_at'
          )
    """)).fetchall()
    function_by_name = {row.function_name: row for row in function_rows}

    def function_security_check(name: str, *, security_definer: bool) -> bool:
        row = function_by_name.get(name)
        if row is None:
            return False
        if row.function_schema != "app" or row.argument_count != 0:
            return False
        if row.return_type != "trigger":
            return False
        if bool(row.security_definer) != security_definer:
            return False
        config = row.proconfig
        if not config or not isinstance(config, (list, tuple)):
            return False
        exact = [str(value).replace(" ", "") for value in config]
        return exact == ['search_path=""']

    checks["provisioning_function_security"] = function_security_check(
        "provision_auth_profile", security_definer=True
    )
    checks["eligibility_function_security"] = function_security_check(
        "ensure_department_membership_eligible", security_definer=True
    )
    checks["profile_transition_function_security"] = function_security_check(
        "prevent_incompatible_profile_changes", security_definer=True
    )
    checks["timestamp_function_security"] = function_security_check(
        "set_identity_updated_at", security_definer=False
    )

    protected_function_grants = session.scalar(text("""
        SELECT NOT EXISTS (
            SELECT 1
            FROM (VALUES
                ('anon', 'app.provision_auth_profile()'),
                ('anon', 'app.ensure_department_membership_eligible()'),
                ('anon', 'app.prevent_incompatible_profile_changes()'),
                ('anon', 'app.set_identity_updated_at()'),
                ('authenticated', 'app.provision_auth_profile()'),
                ('authenticated', 'app.ensure_department_membership_eligible()'),
                ('authenticated', 'app.prevent_incompatible_profile_changes()'),
                ('authenticated', 'app.set_identity_updated_at()')
            ) AS f(role_name, function_signature)
            WHERE pg_catalog.has_function_privilege(
                f.role_name,
                f.function_signature,
                'EXECUTE'
            )
        )
    """))
    checks["protected_function_execute_privileges"] = bool(protected_function_grants)

    index_rows = session.execute(text("""
        SELECT ic.relname AS index_name,
               tn.nspname AS table_schema,
               tc.relname AS table_name,
               am.amname AS access_method,
               i.indisprimary,
               i.indisunique,
               i.indisvalid,
               i.indisready,
               pg_catalog.pg_get_expr(i.indpred, i.indrelid) AS predicate,
               ARRAY(
                   SELECT a.attname
                   FROM unnest(i.indkey::smallint[]) WITH ORDINALITY k(attnum, ord)
                   JOIN pg_catalog.pg_attribute a
                     ON a.attrelid=i.indrelid
                    AND a.attnum=k.attnum
                   WHERE k.attnum <> 0
                   ORDER BY k.ord
               ) AS key_columns
        FROM pg_catalog.pg_index i
        JOIN pg_catalog.pg_class ic ON ic.oid=i.indexrelid
        JOIN pg_catalog.pg_namespace in_s ON in_s.oid=ic.relnamespace
        JOIN pg_catalog.pg_class tc ON tc.oid=i.indrelid
        JOIN pg_catalog.pg_namespace tn ON tn.oid=tc.relnamespace
        JOIN pg_catalog.pg_am am ON am.oid=ic.relam
        WHERE in_s.nspname='app'
          AND tn.nspname='app'
          AND tc.relname IN ('profiles','department_memberships')
    """)).fetchall()
    index_by_name = {row.index_name: row for row in index_rows}

    def check_index(
        name: str,
        table: str,
        columns: list[str],
        *,
        primary: bool = False,
        unique: bool = False,
        predicate: str | None = None,
    ) -> bool:
        row = index_by_name.get(name)
        if row is None:
            return False
        if row.table_schema != "app" or row.table_name != table:
            return False
        if row.access_method != "btree":
            return False
        if not row.indisvalid or not row.indisready:
            return False
        if bool(row.indisprimary) != primary or bool(row.indisunique) != unique:
            return False
        if list(row.key_columns or []) != columns:
            return False
        actual_predicate = " ".join(str(row.predicate or "").split()).lower()
        if predicate is None:
            return actual_predicate == ""
        return actual_predicate == predicate.lower()

    checks["profiles_pkey_index"] = check_index(
        "profiles_pkey", "profiles", ["id"], primary=True, unique=True
    )
    checks["profiles_platform_role_active_index"] = check_index(
        "profiles_platform_role_active_idx",
        "profiles",
        ["platform_role"],
        predicate="is_active",
    )
    checks["profiles_taluka_name_index"] = check_index(
        "profiles_taluka_name_idx",
        "profiles",
        ["taluka_name"],
        predicate="(taluka_name IS NOT NULL)",
    )
    checks["memberships_pkey_index"] = check_index(
        "department_memberships_pkey",
        "department_memberships",
        ["id"],
        primary=True,
        unique=True,
    )
    checks["memberships_user_department_index"] = check_index(
        "department_memberships_user_department_key",
        "department_memberships",
        ["user_id", "department_id"],
        unique=True,
    )
    checks["memberships_active_department_role_index"] = check_index(
        "department_memberships_active_department_role_idx",
        "department_memberships",
        ["department_id", "department_role", "user_id"],
        predicate="is_active",
    )
    checks["memberships_active_user_index"] = check_index(
        "department_memberships_active_user_idx",
        "department_memberships",
        ["user_id", "department_id"],
        predicate="is_active",
    )
    checks["required_indexes"] = all(
        checks[name] is True
        for name in (
            "profiles_pkey_index",
            "profiles_platform_role_active_index",
            "profiles_taluka_name_index",
            "memberships_pkey_index",
            "memberships_user_department_index",
            "memberships_active_department_role_index",
            "memberships_active_user_index",
        )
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
    client_column_grants = session.scalar(text("""
        SELECT NOT EXISTS (
            SELECT 1
            FROM (VALUES
                ('anon','app.profiles'),
                ('anon','app.department_memberships'),
                ('authenticated','app.profiles'),
                ('authenticated','app.department_memberships')
            ) AS c(role_name, table_name)
            WHERE pg_catalog.has_any_column_privilege(c.role_name, c.table_name, 'SELECT')
               OR pg_catalog.has_any_column_privilege(c.role_name, c.table_name, 'INSERT')
               OR pg_catalog.has_any_column_privilege(c.role_name, c.table_name, 'UPDATE')
               OR pg_catalog.has_any_column_privilege(c.role_name, c.table_name, 'REFERENCES')
        )
    """))
    checks["client_table_privileges"] = bool(privilege_state)
    checks["client_column_privileges"] = bool(client_column_grants)
    checks["restricted_client_privileges"] = bool(
        privilege_state and client_column_grants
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
    physical_connection_acquired = False
    try:
        stage = "engine_initialization"
        session_factory = get_session_factory()
        engine = get_engine()
        pool = engine.pool
        stage = "session_created"
        session = session_factory()
        stage = "physical_connection_acquired"
        connection = session.connection()
        physical_connection_acquired = True
        results.record("database_connection", True)
        stage = "read_only_transaction"
        connection.execute(text("SET TRANSACTION READ ONLY"))
        read_only = connection.execute(
            text("SHOW transaction_read_only")
        ).scalar_one() == "on"
        connection.execute(text("SELECT 1")).scalar_one()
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
        if physical_connection_acquired:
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
        if physical_connection_acquired:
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
    _status(output, "Session cleanup", results.checks.get("session_cleanup"))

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
    _status(output, "Profiles PKEY index", results.checks.get("profiles_pkey_index"))
    _status(output, "Profiles role index", results.checks.get("profiles_platform_role_active_index"))
    _status(output, "Profiles taluka index", results.checks.get("profiles_taluka_name_index"))
    _status(output, "Membership PKEY index", results.checks.get("memberships_pkey_index"))
    _status(output, "Membership unique index", results.checks.get("memberships_user_department_index"))
    _status(output, "Active department role index", results.checks.get("memberships_active_department_role_index"))
    _status(output, "Active user index", results.checks.get("memberships_active_user_index"))

    print("\nPROVISIONING", file=output)
    _status(output, "Profile signup trigger", results.checks.get("profile_provisioning_trigger"))
    _status(output, "Profile timestamp trigger", results.checks.get("profile_timestamp_trigger"))
    _status(output, "Membership timestamp trigger", results.checks.get("membership_timestamp_trigger"))
    _status(output, "Membership eligibility trigger", results.checks.get("eligibility_trigger"))
    _status(output, "Profile transition trigger", results.checks.get("profile_transition_trigger"))
    _status(output, "Provisioning function security", results.checks.get("provisioning_function_security"))
    _status(output, "Eligibility function security", results.checks.get("eligibility_function_security"))
    _status(output, "Transition function security", results.checks.get("profile_transition_function_security"))
    _status(output, "Timestamp function security", results.checks.get("timestamp_function_security"))
    _status(output, "Protected function EXECUTE", results.checks.get("protected_function_execute_privileges"))

    print("\nSECURITY", file=output)
    _status(output, "Profiles RLS", results.checks.get("profiles_rls"))
    _status(output, "Memberships RLS", results.checks.get("memberships_rls"))
    _status(output, "Client roles", results.checks.get("required_client_roles") if "required_client_roles" in results.checks else results.checks.get("restricted_client_privileges"))
    _status(output, "Client table privileges", results.checks.get("client_table_privileges"))
    _status(output, "Client column privileges", results.checks.get("client_column_privileges"))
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
