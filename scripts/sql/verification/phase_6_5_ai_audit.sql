-- ============================================================
-- NYAY SAATHI
-- PHASE 6.5 — READ-ONLY AI_SYSTEM AUDIT VERIFICATION (MIGRATION 012)
-- Compatible with PostgreSQL 17 and Supabase SQL Editor.
-- Executes strictly inside a READ ONLY transaction; never emits
-- raw grievance text, credentials, tokens, or personal data.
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
        ('role', 'anon'),
        ('role', 'authenticated'),
        ('table', 'app.grievances'),
        ('table', 'app.ai_execution_runs'),
        ('table', 'app.ai_execution_events'),
        ('absent_public_table', 'ai_execution_runs'),
        ('absent_public_table', 'ai_execution_events')
) AS req(object_kind, object_name)
ORDER BY req.object_kind, req.object_name;

-- 02. Exact column type, nullability, and zero unrestricted JSON contract
WITH expected_columns(table_name, column_name, expected_type, expected_notnull) AS (
    VALUES
        ('ai_execution_runs', 'id', 'uuid', true),
        ('ai_execution_runs', 'trace_id', 'text', true),
        ('ai_execution_runs', 'logical_run_key', 'text', false),
        ('ai_execution_runs', 'actor_type', 'text', true),
        ('ai_execution_runs', 'initiating_role', 'text', true),
        ('ai_execution_runs', 'workflow_track', 'text', true),
        ('ai_execution_runs', 'grievance_id', 'uuid', false),
        ('ai_execution_runs', 'orchestration_version', 'text', true),
        ('ai_execution_runs', 'policy_version', 'text', true),
        ('ai_execution_runs', 'started_at', 'timestamp with time zone', true),
        ('ai_execution_events', 'id', 'uuid', true),
        ('ai_execution_events', 'run_id', 'uuid', true),
        ('ai_execution_events', 'event_key', 'text', true),
        ('ai_execution_events', 'sequence_number', 'integer', true),
        ('ai_execution_events', 'actor_type', 'text', true),
        ('ai_execution_events', 'agent_id', 'text', false),
        ('ai_execution_events', 'event_type', 'text', true),
        ('ai_execution_events', 'action', 'text', true),
        ('ai_execution_events', 'outcome', 'text', true),
        ('ai_execution_events', 'reason_code', 'text', false),
        ('ai_execution_events', 'policy_rule_codes', 'text[]', true),
        ('ai_execution_events', 'evidence_count', 'integer', true),
        ('ai_execution_events', 'evidence_summary_codes', 'text[]', true),
        ('ai_execution_events', 'confidence', 'double precision', false),
        ('ai_execution_events', 'fallback_used', 'boolean', true),
        ('ai_execution_events', 'human_review_required', 'boolean', true),
        ('ai_execution_events', 'abstained', 'boolean', true),
        ('ai_execution_events', 'duration_ms', 'integer', false),
        ('ai_execution_events', 'model_name', 'text', false),
        ('ai_execution_events', 'model_version', 'text', false),
        ('ai_execution_events', 'input_token_count', 'integer', false),
        ('ai_execution_events', 'output_token_count', 'integer', false),
        ('ai_execution_events', 'created_at', 'timestamp with time zone', true)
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
      AND c.relname IN ('ai_execution_runs', 'ai_execution_events')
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

SELECT
    COUNT(*) AS json_column_count,
    (COUNT(*) = 0) AS no_unrestricted_json_ok
FROM pg_catalog.pg_attribute AS a
JOIN pg_catalog.pg_class AS c ON c.oid = a.attrelid
JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
WHERE n.nspname = 'app'
  AND c.relname IN ('ai_execution_runs', 'ai_execution_events')
  AND a.attnum > 0
  AND NOT a.attisdropped
  AND pg_catalog.format_type(a.atttypid, a.atttypmod) IN ('json', 'jsonb');

-- 03. Primary keys, foreign keys, unique constraints, and check constraints
WITH expected_cons(table_name, constraint_name, constraint_type) AS (
    VALUES
        ('ai_execution_runs', 'ai_execution_runs_pkey', 'p'),
        ('ai_execution_runs', 'ai_execution_runs_trace_id_key', 'u'),
        ('ai_execution_runs', 'ai_execution_runs_grievance_id_fkey', 'f'),
        ('ai_execution_runs', 'ai_execution_runs_trace_id_check', 'c'),
        ('ai_execution_runs', 'ai_execution_runs_logical_key_check', 'c'),
        ('ai_execution_runs', 'ai_execution_runs_actor_type_check', 'c'),
        ('ai_execution_runs', 'ai_execution_runs_initiating_role_check', 'c'),
        ('ai_execution_runs', 'ai_execution_runs_workflow_track_check', 'c'),
        ('ai_execution_runs', 'ai_execution_runs_orch_ver_check', 'c'),
        ('ai_execution_runs', 'ai_execution_runs_policy_ver_check', 'c'),
        ('ai_execution_events', 'ai_execution_events_pkey', 'p'),
        ('ai_execution_events', 'ai_execution_events_run_id_fkey', 'f'),
        ('ai_execution_events', 'ai_execution_events_run_event_key_key', 'u'),
        ('ai_execution_events', 'ai_execution_events_run_sequence_key', 'u'),
        ('ai_execution_events', 'ai_execution_events_event_key_check', 'c'),
        ('ai_execution_events', 'ai_execution_events_sequence_check', 'c'),
        ('ai_execution_events', 'ai_execution_events_actor_type_check', 'c'),
        ('ai_execution_events', 'ai_execution_events_agent_id_check', 'c'),
        ('ai_execution_events', 'ai_execution_events_event_type_check', 'c'),
        ('ai_execution_events', 'ai_execution_events_action_check', 'c'),
        ('ai_execution_events', 'ai_execution_events_outcome_check', 'c'),
        ('ai_execution_events', 'ai_execution_events_reason_code_check', 'c'),
        ('ai_execution_events', 'ai_execution_events_policy_rules_len_check', 'c'),
        ('ai_execution_events', 'ai_execution_events_evidence_count_check', 'c'),
        ('ai_execution_events', 'ai_execution_events_evidence_codes_len_check', 'c'),
        ('ai_execution_events', 'ai_execution_events_confidence_check', 'c'),
        ('ai_execution_events', 'ai_execution_events_duration_ms_check', 'c'),
        ('ai_execution_events', 'ai_execution_events_model_name_check', 'c'),
        ('ai_execution_events', 'ai_execution_events_model_version_check', 'c'),
        ('ai_execution_events', 'ai_execution_events_input_tokens_check', 'c'),
        ('ai_execution_events', 'ai_execution_events_output_tokens_check', 'c')
)
SELECT
    e.table_name,
    e.constraint_name,
    e.constraint_type,
    EXISTS (
        SELECT 1
        FROM pg_catalog.pg_constraint AS con
        JOIN pg_catalog.pg_class AS c ON c.oid = con.conrelid
        JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
        WHERE n.nspname = 'app'
          AND c.relname = e.table_name
          AND con.conname = e.constraint_name
          AND con.contype = e.constraint_type
          AND con.convalidated
    ) AS constraint_valid
FROM expected_cons AS e
ORDER BY e.table_name, e.constraint_name;

-- 04. Required indexes ready and valid
SELECT
    req.index_name,
    EXISTS (
        SELECT 1
        FROM pg_catalog.pg_class AS idx
        JOIN pg_catalog.pg_index AS i ON i.indexrelid = idx.oid
        JOIN pg_catalog.pg_namespace AS n ON n.oid = idx.relnamespace
        WHERE n.nspname = 'app'
          AND idx.relname = req.index_name
          AND i.indisvalid
          AND i.indisready
    ) AS index_ready
FROM (
    VALUES
        ('idx_ai_execution_runs_logical_run_key'),
        ('idx_ai_execution_runs_grievance_started'),
        ('idx_ai_execution_runs_started_at'),
        ('idx_ai_execution_events_run_created'),
        ('idx_ai_execution_events_agent_created'),
        ('idx_ai_execution_events_event_type_created')
) AS req(index_name)
ORDER BY req.index_name;

-- 05. Immutability & insert-guard triggers and SECURITY INVOKER functions
SELECT
    req.table_name,
    req.trigger_name,
    EXISTS (
        SELECT 1
        FROM pg_catalog.pg_trigger AS t
        JOIN pg_catalog.pg_class AS c ON c.oid = t.tgrelid
        JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
        WHERE n.nspname = 'app'
          AND c.relname = req.table_name
          AND t.tgname = req.trigger_name
          AND NOT t.tgisinternal
          AND t.tgenabled = 'O'
    ) AS trigger_enabled
FROM (
    VALUES
        ('ai_execution_runs', 'trg_ai_execution_runs_prevent_update'),
        ('ai_execution_runs', 'trg_ai_execution_runs_prevent_delete'),
        ('ai_execution_runs', 'trg_ai_execution_runs_prevent_truncate'),
        ('ai_execution_events', 'trg_ai_execution_events_prepare_insert'),
        ('ai_execution_events', 'trg_ai_execution_events_prevent_update'),
        ('ai_execution_events', 'trg_ai_execution_events_prevent_delete'),
        ('ai_execution_events', 'trg_ai_execution_events_prevent_truncate')
) AS req(table_name, trigger_name)
ORDER BY req.table_name, req.trigger_name;

SELECT
    p.proname AS function_name,
    NOT p.prosecdef AS is_security_invoker,
    ('search_path=pg_catalog' = ANY(pg_catalog.coalesce(p.proconfig, ARRAY[]::text[]))) AS has_safe_search_path,
    NOT pg_catalog.has_function_privilege('public', p.oid, 'EXECUTE') AS public_execute_revoked
FROM pg_catalog.pg_proc AS p
JOIN pg_catalog.pg_namespace AS n ON n.oid = p.pronamespace
WHERE n.nspname = 'app'
  AND p.proname IN ('prevent_ai_audit_mutation', 'prepare_ai_execution_event_insert')
ORDER BY p.proname;

-- 06. RLS enabled and zero client policies or privileges
SELECT
    rt.table_name,
    COALESCE(c.relrowsecurity, false) AS rls_enabled,
    (
        SELECT COUNT(*)
        FROM pg_catalog.pg_policies AS pol
        WHERE pol.schemaname = 'app'
          AND pol.tablename = rt.table_name
    ) AS policy_count
FROM (
    VALUES ('ai_execution_runs'), ('ai_execution_events')
) AS rt(table_name)
LEFT JOIN pg_catalog.pg_class AS c
  ON c.relname = rt.table_name
 AND c.relnamespace = (SELECT oid FROM pg_catalog.pg_namespace WHERE nspname = 'app')
ORDER BY rt.table_name;

SELECT
    t.table_name,
    r.rolname AS grantee,
    (
        pg_catalog.has_table_privilege(r.rolname, 'app.' || t.table_name, 'SELECT')
        OR pg_catalog.has_table_privilege(r.rolname, 'app.' || t.table_name, 'INSERT')
        OR pg_catalog.has_table_privilege(r.rolname, 'app.' || t.table_name, 'UPDATE')
        OR pg_catalog.has_table_privilege(r.rolname, 'app.' || t.table_name, 'DELETE')
        OR pg_catalog.has_table_privilege(r.rolname, 'app.' || t.table_name, 'TRUNCATE')
    ) AS has_table_priv,
    (
        pg_catalog.has_any_column_privilege(r.rolname, 'app.' || t.table_name, 'SELECT')
        OR pg_catalog.has_any_column_privilege(r.rolname, 'app.' || t.table_name, 'INSERT')
        OR pg_catalog.has_any_column_privilege(r.rolname, 'app.' || t.table_name, 'UPDATE')
    ) AS has_col_priv
FROM (
    VALUES ('ai_execution_runs'), ('ai_execution_events')
) AS t(table_name)
CROSS JOIN (
    SELECT rolname
    FROM pg_catalog.pg_roles
    WHERE rolname IN ('anon', 'authenticated')
) AS r
ORDER BY t.table_name, r.rolname;

-- 06b. Explicit zero PUBLIC/anon/authenticated table & column grants
SELECT
    table_schema,
    table_name,
    grantee,
    privilege_type
FROM information_schema.role_table_grants
WHERE table_schema = 'app'
  AND table_name IN ('ai_execution_runs', 'ai_execution_events')
  AND grantee IN ('PUBLIC', 'anon', 'authenticated')
UNION ALL
SELECT
    table_schema,
    table_name,
    grantee,
    privilege_type
FROM information_schema.role_column_grants
WHERE table_schema = 'app'
  AND table_name IN ('ai_execution_runs', 'ai_execution_events')
  AND grantee IN ('PUBLIC', 'anon', 'authenticated')
ORDER BY table_name, grantee, privilege_type;

-- 07. Read-only integrity summary (counts & orphan check only; zero raw payloads)
SELECT
    (SELECT COUNT(*) FROM app.ai_execution_runs) AS total_runs,
    (SELECT COUNT(*) FROM app.ai_execution_events) AS total_events,
    (
        SELECT COUNT(*)
        FROM app.ai_execution_events AS e
        LEFT JOIN app.ai_execution_runs AS r ON r.id = e.run_id
        WHERE r.id IS NULL
    ) AS orphaned_events,
    (
        SELECT COUNT(*)
        FROM app.ai_execution_runs
        WHERE actor_type <> 'AI_SYSTEM'
    ) AS invalid_run_actor_types,
    (
        SELECT COUNT(*)
        FROM app.ai_execution_events
        WHERE actor_type <> 'AI_SYSTEM'
    ) AS invalid_event_actor_types;

COMMIT;
