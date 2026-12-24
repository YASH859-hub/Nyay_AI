-- ============================================================
-- NYAY SAATHI
-- PHASE 5A — READ-ONLY GRIEVANCE FOUNDATION VERIFICATION (HARDENED)
-- Compatible with PostgreSQL 17 and Supabase SQL Editor.
-- Executes strictly inside READ ONLY transaction and rolls back.
-- Uses pg_catalog.to_regclass() safely; never emits PII, raw
-- grievance descriptions, email addresses, tokens, or secret URLs.
-- ============================================================

BEGIN TRANSACTION READ ONLY;

-- 01. Migration prerequisites & operational table preflight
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
        ELSE false
    END AS present
FROM (
    VALUES
        ('schema', 'app'),
        ('schema', 'auth'),
        ('role', 'anon'),
        ('role', 'authenticated'),
        ('table', 'auth.users'),
        ('table', 'app.profiles'),
        ('table', 'app.department_directory'),
        ('table', 'app.grievance_category_master'),
        ('table', 'app.talukas'),
        ('table', 'app.grievances'),
        ('table', 'app.grievance_events')
) AS req(object_kind, object_name)
ORDER BY req.object_kind, req.object_name;

-- 02. Operational table identity and relation kind
SELECT
    req.table_name,
    c.oid IS NOT NULL AS exists_in_db,
    c.relkind AS relation_kind
FROM (VALUES ('grievances'), ('grievance_events')) AS req(table_name)
LEFT JOIN pg_catalog.pg_class AS c
  ON c.relname = req.table_name
 AND c.relnamespace = (SELECT oid FROM pg_catalog.pg_namespace WHERE nspname = 'app')
ORDER BY req.table_name;

-- 03. Exact column contracts (types, lengths, nullability, generated, defaults)
WITH expected_columns(table_name, column_name, expected_type, expected_notnull, expected_default_kind) AS (
    VALUES
        ('grievances', 'id', 'uuid', true, 'gen_random_uuid'),
        ('grievances', 'tracking_number', 'text', true, NULL),
        ('grievances', 'citizen_id', 'uuid', true, NULL),
        ('grievances', 'title', 'character varying(200)', true, NULL),
        ('grievances', 'description', 'text', true, NULL),
        ('grievances', 'original_language', 'text', true, NULL),
        ('grievances', 'category_id', 'text', true, NULL),
        ('grievances', 'department_id', 'text', true, NULL),
        ('grievances', 'taluka_name', 'text', true, NULL),
        ('grievances', 'location_description', 'character varying(500)', false, NULL),
        ('grievances', 'status', 'text', true, 'submitted_default'),
        ('grievances', 'priority', 'text', true, NULL),
        ('grievances', 'sla_days', 'integer', true, NULL),
        ('grievances', 'sla_due_at', 'timestamp with time zone', true, NULL),
        ('grievances', 'is_sensitive', 'boolean', true, NULL),
        ('grievances', 'identity_hiding', 'boolean', true, NULL),
        ('grievances', 'auto_resolution_allowed', 'boolean', true, NULL),
        ('grievances', 'submission_channel', 'text', true, 'web_default'),
        ('grievances', 'idempotency_key', 'uuid', false, NULL),
        ('grievances', 'request_fingerprint', 'text', false, NULL),
        ('grievances', 'submitted_at', 'timestamp with time zone', true, 'now_default'),
        ('grievances', 'created_at', 'timestamp with time zone', true, 'now_default'),
        ('grievances', 'updated_at', 'timestamp with time zone', true, 'now_default'),
        ('grievances', 'version', 'integer', true, 'one_default'),
        ('grievance_events', 'id', 'uuid', true, 'gen_random_uuid'),
        ('grievance_events', 'grievance_id', 'uuid', true, NULL),
        ('grievance_events', 'event_type', 'text', true, NULL),
        ('grievance_events', 'previous_status', 'text', false, NULL),
        ('grievance_events', 'new_status', 'text', true, NULL),
        ('grievance_events', 'actor_type', 'text', true, NULL),
        ('grievance_events', 'actor_user_id', 'uuid', false, NULL),
        ('grievance_events', 'occurred_at', 'timestamp with time zone', true, 'now_default'),
        ('grievance_events', 'event_sequence', 'integer', true, NULL),
        ('grievance_events', 'citizen_visible', 'boolean', true, 'false_default'),
        ('grievance_events', 'metadata', 'jsonb', true, 'empty_jsonb_default')
),
actual_columns AS (
    SELECT
        c.relname AS table_name,
        a.attname AS column_name,
        pg_catalog.format_type(a.atttypid, a.atttypmod) AS formatted_type,
        a.attnotnull AS not_null,
        a.attgenerated AS generated_kind,
        pg_catalog.pg_get_expr(ad.adbin, ad.adrelid) AS default_expr
    FROM pg_catalog.pg_attribute AS a
    JOIN pg_catalog.pg_class AS c ON c.oid = a.attrelid
    JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
    LEFT JOIN pg_catalog.pg_attrdef AS ad ON ad.adrelid = a.attrelid AND ad.adnum = a.attnum
    WHERE n.nspname = 'app'
      AND c.relname IN ('grievances', 'grievance_events')
      AND a.attnum > 0
      AND NOT a.attisdropped
)
SELECT
    ec.table_name,
    ec.column_name,
    (ac.column_name IS NOT NULL) AS present,
    ac.formatted_type,
    ac.not_null,
    ac.default_expr,
    (
        ac.column_name IS NOT NULL
        AND ac.formatted_type = ec.expected_type
        AND ac.not_null = ec.expected_notnull
        AND coalesce(ac.generated_kind::text, '') = ''
        AND (
            (ec.expected_default_kind IS NULL AND ac.default_expr IS NULL)
            OR (ec.expected_default_kind = 'gen_random_uuid' AND coalesce(ac.default_expr, '') IN ('gen_random_uuid()', 'pg_catalog.gen_random_uuid()'))
            OR (ec.expected_default_kind = 'now_default' AND coalesce(ac.default_expr, '') IN ('now()', 'pg_catalog.now()'))
            OR (ec.expected_default_kind = 'submitted_default' AND replace(coalesce(ac.default_expr, ''), '::text', '') = '''SUBMITTED''')
            OR (ec.expected_default_kind = 'web_default' AND replace(coalesce(ac.default_expr, ''), '::text', '') = '''WEB''')
            OR (ec.expected_default_kind = 'one_default' AND coalesce(ac.default_expr, '') = '1')
            OR (ec.expected_default_kind = 'false_default' AND coalesce(ac.default_expr, '') = 'false')
            OR (ec.expected_default_kind = 'empty_jsonb_default' AND replace(coalesce(ac.default_expr, ''), ' ', '') IN ('''{}''::jsonb', '''{}'''))
        )
    ) AS contract_valid
FROM expected_columns AS ec
LEFT JOIN actual_columns AS ac
  ON ac.table_name = ec.table_name
 AND ac.column_name = ec.column_name
ORDER BY ec.table_name, ec.column_name;

-- 04. Primary keys (conkey column check)
SELECT
    cls.relname AS table_name,
    con.conname AS constraint_name,
    con.convalidated AS is_validated,
    ARRAY(
        SELECT a.attname::text
        FROM unnest(con.conkey) WITH ORDINALITY k(attnum, ord)
        JOIN pg_catalog.pg_attribute a ON a.attrelid = con.conrelid AND a.attnum = k.attnum
        ORDER BY k.ord
    ) AS pk_columns
FROM pg_catalog.pg_constraint AS con
JOIN pg_catalog.pg_class AS cls ON cls.oid = con.conrelid
JOIN pg_catalog.pg_namespace AS n ON n.oid = cls.relnamespace
WHERE n.nspname = 'app'
  AND cls.relname IN ('grievances', 'grievance_events')
  AND con.contype = 'p'
ORDER BY cls.relname, con.conname;

-- 05. Foreign keys (conkey, confkey, target relation, delete/update action)
WITH expected_fks(table_name, fk_name, src_cols, dst_table, dst_cols) AS (
    VALUES
        ('grievances', 'grievances_citizen_id_fkey', ARRAY['citizen_id'], 'app.profiles', ARRAY['id']),
        ('grievances', 'grievances_category_id_fkey', ARRAY['category_id'], 'app.grievance_category_master', ARRAY['category_id']),
        ('grievances', 'grievances_department_id_fkey', ARRAY['department_id'], 'app.department_directory', ARRAY['department_id']),
        ('grievances', 'grievances_taluka_name_fkey', ARRAY['taluka_name'], 'app.talukas', ARRAY['name']),
        ('grievance_events', 'grievance_events_grievance_id_fkey', ARRAY['grievance_id'], 'app.grievances', ARRAY['id']),
        ('grievance_events', 'grievance_events_actor_user_id_fkey', ARRAY['actor_user_id'], 'app.profiles', ARRAY['id'])
),
actual_fks AS (
    SELECT
        cls.relname AS table_name,
        con.conname AS fk_name,
        con.convalidated,
        con.condeferrable,
        con.confdeltype,
        con.confupdtype,
        ref_n.nspname || '.' || ref_cls.relname AS dst_table,
        ARRAY(
            SELECT a.attname::text
            FROM unnest(con.conkey) WITH ORDINALITY k(attnum, ord)
            JOIN pg_catalog.pg_attribute a ON a.attrelid = con.conrelid AND a.attnum = k.attnum
            ORDER BY k.ord
        ) AS src_cols,
        ARRAY(
            SELECT a.attname::text
            FROM unnest(con.confkey) WITH ORDINALITY k(attnum, ord)
            JOIN pg_catalog.pg_attribute a ON a.attrelid = con.confrelid AND a.attnum = k.attnum
            ORDER BY k.ord
        ) AS dst_cols
    FROM pg_catalog.pg_constraint AS con
    JOIN pg_catalog.pg_class AS cls ON cls.oid = con.conrelid
    JOIN pg_catalog.pg_namespace AS n ON n.oid = cls.relnamespace
    JOIN pg_catalog.pg_class AS ref_cls ON ref_cls.oid = con.confrelid
    JOIN pg_catalog.pg_namespace AS ref_n ON ref_n.oid = ref_cls.relnamespace
    WHERE n.nspname = 'app'
      AND cls.relname IN ('grievances', 'grievance_events')
      AND con.contype = 'f'
)
SELECT
    ef.table_name,
    ef.fk_name,
    (af.fk_name IS NOT NULL) AS present,
    af.dst_table,
    af.src_cols,
    af.dst_cols,
    af.confdeltype,
    (
        af.fk_name IS NOT NULL
        AND af.convalidated IS TRUE
        AND NOT af.condeferrable
        AND af.confdeltype = 'r'
        AND af.confupdtype = 'a'
        AND af.dst_table = ef.dst_table
        AND af.src_cols = ef.src_cols
        AND af.dst_cols = ef.dst_cols
    ) AS fk_contract_valid
FROM expected_fks AS ef
LEFT JOIN actual_fks AS af
  ON af.table_name = ef.table_name
 AND af.fk_name = ef.fk_name
ORDER BY ef.table_name, ef.fk_name;

-- 06. Unique constraints (conkey column validation)
SELECT
    cls.relname AS table_name,
    con.conname AS constraint_name,
    con.convalidated AS is_validated,
    ARRAY(
        SELECT a.attname::text
        FROM unnest(con.conkey) WITH ORDINALITY k(attnum, ord)
        JOIN pg_catalog.pg_attribute a ON a.attrelid = con.conrelid AND a.attnum = k.attnum
        ORDER BY k.ord
    ) AS unique_columns
FROM pg_catalog.pg_constraint AS con
JOIN pg_catalog.pg_class AS cls ON cls.oid = con.conrelid
JOIN pg_catalog.pg_namespace AS n ON n.oid = cls.relnamespace
WHERE n.nspname = 'app'
  AND cls.relname IN ('grievances', 'grievance_events')
  AND con.contype = 'u'
ORDER BY cls.relname, con.conname;

-- 07. Check constraints (semantic & bypass inspection)
SELECT
    cls.relname AS table_name,
    con.conname AS constraint_name,
    con.convalidated AS is_validated,
    pg_catalog.pg_get_expr(con.conbin, con.conrelid) AS expression,
    (
        pg_catalog.pg_get_expr(con.conbin, con.conrelid) ~* '(^|\W)or\s+true\M'
        OR pg_catalog.pg_get_expr(con.conbin, con.conrelid) IN ('true', '(true)')
    ) AS bypass_detected
FROM pg_catalog.pg_constraint AS con
JOIN pg_catalog.pg_class AS cls ON cls.oid = con.conrelid
JOIN pg_catalog.pg_namespace AS n ON n.oid = cls.relnamespace
WHERE n.nspname = 'app'
  AND cls.relname IN ('grievances', 'grievance_events')
  AND con.contype = 'c'
ORDER BY cls.relname, con.conname;

-- 08. Index contract verification (key columns, direction, partial predicate, validity)
WITH expected_indexes(table_name, index_name, exp_cols, exp_dirs, exp_pred_pattern, exp_unique) AS (
    VALUES
        ('grievances', 'grievances_pkey', ARRAY['id'], ARRAY['ASC'], NULL, true),
        ('grievances', 'grievances_tracking_number_key', ARRAY['tracking_number'], ARRAY['ASC'], NULL, true),
        ('grievances', 'grievances_citizen_idempotency_key', ARRAY['citizen_id', 'idempotency_key'], ARRAY['ASC', 'ASC'], NULL, true),
        ('grievances', 'grievances_citizen_submitted_idx', ARRAY['citizen_id', 'submitted_at', 'id'], ARRAY['ASC', 'DESC', 'DESC'], NULL, false),
        ('grievances', 'grievances_department_status_submitted_idx', ARRAY['department_id', 'status', 'submitted_at', 'id'], ARRAY['ASC', 'ASC', 'DESC', 'DESC'], NULL, false),
        ('grievances', 'grievances_department_sla_due_idx', ARRAY['department_id', 'sla_due_at', 'id'], ARRAY['ASC', 'ASC', 'ASC'], '^\(?status <> ALL \(ARRAY\[''RESOLVED''::text, ''CLOSED''::text\]\)\)?$', false),
        ('grievance_events', 'grievance_events_pkey', ARRAY['id'], ARRAY['ASC'], NULL, true),
        ('grievance_events', 'grievance_events_grievance_sequence_key', ARRAY['grievance_id', 'event_sequence'], ARRAY['ASC', 'ASC'], NULL, true),
        ('grievance_events', 'grievance_events_citizen_timeline_idx', ARRAY['grievance_id', 'event_sequence'], ARRAY['ASC', 'ASC'], '^\(?citizen_visible IS TRUE\)?$', false)
),
actual_indexes AS (
    SELECT
        cls.relname AS table_name,
        idx_cls.relname AS index_name,
        am.amname AS access_method,
        idx.indisunique,
        idx.indnkeyatts,
        idx.indisvalid,
        idx.indisready,
        ARRAY(
            SELECT a.attname::text
            FROM unnest(idx.indkey::smallint[]) WITH ORDINALITY k(attnum, ord)
            JOIN pg_catalog.pg_attribute a ON a.attrelid = idx.indrelid AND a.attnum = k.attnum
            ORDER BY k.ord
        ) AS key_cols,
        ARRAY(
            SELECT CASE WHEN (opt & 1) <> 0 THEN 'DESC' ELSE 'ASC' END
            FROM unnest(idx.indoption::smallint[]) WITH ORDINALITY o(opt, ord)
            ORDER BY o.ord
        ) AS key_dirs,
        pg_catalog.pg_get_expr(idx.indpred, idx.indrelid) AS pred_expr
    FROM pg_catalog.pg_index AS idx
    JOIN pg_catalog.pg_class AS cls ON cls.oid = idx.indrelid
    JOIN pg_catalog.pg_namespace AS n ON n.oid = cls.relnamespace
    JOIN pg_catalog.pg_class AS idx_cls ON idx_cls.oid = idx.indexrelid
    JOIN pg_catalog.pg_am AS am ON am.oid = idx_cls.relam
    WHERE n.nspname = 'app'
      AND cls.relname IN ('grievances', 'grievance_events')
)
SELECT
    ei.table_name,
    ei.index_name,
    (ai.index_name IS NOT NULL) AS present,
    ai.access_method,
    ai.key_cols,
    ai.key_dirs,
    ai.pred_expr,
    ai.indisvalid AS is_valid,
    ai.indisready AS is_ready,
    (
        ai.index_name IS NOT NULL
        AND ai.access_method = 'btree'
        AND ai.indisvalid IS TRUE
        AND ai.indisready IS TRUE
        AND ai.indisunique = ei.exp_unique
        AND ai.indnkeyatts = cardinality(ei.exp_cols)
        AND ai.key_cols = ei.exp_cols
        AND ai.key_dirs = ei.exp_dirs
        AND (
            (ei.exp_pred_pattern IS NULL AND ai.pred_expr IS NULL)
            OR (
                ei.exp_pred_pattern IS NOT NULL
                AND regexp_replace(coalesce(ai.pred_expr, ''), '\s+', ' ', 'g') ~ ei.exp_pred_pattern
            )
        )
    ) AS index_contract_valid
FROM expected_indexes AS ei
LEFT JOIN actual_indexes AS ai
  ON ai.table_name = ei.table_name
 AND ai.index_name = ei.index_name
ORDER BY ei.table_name, ei.index_name;

-- 09. Trigger definitions, bitmasks, and enabled state
WITH expected_triggers(parent_table, trigger_name, exp_tgtype, expected_fn_name) AS (
    VALUES
        ('grievances', 'grievances_set_updated_at', 19, 'set_grievance_updated_at'),
        ('grievances', 'grievances_protect_immutable_fields', 19, 'protect_grievance_immutability'),
        ('grievance_events', 'grievance_events_append_only_row_guard', 27, 'prevent_grievance_event_mutation'),
        ('grievance_events', 'grievance_events_append_only_truncate_guard', 34, 'prevent_grievance_event_mutation')
),
actual_triggers AS (
    SELECT
        cls.relname AS table_name,
        t.tgname AS trigger_name,
        t.tgenabled AS enabled_state,
        t.tgtype,
        (t.tgqual IS NOT NULL OR coalesce(octet_length(t.tgargs), 0) > 0) AS has_extra_qual_or_args,
        fn_ns.nspname AS function_schema,
        p.proname AS function_name
    FROM pg_catalog.pg_trigger AS t
    JOIN pg_catalog.pg_class AS cls ON cls.oid = t.tgrelid
    JOIN pg_catalog.pg_namespace AS n ON n.oid = cls.relnamespace
    JOIN pg_catalog.pg_proc AS p ON p.oid = t.tgfoid
    JOIN pg_catalog.pg_namespace AS fn_ns ON fn_ns.oid = p.pronamespace
    WHERE NOT t.tgisinternal
      AND n.nspname = 'app'
      AND cls.relname IN ('grievances', 'grievance_events')
)
SELECT
    e.parent_table AS table_name,
    e.trigger_name,
    (a.trigger_name IS NOT NULL) AS present,
    a.enabled_state,
    a.tgtype,
    a.function_schema || '.' || a.function_name AS function_name,
    (
        a.trigger_name IS NOT NULL
        AND a.enabled_state IN ('O', 'A')
        AND a.tgtype = e.exp_tgtype
        AND a.has_extra_qual_or_args IS FALSE
        AND a.function_schema = 'app'
        AND a.function_name = e.expected_fn_name
    ) AS trigger_valid
FROM expected_triggers AS e
LEFT JOIN actual_triggers AS a
  ON a.table_name = e.parent_table
 AND a.trigger_name = e.trigger_name
ORDER BY e.parent_table, e.trigger_name;

-- 10. Function security, search_path, language, and execute privileges
WITH expected_functions(fn_name, exp_nargs, exp_ret, exp_volatile) AS (
    VALUES
        ('set_grievance_updated_at', 0, 'trigger', NULL),
        ('protect_grievance_immutability', 0, 'trigger', NULL),
        ('prevent_grievance_event_mutation', 0, 'trigger', NULL),
        ('is_valid_grievance_event_metadata', 2, 'bool', 'i')
)
SELECT
    ef.fn_name AS function_name,
    (p.proname IS NOT NULL) AS present,
    p.prosecdef AS security_definer,
    p.pronargs AS argument_count,
    rt.typname AS return_type,
    l.lanname AS language_name,
    ARRAY(
        SELECT replace(cfg, ' ', '')
        FROM unnest(coalesce(p.proconfig, ARRAY[]::text[])) AS cfg
    ) AS normalized_config,
    (
        p.proacl IS NOT NULL
        AND NOT EXISTS (
            SELECT 1 FROM pg_catalog.aclexplode(p.proacl) AS ax
            WHERE ax.grantee = 0 AND ax.privilege_type = 'EXECUTE'
        )
        AND NOT EXISTS (
            SELECT 1 FROM pg_catalog.pg_roles AS pr
            WHERE pr.rolname IN ('anon', 'authenticated')
              AND pg_catalog.has_function_privilege(pr.rolname, p.oid, 'EXECUTE')
        )
    ) AS execute_restricted,
    (
        p.proname IS NOT NULL
        AND p.prosecdef IS FALSE
        AND p.pronargs = ef.exp_nargs
        AND rt.typname = ef.exp_ret
        AND (ef.exp_volatile IS NULL OR p.provolatile = ef.exp_volatile)
        AND l.lanname = 'plpgsql'
        AND ARRAY(SELECT replace(cfg, ' ', '') FROM unnest(coalesce(p.proconfig, ARRAY[]::text[])) AS cfg) = ARRAY['search_path=""']::text[]
        AND p.proacl IS NOT NULL
        AND NOT EXISTS (
            SELECT 1 FROM pg_catalog.aclexplode(p.proacl) AS ax
            WHERE ax.grantee = 0 AND ax.privilege_type = 'EXECUTE'
        )
        AND NOT EXISTS (
            SELECT 1 FROM pg_catalog.pg_roles AS pr
            WHERE pr.rolname IN ('anon', 'authenticated')
              AND pg_catalog.has_function_privilege(pr.rolname, p.oid, 'EXECUTE')
        )
    ) AS function_contract_valid
FROM expected_functions AS ef
LEFT JOIN pg_catalog.pg_proc AS p
  ON p.proname = ef.fn_name
 AND p.pronamespace = (SELECT oid FROM pg_catalog.pg_namespace WHERE nspname = 'app')
LEFT JOIN pg_catalog.pg_type AS rt ON rt.oid = p.prorettype
LEFT JOIN pg_catalog.pg_language AS l ON l.oid = p.prolang
ORDER BY ef.fn_name;

-- 11. RLS status and policy audit
SELECT
    req.table_name,
    (c.oid IS NOT NULL) AS table_present,
    coalesce(c.relrowsecurity, false) AS rls_enabled,
    coalesce(c.relforcerowsecurity, false) AS force_rls,
    (
        SELECT COUNT(*)
        FROM pg_catalog.pg_policies AS pol
        WHERE pol.schemaname = 'app' AND pol.tablename = req.table_name
    ) AS policy_count
FROM (VALUES ('grievances'), ('grievance_events')) AS req(table_name)
LEFT JOIN pg_catalog.pg_class AS c
  ON c.relname = req.table_name
 AND c.relnamespace = (SELECT oid FROM pg_catalog.pg_namespace WHERE nspname = 'app')
ORDER BY req.table_name;

-- 12. Effective anon/authenticated/PUBLIC table privileges (including MAINTAIN on PG 17+)
SELECT
    tt.table_name,
    EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'anon') AS anon_present,
    EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'authenticated') AS authenticated_present,
    (
        SELECT COUNT(*)
        FROM pg_catalog.pg_roles AS pr
        CROSS JOIN (
            VALUES ('SELECT'), ('INSERT'), ('UPDATE'), ('DELETE'),
                   ('TRUNCATE'), ('REFERENCES'), ('TRIGGER')
        ) AS priv(privilege_type)
        WHERE pr.rolname IN ('anon', 'authenticated')
          AND pg_catalog.to_regclass(tt.table_name) IS NOT NULL
          AND pg_catalog.has_table_privilege(pr.rolname, tt.table_name, priv.privilege_type)
    ) + CASE
        WHEN pg_catalog.current_setting('server_version_num')::integer >= 170000 THEN (
            SELECT COUNT(*)
            FROM pg_catalog.pg_roles AS pr
            WHERE pr.rolname IN ('anon', 'authenticated')
              AND pg_catalog.to_regclass(tt.table_name) IS NOT NULL
              AND pg_catalog.has_table_privilege(pr.rolname, tt.table_name, 'MAINTAIN')
        )
        ELSE 0
    END AS exposed_table_privileges,
    COALESCE(
        (
            SELECT COUNT(*)
            FROM information_schema.role_table_grants AS tg
            WHERE tg.table_schema = 'app'
              AND 'app.' || tg.table_name = tt.table_name
              AND tg.grantee = 'PUBLIC'
        ),
        0
    ) AS exposed_public_table_grants
FROM (VALUES ('app.grievances'), ('app.grievance_events')) AS tt(table_name)
ORDER BY tt.table_name;

-- 13. Effective column privileges (direct, inherited, and PUBLIC)
SELECT
    tt.table_name,
    (
        SELECT COUNT(*)
        FROM pg_catalog.pg_roles AS pr
        CROSS JOIN (
            VALUES ('SELECT'), ('INSERT'), ('UPDATE'), ('REFERENCES')
        ) AS priv(privilege_type)
        WHERE pr.rolname IN ('anon', 'authenticated')
          AND pg_catalog.to_regclass(tt.table_name) IS NOT NULL
          AND pg_catalog.has_any_column_privilege(pr.rolname, tt.table_name, priv.privilege_type)
    ) AS exposed_column_privileges,
    COALESCE(
        (
            SELECT COUNT(*)
            FROM information_schema.role_column_grants AS cg
            WHERE cg.table_schema = 'app'
              AND 'app.' || cg.table_name = tt.table_name
              AND cg.grantee = 'PUBLIC'
        ),
        0
    ) AS exposed_public_column_grants
FROM (VALUES ('app.grievances'), ('app.grievance_events')) AS tt(table_name)
ORDER BY tt.table_name;

-- 14. Existing reference & identity preservation summary
-- Optional Migration 005 embeddings relation is checked via query_to_xml only
-- when to_regclass() confirms existence, preventing parse errors when 005 is absent.
SELECT
    (SELECT COUNT(*) FROM app.department_directory) AS departments_count,
    (SELECT COUNT(*) FROM app.grievance_category_master) AS categories_count,
    (SELECT COUNT(*) FROM app.mock_grievance_history) AS historical_grievances_count,
    (SELECT COUNT(*) FROM app.talukas) AS talukas_count,
    (SELECT COUNT(*) FROM auth.users) AS auth_users_count,
    (SELECT COUNT(*) FROM app.profiles) AS profiles_count,
    (SELECT COUNT(*) FROM app.department_memberships) AS memberships_count,
    (pg_catalog.to_regclass('app.grievance_history_embeddings') IS NOT NULL) AS embeddings_table_present,
    CASE
        WHEN pg_catalog.to_regclass('app.grievance_history_embeddings') IS NOT NULL THEN
            (
                pg_catalog.xpath(
                    '/row/cnt/text()',
                    pg_catalog.query_to_xml(
                        'SELECT COUNT(*) AS cnt FROM app.grievance_history_embeddings',
                        false,
                        true,
                        ''
                    )
                )
            )[1]::text::bigint
        ELSE NULL::bigint
    END AS embeddings_count;

-- 15. Consolidated Phase 5A mandatory verification summary (safe even if operational tables are missing)
-- Notice: if app.grievances or app.grievance_events is absent, preflight fails cleanly without parse error.
WITH table_check AS (
    SELECT
        pg_catalog.to_regclass('app.grievances') AS grievances_oid,
        pg_catalog.to_regclass('app.grievance_events') AS events_oid
),
col_check AS (
    SELECT COUNT(*) AS bad_columns
    FROM (
        VALUES
            ('grievances', 'id', 'uuid', true, 'gen_random_uuid'),
            ('grievances', 'tracking_number', 'text', true, NULL),
            ('grievances', 'citizen_id', 'uuid', true, NULL),
            ('grievances', 'title', 'character varying(200)', true, NULL),
            ('grievances', 'description', 'text', true, NULL),
            ('grievances', 'original_language', 'text', true, NULL),
            ('grievances', 'category_id', 'text', true, NULL),
            ('grievances', 'department_id', 'text', true, NULL),
            ('grievances', 'taluka_name', 'text', true, NULL),
            ('grievances', 'location_description', 'character varying(500)', false, NULL),
            ('grievances', 'status', 'text', true, 'submitted_default'),
            ('grievances', 'priority', 'text', true, NULL),
            ('grievances', 'sla_days', 'integer', true, NULL),
            ('grievances', 'sla_due_at', 'timestamp with time zone', true, NULL),
            ('grievances', 'is_sensitive', 'boolean', true, NULL),
            ('grievances', 'identity_hiding', 'boolean', true, NULL),
            ('grievances', 'auto_resolution_allowed', 'boolean', true, NULL),
            ('grievances', 'submission_channel', 'text', true, 'web_default'),
            ('grievances', 'idempotency_key', 'uuid', false, NULL),
            ('grievances', 'request_fingerprint', 'text', false, NULL),
            ('grievances', 'submitted_at', 'timestamp with time zone', true, 'now_default'),
            ('grievances', 'created_at', 'timestamp with time zone', true, 'now_default'),
            ('grievances', 'updated_at', 'timestamp with time zone', true, 'now_default'),
            ('grievances', 'version', 'integer', true, 'one_default'),
            ('grievance_events', 'id', 'uuid', true, 'gen_random_uuid'),
            ('grievance_events', 'grievance_id', 'uuid', true, NULL),
            ('grievance_events', 'event_type', 'text', true, NULL),
            ('grievance_events', 'previous_status', 'text', false, NULL),
            ('grievance_events', 'new_status', 'text', true, NULL),
            ('grievance_events', 'actor_type', 'text', true, NULL),
            ('grievance_events', 'actor_user_id', 'uuid', false, NULL),
            ('grievance_events', 'occurred_at', 'timestamp with time zone', true, 'now_default'),
            ('grievance_events', 'event_sequence', 'integer', true, NULL),
            ('grievance_events', 'citizen_visible', 'boolean', true, 'false_default'),
            ('grievance_events', 'metadata', 'jsonb', true, 'empty_jsonb_default')
    ) AS ec(tbl, col, typ, nn, def_kind)
    LEFT JOIN pg_catalog.pg_class c
      ON c.relname = ec.tbl
     AND c.relnamespace = (SELECT oid FROM pg_catalog.pg_namespace WHERE nspname = 'app')
     AND c.relkind = 'r'
    LEFT JOIN pg_catalog.pg_attribute a
      ON a.attrelid = c.oid
     AND a.attname = ec.col
     AND NOT a.attisdropped
    LEFT JOIN pg_catalog.pg_attrdef ad
      ON ad.adrelid = a.attrelid
     AND ad.adnum = a.attnum
    WHERE a.attname IS NULL
       OR pg_catalog.format_type(a.atttypid, a.atttypmod) <> ec.typ
       OR a.attnotnull <> ec.nn
       OR coalesce(a.attgenerated::text, '') <> ''
       OR NOT (
           (ec.def_kind IS NULL AND ad.adbin IS NULL)
           OR (ec.def_kind = 'gen_random_uuid' AND coalesce(pg_catalog.pg_get_expr(ad.adbin, ad.adrelid), '') IN ('gen_random_uuid()', 'pg_catalog.gen_random_uuid()'))
           OR (ec.def_kind = 'now_default' AND coalesce(pg_catalog.pg_get_expr(ad.adbin, ad.adrelid), '') IN ('now()', 'pg_catalog.now()'))
           OR (ec.def_kind = 'submitted_default' AND replace(coalesce(pg_catalog.pg_get_expr(ad.adbin, ad.adrelid), ''), '::text', '') = '''SUBMITTED''')
           OR (ec.def_kind = 'web_default' AND replace(coalesce(pg_catalog.pg_get_expr(ad.adbin, ad.adrelid), ''), '::text', '') = '''WEB''')
           OR (ec.def_kind = 'one_default' AND coalesce(pg_catalog.pg_get_expr(ad.adbin, ad.adrelid), '') = '1')
           OR (ec.def_kind = 'false_default' AND coalesce(pg_catalog.pg_get_expr(ad.adbin, ad.adrelid), '') = 'false')
           OR (ec.def_kind = 'empty_jsonb_default' AND replace(coalesce(pg_catalog.pg_get_expr(ad.adbin, ad.adrelid), ''), ' ', '') IN ('''{}''::jsonb', '''{}'''))
       )
),
fk_check AS (
    SELECT COUNT(*) AS valid_fks
    FROM (
        VALUES
            ('grievances', 'grievances_citizen_id_fkey', ARRAY['citizen_id'], 'app.profiles', ARRAY['id']),
            ('grievances', 'grievances_category_id_fkey', ARRAY['category_id'], 'app.grievance_category_master', ARRAY['category_id']),
            ('grievances', 'grievances_department_id_fkey', ARRAY['department_id'], 'app.department_directory', ARRAY['department_id']),
            ('grievances', 'grievances_taluka_name_fkey', ARRAY['taluka_name'], 'app.talukas', ARRAY['name']),
            ('grievance_events', 'grievance_events_grievance_id_fkey', ARRAY['grievance_id'], 'app.grievances', ARRAY['id']),
            ('grievance_events', 'grievance_events_actor_user_id_fkey', ARRAY['actor_user_id'], 'app.profiles', ARRAY['id'])
    ) AS ef(src_tbl, fk_name, src_cols, dst_rel, dst_cols)
    JOIN pg_catalog.pg_constraint con
      ON con.conname = ef.fk_name
     AND con.contype = 'f'
     AND con.convalidated IS TRUE
     AND NOT con.condeferrable
     AND con.confdeltype = 'r'
     AND con.confupdtype = 'a'
     AND con.conrelid = pg_catalog.to_regclass('app.' || ef.src_tbl)
     AND con.confrelid = pg_catalog.to_regclass(ef.dst_rel)
     AND ARRAY(SELECT a.attname::text FROM unnest(con.conkey) WITH ORDINALITY k(attnum, ord) JOIN pg_catalog.pg_attribute a ON a.attrelid = con.conrelid AND a.attnum = k.attnum ORDER BY k.ord) = ef.src_cols
     AND ARRAY(SELECT a.attname::text FROM unnest(con.confkey) WITH ORDINALITY k(attnum, ord) JOIN pg_catalog.pg_attribute a ON a.attrelid = con.confrelid AND a.attnum = k.attnum ORDER BY k.ord) = ef.dst_cols
),
unique_check AS (
    SELECT COUNT(*) AS valid_uniques
    FROM (
        VALUES
            ('grievances', 'grievances_tracking_number_key', ARRAY['tracking_number']),
            ('grievances', 'grievances_citizen_idempotency_key', ARRAY['citizen_id', 'idempotency_key']),
            ('grievance_events', 'grievance_events_grievance_sequence_key', ARRAY['grievance_id', 'event_sequence'])
    ) AS eu(tbl, uq_name, cols)
    JOIN pg_catalog.pg_constraint con
      ON con.conname = eu.uq_name
     AND con.contype = 'u'
     AND con.convalidated IS TRUE
     AND con.conrelid = pg_catalog.to_regclass('app.' || eu.tbl)
     AND ARRAY(SELECT a.attname::text FROM unnest(con.conkey) WITH ORDINALITY k(attnum, ord) JOIN pg_catalog.pg_attribute a ON a.attrelid = con.conrelid AND a.attnum = k.attnum ORDER BY k.ord) = eu.cols
),
check_eval AS (
    SELECT
        COUNT(*) FILTER (
            WHERE con.oid IS NULL
               OR con.convalidated IS NOT TRUE
               OR pg_catalog.pg_get_expr(con.conbin, con.conrelid) ~* '(^|\W)or\s+true\M'
               OR pg_catalog.pg_get_expr(con.conbin, con.conrelid) IN ('true', '(true)')
               OR (ec.req_pattern IS NOT NULL AND regexp_replace(pg_catalog.pg_get_expr(con.conbin, con.conrelid), '\s+', ' ', 'g') !~ ec.req_pattern)
               OR (ec.allowed_exprs IS NOT NULL AND NOT (regexp_replace(pg_catalog.pg_get_expr(con.conbin, con.conrelid), '\s+', ' ', 'g') = ANY (ec.allowed_exprs)))
        ) AS invalid_checks
    FROM (
        VALUES
            ('grievances', 'grievances_tracking_number_format_check', '^\(?tracking_number ~ ''\^NYAY-\[0-9\]\{4\}-\[A-Z0-9\]\{12\}\$''::text\)?$', NULL::text[]),
            (
                'grievances',
                'grievances_title_check',
                NULL::text,
                ARRAY[
                    '(((char_length(btrim((title)::text)) >= 5) AND (char_length(btrim((title)::text)) <= 200)) AND ((title)::text = btrim((title)::text)))',
                    '((char_length(btrim((title)::text)) >= 5) AND (char_length(btrim((title)::text)) <= 200) AND ((title)::text = btrim((title)::text)))'
                ]
            ),
            (
                'grievances',
                'grievances_description_check',
                NULL::text,
                ARRAY[
                    '(((char_length(btrim(description)) >= 10) AND (char_length(btrim(description)) <= 5000)) AND (description = btrim(description)))',
                    '((char_length(btrim(description)) >= 10) AND (char_length(btrim(description)) <= 5000) AND (description = btrim(description)))'
                ]
            ),
            ('grievances', 'grievances_original_language_check', '^\(?original_language = ANY \(ARRAY\[''mr''::text, ''hi''::text, ''en''::text\]\)\)?$', NULL::text[]),
            (
                'grievances',
                'grievances_location_description_check',
                NULL::text,
                ARRAY[
                    '((location_description IS NULL) OR (((char_length(btrim((location_description)::text)) >= 1) AND (char_length(btrim((location_description)::text)) <= 500)) AND ((location_description)::text = btrim((location_description)::text))))',
                    '(location_description IS NULL OR (((char_length(btrim((location_description)::text)) >= 1) AND (char_length(btrim((location_description)::text)) <= 500)) AND ((location_description)::text = btrim((location_description)::text))))',
                    '((location_description IS NULL) OR ((char_length(btrim((location_description)::text)) >= 1) AND (char_length(btrim((location_description)::text)) <= 500) AND ((location_description)::text = btrim((location_description)::text))))',
                    '(location_description IS NULL OR ((char_length(btrim((location_description)::text)) >= 1) AND (char_length(btrim((location_description)::text)) <= 500) AND ((location_description)::text = btrim((location_description)::text))))'
                ]
            ),
            ('grievances', 'grievances_status_check', '^\(?status = ANY \(ARRAY\[''SUBMITTED''::text, ''ASSIGNED''::text, ''IN_PROGRESS''::text, ''RESOLVED''::text, ''CLOSED''::text, ''REOPENED''::text\]\)\)?$', NULL::text[]),
            ('grievances', 'grievances_priority_check', '^\(?priority = ANY \(ARRAY\[''LOW''::text, ''MEDIUM''::text, ''HIGH''::text, ''CRITICAL''::text\]\)\)?$', NULL::text[]),
            ('grievances', 'grievances_sla_days_check', '^\(?sla_days > 0\)?$', NULL::text[]),
            ('grievances', 'grievances_sla_due_exact_check', '^\(?(?:pg_catalog\.)?isfinite\(submitted_at\) AND (?:pg_catalog\.)?isfinite\(sla_due_at\) AND \(?sla_days > 0\)? AND \(?sla_due_at = \(submitted_at \+ \(\(sla_days\)::double precision \* ''24:00:00''::interval\)\)\)?\)?$', NULL::text[]),
            ('grievances', 'grievances_sensitive_auto_resolution_check', '^\(?NOT \(\(is_sensitive OR identity_hiding\) AND auto_resolution_allowed\)\)?$', NULL::text[]),
            ('grievances', 'grievances_submission_channel_check', '^\(?(?:submission_channel = ''WEB''::text|submission_channel = ANY \(ARRAY\[''WEB''::text\]\))\)?$', NULL::text[]),
            ('grievances', 'grievances_idempotency_pair_check', '^\(?\(?\(?idempotency_key IS NULL\)? = \(?request_fingerprint IS NULL\)?\)? AND \(?\(?request_fingerprint IS NULL\)? OR \(?request_fingerprint ~ ''\^\[0-9a-f\]\{64\}\$''::text\)?\)?\)?$', NULL::text[]),
            ('grievances', 'grievances_version_check', '^\(?version >= 1\)?$', NULL::text[]),
            ('grievance_events', 'grievance_events_event_type_check', '^\(?event_type = ANY \(ARRAY\[''SUBMITTED''::text, ''ROUTED''::text, ''ASSIGNED''::text, ''IN_PROGRESS''::text, ''RESOLVED''::text, ''CLOSED''::text, ''REOPENED''::text\]\)\)?$', NULL::text[]),
            ('grievance_events', 'grievance_events_previous_status_check', '^\(?\(?previous_status IS NULL\)? OR \(?previous_status = ANY \(ARRAY\[''SUBMITTED''::text, ''ASSIGNED''::text, ''IN_PROGRESS''::text, ''RESOLVED''::text, ''CLOSED''::text, ''REOPENED''::text\]\)\)?\)?$', NULL::text[]),
            ('grievance_events', 'grievance_events_new_status_check', '^\(?new_status = ANY \(ARRAY\[''SUBMITTED''::text, ''ASSIGNED''::text, ''IN_PROGRESS''::text, ''RESOLVED''::text, ''CLOSED''::text, ''REOPENED''::text\]\)\)?$', NULL::text[]),
            ('grievance_events', 'grievance_events_actor_type_check', '^\(?actor_type = ANY \(ARRAY\[''CITIZEN''::text, ''STAFF''::text, ''ADMIN''::text, ''SYSTEM''::text\]\)\)?$', NULL::text[]),
            ('grievance_events', 'grievance_events_sequence_check', '^\(?event_sequence >= 1\)?$', NULL::text[]),
            ('grievance_events', 'grievance_events_metadata_object_check', '^\(?(?:pg_catalog\.)?jsonb_typeof\(metadata\) = ''object''::text\)?$', NULL::text[]),
            ('grievance_events', 'grievance_events_metadata_contract_check', '^\(?app\.is_valid_grievance_event_metadata\(event_type, metadata\)\)?$', NULL::text[])
    ) AS ec(tbl, cname, req_pattern, allowed_exprs)
    LEFT JOIN pg_catalog.pg_constraint con
      ON con.conrelid = pg_catalog.to_regclass('app.' || ec.tbl)
     AND con.conname = ec.cname
     AND con.contype = 'c'
),
index_check AS (
    SELECT
        COUNT(*) FILTER (
            WHERE idx.indexrelid IS NULL
               OR am.amname <> 'btree'
               OR idx.indisunique IS DISTINCT FROM ei.exp_unique
               OR idx.indnkeyatts <> cardinality(ei.exp_cols)
               OR idx.indisvalid IS NOT TRUE
               OR idx.indisready IS NOT TRUE
               OR ARRAY(SELECT a.attname::text FROM unnest(idx.indkey::smallint[]) WITH ORDINALITY k(attnum, ord) JOIN pg_catalog.pg_attribute a ON a.attrelid = idx.indrelid AND a.attnum = k.attnum ORDER BY k.ord) <> ei.exp_cols
               OR ARRAY(SELECT CASE WHEN (opt & 1) <> 0 THEN 'DESC' ELSE 'ASC' END FROM unnest(idx.indoption::smallint[]) WITH ORDINALITY o(opt, ord) ORDER BY o.ord) <> ei.exp_dirs
               OR (ei.exp_pred_pattern IS NULL AND idx.indpred IS NOT NULL)
               OR (ei.exp_pred_pattern IS NOT NULL AND regexp_replace(coalesce(pg_catalog.pg_get_expr(idx.indpred, idx.indrelid), ''), '\s+', ' ', 'g') !~ ei.exp_pred_pattern)
        ) AS invalid_indexes
    FROM (
        VALUES
            ('grievances', 'grievances_pkey', ARRAY['id'], ARRAY['ASC'], NULL, true),
            ('grievances', 'grievances_tracking_number_key', ARRAY['tracking_number'], ARRAY['ASC'], NULL, true),
            ('grievances', 'grievances_citizen_idempotency_key', ARRAY['citizen_id', 'idempotency_key'], ARRAY['ASC', 'ASC'], NULL, true),
            ('grievances', 'grievances_citizen_submitted_idx', ARRAY['citizen_id', 'submitted_at', 'id'], ARRAY['ASC', 'DESC', 'DESC'], NULL, false),
            ('grievances', 'grievances_department_status_submitted_idx', ARRAY['department_id', 'status', 'submitted_at', 'id'], ARRAY['ASC', 'ASC', 'DESC', 'DESC'], NULL, false),
            ('grievances', 'grievances_department_sla_due_idx', ARRAY['department_id', 'sla_due_at', 'id'], ARRAY['ASC', 'ASC', 'ASC'], '^\(?status <> ALL \(ARRAY\[''RESOLVED''::text, ''CLOSED''::text\]\)\)?$', false),
            ('grievance_events', 'grievance_events_pkey', ARRAY['id'], ARRAY['ASC'], NULL, true),
            ('grievance_events', 'grievance_events_grievance_sequence_key', ARRAY['grievance_id', 'event_sequence'], ARRAY['ASC', 'ASC'], NULL, true),
            ('grievance_events', 'grievance_events_citizen_timeline_idx', ARRAY['grievance_id', 'event_sequence'], ARRAY['ASC', 'ASC'], '^\(?citizen_visible IS TRUE\)?$', false)
    ) AS ei(tbl, idx_name, exp_cols, exp_dirs, exp_pred_pattern, exp_unique)
    LEFT JOIN pg_catalog.pg_class ic
      ON ic.relname = ei.idx_name
     AND ic.relnamespace = (SELECT oid FROM pg_catalog.pg_namespace WHERE nspname = 'app')
    LEFT JOIN pg_catalog.pg_index idx
      ON idx.indexrelid = ic.oid AND idx.indrelid = pg_catalog.to_regclass('app.' || ei.tbl)
    LEFT JOIN pg_catalog.pg_am am ON am.oid = ic.relam
),
trigger_check AS (
    SELECT COUNT(*) FILTER (
        WHERE t.oid IS NULL OR t.tgenabled NOT IN ('O', 'A') OR t.tgtype <> req.exp_tgtype
           OR cardinality(t.tgattr) <> 0
           OR t.tgqual IS NOT NULL OR coalesce(octet_length(t.tgargs), 0) > 0
           OR p.proname IS DISTINCT FROM req.exp_fn OR pn.nspname IS DISTINCT FROM 'app'
    ) AS invalid_triggers
    FROM (
        VALUES
            ('grievances', 'grievances_set_updated_at', 19, 'set_grievance_updated_at'),
            ('grievances', 'grievances_protect_immutable_fields', 19, 'protect_grievance_immutability'),
            ('grievance_events', 'grievance_events_append_only_row_guard', 27, 'prevent_grievance_event_mutation'),
            ('grievance_events', 'grievance_events_append_only_truncate_guard', 34, 'prevent_grievance_event_mutation')
    ) AS req(tbl, trig_name, exp_tgtype, exp_fn)
    LEFT JOIN pg_catalog.pg_trigger t
      ON t.tgrelid = pg_catalog.to_regclass('app.' || req.tbl) AND t.tgname = req.trig_name AND NOT t.tgisinternal
    LEFT JOIN pg_catalog.pg_proc p ON p.oid = t.tgfoid
    LEFT JOIN pg_catalog.pg_namespace pn ON pn.oid = p.pronamespace
),
fn_check AS (
    SELECT COUNT(*) FILTER (
        WHERE p.proname IS NULL OR p.prosecdef IS TRUE OR p.pronargs <> ef.exp_nargs
           OR rt.typname <> ef.exp_ret OR (ef.exp_vol IS NOT NULL AND p.provolatile <> ef.exp_vol)
           OR l.lanname <> 'plpgsql'
           OR ARRAY(SELECT replace(cfg, ' ', '') FROM unnest(coalesce(p.proconfig, ARRAY[]::text[])) AS cfg) <> ARRAY['search_path=""']::text[]
           OR p.proacl IS NULL
           OR EXISTS (SELECT 1 FROM pg_catalog.aclexplode(p.proacl) ax WHERE ax.grantee = 0 AND ax.privilege_type = 'EXECUTE')
           OR EXISTS (SELECT 1 FROM pg_catalog.pg_roles pr WHERE pr.rolname IN ('anon', 'authenticated') AND pg_catalog.has_function_privilege(pr.rolname, p.oid, 'EXECUTE'))
    ) AS invalid_functions
    FROM (
        VALUES
            ('set_grievance_updated_at', 0, 'trigger', NULL),
            ('protect_grievance_immutability', 0, 'trigger', NULL),
            ('prevent_grievance_event_mutation', 0, 'trigger', NULL),
            ('is_valid_grievance_event_metadata', 2, 'bool', 'i')
    ) AS ef(fn_name, exp_nargs, exp_ret, exp_vol)
    LEFT JOIN pg_catalog.pg_proc p ON p.proname = ef.fn_name AND p.pronamespace = (SELECT oid FROM pg_catalog.pg_namespace WHERE nspname = 'app')
    LEFT JOIN pg_catalog.pg_type rt ON rt.oid = p.prorettype
    LEFT JOIN pg_catalog.pg_language l ON l.oid = p.prolang
),
priv_check AS (
    SELECT
        (2 - (SELECT COUNT(*) FROM pg_catalog.pg_roles WHERE rolname IN ('anon', 'authenticated'))) AS missing_roles,
        (2 - (SELECT COUNT(*) FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'app' AND c.relname IN ('grievances', 'grievance_events') AND c.relrowsecurity IS TRUE)) AS rls_disabled_tables,
        (SELECT COUNT(*) FROM pg_catalog.pg_policies WHERE schemaname = 'app' AND tablename IN ('grievances', 'grievance_events')) AS unexpected_policies,
        (
            SELECT COUNT(*)
            FROM pg_catalog.pg_roles pr
            CROSS JOIN (VALUES ('app.grievances'), ('app.grievance_events')) tt(table_name)
            CROSS JOIN (VALUES ('SELECT'), ('INSERT'), ('UPDATE'), ('DELETE'), ('TRUNCATE'), ('REFERENCES'), ('TRIGGER')) priv(p)
            WHERE pr.rolname IN ('anon', 'authenticated')
              AND pg_catalog.to_regclass(tt.table_name) IS NOT NULL
              AND pg_catalog.has_table_privilege(pr.rolname, tt.table_name, priv.p)
        ) + CASE
            WHEN pg_catalog.current_setting('server_version_num')::integer >= 170000 THEN (
                SELECT COUNT(*) FROM pg_catalog.pg_roles pr CROSS JOIN (VALUES ('app.grievances'), ('app.grievance_events')) tt(table_name)
                WHERE pr.rolname IN ('anon', 'authenticated') AND pg_catalog.to_regclass(tt.table_name) IS NOT NULL AND pg_catalog.has_table_privilege(pr.rolname, tt.table_name, 'MAINTAIN')
            ) ELSE 0
        END + COALESCE((SELECT COUNT(*) FROM information_schema.role_table_grants WHERE table_schema = 'app' AND table_name IN ('grievances', 'grievance_events') AND grantee = 'PUBLIC'), 0) AS exposed_table_privileges,
        (
            SELECT COUNT(*)
            FROM pg_catalog.pg_roles pr
            CROSS JOIN (VALUES ('app.grievances'), ('app.grievance_events')) tt(table_name)
            CROSS JOIN (VALUES ('SELECT'), ('INSERT'), ('UPDATE'), ('REFERENCES')) priv(p)
            WHERE pr.rolname IN ('anon', 'authenticated')
              AND pg_catalog.to_regclass(tt.table_name) IS NOT NULL
              AND pg_catalog.has_any_column_privilege(pr.rolname, tt.table_name, priv.p)
        ) + COALESCE((SELECT COUNT(*) FROM information_schema.role_column_grants WHERE table_schema = 'app' AND table_name IN ('grievances', 'grievance_events') AND grantee = 'PUBLIC'), 0) AS exposed_column_privileges
),
ref_check AS (
    SELECT (
        (SELECT COUNT(*) FROM app.department_directory) = 20
        AND (SELECT COUNT(*) FROM app.grievance_category_master) = 30
        AND (SELECT COUNT(*) FROM app.mock_grievance_history) = 800
        AND (SELECT COUNT(*) FROM app.talukas) = 16
    ) AS reference_data_valid
)
SELECT
    (tc.grievances_oid IS NOT NULL) AS grievances_present,
    (tc.events_oid IS NOT NULL) AS events_present,
    cc.bad_columns,
    fk.valid_fks,
    uc.valid_uniques,
    ce.invalid_checks,
    ic.invalid_indexes,
    trc.invalid_triggers,
    fnc.invalid_functions,
    pc.missing_roles,
    pc.rls_disabled_tables,
    pc.unexpected_policies,
    pc.exposed_table_privileges,
    pc.exposed_column_privileges,
    rc.reference_data_valid,
    (
        tc.grievances_oid IS NOT NULL
        AND tc.events_oid IS NOT NULL
        AND cc.bad_columns = 0
        AND fk.valid_fks = 6
        AND uc.valid_uniques = 3
        AND ce.invalid_checks = 0
        AND ic.invalid_indexes = 0
        AND trc.invalid_triggers = 0
        AND fnc.invalid_functions = 0
        AND pc.missing_roles = 0
        AND pc.rls_disabled_tables = 0
        AND pc.unexpected_policies = 0
        AND pc.exposed_table_privileges = 0
        AND pc.exposed_column_privileges = 0
        AND rc.reference_data_valid IS TRUE
    ) AS phase_5a_schema_and_security_ready
FROM table_check tc
CROSS JOIN col_check cc
CROSS JOIN fk_check fk
CROSS JOIN unique_check uc
CROSS JOIN check_eval ce
CROSS JOIN index_check ic
CROSS JOIN trigger_check trc
CROSS JOIN fn_check fnc
CROSS JOIN priv_check pc
CROSS JOIN ref_check rc;

-- 16. Safe data integrity summary (uses dynamic query_to_xml only when both tables exist;
-- zero parse errors if a table was dropped during fault injection)
WITH tables_present AS (
    SELECT
        pg_catalog.to_regclass('app.grievances') IS NOT NULL AS g_ok,
        pg_catalog.to_regclass('app.grievance_events') IS NOT NULL AS e_ok
),
counts_xml AS (
    SELECT
        tp.g_ok,
        tp.e_ok,
        CASE
            WHEN tp.g_ok AND tp.e_ok THEN
                pg_catalog.query_to_xml(
                    'SELECT
                        (SELECT COUNT(*) FROM app.grievances) AS total_grievances,
                        (SELECT COUNT(*) FROM app.grievance_events) AS total_events,
                        (SELECT COUNT(*) FROM app.grievances g LEFT JOIN app.profiles p ON p.id = g.citizen_id WHERE p.id IS NULL) AS missing_citizens,
                        (SELECT COUNT(*) FROM app.grievance_events e LEFT JOIN app.grievances g ON g.id = e.grievance_id WHERE g.id IS NULL) AS orphan_events,
                        (SELECT COUNT(*) FROM app.grievances g WHERE NOT EXISTS (SELECT 1 FROM app.grievance_events e WHERE e.grievance_id = g.id AND e.event_sequence = 1 AND e.event_type = ''SUBMITTED'')) AS missing_initial_events,
                        (SELECT COUNT(*) FROM app.grievances WHERE NOT pg_catalog.isfinite(submitted_at) OR NOT pg_catalog.isfinite(sla_due_at) OR sla_days <= 0 OR sla_due_at <> submitted_at + (sla_days * interval ''24 hours'')) AS invalid_sla_rows,
                        (SELECT COUNT(*) FROM app.grievances WHERE (is_sensitive OR identity_hiding) AND auto_resolution_allowed) AS policy_violations,
                        (SELECT COUNT(*) FROM app.grievance_events WHERE event_sequence < 1 OR pg_catalog.jsonb_typeof(metadata) <> ''object'' OR NOT app.is_valid_grievance_event_metadata(event_type, metadata)) AS invalid_event_rows',
                    false,
                    true,
                    ''
                )
            ELSE NULL
        END AS xdoc
    FROM tables_present AS tp
)
SELECT
    cx.g_ok AND cx.e_ok AS operational_tables_present,
    (xpath('/row/total_grievances/text()', cx.xdoc))[1]::text::bigint AS total_grievances,
    (xpath('/row/total_events/text()', cx.xdoc))[1]::text::bigint AS total_events,
    (xpath('/row/missing_citizens/text()', cx.xdoc))[1]::text::bigint AS missing_citizens,
    (xpath('/row/orphan_events/text()', cx.xdoc))[1]::text::bigint AS orphan_events,
    (xpath('/row/missing_initial_events/text()', cx.xdoc))[1]::text::bigint AS missing_initial_events,
    (xpath('/row/invalid_sla_rows/text()', cx.xdoc))[1]::text::bigint AS invalid_sla_rows,
    (xpath('/row/policy_violations/text()', cx.xdoc))[1]::text::bigint AS policy_violations,
    (xpath('/row/invalid_event_rows/text()', cx.xdoc))[1]::text::bigint AS invalid_event_rows,
    (
        cx.g_ok
        AND cx.e_ok
        AND coalesce((xpath('/row/missing_citizens/text()', cx.xdoc))[1]::text::bigint, 1) = 0
        AND coalesce((xpath('/row/orphan_events/text()', cx.xdoc))[1]::text::bigint, 1) = 0
        AND coalesce((xpath('/row/missing_initial_events/text()', cx.xdoc))[1]::text::bigint, 1) = 0
        AND coalesce((xpath('/row/invalid_sla_rows/text()', cx.xdoc))[1]::text::bigint, 1) = 0
        AND coalesce((xpath('/row/policy_violations/text()', cx.xdoc))[1]::text::bigint, 1) = 0
        AND coalesce((xpath('/row/invalid_event_rows/text()', cx.xdoc))[1]::text::bigint, 1) = 0
    ) AS data_integrity_ready
FROM counts_xml AS cx;

ROLLBACK;
