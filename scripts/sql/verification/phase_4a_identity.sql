-- Phase 4A identity verification. Execute only as a read-only transaction.
BEGIN TRANSACTION READ ONLY;
SHOW transaction_read_only;

-- 01. PostgreSQL version.
SELECT current_setting('server_version') AS postgres_version;

-- 02. Existing reference tables.
SELECT table_name
FROM information_schema.tables
WHERE table_schema='app'
  AND table_name IN (
      'department_directory',
      'grievance_category_master',
      'mock_grievance_history',
      'talukas'
  )
ORDER BY table_name;

-- 03. Presence of auth.users.
SELECT EXISTS (
    SELECT 1 FROM information_schema.tables
    WHERE table_schema='auth' AND table_name='users'
) AS auth_users_available;

-- 04-05. Identity tables.
SELECT table_name
FROM information_schema.tables
WHERE table_schema='app'
  AND table_name IN ('profiles','department_memberships')
ORDER BY table_name;

-- 06. Column names and data types.
SELECT table_name, column_name, data_type, udt_name,
       is_nullable, column_default
FROM information_schema.columns
WHERE table_schema='app'
  AND table_name IN ('profiles','department_memberships')
ORDER BY table_name, ordinal_position;

-- 07. Server defaults and nullability.
SELECT table_name, column_name, is_nullable, column_default
FROM information_schema.columns
WHERE table_schema='app'
  AND table_name IN ('profiles','department_memberships')
  AND column_name IN (
      'id','display_name','platform_role','preferred_language',
      'taluka_name','is_active','created_at','updated_at',
      'user_id','department_id','department_role'
  )
ORDER BY table_name, ordinal_position;

-- 08-09. Primary and foreign keys.
SELECT tc.table_name, tc.constraint_name, tc.constraint_type,
       pg_get_constraintdef(pgc.oid, true) AS definition
FROM information_schema.table_constraints tc
JOIN pg_catalog.pg_constraint pgc
  ON pgc.conname=tc.constraint_name
 AND pgc.connamespace=tc.constraint_schema::regnamespace
WHERE tc.table_schema='app'
  AND tc.table_name IN ('profiles','department_memberships')
  AND tc.constraint_type IN ('PRIMARY KEY','FOREIGN KEY','UNIQUE')
ORDER BY tc.table_name, tc.constraint_name;

-- 10-12. CHECK constraints.
SELECT conrelid::regclass AS table_name,
       conname AS constraint_name,
       pg_get_constraintdef(oid, true) AS definition
FROM pg_catalog.pg_constraint
WHERE connamespace='app'::regnamespace
  AND conrelid::regclass::text IN (
      'app.profiles',
      'app.department_memberships'
  )
  AND contype='c'
ORDER BY conrelid::regclass::text, conname;

-- 13. Index definitions.
SELECT tablename, indexname, indexdef
FROM pg_catalog.pg_indexes
WHERE schemaname='app'
  AND tablename IN ('profiles','department_memberships')
ORDER BY tablename, indexname;

-- 14. RLS enablement.
SELECT relname AS table_name, relrowsecurity AS rls_enabled,
       relforcerowsecurity AS force_rls
FROM pg_catalog.pg_class
WHERE relnamespace='app'::regnamespace
  AND relname IN ('profiles','department_memberships')
ORDER BY relname;

-- 15. Existing RLS policies.
SELECT schemaname, tablename, policyname, permissive, roles,
       cmd, qual, with_check
FROM pg_catalog.pg_policies
WHERE schemaname='app'
  AND tablename IN ('profiles','department_memberships')
ORDER BY tablename, policyname;

-- 16. Effective table privileges for anon and authenticated.
SELECT grantee, table_name, privilege_type
FROM information_schema.table_privileges
WHERE table_schema='app'
  AND table_name IN ('profiles','department_memberships')
  AND grantee IN ('anon','authenticated','PUBLIC')
ORDER BY table_name, grantee, privilege_type;

-- 17. Signup profile trigger registration.
SELECT t.tgname,
       t.tgenabled,
       pg_get_triggerdef(t.oid, true) AS trigger_definition
FROM pg_catalog.pg_trigger t
JOIN pg_catalog.pg_class c ON c.oid=t.tgrelid
JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
WHERE n.nspname='auth'
  AND c.relname='users'
  AND NOT t.tgisinternal
ORDER BY t.tgname;

-- 18. Trigger function security.
SELECT p.proname,
       p.prosecdef AS security_definer,
       pg_get_userbyid(p.proowner) AS owner,
       coalesce(p.proconfig::text, '<unset>') AS config
FROM pg_catalog.pg_proc p
JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace
WHERE n.nspname='app'
  AND p.proname IN (
      'provision_auth_profile',
      'set_identity_updated_at',
      'ensure_department_membership_eligible',
      'prevent_incompatible_profile_changes'
  )
ORDER BY p.proname;

-- 19. Timestamp trigger registration.
SELECT c.relname AS table_name, t.tgname, t.tgenabled,
       pg_get_triggerdef(t.oid, true) AS trigger_definition
FROM pg_catalog.pg_trigger t
JOIN pg_catalog.pg_class c ON c.oid=t.tgrelid
JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
WHERE n.nspname='app'
  AND c.relname IN ('profiles','department_memberships')
  AND NOT t.tgisinternal
ORDER BY c.relname, t.tgname;

-- 20-22. Missing profiles, orphan profiles and memberships.
SELECT COUNT(*) AS missing_application_profiles
FROM auth.users u
LEFT JOIN app.profiles p ON p.id=u.id
WHERE p.id IS NULL;

SELECT COUNT(*) AS orphan_profiles
FROM app.profiles p
LEFT JOIN auth.users u ON u.id=p.id
WHERE u.id IS NULL;

SELECT COUNT(*) AS orphan_department_memberships
FROM app.department_memberships m
LEFT JOIN app.profiles p ON p.id=m.user_id
LEFT JOIN app.department_directory d ON d.department_id=m.department_id
WHERE p.id IS NULL OR d.department_id IS NULL;

-- 23-26. Invalid data and duplicate memberships.
SELECT COUNT(*) AS invalid_platform_roles
FROM app.profiles
WHERE platform_role NOT IN ('CITIZEN','STAFF','ADMIN');

SELECT COUNT(*) AS invalid_department_roles
FROM app.department_memberships
WHERE department_role NOT IN ('OFFICER','SUPERVISOR');

SELECT COUNT(*) AS invalid_language_values
FROM app.profiles
WHERE preferred_language NOT IN ('mr','hi','en');

SELECT COUNT(*) AS duplicate_department_memberships
FROM (
    SELECT user_id, department_id
    FROM app.department_memberships
    GROUP BY user_id, department_id
    HAVING COUNT(*) > 1
) d;

-- 27. Memberships referencing unavailable departments.
SELECT COUNT(*) AS memberships_for_unavailable_departments
FROM app.department_memberships m
LEFT JOIN app.department_directory d ON d.department_id=m.department_id
WHERE d.department_id IS NULL;

-- 28. Incompatible citizen staff memberships.
SELECT COUNT(*) AS incompatible_citizen_memberships
FROM app.department_memberships m
JOIN app.profiles p ON p.id=m.user_id
WHERE m.is_active
  AND (p.platform_role='CITIZEN' OR p.is_active IS FALSE);

-- 29-30. Active and inactive counts.
SELECT COUNT(*) FILTER (WHERE is_active) AS active_profiles,
       COUNT(*) FILTER (WHERE NOT is_active) AS inactive_profiles
FROM app.profiles;

SELECT COUNT(*) FILTER (WHERE is_active) AS active_memberships,
       COUNT(*) FILTER (WHERE NOT is_active) AS inactive_memberships
FROM app.department_memberships;

-- 31. Reference dataset counts.
SELECT
    (SELECT COUNT(*) FROM app.department_directory) AS departments,
    (SELECT COUNT(*) FROM app.grievance_category_master) AS categories,
    (SELECT COUNT(*) FROM app.mock_grievance_history) AS historical_grievances,
    (SELECT COUNT(*) FROM app.talukas) AS talukas;

-- 32. Credential-safe aggregate verification summary.
SELECT
    EXISTS (
        SELECT 1 FROM information_schema.tables
        WHERE table_schema='app' AND table_name='profiles'
    ) AS profiles_exists,
    EXISTS (
        SELECT 1 FROM information_schema.tables
        WHERE table_schema='app' AND table_name='department_memberships'
    ) AS memberships_exists,
    (
        SELECT relrowsecurity
        FROM pg_catalog.pg_class
        WHERE oid='app.profiles'::regclass
    ) AS profiles_rls,
    (
        SELECT relrowsecurity
        FROM pg_catalog.pg_class
        WHERE oid='app.department_memberships'::regclass
    ) AS memberships_rls,
    (
        SELECT COUNT(*)
        FROM app.profiles
    ) AS profile_count,
    (
        SELECT COUNT(*)
        FROM app.department_memberships
    ) AS membership_count;

ROLLBACK;
