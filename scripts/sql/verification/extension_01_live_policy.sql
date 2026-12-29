-- ============================================================
-- NYAY SAATHI
-- EXTENSION 01 — READ-ONLY VERIFICATION FOR MIGRATION 013
-- ============================================================

BEGIN TRANSACTION READ ONLY;

SET LOCAL search_path = pg_catalog;

DO $verify$
DECLARE
    tbl_cnt integer;
    rls_cnt integer;
    idx_cnt integer;
    trg_cnt integer;
    priv_cnt integer;
    active_cnt integer;
BEGIN
    SELECT COUNT(*) INTO tbl_cnt
    FROM pg_catalog.pg_class AS c
    JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
    WHERE n.nspname = 'app'
      AND c.relkind = 'r'
      AND c.relname IN (
          'policy_versions', 'policy_departments', 'policy_fields',
          'policy_categories', 'policy_local_rules', 'policy_activation_events',
          'grievance_effective_policies', 'grievance_field_answers', 'grievance_policy_history',
          'policy_reconciliation_deliveries'
      );
    IF tbl_cnt <> 10 THEN
        RAISE EXCEPTION 'Expected 10 E01 live policy tables, found %.', tbl_cnt;
    END IF;

    SELECT COUNT(*) INTO rls_cnt
    FROM pg_catalog.pg_class AS c
    JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
    WHERE n.nspname = 'app'
      AND c.relrowsecurity IS TRUE
      AND c.relname IN (
          'policy_versions', 'policy_departments', 'policy_fields',
          'policy_categories', 'policy_local_rules', 'policy_activation_events',
          'grievance_effective_policies', 'grievance_field_answers', 'grievance_policy_history',
          'policy_reconciliation_deliveries'
      );
    IF rls_cnt <> 10 THEN
        RAISE EXCEPTION 'Expected RLS enabled on all 10 E01 tables, found %.', rls_cnt;
    END IF;

    SELECT COUNT(*) INTO idx_cnt
    FROM pg_catalog.pg_class AS idx
    JOIN pg_catalog.pg_index AS i ON i.indexrelid = idx.oid
    JOIN pg_catalog.pg_namespace AS n ON n.oid = idx.relnamespace
    WHERE n.nspname = 'app'
      AND idx.relname = 'policy_versions_single_active_uidx'
      AND i.indisunique
      AND i.indisvalid;
    IF idx_cnt <> 1 THEN
        RAISE EXCEPTION 'Missing unique partial index policy_versions_single_active_uidx.';
    END IF;

    SELECT COUNT(*) INTO trg_cnt
    FROM pg_catalog.pg_trigger AS t
    JOIN pg_catalog.pg_class AS c ON c.oid = t.tgrelid
    JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
    WHERE n.nspname = 'app'
      AND NOT t.tgisinternal
      AND t.tgenabled = 'O'
      AND c.relname IN ('policy_activation_events', 'grievance_policy_history')
      AND t.tgname LIKE '%_prevent_%';
    IF trg_cnt <> 6 THEN
        RAISE EXCEPTION 'Expected 6 append-only triggers on E01 audit tables, found %.', trg_cnt;
    END IF;

    SELECT COUNT(*) INTO priv_cnt
    FROM (
        VALUES
            ('policy_versions'), ('policy_departments'), ('policy_fields'),
            ('policy_categories'), ('policy_local_rules'), ('policy_activation_events'),
            ('grievance_effective_policies'), ('grievance_field_answers'), ('grievance_policy_history'),
            ('policy_reconciliation_deliveries')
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
        RAISE EXCEPTION 'Client roles must have zero privileges on E01 tables (found %).', priv_cnt;
    END IF;

    SELECT COUNT(*) INTO active_cnt
    FROM app.policy_versions
    WHERE is_active IS TRUE;
    IF active_cnt > 1 THEN
        RAISE EXCEPTION 'At most one active policy version allowed, found %.', active_cnt;
    END IF;
END;
$verify$;

ROLLBACK;
