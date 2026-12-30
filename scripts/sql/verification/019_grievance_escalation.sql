-- ============================================================
-- NYAY SAATHI
-- E07 — READ-ONLY VERIFICATION FOR MIGRATION 019
-- Reports catalog metadata only; does not read grievance records.
-- ============================================================

BEGIN TRANSACTION READ ONLY;

SET LOCAL search_path = pg_catalog;

-- 01. Required tables and schema placement
SELECT
    expected.table_name,
    pg_catalog.to_regclass('app.' || expected.table_name) IS NOT NULL AS exists_in_app,
    pg_catalog.to_regclass('public.' || expected.table_name) IS NOT NULL AS exists_in_public
FROM (
    VALUES
        ('grievance_escalation_state'),
        ('grievance_escalation_history')
) AS expected(table_name)
ORDER BY expected.table_name;

-- 02. Exact column types, nullability, and defaults
SELECT
    c.table_name,
    c.ordinal_position,
    c.column_name,
    c.data_type,
    c.is_nullable,
    c.column_default
FROM information_schema.columns AS c
WHERE c.table_schema = 'app'
  AND c.table_name IN (
      'grievance_escalation_state',
      'grievance_escalation_history'
  )
ORDER BY c.table_name, c.ordinal_position;

-- 03. Required assignment, escalation, policy-window, and resolution fields
SELECT
    expected.table_name,
    expected.column_name,
    actual.column_name IS NOT NULL AS present
FROM (
    VALUES
        ('grievance_escalation_state', 'target_user_id'),
        ('grievance_escalation_state', 'target_membership_id'),
        ('grievance_escalation_state', 'target_department_id'),
        ('grievance_escalation_state', 'escalation_level'),
        ('grievance_escalation_state', 'escalation_status'),
        ('grievance_escalation_state', 'escalation_rule'),
        ('grievance_escalation_state', 'window_start_at'),
        ('grievance_escalation_state', 'window_hours'),
        ('grievance_escalation_state', 'window_due_at'),
        ('grievance_escalation_state', 'manual_assignment_required'),
        ('grievance_escalation_state', 'resolved_at'),
        ('grievance_escalation_history', 'target_user_id'),
        ('grievance_escalation_history', 'target_membership_id'),
        ('grievance_escalation_history', 'target_department_id'),
        ('grievance_escalation_history', 'escalation_level'),
        ('grievance_escalation_history', 'escalation_status'),
        ('grievance_escalation_history', 'escalation_rule'),
        ('grievance_escalation_history', 'window_start_at'),
        ('grievance_escalation_history', 'window_hours'),
        ('grievance_escalation_history', 'window_due_at'),
        ('grievance_escalation_history', 'manual_assignment_required')
) AS expected(table_name, column_name)
LEFT JOIN information_schema.columns AS actual
  ON actual.table_schema = 'app'
 AND actual.table_name = expected.table_name
 AND actual.column_name = expected.column_name
ORDER BY expected.table_name, expected.column_name;

-- 04. Primary, foreign, unique, and check constraints
SELECT
    c.relname AS table_name,
    con.conname AS constraint_name,
    con.contype AS constraint_type,
    con.convalidated AS constraint_validated,
    pg_catalog.pg_get_constraintdef(con.oid, true) AS definition
FROM pg_catalog.pg_constraint AS con
JOIN pg_catalog.pg_class AS c ON c.oid = con.conrelid
JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
WHERE n.nspname = 'app'
  AND c.relname IN (
      'grievance_escalation_state',
      'grievance_escalation_history'
  )
ORDER BY c.relname, con.conname;

-- 05. Index definitions and readiness
SELECT
    idx.relname AS index_name,
    tbl.relname AS table_name,
    i.indisunique AS is_unique,
    i.indisvalid AS is_valid,
    i.indisready AS is_ready,
    pg_catalog.pg_get_indexdef(idx.oid) AS definition
FROM pg_catalog.pg_index AS i
JOIN pg_catalog.pg_class AS idx ON idx.oid = i.indexrelid
JOIN pg_catalog.pg_class AS tbl ON tbl.oid = i.indrelid
JOIN pg_catalog.pg_namespace AS n ON n.oid = tbl.relnamespace
WHERE n.nspname = 'app'
  AND tbl.relname IN (
      'grievance_escalation_state',
      'grievance_escalation_history'
  )
ORDER BY tbl.relname, idx.relname;

-- 06. RLS status and policy count
SELECT
    c.relname AS table_name,
    c.relrowsecurity AS rls_enabled,
    c.relforcerowsecurity AS rls_forced,
    (
        SELECT COUNT(*)
        FROM pg_catalog.pg_policies AS pol
        WHERE pol.schemaname = 'app'
          AND pol.tablename = c.relname
    ) AS policy_count
FROM pg_catalog.pg_class AS c
JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
WHERE n.nspname = 'app'
  AND c.relname IN (
      'grievance_escalation_state',
      'grievance_escalation_history'
  )
ORDER BY c.relname;

-- 07. Any explicit PUBLIC, anon, or authenticated table/column grants
SELECT
    grants.table_name,
    grants.grantee,
    grants.privilege_type,
    grants.grantable,
    grants.privilege_scope
FROM (
    SELECT
        table_name,
        grantee,
        privilege_type,
        is_grantable AS grantable,
        'TABLE'::text AS privilege_scope
    FROM information_schema.role_table_grants
    WHERE table_schema = 'app'
      AND table_name IN (
          'grievance_escalation_state',
          'grievance_escalation_history'
      )
      AND grantee IN ('PUBLIC', 'anon', 'authenticated')
    UNION ALL
    SELECT
        table_name,
        grantee,
        privilege_type,
        is_grantable AS grantable,
        'COLUMN'::text AS privilege_scope
    FROM information_schema.role_column_grants
    WHERE table_schema = 'app'
      AND table_name IN (
          'grievance_escalation_state',
          'grievance_escalation_history'
      )
      AND grantee IN ('PUBLIC', 'anon', 'authenticated')
) AS grants
ORDER BY grants.table_name, grants.grantee, grants.privilege_scope, grants.privilege_type;

COMMIT;
