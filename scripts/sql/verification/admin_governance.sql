-- ============================================================
-- NYAY SAATHI
-- READ-ONLY VERIFICATION SQL FOR MIGRATION 019 (ADMIN GOVERNANCE)
-- Fails loudly if any mandatory table, column, constraint, RLS flag,
-- privilege revocation, or append-only trigger is missing.
-- ============================================================

-- 1. pg_tables RLS overview
SELECT
    tablename,
    rowsecurity
FROM pg_catalog.pg_tables
WHERE schemaname = 'app'
  AND tablename IN (
      'admin_audit_events',
      'grievance_assignments',
      'grievance_workflow_audit'
  )
ORDER BY tablename;

-- 2. Detailed pg_class RLS + FORCE RLS check
SELECT
    c.relname AS tablename,
    c.relrowsecurity AS rls_enabled,
    c.relforcerowsecurity AS rls_forced
FROM pg_catalog.pg_class AS c
JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
WHERE n.nspname = 'app'
  AND c.relname IN (
      'admin_audit_events',
      'grievance_assignments',
      'grievance_workflow_audit'
  )
ORDER BY c.relname;

-- 3. Administrative attribution columns, data types, and nullability
SELECT
    table_name,
    column_name,
    is_nullable,
    data_type
FROM information_schema.columns
WHERE table_schema = 'app'
  AND (
      (table_name = 'grievance_assignments'
       AND column_name IN ('assigned_by_membership_id', 'assigned_by_admin_user_id', 'ended_by_admin_user_id'))
      OR (table_name = 'grievance_workflow_audit'
          AND column_name IN ('actor_membership_id', 'actor_admin_user_id'))
  )
ORDER BY table_name, column_name;

-- 4. Triggers on admin_audit_events and grievance_assignments
SELECT
    c.relname AS tablename,
    t.tgname AS trigger_name
FROM pg_catalog.pg_trigger AS t
JOIN pg_catalog.pg_class AS c ON c.oid = t.tgrelid
JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
WHERE n.nspname = 'app'
  AND c.relname IN ('admin_audit_events', 'grievance_assignments')
  AND NOT t.tgisinternal
ORDER BY c.relname, t.tgname;

-- 5. Fail-closed assertions (raises exception if any mandatory object is missing or misconfigured)
DO $verify_019$
DECLARE
    v_count integer;
    v_rls boolean;
    v_force_rls boolean;
    v_role text;
BEGIN
    -- 5a. Mandatory table app.admin_audit_events + RLS + FORCE RLS
    SELECT c.relrowsecurity, c.relforcerowsecurity
      INTO v_rls, v_force_rls
      FROM pg_catalog.pg_class AS c
      JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
     WHERE n.nspname = 'app'
       AND c.relname = 'admin_audit_events'
       AND c.relkind = 'r';

    IF NOT FOUND THEN
        RAISE EXCEPTION 'Verification failed: app.admin_audit_events table is missing';
    END IF;
    IF v_rls IS NOT TRUE OR v_force_rls IS NOT TRUE THEN
        RAISE EXCEPTION 'Verification failed: app.admin_audit_events must have RLS and FORCE RLS enabled';
    END IF;

    -- 5b. No direct privileges for anon/authenticated on app.admin_audit_events
    FOR v_role IN SELECT unnest(ARRAY['anon', 'authenticated']) LOOP
        IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = v_role) THEN
            IF pg_catalog.has_table_privilege(v_role, 'app.admin_audit_events', 'SELECT')
               OR pg_catalog.has_table_privilege(v_role, 'app.admin_audit_events', 'INSERT')
               OR pg_catalog.has_table_privilege(v_role, 'app.admin_audit_events', 'UPDATE')
               OR pg_catalog.has_table_privilege(v_role, 'app.admin_audit_events', 'DELETE')
               OR pg_catalog.has_table_privilege(v_role, 'app.admin_audit_events', 'TRUNCATE') THEN
                RAISE EXCEPTION 'Verification failed: role % has unauthorized privileges on app.admin_audit_events', v_role;
            END IF;
        END IF;
    END LOOP;

    -- 5c. Append-only triggers (UPDATE/DELETE + TRUNCATE) on app.admin_audit_events
    SELECT COUNT(*)
      INTO v_count
      FROM pg_catalog.pg_trigger AS t
      JOIN pg_catalog.pg_class AS c ON c.oid = t.tgrelid
      JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
     WHERE n.nspname = 'app'
       AND c.relname = 'admin_audit_events'
       AND NOT t.tgisinternal
       AND t.tgname IN (
           'trg_prevent_admin_audit_events_mutation',
           'trg_prevent_admin_audit_events_truncate'
       );
    IF v_count <> 2 THEN
        RAISE EXCEPTION 'Verification failed: expected 2 append-only triggers on app.admin_audit_events, found %', v_count;
    END IF;

    -- 5d. Mandatory nullable UUID attribution columns
    SELECT COUNT(*)
      INTO v_count
      FROM information_schema.columns
     WHERE table_schema = 'app'
       AND data_type = 'uuid'
       AND is_nullable = 'YES'
       AND (
           (table_name = 'grievance_assignments'
            AND column_name IN ('assigned_by_membership_id', 'assigned_by_admin_user_id', 'ended_by_admin_user_id'))
           OR (table_name = 'grievance_workflow_audit'
               AND column_name IN ('actor_membership_id', 'actor_admin_user_id'))
       );
    IF v_count <> 5 THEN
        RAISE EXCEPTION 'Verification failed: expected 5 nullable UUID attribution columns, found %', v_count;
    END IF;

    -- 5e. Mandatory attribution exclusivity constraints
    SELECT COUNT(*)
      INTO v_count
      FROM pg_catalog.pg_constraint AS con
      JOIN pg_catalog.pg_class AS c ON c.oid = con.conrelid
      JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
     WHERE n.nspname = 'app'
       AND con.conname IN (
           'grievance_assignments_actor_attribution_check',
           'grievance_assignments_lifecycle_consistency_check',
           'grievance_workflow_audit_actor_attribution_check'
       );
    IF v_count <> 3 THEN
        RAISE EXCEPTION 'Verification failed: expected 3 attribution/lifecycle constraints, found %', v_count;
    END IF;
END;
$verify_019$;
