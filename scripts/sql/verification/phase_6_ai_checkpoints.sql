-- ============================================================
-- NYAY SAATHI
-- PHASE 6 — READ-ONLY AI CHECKPOINTER VERIFICATION (MIGRATION 009)
-- Compatible with PostgreSQL 17 and Supabase SQL Editor.
-- Executes strictly inside a READ ONLY transaction; never emits
-- checkpoint payloads, raw grievance text, vectors, tokens, or secrets.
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
        ('table', 'app.profiles'),
        ('table', 'app.checkpoint_migrations'),
        ('table', 'app.checkpoints'),
        ('table', 'app.checkpoint_blobs'),
        ('table', 'app.checkpoint_writes'),
        ('absent_public_table', 'checkpoint_migrations'),
        ('absent_public_table', 'checkpoints'),
        ('absent_public_table', 'checkpoint_blobs'),
        ('absent_public_table', 'checkpoint_writes')
) AS req(object_kind, object_name)
ORDER BY req.object_kind, req.object_name;

-- 02. Exact column type and nullability contracts matching langgraph-checkpoint-postgres==3.3.0
WITH expected_columns(table_name, column_name, expected_type, expected_notnull) AS (
    VALUES
        ('checkpoint_migrations', 'v', 'integer', true),
        ('checkpoints', 'thread_id', 'text', true),
        ('checkpoints', 'checkpoint_ns', 'text', true),
        ('checkpoints', 'checkpoint_id', 'text', true),
        ('checkpoints', 'parent_checkpoint_id', 'text', false),
        ('checkpoints', 'type', 'text', false),
        ('checkpoints', 'checkpoint', 'jsonb', true),
        ('checkpoints', 'metadata', 'jsonb', true),
        ('checkpoint_blobs', 'thread_id', 'text', true),
        ('checkpoint_blobs', 'checkpoint_ns', 'text', true),
        ('checkpoint_blobs', 'channel', 'text', true),
        ('checkpoint_blobs', 'version', 'text', true),
        ('checkpoint_blobs', 'type', 'text', true),
        ('checkpoint_blobs', 'blob', 'bytea', false),
        ('checkpoint_writes', 'thread_id', 'text', true),
        ('checkpoint_writes', 'checkpoint_ns', 'text', true),
        ('checkpoint_writes', 'checkpoint_id', 'text', true),
        ('checkpoint_writes', 'task_id', 'text', true),
        ('checkpoint_writes', 'idx', 'integer', true),
        ('checkpoint_writes', 'channel', 'text', true),
        ('checkpoint_writes', 'type', 'text', false),
        ('checkpoint_writes', 'blob', 'bytea', true),
        ('checkpoint_writes', 'task_path', 'text', true)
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
          'checkpoint_migrations',
          'checkpoints',
          'checkpoint_blobs',
          'checkpoint_writes'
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

-- 03. Primary keys, indexes, RLS, and zero client policies
WITH req_tables(table_name) AS (
    VALUES
        ('checkpoint_migrations'),
        ('checkpoints'),
        ('checkpoint_blobs'),
        ('checkpoint_writes')
)
SELECT
    rt.table_name,
    COALESCE(c.relrowsecurity, false) AS rls_enabled,
    EXISTS (
        SELECT 1
        FROM pg_catalog.pg_constraint con
        WHERE con.conrelid = c.oid
          AND con.contype = 'p'
          AND con.convalidated
    ) AS has_valid_pk,
    (
        SELECT COUNT(*)
        FROM pg_catalog.pg_policies pol
        WHERE pol.schemaname = 'app'
          AND pol.tablename = rt.table_name
    ) AS policy_count
FROM req_tables AS rt
LEFT JOIN pg_catalog.pg_class AS c
  ON c.relname = rt.table_name
 AND c.relnamespace = (SELECT oid FROM pg_catalog.pg_namespace WHERE nspname = 'app')
ORDER BY rt.table_name;

SELECT
    req.index_name,
    EXISTS (
        SELECT 1
        FROM pg_catalog.pg_class idx
        JOIN pg_catalog.pg_index i ON i.indexrelid = idx.oid
        JOIN pg_catalog.pg_namespace n ON n.oid = idx.relnamespace
        WHERE n.nspname = 'app'
          AND idx.relname = req.index_name
          AND i.indisvalid
          AND i.indisready
    ) AS index_ready
FROM (
    VALUES
        ('checkpoints_thread_id_idx'),
        ('checkpoint_blobs_thread_id_idx'),
        ('checkpoint_writes_thread_id_idx')
) AS req(index_name)
ORDER BY req.index_name;

-- 04. Checkpoint migration version metadata (v=0..9)
SELECT
    COUNT(DISTINCT v) AS distinct_versions,
    MIN(v) AS min_version,
    MAX(v) AS max_version,
    (COUNT(DISTINCT v) = 10 AND MIN(v) = 0 AND MAX(v) = 9) AS version_metadata_ok
FROM app.checkpoint_migrations;

-- 05. Zero table and column privileges for PUBLIC, anon, or authenticated
SELECT
    t.table_name,
    r.rolname AS grantee,
    (
        pg_catalog.has_table_privilege(r.rolname, 'app.' || t.table_name, 'SELECT')
        OR pg_catalog.has_table_privilege(r.rolname, 'app.' || t.table_name, 'INSERT')
        OR pg_catalog.has_table_privilege(r.rolname, 'app.' || t.table_name, 'UPDATE')
        OR pg_catalog.has_table_privilege(r.rolname, 'app.' || t.table_name, 'DELETE')
    ) AS has_table_priv,
    (
        pg_catalog.has_any_column_privilege(r.rolname, 'app.' || t.table_name, 'SELECT')
        OR pg_catalog.has_any_column_privilege(r.rolname, 'app.' || t.table_name, 'INSERT')
        OR pg_catalog.has_any_column_privilege(r.rolname, 'app.' || t.table_name, 'UPDATE')
    ) AS has_col_priv
FROM (
    VALUES
        ('checkpoint_migrations'),
        ('checkpoints'),
        ('checkpoint_blobs'),
        ('checkpoint_writes')
) AS t(table_name)
CROSS JOIN (
    SELECT rolname
    FROM pg_catalog.pg_roles
    WHERE rolname IN ('anon', 'authenticated')
) AS r
ORDER BY t.table_name, r.rolname;

SELECT
    table_schema,
    table_name,
    grantee,
    privilege_type
FROM information_schema.role_table_grants
WHERE table_schema = 'app'
  AND table_name IN (
      'checkpoint_migrations',
      'checkpoints',
      'checkpoint_blobs',
      'checkpoint_writes'
  )
  AND grantee IN ('PUBLIC', 'anon', 'authenticated')
UNION ALL
SELECT
    table_schema,
    table_name,
    grantee,
    privilege_type
FROM information_schema.role_column_grants
WHERE table_schema = 'app'
  AND table_name IN (
      'checkpoint_migrations',
      'checkpoints',
      'checkpoint_blobs',
      'checkpoint_writes'
  )
  AND grantee IN ('PUBLIC', 'anon', 'authenticated')
ORDER BY table_name, grantee, privilege_type;

COMMIT;
