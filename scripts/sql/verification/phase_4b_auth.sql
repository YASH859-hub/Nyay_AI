-- Phase 4B Read-Only Authentication and Identity Readiness Verification
-- Safe for PostgreSQL 17 / Supabase SQL Editor execution.
-- Outputs only structural verification state and redacted role aggregates.

BEGIN READ ONLY;

SELECT
    table_schema,
    table_name
FROM information_schema.tables
WHERE table_schema = 'app'
  AND table_name IN ('profiles', 'department_memberships')
ORDER BY table_name;

SELECT
    c.relname AS table_name,
    c.relrowsecurity AS rls_enabled,
    c.relforcerowsecurity AS force_rls
FROM pg_catalog.pg_class c
JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = 'app'
  AND c.relname IN ('profiles', 'department_memberships')
ORDER BY c.relname;

SELECT
    grantee,
    table_name,
    privilege_type
FROM information_schema.role_table_grants
WHERE table_schema = 'app'
  AND table_name IN ('profiles', 'department_memberships')
  AND grantee IN ('PUBLIC', 'anon', 'authenticated')
ORDER BY table_name, grantee, privilege_type;

SELECT
    platform_role,
    is_active,
    COUNT(*) AS profile_count
FROM app.profiles
GROUP BY platform_role, is_active
ORDER BY platform_role, is_active DESC;

SELECT
    department_id,
    department_role,
    is_active,
    COUNT(*) AS membership_count
FROM app.department_memberships
GROUP BY department_id, department_role, is_active
ORDER BY department_id, department_role, is_active DESC;

COMMIT;
