-- ============================================================
-- NYAY SAATHI
-- PHASE 6.2 — READ-ONLY NOTIFICATION OUTBOX VERIFICATION (MIGRATION 010)
-- Compatible with PostgreSQL 17 and Supabase SQL Editor.
-- Executes strictly inside a READ ONLY transaction.
-- ============================================================

BEGIN TRANSACTION READ ONLY;

-- 01. Schema, role, prerequisite, and app/public placement preflight
SELECT
    req.object_kind,
    req.object_name,
    CASE
        WHEN req.object_kind = 'schema' THEN EXISTS (
            SELECT 1 FROM pg_catalog.pg_namespace WHERE nspname = req.object_name
        )
        WHEN req.object_kind = 'role' THEN EXISTS (
            SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = req.object_name
        )
        WHEN req.object_kind = 'table' THEN (
            pg_catalog.to_regclass(req.object_name) IS NOT NULL
        )
        WHEN req.object_kind = 'absent_public_table' THEN (
            pg_catalog.to_regclass('public.' || req.object_name) IS NULL
        )
        ELSE false
    END AS passed
FROM (
    VALUES
        ('schema', 'app'),
        ('schema', 'auth'),
        ('role', 'anon'),
        ('role', 'authenticated'),
        ('table', 'app.grievances'),
        ('table', 'app.grievance_events'),
        ('table', 'app.notification_outbox'),
        ('table', 'app.notification_deliveries'),
        ('table', 'app.notification_delivery_attempts'),
        ('table', 'app.notification_callback_receipts'),
        ('table', 'app.sla_alert_claims'),
        ('absent_public_table', 'notification_outbox'),
        ('absent_public_table', 'notification_deliveries'),
        ('absent_public_table', 'notification_delivery_attempts'),
        ('absent_public_table', 'notification_callback_receipts'),
        ('absent_public_table', 'sla_alert_claims')
) AS req(object_kind, object_name)
ORDER BY req.object_kind, req.object_name;

-- 02. RLS and zero client role privileges/policies
WITH req_tables(table_name) AS (
    VALUES
        ('notification_outbox'),
        ('notification_deliveries'),
        ('notification_delivery_attempts'),
        ('notification_callback_receipts'),
        ('sla_alert_claims')
)
SELECT
    rt.table_name,
    COALESCE(c.relrowsecurity, false) AS rls_enabled,
    NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_policies p
        WHERE p.schemaname = 'app' AND p.tablename = rt.table_name
    ) AS zero_policies,
    COALESCE(
        NOT EXISTS (
            SELECT 1
            FROM information_schema.table_privileges tp
            WHERE tp.table_schema = 'app'
              AND tp.table_name = rt.table_name
              AND tp.grantee IN ('PUBLIC', 'anon', 'authenticated')
        ),
        false
    ) AS client_table_privs_revoked,
    COALESCE(
        NOT EXISTS (
            SELECT 1
            FROM information_schema.column_privileges cp
            WHERE cp.table_schema = 'app'
              AND cp.table_name = rt.table_name
              AND cp.grantee IN ('PUBLIC', 'anon', 'authenticated')
        ),
        false
    ) AS client_col_privs_revoked
FROM req_tables AS rt
LEFT JOIN pg_catalog.pg_namespace AS n ON n.nspname = 'app'
LEFT JOIN pg_catalog.pg_class AS c ON c.relnamespace = n.oid AND c.relname = rt.table_name
ORDER BY rt.table_name;

-- 03. Monotonic trigger & required indexes
SELECT
    EXISTS (
        SELECT 1 FROM pg_catalog.pg_trigger
        WHERE tgname = 'trg_notification_delivery_monotonic'
          AND tgrelid = pg_catalog.to_regclass('app.notification_deliveries')
          AND NOT tgisinternal
    ) AS monotonic_trigger_present,
    COUNT(DISTINCT idx.relname) AS required_index_count
FROM pg_catalog.pg_class AS idx
JOIN pg_catalog.pg_namespace AS n ON n.oid = idx.relnamespace
WHERE n.nspname = 'app'
  AND idx.relname IN (
      'notification_outbox_grievance_created_idx',
      'notification_deliveries_due_dispatch_idx',
      'notification_deliveries_expired_lease_idx',
      'notification_deliveries_awaiting_cb_idx',
      'notification_deliveries_outbox_idx',
      'notification_delivery_attempts_delivery_idx',
      'notification_callback_receipts_delivery_idx',
      'sla_alert_claims_outbox_idx'
  );

ROLLBACK;
