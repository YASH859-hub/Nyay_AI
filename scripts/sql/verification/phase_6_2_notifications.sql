-- ============================================================
-- NYAY SAATHI
-- PHASE 6.2 — READ-ONLY NOTIFICATION OUTBOX VERIFICATION (MIGRATION 010)
-- Compatible with PostgreSQL 17 and Supabase SQL Editor.
-- Executes strictly inside a READ ONLY transaction; emits zero
-- payload content, PII, tokens, or secrets.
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

-- 02. Exact column type and nullability contracts
WITH expected_columns(table_name, column_name, expected_type, expected_notnull) AS (
    VALUES
        ('notification_outbox', 'id', 'uuid', true),
        ('notification_outbox', 'event_id', 'text', true),
        ('notification_outbox', 'action_key', 'text', true),
        ('notification_outbox', 'grievance_id', 'uuid', false),
        ('notification_outbox', 'source_event_id', 'uuid', false),
        ('notification_outbox', 'event_type', 'text', true),
        ('notification_outbox', 'recipient_alias', 'text', true),
        ('notification_outbox', 'preferred_language', 'text', true),
        ('notification_outbox', 'template', 'text', true),
        ('notification_outbox', 'trace_id', 'text', true),
        ('notification_outbox', 'is_sensitive_masked', 'boolean', true),
        ('notification_outbox', 'created_at', 'timestamp with time zone', true),
        ('notification_outbox', 'updated_at', 'timestamp with time zone', true),
        ('notification_deliveries', 'id', 'uuid', true),
        ('notification_deliveries', 'delivery_id', 'text', true),
        ('notification_deliveries', 'outbox_id', 'uuid', true),
        ('notification_deliveries', 'channel', 'text', true),
        ('notification_deliveries', 'canonical_payload', 'text', true),
        ('notification_deliveries', 'payload_hash', 'text', true),
        ('notification_deliveries', 'status', 'text', true),
        ('notification_deliveries', 'attempt_count', 'integer', true),
        ('notification_deliveries', 'max_attempts', 'integer', true),
        ('notification_deliveries', 'next_attempt_at', 'timestamp with time zone', false),
        ('notification_deliveries', 'last_attempt_at', 'timestamp with time zone', false),
        ('notification_deliveries', 'lease_owner', 'text', false),
        ('notification_deliveries', 'lease_expires_at', 'timestamp with time zone', false),
        ('notification_deliveries', 'delivered_at', 'timestamp with time zone', false),
        ('notification_deliveries', 'last_error_code', 'text', false),
        ('notification_deliveries', 'created_at', 'timestamp with time zone', true),
        ('notification_deliveries', 'updated_at', 'timestamp with time zone', true),
        ('notification_delivery_attempts', 'id', 'uuid', true),
        ('notification_delivery_attempts', 'delivery_id', 'text', true),
        ('notification_delivery_attempts', 'attempt_number', 'integer', true),
        ('notification_delivery_attempts', 'started_at', 'timestamp with time zone', true),
        ('notification_delivery_attempts', 'completed_at', 'timestamp with time zone', false),
        ('notification_delivery_attempts', 'result_status', 'text', true),
        ('notification_delivery_attempts', 'http_status', 'integer', false),
        ('notification_delivery_attempts', 'error_code', 'text', false),
        ('notification_delivery_attempts', 'callback_received_at', 'timestamp with time zone', false),
        ('notification_delivery_attempts', 'created_at', 'timestamp with time zone', true),
        ('notification_callback_receipts', 'id', 'uuid', true),
        ('notification_callback_receipts', 'delivery_id', 'text', true),
        ('notification_callback_receipts', 'receipt_fingerprint', 'text', true),
        ('notification_callback_receipts', 'reported_status', 'text', true),
        ('notification_callback_receipts', 'callback_timestamp', 'bigint', true),
        ('notification_callback_receipts', 'replay_flag', 'boolean', true),
        ('notification_callback_receipts', 'processing_outcome', 'text', true),
        ('notification_callback_receipts', 'received_at', 'timestamp with time zone', true),
        ('sla_alert_claims', 'id', 'uuid', true),
        ('sla_alert_claims', 'grievance_id', 'uuid', true),
        ('sla_alert_claims', 'deadline_at', 'timestamp with time zone', true),
        ('sla_alert_claims', 'threshold', 'text', true),
        ('sla_alert_claims', 'outbox_id', 'uuid', true),
        ('sla_alert_claims', 'claimed_at', 'timestamp with time zone', true)
),
actual_columns AS (
    SELECT
        c.relname AS table_name,
        a.attname AS column_name,
        pg_catalog.format_type(a.atttypid, a.atttypmod) AS actual_type,
        a.attnotnull AS actual_notnull
    FROM pg_catalog.pg_attribute AS a
    JOIN pg_catalog.pg_class AS c ON c.oid = a.attrelid
    JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
    WHERE n.nspname = 'app'
      AND c.relname IN (
          'notification_outbox',
          'notification_deliveries',
          'notification_delivery_attempts',
          'notification_callback_receipts',
          'sla_alert_claims'
      )
      AND a.attnum > 0
      AND NOT a.attisdropped
)
SELECT
    e.table_name,
    e.column_name,
    e.expected_type,
    a.actual_type,
    e.expected_notnull,
    a.actual_notnull,
    (a.actual_type = e.expected_type AND a.actual_notnull = e.expected_notnull) AS contract_ok
FROM expected_columns AS e
LEFT JOIN actual_columns AS a
  ON a.table_name = e.table_name
 AND a.column_name = e.column_name
ORDER BY e.table_name, e.column_name;

-- 03. Primary keys, ON DELETE RESTRICT foreign keys, unique constraints, and validated CHECK constraints
SELECT
    req.table_name,
    req.conname,
    req.contype,
    EXISTS (
        SELECT 1
        FROM pg_catalog.pg_constraint con
        JOIN pg_catalog.pg_class c ON c.oid = con.conrelid
        JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'app'
          AND c.relname = req.table_name
          AND con.conname = req.conname
          AND con.contype = req.contype
          AND con.convalidated
          AND (req.contype <> 'f' OR con.confdeltype = 'r')
    ) AS constraint_ok
FROM (
    VALUES
        ('notification_outbox', 'notification_outbox_pkey', 'p'),
        ('notification_deliveries', 'notification_deliveries_pkey', 'p'),
        ('notification_delivery_attempts', 'notification_delivery_attempts_pkey', 'p'),
        ('notification_callback_receipts', 'notification_callback_receipts_pkey', 'p'),
        ('sla_alert_claims', 'sla_alert_claims_pkey', 'p'),
        ('notification_outbox', 'notification_outbox_grievance_id_fkey', 'f'),
        ('notification_outbox', 'notification_outbox_source_event_id_fkey', 'f'),
        ('notification_deliveries', 'notification_deliveries_outbox_id_fkey', 'f'),
        ('notification_delivery_attempts', 'notification_delivery_attempts_delivery_fkey', 'f'),
        ('notification_callback_receipts', 'notification_callback_receipts_delivery_fkey', 'f'),
        ('sla_alert_claims', 'sla_alert_claims_grievance_fkey', 'f'),
        ('sla_alert_claims', 'sla_alert_claims_outbox_fkey', 'f'),
        ('notification_outbox', 'notification_outbox_event_id_key', 'u'),
        ('notification_outbox', 'notification_outbox_action_key_key', 'u'),
        ('notification_deliveries', 'notification_deliveries_delivery_id_key', 'u'),
        ('notification_deliveries', 'notification_deliveries_outbox_channel_key', 'u'),
        ('notification_delivery_attempts', 'notification_delivery_attempts_seq_key', 'u'),
        ('notification_callback_receipts', 'notification_callback_receipts_fingerprint_key', 'u'),
        ('sla_alert_claims', 'sla_alert_claims_unique_key', 'u'),
        ('notification_deliveries', 'notification_deliveries_delivered_consistency_check', 'c'),
        ('notification_deliveries', 'notification_deliveries_attempt_count_check', 'c'),
        ('notification_deliveries', 'notification_deliveries_lease_pair_check', 'c'),
        ('notification_callback_receipts', 'notification_callback_receipts_outcome_check', 'c')
) AS req(table_name, conname, contype)
ORDER BY req.table_name, req.contype, req.conname;

-- 04. Required indexes (pg_index + pg_get_indexdef validity, method, columns, and partial predicate)
WITH req_indexes(table_name, index_name, expected_fragment) AS (
    VALUES
        ('notification_outbox', 'notification_outbox_grievance_created_idx', '(grievance_id, created_at DESC, id)'),
        ('notification_deliveries', 'notification_deliveries_due_dispatch_idx', '(next_attempt_at, created_at, id)'),
        ('notification_deliveries', 'notification_deliveries_expired_lease_idx', '(lease_expires_at, id)'),
        ('notification_deliveries', 'notification_deliveries_awaiting_cb_idx', '(last_attempt_at, id)'),
        ('notification_deliveries', 'notification_deliveries_outbox_idx', '(outbox_id, channel)'),
        ('notification_delivery_attempts', 'notification_delivery_attempts_delivery_idx', '(delivery_id, attempt_number DESC)'),
        ('notification_callback_receipts', 'notification_callback_receipts_delivery_idx', '(delivery_id, received_at DESC)'),
        ('sla_alert_claims', 'sla_alert_claims_outbox_idx', '(outbox_id)')
)
SELECT
    r.table_name,
    r.index_name,
    EXISTS (
        SELECT 1
        FROM pg_catalog.pg_class idx
        JOIN pg_catalog.pg_index i ON i.indexrelid = idx.oid
        JOIN pg_catalog.pg_class tbl ON tbl.oid = i.indrelid
        JOIN pg_catalog.pg_namespace n ON n.oid = idx.relnamespace
        WHERE n.nspname = 'app'
          AND tbl.relname = r.table_name
          AND idx.relname = r.index_name
          AND i.indisvalid
          AND i.indisready
          AND pg_catalog.pg_get_indexdef(idx.oid) LIKE '%USING btree%'
          AND pg_catalog.pg_get_indexdef(idx.oid) LIKE '%' || r.expected_fragment || '%'
    ) AS index_ok
FROM req_indexes AS r
ORDER BY r.table_name, r.index_name;

-- 05. Monotonic trigger & hardened function contract
SELECT
    EXISTS (
        SELECT 1
        FROM pg_catalog.pg_trigger tg
        JOIN pg_catalog.pg_proc p ON p.oid = tg.tgfoid
        JOIN pg_catalog.pg_namespace pn ON pn.oid = p.pronamespace
        WHERE tg.tgrelid = pg_catalog.to_regclass('app.notification_deliveries')
          AND tg.tgname = 'trg_notification_delivery_monotonic'
          AND NOT tg.tgisinternal
          AND tg.tgenabled <> 'D'
          AND pn.nspname = 'app'
          AND p.proname = 'enforce_notification_delivery_monotonic'
          AND NOT p.prosecdef
          AND 'search_path=pg_catalog' = ANY (COALESCE(p.proconfig, ARRAY[]::text[]))
          AND pg_catalog.pg_get_functiondef(p.oid) LIKE '%delivered_at%'
          AND pg_catalog.pg_get_functiondef(p.oid) LIKE '%ERRCODE%'
    ) AS monotonic_trigger_hardened;

-- 06. Row-Level Security enabled and zero client policies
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
        SELECT 1
        FROM pg_catalog.pg_policies pol
        WHERE pol.schemaname = 'app'
          AND pol.tablename = rt.table_name
          AND pol.roles && ARRAY['public', 'anon', 'authenticated']::name[]
    ) AS zero_client_policies
FROM req_tables AS rt
LEFT JOIN pg_catalog.pg_namespace AS n ON n.nspname = 'app'
LEFT JOIN pg_catalog.pg_class AS c ON c.relnamespace = n.oid AND c.relname = rt.table_name
ORDER BY rt.table_name;

-- 07. Effective table, column, and function privileges for PUBLIC, anon, and authenticated
SELECT
    t.table_name,
    r.rolname AS grantee,
    CASE
        WHEN c.oid IS NULL THEN NULL::boolean
        ELSE (
            pg_catalog.has_table_privilege(r.rolname, c.oid, 'SELECT')
            OR pg_catalog.has_table_privilege(r.rolname, c.oid, 'INSERT')
            OR pg_catalog.has_table_privilege(r.rolname, c.oid, 'UPDATE')
            OR pg_catalog.has_table_privilege(r.rolname, c.oid, 'DELETE')
        )
    END AS has_table_priv,
    CASE
        WHEN c.oid IS NULL THEN NULL::boolean
        ELSE (
            pg_catalog.has_any_column_privilege(r.rolname, c.oid, 'SELECT')
            OR pg_catalog.has_any_column_privilege(r.rolname, c.oid, 'INSERT')
            OR pg_catalog.has_any_column_privilege(r.rolname, c.oid, 'UPDATE')
        )
    END AS has_col_priv
FROM (
    VALUES
        ('notification_outbox'),
        ('notification_deliveries'),
        ('notification_delivery_attempts'),
        ('notification_callback_receipts'),
        ('sla_alert_claims')
) AS t(table_name)
LEFT JOIN pg_catalog.pg_namespace AS n ON n.nspname = 'app'
LEFT JOIN pg_catalog.pg_class AS c
  ON c.relnamespace = n.oid
 AND c.relname = t.table_name
 AND c.relkind IN ('r', 'p')
CROSS JOIN (
    SELECT rolname FROM pg_catalog.pg_roles WHERE rolname IN ('anon', 'authenticated')
) AS r
ORDER BY t.table_name, r.rolname;

SELECT
    r.rolname AS grantee,
    CASE
        WHEN fn.fn_oid IS NULL THEN NULL::boolean
        ELSE pg_catalog.has_function_privilege(r.rolname, fn.fn_oid, 'EXECUTE')
    END AS has_execute_priv
FROM pg_catalog.pg_roles AS r
LEFT JOIN (
    SELECT p.oid AS fn_oid
    FROM pg_catalog.pg_proc AS p
    JOIN pg_catalog.pg_namespace AS pn ON pn.oid = p.pronamespace
    WHERE pn.nspname = 'app'
      AND p.proname = 'enforce_notification_delivery_monotonic'
      AND p.pronargs = 0
    LIMIT 1
) AS fn ON TRUE
WHERE r.rolname IN ('anon', 'authenticated')
ORDER BY r.rolname;

SELECT
    table_schema,
    table_name,
    grantee,
    privilege_type
FROM information_schema.table_privileges
WHERE table_schema = 'app'
  AND table_name IN (
      'notification_outbox',
      'notification_deliveries',
      'notification_delivery_attempts',
      'notification_callback_receipts',
      'sla_alert_claims'
  )
  AND grantee IN ('PUBLIC', 'anon', 'authenticated')
UNION ALL
SELECT
    table_schema,
    table_name,
    grantee,
    privilege_type
FROM information_schema.column_privileges
WHERE table_schema = 'app'
  AND table_name IN (
      'notification_outbox',
      'notification_deliveries',
      'notification_delivery_attempts',
      'notification_callback_receipts',
      'sla_alert_claims'
  )
  AND grantee IN ('PUBLIC', 'anon', 'authenticated')
UNION ALL
SELECT
    routine_schema AS table_schema,
    routine_name AS table_name,
    grantee,
    privilege_type
FROM information_schema.routine_privileges
WHERE routine_schema = 'app'
  AND routine_name = 'enforce_notification_delivery_monotonic'
  AND grantee IN ('PUBLIC', 'anon', 'authenticated')
ORDER BY table_name, grantee, privilege_type;

COMMIT;
