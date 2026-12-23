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

-- Query 04 — Trigger configuration
SELECT
    n.nspname AS table_schema,
    cls.relname AS table_name,
    t.tgname AS trigger_name,
    t.tgenabled AS enabled_state,
    CASE
        WHEN (t.tgtype & 2) <> 0 THEN 'BEFORE'
        WHEN (t.tgtype & 64) <> 0 THEN 'INSTEAD OF'
        ELSE 'AFTER'
    END AS timing,
    concat_ws(
        ', ',
        CASE WHEN (t.tgtype & 4) <> 0 THEN 'INSERT' END,
        CASE WHEN (t.tgtype & 8) <> 0 THEN 'DELETE' END,
        CASE WHEN (t.tgtype & 16) <> 0 THEN 'UPDATE' END
    ) AS operation,
    fn_ns.nspname || '.' || p.proname AS function_name,
    p.prosecdef AS security_definer
FROM pg_catalog.pg_trigger AS t
JOIN pg_catalog.pg_class AS cls
  ON cls.oid = t.tgrelid
JOIN pg_catalog.pg_namespace AS n
  ON n.oid = cls.relnamespace
JOIN pg_catalog.pg_proc AS p
  ON p.oid = t.tgfoid
JOIN pg_catalog.pg_namespace AS fn_ns
  ON fn_ns.oid = p.pronamespace
WHERE NOT t.tgisinternal
  AND (
      (n.nspname = 'app' AND cls.relname IN ('profiles', 'department_memberships'))
      OR (n.nspname = 'auth' AND cls.relname = 'users' AND fn_ns.nspname = 'app')
  )
ORDER BY n.nspname, cls.relname, t.tgname;

-- Query 05 — RLS and privileges (anon and authenticated)
SELECT
    n.nspname AS schema_name,
    c.relname AS table_name,
    c.relrowsecurity AS rls_enabled,
    c.relforcerowsecurity AS force_rls,
    COALESCE(
        (
            SELECT COUNT(*)
            FROM information_schema.role_table_grants AS tg
            WHERE tg.table_schema = n.nspname
              AND tg.table_name = c.relname
              AND tg.grantee IN ('PUBLIC', 'anon', 'authenticated')
        ),
        0
    ) AS exposed_table_grants,
    COALESCE(
        (
            SELECT COUNT(*)
            FROM information_schema.role_column_grants AS cg
            WHERE cg.table_schema = n.nspname
              AND cg.table_name = c.relname
              AND cg.grantee IN ('PUBLIC', 'anon', 'authenticated')
        ),
        0
    ) AS exposed_column_grants
FROM pg_catalog.pg_class AS c
JOIN pg_catalog.pg_namespace AS n
  ON n.oid = c.relnamespace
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
        WHERE m.is_active AND p.platform_role = 'CITIZEN'
    ) AS active_memberships_for_ineligible_profiles;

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
WITH integrity AS (
    SELECT
        (SELECT COUNT(*) FROM auth.users AS u LEFT JOIN app.profiles AS p ON p.id = u.id WHERE p.id IS NULL) AS missing_profiles,
        (SELECT COUNT(*) FROM app.profiles AS p LEFT JOIN auth.users AS u ON u.id = p.id WHERE u.id IS NULL) AS orphan_profiles,
        (SELECT COUNT(*) FROM app.department_memberships AS m JOIN app.profiles AS p ON p.id = m.user_id WHERE m.is_active AND (p.is_active IS NOT TRUE OR p.platform_role = 'CITIZEN')) AS invalid_active_memberships,
        (SELECT COUNT(*) FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'app' AND c.relname IN ('profiles', 'department_memberships') AND c.relrowsecurity IS NOT TRUE) AS rls_disabled_tables,
        (SELECT COUNT(*) FROM information_schema.role_table_grants WHERE table_schema = 'app' AND table_name IN ('profiles', 'department_memberships') AND grantee IN ('PUBLIC', 'anon', 'authenticated')) AS exposed_grants
)
SELECT
    (SELECT COUNT(*) FROM app.profiles) AS total_profiles,
    (SELECT COUNT(*) FROM app.department_memberships WHERE is_active) AS active_memberships,
    missing_profiles,
    orphan_profiles,
    invalid_active_memberships,
    rls_disabled_tables,
    exposed_grants,
    (
        missing_profiles = 0
        AND orphan_profiles = 0
        AND invalid_active_memberships = 0
        AND rls_disabled_tables = 0
        AND exposed_grants = 0
    ) AS phase_4c_ready
FROM integrity;

ROLLBACK;
