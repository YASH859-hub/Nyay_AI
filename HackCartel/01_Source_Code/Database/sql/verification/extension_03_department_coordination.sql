-- ============================================================
-- NYAY SAATHI
-- EXTENSION 03 — READ-ONLY VERIFICATION FOR MIGRATION 014
-- ============================================================

BEGIN TRANSACTION READ ONLY;

SET LOCAL search_path = pg_catalog;

DO $verify$
DECLARE
    tbl_cnt integer;
    rls_cnt integer;
    policy_cnt integer;
    trg_cnt integer;
    priv_cnt integer;
    bad_fn_cnt integer;
BEGIN
    SELECT COUNT(*) INTO tbl_cnt
    FROM pg_catalog.pg_class AS c
    JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
    WHERE n.nspname = 'app'
      AND c.relkind = 'r'
      AND c.relname IN (
          'grievance_department_tasks',
          'task_dependencies',
          'task_progress_entries',
          'task_transfer_history',
          'task_audit_events',
          'task_policy_reconciliations'
      );
    IF tbl_cnt <> 6 THEN
        RAISE EXCEPTION 'Expected 6 E03 department coordination tables, found %.', tbl_cnt;
    END IF;

    SELECT COUNT(*) INTO rls_cnt
    FROM pg_catalog.pg_class AS c
    JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
    WHERE n.nspname = 'app'
      AND c.relrowsecurity IS TRUE
      AND c.relforcerowsecurity IS TRUE
      AND c.relname IN (
          'grievance_department_tasks',
          'task_dependencies',
          'task_progress_entries',
          'task_transfer_history',
          'task_audit_events',
          'task_policy_reconciliations'
      );
    IF rls_cnt <> 6 THEN
        RAISE EXCEPTION 'Expected RLS + FORCE RLS on all 6 E03 tables, found %.', rls_cnt;
    END IF;

    SELECT COUNT(*) INTO policy_cnt
    FROM pg_catalog.pg_policy AS pol
    JOIN pg_catalog.pg_class AS c ON c.oid = pol.polrelid
    JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
    WHERE n.nspname = 'app'
      AND c.relname IN (
          'grievance_department_tasks',
          'task_dependencies',
          'task_progress_entries',
          'task_transfer_history',
          'task_audit_events',
          'task_policy_reconciliations'
      );
    IF policy_cnt > 0 THEN
        RAISE EXCEPTION 'Expected zero client RLS policies on E03 tables, found %.', policy_cnt;
    END IF;

    SELECT COUNT(*) INTO trg_cnt
    FROM pg_catalog.pg_trigger AS t
    JOIN pg_catalog.pg_class AS c ON c.oid = t.tgrelid
    JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
    WHERE n.nspname = 'app'
      AND NOT t.tgisinternal
      AND t.tgenabled = 'O'
      AND c.relname IN (
          'task_progress_entries',
          'task_transfer_history',
          'task_audit_events',
          'task_policy_reconciliations'
      )
      AND t.tgname LIKE '%_prevent_%';
    IF trg_cnt <> 12 THEN
        RAISE EXCEPTION 'Expected 12 append-only triggers on E03 tables, found %.', trg_cnt;
    END IF;

    SELECT COUNT(*) INTO priv_cnt
    FROM (
        VALUES
            ('grievance_department_tasks'),
            ('task_dependencies'),
            ('task_progress_entries'),
            ('task_transfer_history'),
            ('task_audit_events'),
            ('task_policy_reconciliations')
    ) AS t(tbl)
    CROSS JOIN pg_catalog.pg_roles AS r
    WHERE r.rolname IN ('anon', 'authenticated')
      AND (
          pg_catalog.has_table_privilege(r.rolname, 'app.' || t.tbl, 'SELECT')
          OR pg_catalog.has_table_privilege(r.rolname, 'app.' || t.tbl, 'INSERT')
          OR pg_catalog.has_table_privilege(r.rolname, 'app.' || t.tbl, 'UPDATE')
          OR pg_catalog.has_table_privilege(r.rolname, 'app.' || t.tbl, 'DELETE')
      );
    IF priv_cnt > 0 THEN
        RAISE EXCEPTION 'Client roles must have zero privileges on E03 tables (found %).', priv_cnt;
    END IF;

    SELECT COUNT(*) INTO bad_fn_cnt
    FROM pg_catalog.pg_proc AS p
    JOIN pg_catalog.pg_namespace AS n ON n.oid = p.pronamespace
    WHERE n.nspname = 'app'
      AND p.proname IN ('set_dept_coord_updated_at', 'prevent_dept_coord_append_only_mutation')
      AND (
          p.prosecdef
          OR NOT ('search_path=pg_catalog' = ANY(COALESCE(p.proconfig, ARRAY[]::text[])))
      );
    IF bad_fn_cnt > 0 THEN
        RAISE EXCEPTION 'E03 trigger functions must be SECURITY INVOKER with search_path=pg_catalog.';
    END IF;
END;
$verify$;

ROLLBACK;
