-- Phase 4C Read-Only Citizen Profile and Staff Provisioning Verification
-- Compatible with PostgreSQL 17 and Supabase SQL Editor.
-- Executes strictly inside READ ONLY transaction and rolls back cleanly.

BEGIN TRANSACTION READ ONLY;

-- Query 01 — Identity and reference table existence
SELECT
    req.schema_name,
    req.table_name,
    (pg_catalog.to_regclass(format('%I.%I', req.schema_name, req.table_name)) IS NOT NULL) AS exists_in_db
FROM (
    VALUES
        ('app', 'profiles'),
        ('app', 'department_memberships'),
        ('auth', 'users'),
        ('app', 'talukas'),
        ('app', 'department_directory')
) AS req(schema_name, table_name)
ORDER BY req.schema_name, req.table_name;

-- Query 02 — Profile column verification
SELECT
    c.column_name,
    c.data_type,
    c.character_maximum_length,
    c.is_nullable,
    c.column_default
FROM information_schema.columns AS c
WHERE c.table_schema = 'app'
  AND c.table_name = 'profiles'
ORDER BY c.ordinal_position;

-- Query 03 — Profile and membership constraints
SELECT
    n.nspname AS schema_name,
    cls.relname AS table_name,
    con.conname AS constraint_name,
    con.contype AS constraint_type,
    con.convalidated AS is_validated,
    pg_catalog.pg_get_constraintdef(con.oid, true) AS definition
FROM pg_catalog.pg_constraint AS con
JOIN pg_catalog.pg_class AS cls
  ON cls.oid = con.conrelid
JOIN pg_catalog.pg_namespace AS n
  ON n.oid = cls.relnamespace
WHERE n.nspname = 'app'
  AND cls.relname IN ('profiles', 'department_memberships')
ORDER BY cls.relname, con.contype, con.conname;

-- Query 04 — Trigger configuration and function security
WITH expected_triggers(
    parent_schema,
    parent_table,
    trigger_name,
    expected_timing,
    expected_events,
    expected_update_columns,
    expected_fn_schema,
    expected_fn_name,
    expected_secdef
) AS (
    VALUES
        ('auth', 'users', 'provision_app_profile_after_auth_user', 'AFTER', 'INSERT', ARRAY[]::text[], 'app', 'provision_auth_profile', true),
        ('app', 'profiles', 'profiles_set_updated_at', 'BEFORE', 'UPDATE', ARRAY[]::text[], 'app', 'set_identity_updated_at', false),
        ('app', 'profiles', 'profiles_incompatible_change_check', 'BEFORE', 'UPDATE', ARRAY['is_active', 'platform_role']::text[], 'app', 'prevent_incompatible_profile_changes', true),
        ('app', 'department_memberships', 'department_memberships_set_updated_at', 'BEFORE', 'UPDATE', ARRAY[]::text[], 'app', 'set_identity_updated_at', false),
        ('app', 'department_memberships', 'department_memberships_eligibility_check', 'BEFORE', 'INSERT, UPDATE', ARRAY['is_active', 'user_id']::text[], 'app', 'ensure_department_membership_eligible', true)
),
actual_triggers AS (
    SELECT
        n.nspname AS table_schema,
        cls.relname AS table_name,
        t.tgname AS trigger_name,
        t.tgenabled AS enabled_state,
        ((t.tgtype & 1) <> 0) AS row_level,
        CASE
            WHEN (t.tgtype & 2) <> 0 THEN 'BEFORE'
            WHEN (t.tgtype & 64) <> 0 THEN 'INSTEAD OF'
            ELSE 'AFTER'
        END AS timing,
        concat_ws(
            ', ',
            CASE WHEN (t.tgtype & 4) <> 0 THEN 'INSERT' END,
            CASE WHEN (t.tgtype & 8) <> 0 THEN 'DELETE' END,
            CASE WHEN (t.tgtype & 16) <> 0 THEN 'UPDATE' END,
            CASE WHEN (t.tgtype & 32) <> 0 THEN 'TRUNCATE' END
        ) AS operation,
        ARRAY(
            SELECT att.attname::text
            FROM pg_catalog.pg_attribute AS att
            WHERE att.attrelid = cls.oid
              AND att.attnum = ANY(t.tgattr::smallint[])
            ORDER BY att.attname::text
        ) AS update_columns,
        (t.tgqual IS NOT NULL OR coalesce(octet_length(t.tgargs), 0) > 0) AS has_extra_qual_or_args,
        fn_ns.nspname AS function_schema,
        p.proname AS function_name,
        p.pronargs AS function_args,
        rt.typname AS function_return_type,
        p.prosecdef AS security_definer,
        ARRAY(
            SELECT replace(cfg, ' ', '')
            FROM unnest(coalesce(p.proconfig, ARRAY[]::text[])) AS cfg
        ) AS normalized_config,
        (
            p.proacl IS NOT NULL
            AND NOT EXISTS (
                SELECT 1
                FROM pg_catalog.aclexplode(p.proacl) AS ax
                WHERE ax.grantee = 0 AND ax.privilege_type = 'EXECUTE'
            )
            AND NOT EXISTS (
                SELECT 1
                FROM pg_catalog.pg_roles AS pr
                WHERE pr.rolname IN ('anon', 'authenticated')
                  AND pg_catalog.has_function_privilege(pr.rolname, p.oid, 'EXECUTE')
            )
        ) AS execute_restricted
    FROM pg_catalog.pg_trigger AS t
    JOIN pg_catalog.pg_class AS cls
      ON cls.oid = t.tgrelid
    JOIN pg_catalog.pg_namespace AS n
      ON n.oid = cls.relnamespace
    JOIN pg_catalog.pg_proc AS p
      ON p.oid = t.tgfoid
    JOIN pg_catalog.pg_namespace AS fn_ns
      ON fn_ns.oid = p.pronamespace
    JOIN pg_catalog.pg_type AS rt
      ON rt.oid = p.prorettype
    WHERE NOT t.tgisinternal
)
SELECT
    e.parent_schema AS table_schema,
    e.parent_table AS table_name,
    e.trigger_name,
    (a.trigger_name IS NOT NULL) AS present,
    a.enabled_state,
    a.row_level,
    a.timing,
    a.operation,
    a.update_columns,
    a.function_schema || '.' || a.function_name AS function_name,
    a.security_definer,
    a.normalized_config,
    a.execute_restricted,
    (
        a.trigger_name IS NOT NULL
        AND a.enabled_state IN ('O', 'A')
        AND a.row_level IS TRUE
        AND a.timing = e.expected_timing
        AND a.operation = e.expected_events
        AND a.update_columns = e.expected_update_columns
        AND a.has_extra_qual_or_args IS FALSE
        AND a.function_schema = e.expected_fn_schema
        AND a.function_name = e.expected_fn_name
        AND a.function_args = 0
        AND a.function_return_type = 'trigger'
        AND a.security_definer = e.expected_secdef
        AND a.normalized_config = ARRAY['search_path=""']::text[]
        AND a.execute_restricted IS TRUE
    ) AS trigger_contract_valid
FROM expected_triggers AS e
LEFT JOIN actual_triggers AS a
  ON a.table_schema = e.parent_schema
 AND a.table_name = e.parent_table
 AND a.trigger_name = e.trigger_name
ORDER BY e.parent_schema, e.parent_table, e.trigger_name;

-- Query 05 — RLS and effective privileges (anon, authenticated, and PUBLIC)
WITH role_check AS (
    SELECT
        EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'anon') AS anon_present,
        EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'authenticated') AS authenticated_present
)
SELECT
    n.nspname AS schema_name,
    c.relname AS table_name,
    c.relrowsecurity AS rls_enabled,
    c.relforcerowsecurity AS force_rls,
    rc.anon_present,
    rc.authenticated_present,
    (
        SELECT COUNT(*)
        FROM pg_catalog.pg_roles AS pr
        CROSS JOIN (
            VALUES ('SELECT'), ('INSERT'), ('UPDATE'), ('DELETE'),
                   ('TRUNCATE'), ('REFERENCES'), ('TRIGGER')
        ) AS priv(privilege_type)
        WHERE pr.rolname IN ('anon', 'authenticated')
          AND pg_catalog.has_table_privilege(pr.rolname, format('%I.%I', n.nspname, c.relname), priv.privilege_type)
    ) AS exposed_table_privileges,
    (
        SELECT COUNT(*)
        FROM pg_catalog.pg_roles AS pr
        CROSS JOIN (
            VALUES ('SELECT'), ('INSERT'), ('UPDATE'), ('REFERENCES')
        ) AS priv(privilege_type)
        WHERE pr.rolname IN ('anon', 'authenticated')
          AND pg_catalog.has_any_column_privilege(pr.rolname, format('%I.%I', n.nspname, c.relname), priv.privilege_type)
    ) AS exposed_column_privileges,
    COALESCE(
        (
            SELECT COUNT(*)
            FROM information_schema.role_table_grants AS tg
            WHERE tg.table_schema = n.nspname
              AND tg.table_name = c.relname
              AND tg.grantee = 'PUBLIC'
        ),
        0
    ) + COALESCE(
        (
            SELECT COUNT(*)
            FROM information_schema.role_column_grants AS cg
            WHERE cg.table_schema = n.nspname
              AND cg.table_name = c.relname
              AND cg.grantee = 'PUBLIC'
        ),
        0
    ) AS exposed_public_grants
FROM pg_catalog.pg_class AS c
JOIN pg_catalog.pg_namespace AS n
  ON n.oid = c.relnamespace
CROSS JOIN role_check AS rc
WHERE n.nspname = 'app'
  AND c.relname IN ('profiles', 'department_memberships')
ORDER BY c.relname;

-- Query 06 — Identity counts
SELECT
    (SELECT COUNT(*) FROM auth.users) AS auth_users,
    COUNT(*) AS profiles,
    COUNT(*) FILTER (WHERE p.is_active) AS active_profiles,
    COUNT(*) FILTER (WHERE NOT p.is_active) AS inactive_profiles,
    COUNT(*) FILTER (WHERE p.platform_role = 'CITIZEN') AS citizens,
    COUNT(*) FILTER (WHERE p.platform_role = 'STAFF') AS staff,
    COUNT(*) FILTER (WHERE p.platform_role = 'ADMIN') AS administrators,
    (SELECT COUNT(*) FROM app.department_memberships) AS memberships,
    (SELECT COUNT(*) FROM app.department_memberships WHERE is_active) AS active_memberships,
    (SELECT COUNT(*) FROM app.department_memberships WHERE is_active AND department_role = 'OFFICER') AS officers,
    (SELECT COUNT(*) FROM app.department_memberships WHERE is_active AND department_role = 'SUPERVISOR') AS supervisors
FROM app.profiles AS p;

-- Query 07 — Profile completeness (citizen accounts)
-- Note: SQL validates trim/char_length/FK/language; FastAPI additionally rejects Unicode control chars.
SELECT
    COUNT(*) FILTER (
        WHERE p.platform_role = 'CITIZEN'
          AND p.display_name IS NOT NULL
          AND char_length(btrim(p.display_name)) BETWEEN 2 AND 120
          AND p.preferred_language IN ('mr', 'hi', 'en')
          AND p.taluka_name IS NOT NULL
          AND EXISTS (SELECT 1 FROM app.talukas AS t WHERE t.name = p.taluka_name)
    ) AS complete_citizens,
    COUNT(*) FILTER (
        WHERE p.platform_role = 'CITIZEN'
          AND NOT (
              p.display_name IS NOT NULL
              AND char_length(btrim(p.display_name)) BETWEEN 2 AND 120
              AND p.preferred_language IN ('mr', 'hi', 'en')
              AND p.taluka_name IS NOT NULL
              AND EXISTS (SELECT 1 FROM app.talukas AS t WHERE t.name = p.taluka_name)
          )
    ) AS incomplete_citizens,
    COUNT(*) FILTER (
        WHERE p.platform_role = 'CITIZEN'
          AND (p.display_name IS NULL OR char_length(btrim(p.display_name)) < 2)
    ) AS missing_display_names,
    COUNT(*) FILTER (
        WHERE p.platform_role = 'CITIZEN' AND p.taluka_name IS NULL
    ) AS missing_talukas,
    COUNT(*) FILTER (
        WHERE p.preferred_language NOT IN ('mr', 'hi', 'en')
    ) AS invalid_languages,
    COUNT(*) FILTER (
        WHERE p.taluka_name IS NOT NULL
          AND NOT EXISTS (SELECT 1 FROM app.talukas AS t WHERE t.name = p.taluka_name)
    ) AS invalid_taluka_references
FROM app.profiles AS p;

-- Query 08 — Membership and identity integrity
SELECT
    (
        SELECT COUNT(*)
        FROM app.profiles AS p
        LEFT JOIN auth.users AS u ON u.id = p.id
        WHERE u.id IS NULL
    ) AS orphan_profiles,
    (
        SELECT COUNT(*)
        FROM auth.users AS u
        LEFT JOIN app.profiles AS p ON p.id = u.id
        WHERE p.id IS NULL
    ) AS missing_profiles,
    (
        SELECT COUNT(*)
        FROM app.department_memberships AS m
        LEFT JOIN app.profiles AS p ON p.id = m.user_id
        WHERE p.id IS NULL
    ) AS orphan_memberships,
    (
        SELECT COUNT(*)
        FROM app.department_memberships AS m
        LEFT JOIN app.department_directory AS d ON d.department_id = m.department_id
        WHERE d.department_id IS NULL
    ) AS invalid_departments,
    (
        SELECT COUNT(*)
        FROM app.department_memberships AS m
        WHERE m.department_role NOT IN ('OFFICER', 'SUPERVISOR')
    ) AS invalid_department_roles,
    (
        SELECT COUNT(*)
        FROM (
            SELECT user_id, department_id
            FROM app.department_memberships
            GROUP BY user_id, department_id
            HAVING COUNT(*) > 1
        ) AS dup
    ) AS duplicate_memberships,
    (
        SELECT COUNT(*)
        FROM app.department_memberships AS m
        JOIN app.profiles AS p ON p.id = m.user_id
        WHERE m.is_active AND p.is_active IS NOT TRUE
    ) AS active_memberships_for_inactive_profiles,
    (
        SELECT COUNT(*)
        FROM app.department_memberships AS m
        JOIN app.profiles AS p ON p.id = m.user_id
        WHERE m.is_active AND p.platform_role NOT IN ('STAFF', 'ADMIN')
    ) AS active_memberships_for_ineligible_profiles,
    (
        SELECT COUNT(*)
        FROM app.profiles AS p
        WHERE p.platform_role NOT IN ('CITIZEN', 'STAFF', 'ADMIN')
    ) AS invalid_platform_roles,
    (
        SELECT COUNT(*)
        FROM app.profiles AS p
        WHERE p.preferred_language NOT IN ('mr', 'hi', 'en')
    ) AS invalid_preferred_languages,
    (
        SELECT COUNT(*)
        FROM app.profiles AS p
        WHERE p.taluka_name IS NOT NULL
          AND NOT EXISTS (SELECT 1 FROM app.talukas AS t WHERE t.name = p.taluka_name)
    ) AS invalid_taluka_references;

-- Query 09 — Department-wise active staff distribution (aggregated only)
SELECT
    d.department_id,
    d.department_name,
    COUNT(m.id) FILTER (WHERE m.is_active AND m.department_role = 'OFFICER') AS active_officers,
    COUNT(m.id) FILTER (WHERE m.is_active AND m.department_role = 'SUPERVISOR') AS active_supervisors,
    COUNT(m.id) FILTER (WHERE m.is_active) AS total_active_memberships
FROM app.department_directory AS d
LEFT JOIN app.department_memberships AS m
  ON m.department_id = d.department_id
GROUP BY d.department_id, d.department_name
ORDER BY d.department_id;

-- Query 10 — Unassigned active STAFF operational warning (zero rows expected when all staff assigned)
SELECT
    COUNT(*) AS unassigned_active_staff_count,
    CASE
        WHEN COUNT(*) > 0 THEN 'WARNING: Active STAFF accounts exist with zero active memberships'
        ELSE 'OK'
    END AS operational_status
FROM app.profiles AS p
WHERE p.platform_role = 'STAFF'
  AND p.is_active IS TRUE
  AND NOT EXISTS (
      SELECT 1
      FROM app.department_memberships AS m
      WHERE m.user_id = p.id
        AND m.is_active IS TRUE
  );

-- Query 11 — Reference-data and embedding table integrity
SELECT
    (SELECT COUNT(*) FROM app.department_directory) AS departments_count,
    (SELECT COUNT(*) FROM app.grievance_category_master) AS categories_count,
    (SELECT COUNT(*) FROM app.mock_grievance_history) AS historical_grievances_count,
    (SELECT COUNT(*) FROM app.talukas) AS talukas_count,
    (pg_catalog.to_regclass('app.grievance_history_embeddings') IS NOT NULL) AS embeddings_table_present;

-- Query 12 — Consolidated Phase 4C readiness summary
WITH expected_triggers(
    parent_schema,
    parent_table,
    trigger_name,
    expected_timing,
    expected_events,
    expected_update_columns,
    expected_fn_schema,
    expected_fn_name
) AS (
    VALUES
        ('auth', 'users', 'provision_app_profile_after_auth_user', 'AFTER', 'INSERT', ARRAY[]::text[], 'app', 'provision_auth_profile'),
        ('app', 'profiles', 'profiles_set_updated_at', 'BEFORE', 'UPDATE', ARRAY[]::text[], 'app', 'set_identity_updated_at'),
        ('app', 'profiles', 'profiles_incompatible_change_check', 'BEFORE', 'UPDATE', ARRAY['is_active', 'platform_role']::text[], 'app', 'prevent_incompatible_profile_changes'),
        ('app', 'department_memberships', 'department_memberships_set_updated_at', 'BEFORE', 'UPDATE', ARRAY[]::text[], 'app', 'set_identity_updated_at'),
        ('app', 'department_memberships', 'department_memberships_eligibility_check', 'BEFORE', 'INSERT, UPDATE', ARRAY['is_active', 'user_id']::text[], 'app', 'ensure_department_membership_eligible')
),
expected_functions(fn_name, expected_secdef) AS (
    VALUES
        ('provision_auth_profile', true),
        ('set_identity_updated_at', false),
        ('ensure_department_membership_eligible', true),
        ('prevent_incompatible_profile_changes', true)
),
actual_triggers AS (
    SELECT
        n.nspname AS parent_schema,
        cls.relname AS parent_table,
        t.tgname AS trigger_name,
        t.tgenabled AS enabled_state,
        ((t.tgtype & 1) <> 0) AS row_level,
        CASE
            WHEN (t.tgtype & 2) <> 0 THEN 'BEFORE'
            WHEN (t.tgtype & 64) <> 0 THEN 'INSTEAD OF'
            ELSE 'AFTER'
        END AS timing,
        concat_ws(
            ', ',
            CASE WHEN (t.tgtype & 4) <> 0 THEN 'INSERT' END,
            CASE WHEN (t.tgtype & 8) <> 0 THEN 'DELETE' END,
            CASE WHEN (t.tgtype & 16) <> 0 THEN 'UPDATE' END,
            CASE WHEN (t.tgtype & 32) <> 0 THEN 'TRUNCATE' END
        ) AS operation,
        ARRAY(
            SELECT att.attname::text
            FROM pg_catalog.pg_attribute AS att
            WHERE att.attrelid = cls.oid
              AND att.attnum = ANY(t.tgattr::smallint[])
            ORDER BY att.attname::text
        ) AS update_columns,
        (t.tgqual IS NOT NULL OR coalesce(octet_length(t.tgargs), 0) > 0) AS has_extra_qual_or_args,
        fn_ns.nspname AS fn_schema,
        p.proname AS fn_name
    FROM pg_catalog.pg_trigger AS t
    JOIN pg_catalog.pg_class AS cls ON cls.oid = t.tgrelid
    JOIN pg_catalog.pg_namespace AS n ON n.oid = cls.relnamespace
    JOIN pg_catalog.pg_proc AS p ON p.oid = t.tgfoid
    JOIN pg_catalog.pg_namespace AS fn_ns ON fn_ns.oid = p.pronamespace
    WHERE NOT t.tgisinternal
),
trigger_eval AS (
    SELECT
        COUNT(*) FILTER (WHERE a.trigger_name IS NULL) AS missing_required_triggers,
        COUNT(*) FILTER (WHERE a.trigger_name IS NOT NULL AND a.enabled_state NOT IN ('O', 'A')) AS disabled_required_triggers,
        COUNT(*) FILTER (
            WHERE a.trigger_name IS NOT NULL
              AND a.enabled_state IN ('O', 'A')
              AND NOT (
                  a.row_level IS TRUE
                  AND a.timing = e.expected_timing
                  AND a.operation = e.expected_events
                  AND a.update_columns = e.expected_update_columns
                  AND a.has_extra_qual_or_args IS FALSE
                  AND a.fn_schema = e.expected_fn_schema
                  AND a.fn_name = e.expected_fn_name
              )
        ) AS invalid_required_triggers
    FROM expected_triggers AS e
    LEFT JOIN actual_triggers AS a
      ON a.parent_schema = e.parent_schema
     AND a.parent_table = e.parent_table
     AND a.trigger_name = e.trigger_name
),
function_eval AS (
    SELECT
        COUNT(*) FILTER (
            WHERE p.proname IS NULL
               OR p.pronargs <> 0
               OR rt.typname <> 'trigger'
               OR p.prosecdef <> ef.expected_secdef
               OR ARRAY(
                   SELECT replace(cfg, ' ', '')
                   FROM unnest(coalesce(p.proconfig, ARRAY[]::text[])) AS cfg
               ) <> ARRAY['search_path=""']::text[]
               OR p.proacl IS NULL
               OR EXISTS (
                   SELECT 1
                   FROM pg_catalog.aclexplode(p.proacl) AS ax
                   WHERE ax.grantee = 0 AND ax.privilege_type = 'EXECUTE'
               )
               OR EXISTS (
                   SELECT 1
                   FROM pg_catalog.pg_roles AS pr
                   WHERE pr.rolname IN ('anon', 'authenticated')
                     AND pg_catalog.has_function_privilege(pr.rolname, p.oid, 'EXECUTE')
               )
        ) AS invalid_trigger_functions
    FROM expected_functions AS ef
    LEFT JOIN pg_catalog.pg_proc AS p
      ON p.proname = ef.fn_name
     AND p.pronamespace = 'app'::regnamespace
    LEFT JOIN pg_catalog.pg_type AS rt
      ON rt.oid = p.prorettype
),
privilege_eval AS (
    SELECT
        (
            2 - (
                SELECT COUNT(*)
                FROM pg_catalog.pg_roles AS pr
                WHERE pr.rolname IN ('anon', 'authenticated')
            )
        ) AS missing_required_roles,
        (
            2 - (
                SELECT COUNT(*)
                FROM pg_catalog.pg_class AS c
                JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
                WHERE n.nspname = 'app'
                  AND c.relname IN ('profiles', 'department_memberships')
                  AND c.relrowsecurity IS TRUE
            )
        ) AS rls_disabled_tables,
        (
            SELECT COUNT(*)
            FROM pg_catalog.pg_roles AS pr
            CROSS JOIN (VALUES ('app.profiles'), ('app.department_memberships')) AS tt(table_name)
            CROSS JOIN (
                VALUES ('SELECT'), ('INSERT'), ('UPDATE'), ('DELETE'),
                       ('TRUNCATE'), ('REFERENCES'), ('TRIGGER')
            ) AS priv(privilege_type)
            WHERE pr.rolname IN ('anon', 'authenticated')
              AND pg_catalog.to_regclass(tt.table_name) IS NOT NULL
              AND pg_catalog.has_table_privilege(pr.rolname, tt.table_name, priv.privilege_type)
        ) + COALESCE(
            (
                SELECT COUNT(*)
                FROM information_schema.role_table_grants
                WHERE table_schema = 'app'
                  AND table_name IN ('profiles', 'department_memberships')
                  AND grantee = 'PUBLIC'
            ),
            0
        ) AS exposed_table_privileges,
        (
            SELECT COUNT(*)
            FROM pg_catalog.pg_roles AS pr
            CROSS JOIN (VALUES ('app.profiles'), ('app.department_memberships')) AS tt(table_name)
            CROSS JOIN (VALUES ('SELECT'), ('INSERT'), ('UPDATE'), ('REFERENCES')) AS priv(privilege_type)
            WHERE pr.rolname IN ('anon', 'authenticated')
              AND pg_catalog.to_regclass(tt.table_name) IS NOT NULL
              AND pg_catalog.has_any_column_privilege(pr.rolname, tt.table_name, priv.privilege_type)
        ) + COALESCE(
            (
                SELECT COUNT(*)
                FROM information_schema.role_column_grants
                WHERE table_schema = 'app'
                  AND table_name IN ('profiles', 'department_memberships')
                  AND grantee = 'PUBLIC'
            ),
            0
        ) AS exposed_column_privileges
),
integrity AS (
    SELECT
        (SELECT COUNT(*) FROM auth.users AS u LEFT JOIN app.profiles AS p ON p.id = u.id WHERE p.id IS NULL) AS missing_profiles,
        (SELECT COUNT(*) FROM app.profiles AS p LEFT JOIN auth.users AS u ON u.id = p.id WHERE u.id IS NULL) AS orphan_profiles,
        (SELECT COUNT(*) FROM app.department_memberships AS m LEFT JOIN app.profiles AS p ON p.id = m.user_id WHERE p.id IS NULL) AS orphan_memberships,
        (SELECT COUNT(*) FROM app.department_memberships AS m LEFT JOIN app.department_directory AS d ON d.department_id = m.department_id WHERE d.department_id IS NULL) AS invalid_departments,
        (SELECT COUNT(*) FROM (SELECT user_id, department_id FROM app.department_memberships GROUP BY user_id, department_id HAVING COUNT(*) > 1) AS dup) AS duplicate_memberships,
        (SELECT COUNT(*) FROM app.department_memberships AS m JOIN app.profiles AS p ON p.id = m.user_id WHERE m.is_active AND (p.is_active IS NOT TRUE OR p.platform_role NOT IN ('STAFF', 'ADMIN'))) AS invalid_active_memberships,
        (SELECT COUNT(*) FROM app.profiles AS p WHERE p.platform_role NOT IN ('CITIZEN', 'STAFF', 'ADMIN')) AS invalid_platform_roles,
        (SELECT COUNT(*) FROM app.department_memberships AS m WHERE m.department_role NOT IN ('OFFICER', 'SUPERVISOR')) AS invalid_department_roles,
        (SELECT COUNT(*) FROM app.profiles AS p WHERE p.taluka_name IS NOT NULL AND NOT EXISTS (SELECT 1 FROM app.talukas AS t WHERE t.name = p.taluka_name)) AS invalid_taluka_references,
        (SELECT COUNT(*) FROM app.profiles AS p WHERE p.preferred_language NOT IN ('mr', 'hi', 'en')) AS invalid_preferred_languages,
        (
            (SELECT COUNT(*) FROM app.department_directory) = 20
            AND (SELECT COUNT(*) FROM app.grievance_category_master) = 30
            AND (SELECT COUNT(*) FROM app.mock_grievance_history) = 800
            AND (SELECT COUNT(*) FROM app.talukas) = 16
        ) AS reference_data_valid
)
SELECT
    (SELECT COUNT(*) FROM app.profiles) AS total_profiles,
    (SELECT COUNT(*) FROM app.department_memberships WHERE is_active) AS active_memberships,
    i.missing_profiles,
    i.orphan_profiles,
    i.orphan_memberships,
    i.invalid_departments,
    i.duplicate_memberships,
    i.invalid_active_memberships,
    i.invalid_platform_roles,
    i.invalid_department_roles,
    i.invalid_taluka_references,
    i.invalid_preferred_languages,
    te.missing_required_triggers,
    te.disabled_required_triggers,
    te.invalid_required_triggers,
    fe.invalid_trigger_functions,
    pe.rls_disabled_tables,
    pe.missing_required_roles,
    pe.exposed_table_privileges,
    pe.exposed_column_privileges,
    i.reference_data_valid,
    (
        i.missing_profiles = 0
        AND i.orphan_profiles = 0
        AND i.orphan_memberships = 0
        AND i.invalid_departments = 0
        AND i.duplicate_memberships = 0
        AND i.invalid_active_memberships = 0
        AND i.invalid_platform_roles = 0
        AND i.invalid_department_roles = 0
        AND i.invalid_taluka_references = 0
        AND i.invalid_preferred_languages = 0
        AND te.missing_required_triggers = 0
        AND te.disabled_required_triggers = 0
        AND te.invalid_required_triggers = 0
        AND fe.invalid_trigger_functions = 0
        AND pe.rls_disabled_tables = 0
        AND pe.missing_required_roles = 0
        AND pe.exposed_table_privileges = 0
        AND pe.exposed_column_privileges = 0
        AND i.reference_data_valid IS TRUE
    ) AS phase_4c_ready
FROM integrity AS i
CROSS JOIN trigger_eval AS te
CROSS JOIN function_eval AS fe
CROSS JOIN privilege_eval AS pe;

ROLLBACK;
