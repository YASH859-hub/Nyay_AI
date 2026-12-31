-- ============================================================
-- NYAY SAATHI
-- PHASE 5C — READ-ONLY GRIEVANCE FEEDBACK & ACCOUNTABILITY VERIFICATION
-- Compatible with PostgreSQL 17 and Supabase SQL Editor.
-- Executes strictly inside READ ONLY transaction and rolls back.
-- Uses pg_catalog.to_regclass() and query_to_xml safely; never emits
-- PII, raw grievance text, private feedback reasons, tokens, or secrets.
-- ============================================================

BEGIN TRANSACTION READ ONLY;

-- 01. Migration prerequisites & Phase 5C feedback table preflight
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
        ('table', 'app.department_directory'),
        ('table', 'app.grievance_category_master'),
        ('table', 'app.mock_grievance_history'),
        ('table', 'app.talukas'),
        ('table', 'app.profiles'),
        ('table', 'app.department_memberships'),
        ('table', 'app.grievances'),
        ('table', 'app.grievance_events'),
        ('table', 'app.grievance_assignments'),
        ('table', 'app.grievance_resolutions'),
        ('table', 'app.grievance_workflow_audit'),
        ('table', 'app.grievance_workflow_requests'),
        ('table', 'app.grievance_feedback'),
        ('table', 'app.grievance_reopenings'),
        ('table', 'app.grievance_feedback_requests')
) AS req(object_kind, object_name)
ORDER BY req.object_kind, req.object_name;

-- 02. Phase 5C table identity and relation kind
SELECT
    req.table_name,
    c.oid IS NOT NULL AS exists_in_db,
    c.relkind AS relation_kind
FROM (
    VALUES
        ('grievance_feedback'),
        ('grievance_reopenings'),
        ('grievance_feedback_requests')
) AS req(table_name)
LEFT JOIN pg_catalog.pg_class AS c
  ON c.relname = req.table_name
 AND c.relnamespace = (SELECT oid FROM pg_catalog.pg_namespace WHERE nspname = 'app')
ORDER BY req.table_name;

-- 03. Exact column contracts (types, nullability, generated, defaults)
WITH expected_columns(table_name, column_name, expected_type, expected_notnull, expected_default_kind) AS (
    VALUES
        ('grievance_feedback', 'id', 'uuid', true, 'gen_random_uuid'),
        ('grievance_feedback', 'grievance_id', 'uuid', true, NULL),
        ('grievance_feedback', 'resolution_id', 'uuid', true, NULL),
        ('grievance_feedback', 'resolution_cycle', 'integer', true, NULL),
        ('grievance_feedback', 'citizen_id', 'uuid', true, NULL),
        ('grievance_feedback', 'decision', 'text', true, NULL),
        ('grievance_feedback', 'confirmation_comment', 'text', false, NULL),
        ('grievance_feedback', 'dispute_reason', 'text', false, NULL),
        ('grievance_feedback', 'satisfaction_rating', 'smallint', false, NULL),
        ('grievance_feedback', 'previous_status', 'text', true, NULL),
        ('grievance_feedback', 'resulting_status', 'text', true, NULL),
        ('grievance_feedback', 'resulting_version', 'integer', true, NULL),
        ('grievance_feedback', 'created_at', 'timestamp with time zone', true, 'now_default'),
        ('grievance_reopenings', 'id', 'uuid', true, 'gen_random_uuid'),
        ('grievance_reopenings', 'grievance_id', 'uuid', true, NULL),
        ('grievance_reopenings', 'resolution_id', 'uuid', true, NULL),
        ('grievance_reopenings', 'resolution_cycle', 'integer', true, NULL),
        ('grievance_reopenings', 'citizen_id', 'uuid', true, NULL),
        ('grievance_reopenings', 'related_feedback_id', 'uuid', true, NULL),
        ('grievance_reopenings', 'reopening_source', 'text', true, NULL),
        ('grievance_reopenings', 'reopen_reason', 'text', false, NULL),
        ('grievance_reopenings', 'previous_status', 'text', true, NULL),
        ('grievance_reopenings', 'resulting_status', 'text', true, 'reopened_default'),
        ('grievance_reopenings', 'resulting_version', 'integer', true, NULL),
        ('grievance_reopenings', 'reopened_at', 'timestamp with time zone', true, 'now_default'),
        ('grievance_feedback_requests', 'id', 'uuid', true, 'gen_random_uuid'),
        ('grievance_feedback_requests', 'actor_user_id', 'uuid', true, NULL),
        ('grievance_feedback_requests', 'grievance_id', 'uuid', true, NULL),
        ('grievance_feedback_requests', 'resolution_id', 'uuid', true, NULL),
        ('grievance_feedback_requests', 'action_type', 'text', true, NULL),
        ('grievance_feedback_requests', 'idempotency_key', 'uuid', true, NULL),
        ('grievance_feedback_requests', 'request_fingerprint', 'text', true, NULL),
        ('grievance_feedback_requests', 'previous_status', 'text', true, NULL),
        ('grievance_feedback_requests', 'resulting_status', 'text', true, NULL),
        ('grievance_feedback_requests', 'resulting_version', 'integer', true, NULL),
        ('grievance_feedback_requests', 'result_reference', 'uuid', true, NULL),
        ('grievance_feedback_requests', 'created_at', 'timestamp with time zone', true, 'now_default')
),
actual_columns AS (
    SELECT
        c.relname AS table_name,
        a.attname AS column_name,
        pg_catalog.format_type(a.atttypid, a.atttypmod) AS formatted_type,
        a.attnotnull AS not_null,
        a.attgenerated::text AS generated_kind,
        pg_catalog.pg_get_expr(ad.adbin, ad.adrelid) AS default_expr
    FROM pg_catalog.pg_attribute AS a
    JOIN pg_catalog.pg_class AS c ON c.oid = a.attrelid
    JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
    LEFT JOIN pg_catalog.pg_attrdef AS ad ON ad.adrelid = a.attrelid AND ad.adnum = a.attnum
    WHERE n.nspname = 'app'
      AND c.relname IN ('grievance_feedback', 'grievance_reopenings', 'grievance_feedback_requests')
      AND a.attnum > 0
      AND NOT a.attisdropped
)
SELECT
    ec.table_name,
    ec.column_name,
    ac.formatted_type,
    ac.not_null,
    ac.default_expr,
    (
        ac.column_name IS NOT NULL
        AND ac.formatted_type IS NOT DISTINCT FROM ec.expected_type
        AND ac.not_null IS NOT DISTINCT FROM ec.expected_notnull
        AND coalesce(ac.generated_kind, '') = ''
        AND (
            CASE
                WHEN ec.expected_default_kind IS NULL THEN ac.default_expr IS NULL
                WHEN ec.expected_default_kind = 'gen_random_uuid' THEN
                    ac.default_expr IS NOT NULL
                    AND coalesce(ac.default_expr, '') IN ('gen_random_uuid()', 'pg_catalog.gen_random_uuid()')
                WHEN ec.expected_default_kind = 'now_default' THEN
                    ac.default_expr IS NOT NULL
                    AND coalesce(ac.default_expr, '') IN ('now()', 'pg_catalog.now()')
                WHEN ec.expected_default_kind = 'reopened_default' THEN
                    ac.default_expr IS NOT NULL
                    AND replace(coalesce(pg_catalog.pg_get_expr(ad.adbin, ad.adrelid), ac.default_expr), '::text', '') = '''REOPENED'''
                ELSE false
            END
        ) IS TRUE
    ) AS contract_valid
FROM expected_columns AS ec
LEFT JOIN actual_columns AS ac
  ON ac.table_name = ec.table_name AND ac.column_name = ec.column_name
LEFT JOIN pg_catalog.pg_class cc ON cc.relname = ec.table_name AND cc.relnamespace = (SELECT oid FROM pg_catalog.pg_namespace WHERE nspname = 'app')
LEFT JOIN pg_catalog.pg_attribute ca ON ca.attrelid = cc.oid AND ca.attname = ec.column_name AND ca.attnum > 0 AND NOT ca.attisdropped
LEFT JOIN pg_catalog.pg_attrdef ad ON ad.adrelid = ca.attrelid AND ad.adnum = ca.attnum
ORDER BY ec.table_name, ec.column_name;

-- 04. Consolidated Schema & Security Summary
WITH app_nsp AS (
    SELECT oid AS nsp_oid FROM pg_catalog.pg_namespace WHERE nspname = 'app'
),
table_check AS (
    SELECT
        pg_catalog.to_regclass('app.grievance_feedback') AS fb_oid,
        pg_catalog.to_regclass('app.grievance_reopenings') AS reopen_oid,
        pg_catalog.to_regclass('app.grievance_feedback_requests') AS req_oid
),
col_check AS (
    SELECT COUNT(*) AS bad_columns
    FROM (
        VALUES
            ('grievance_feedback', 'id', 'uuid', true, 'gen_random_uuid'),
            ('grievance_feedback', 'grievance_id', 'uuid', true, NULL),
            ('grievance_feedback', 'resolution_id', 'uuid', true, NULL),
            ('grievance_feedback', 'resolution_cycle', 'integer', true, NULL),
            ('grievance_feedback', 'citizen_id', 'uuid', true, NULL),
            ('grievance_feedback', 'decision', 'text', true, NULL),
            ('grievance_feedback', 'confirmation_comment', 'text', false, NULL),
            ('grievance_feedback', 'dispute_reason', 'text', false, NULL),
            ('grievance_feedback', 'satisfaction_rating', 'smallint', false, NULL),
            ('grievance_feedback', 'previous_status', 'text', true, NULL),
            ('grievance_feedback', 'resulting_status', 'text', true, NULL),
            ('grievance_feedback', 'resulting_version', 'integer', true, NULL),
            ('grievance_feedback', 'created_at', 'timestamp with time zone', true, 'now_default'),
            ('grievance_reopenings', 'id', 'uuid', true, 'gen_random_uuid'),
            ('grievance_reopenings', 'grievance_id', 'uuid', true, NULL),
            ('grievance_reopenings', 'resolution_id', 'uuid', true, NULL),
            ('grievance_reopenings', 'resolution_cycle', 'integer', true, NULL),
            ('grievance_reopenings', 'citizen_id', 'uuid', true, NULL),
            ('grievance_reopenings', 'related_feedback_id', 'uuid', true, NULL),
            ('grievance_reopenings', 'reopening_source', 'text', true, NULL),
            ('grievance_reopenings', 'reopen_reason', 'text', false, NULL),
            ('grievance_reopenings', 'previous_status', 'text', true, NULL),
            ('grievance_reopenings', 'resulting_status', 'text', true, 'reopened_default'),
            ('grievance_reopenings', 'resulting_version', 'integer', true, NULL),
            ('grievance_reopenings', 'reopened_at', 'timestamp with time zone', true, 'now_default'),
            ('grievance_feedback_requests', 'id', 'uuid', true, 'gen_random_uuid'),
            ('grievance_feedback_requests', 'actor_user_id', 'uuid', true, NULL),
            ('grievance_feedback_requests', 'grievance_id', 'uuid', true, NULL),
            ('grievance_feedback_requests', 'resolution_id', 'uuid', true, NULL),
            ('grievance_feedback_requests', 'action_type', 'text', true, NULL),
            ('grievance_feedback_requests', 'idempotency_key', 'uuid', true, NULL),
            ('grievance_feedback_requests', 'request_fingerprint', 'text', true, NULL),
            ('grievance_feedback_requests', 'previous_status', 'text', true, NULL),
            ('grievance_feedback_requests', 'resulting_status', 'text', true, NULL),
            ('grievance_feedback_requests', 'resulting_version', 'integer', true, NULL),
            ('grievance_feedback_requests', 'result_reference', 'uuid', true, NULL),
            ('grievance_feedback_requests', 'created_at', 'timestamp with time zone', true, 'now_default')
    ) AS ec(tbl, col, exp_type, exp_notnull, exp_def)
    CROSS JOIN app_nsp n
    LEFT JOIN pg_catalog.pg_class c ON c.relname = ec.tbl AND c.relnamespace = n.nsp_oid
    LEFT JOIN pg_catalog.pg_attribute a ON a.attrelid = c.oid AND a.attname = ec.col AND a.attnum > 0 AND NOT a.attisdropped
    LEFT JOIN pg_catalog.pg_attrdef ad ON ad.adrelid = a.attrelid AND ad.adnum = a.attnum
    WHERE a.attname IS NULL
       OR pg_catalog.format_type(a.atttypid, a.atttypmod) IS DISTINCT FROM ec.exp_type
       OR a.attnotnull IS DISTINCT FROM ec.exp_notnull
       OR coalesce(a.attgenerated::text, '') <> ''
       OR (
           CASE
               WHEN ec.exp_def IS NULL THEN ad.adbin IS NULL
               WHEN ec.exp_def = 'gen_random_uuid' THEN
                   ad.adbin IS NOT NULL
                   AND coalesce(pg_catalog.pg_get_expr(ad.adbin, ad.adrelid), '') IN ('gen_random_uuid()', 'pg_catalog.gen_random_uuid()')
               WHEN ec.exp_def = 'now_default' THEN
                   ad.adbin IS NOT NULL
                   AND coalesce(pg_catalog.pg_get_expr(ad.adbin, ad.adrelid), '') IN ('now()', 'pg_catalog.now()')
               WHEN ec.exp_def = 'reopened_default' THEN
                   ad.adbin IS NOT NULL
                   AND replace(coalesce(pg_catalog.pg_get_expr(ad.adbin, ad.adrelid), ''), '::text', '') = '''REOPENED'''
               ELSE false
           END
       ) IS NOT TRUE
),
fk_check AS (
    SELECT COUNT(*) AS valid_fks
    FROM (
        VALUES
            ('grievance_feedback', 'grievance_feedback_grievance_id_fkey', ARRAY['grievance_id'], 'grievances', ARRAY['id']),
            ('grievance_feedback', 'grievance_feedback_resolution_id_fkey', ARRAY['resolution_id'], 'grievance_resolutions', ARRAY['id']),
            ('grievance_feedback', 'grievance_feedback_citizen_id_fkey', ARRAY['citizen_id'], 'profiles', ARRAY['id']),
            ('grievance_reopenings', 'grievance_reopenings_grievance_id_fkey', ARRAY['grievance_id'], 'grievances', ARRAY['id']),
            ('grievance_reopenings', 'grievance_reopenings_resolution_id_fkey', ARRAY['resolution_id'], 'grievance_resolutions', ARRAY['id']),
            ('grievance_reopenings', 'grievance_reopenings_citizen_id_fkey', ARRAY['citizen_id'], 'profiles', ARRAY['id']),
            ('grievance_reopenings', 'grievance_reopenings_feedback_id_fkey', ARRAY['related_feedback_id'], 'grievance_feedback', ARRAY['id']),
            ('grievance_reopenings', 'grievance_reopenings_feedback_scope_fkey', ARRAY['related_feedback_id', 'grievance_id', 'resolution_id', 'citizen_id'], 'grievance_feedback', ARRAY['id', 'grievance_id', 'resolution_id', 'citizen_id']),
            ('grievance_feedback_requests', 'grievance_feedback_requests_actor_user_id_fkey', ARRAY['actor_user_id'], 'profiles', ARRAY['id']),
            ('grievance_feedback_requests', 'grievance_feedback_requests_grievance_id_fkey', ARRAY['grievance_id'], 'grievances', ARRAY['id']),
            ('grievance_feedback_requests', 'grievance_feedback_requests_resolution_id_fkey', ARRAY['resolution_id'], 'grievance_resolutions', ARRAY['id'])
    ) AS efk(tbl, cname, local_cols, ref_tbl, ref_cols)
    CROSS JOIN app_nsp n
    JOIN pg_catalog.pg_class lc ON lc.relname = efk.tbl AND lc.relnamespace = n.nsp_oid
    JOIN pg_catalog.pg_constraint con ON con.conrelid = lc.oid AND con.conname = efk.cname AND con.contype = 'f'
    JOIN pg_catalog.pg_class rc ON rc.oid = con.confrelid AND rc.relnamespace = n.nsp_oid
    WHERE con.convalidated IS TRUE
      AND con.confdeltype = 'r'
      AND con.confupdtype = 'a'
      AND con.confrelid IS NOT DISTINCT FROM pg_catalog.to_regclass('app.' || efk.ref_tbl)
      AND rc.relname = efk.ref_tbl
      AND ARRAY(SELECT a.attname::text FROM unnest(con.conkey) WITH ORDINALITY k(attnum, ord) JOIN pg_catalog.pg_attribute a ON a.attrelid = con.conrelid AND a.attnum = k.attnum ORDER BY k.ord) = efk.local_cols
      AND ARRAY(SELECT a.attname::text FROM unnest(con.confkey) WITH ORDINALITY k(attnum, ord) JOIN pg_catalog.pg_attribute a ON a.attrelid = con.confrelid AND a.attnum = k.attnum ORDER BY k.ord) = efk.ref_cols
),
index_check AS (
    SELECT COUNT(*) AS valid_indexes
    FROM (
        VALUES
            ('grievance_feedback', 'grievance_feedback_pkey', true, ARRAY['id'], ARRAY['ASC']),
            ('grievance_feedback', 'grievance_feedback_resolution_id_key', true, ARRAY['resolution_id'], ARRAY['ASC']),
            ('grievance_feedback', 'grievance_feedback_grievance_cycle_key', true, ARRAY['grievance_id', 'resolution_cycle'], ARRAY['ASC', 'ASC']),
            ('grievance_feedback', 'grievance_feedback_identity_key', true, ARRAY['id', 'grievance_id', 'resolution_id', 'citizen_id'], ARRAY['ASC', 'ASC', 'ASC', 'ASC']),
            ('grievance_feedback', 'grievance_feedback_grievance_created_idx', false, ARRAY['grievance_id', 'created_at', 'id'], ARRAY['ASC', 'ASC', 'ASC']),
            ('grievance_feedback', 'grievance_feedback_citizen_created_idx', false, ARRAY['citizen_id', 'created_at', 'id'], ARRAY['ASC', 'DESC', 'DESC']),
            ('grievance_reopenings', 'grievance_reopenings_pkey', true, ARRAY['id'], ARRAY['ASC']),
            ('grievance_reopenings', 'grievance_reopenings_resolution_id_key', true, ARRAY['resolution_id'], ARRAY['ASC']),
            ('grievance_reopenings', 'grievance_reopenings_grievance_cycle_key', true, ARRAY['grievance_id', 'resolution_cycle'], ARRAY['ASC', 'ASC']),
            ('grievance_reopenings', 'grievance_reopenings_feedback_id_key', true, ARRAY['related_feedback_id'], ARRAY['ASC']),
            ('grievance_reopenings', 'grievance_reopenings_grievance_reopened_idx', false, ARRAY['grievance_id', 'reopened_at', 'id'], ARRAY['ASC', 'ASC', 'ASC']),
            ('grievance_reopenings', 'grievance_reopenings_citizen_reopened_idx', false, ARRAY['citizen_id', 'reopened_at', 'id'], ARRAY['ASC', 'DESC', 'DESC']),
            ('grievance_feedback_requests', 'grievance_feedback_requests_pkey', true, ARRAY['id'], ARRAY['ASC']),
            ('grievance_feedback_requests', 'grievance_feedback_requests_actor_grievance_action_key', true, ARRAY['actor_user_id', 'grievance_id', 'action_type', 'idempotency_key'], ARRAY['ASC', 'ASC', 'ASC', 'ASC']),
            ('grievance_feedback_requests', 'grievance_feedback_requests_grievance_created_idx', false, ARRAY['grievance_id', 'created_at', 'id'], ARRAY['ASC', 'ASC', 'ASC'])
    ) AS ei(tbl, iname, exp_unique, exp_cols, exp_dirs)
    CROSS JOIN app_nsp n
    JOIN pg_catalog.pg_class c ON c.relname = ei.tbl AND c.relnamespace = n.nsp_oid
    JOIN pg_catalog.pg_class ic ON ic.relname = ei.iname AND ic.relnamespace = n.nsp_oid AND ic.relkind = 'i'
    JOIN pg_catalog.pg_index idx ON idx.indexrelid = ic.oid AND idx.indrelid = c.oid
    WHERE (idx.indisvalid AND idx.indisready)
      AND idx.indisunique = ei.exp_unique
      AND idx.indpred IS NULL
      AND ARRAY(SELECT a.attname::text FROM unnest(idx.indkey::int2[]) WITH ORDINALITY k(attnum, ord) JOIN pg_catalog.pg_attribute a ON a.attrelid = idx.indrelid AND a.attnum = k.attnum ORDER BY k.ord) = ei.exp_cols
      AND ARRAY(SELECT CASE WHEN (opt & 1) <> 0 THEN 'DESC' ELSE 'ASC' END FROM unnest(idx.indoption::smallint[]) WITH ORDINALITY o(opt, ord) ORDER BY o.ord) = ei.exp_dirs
),
chk_check AS (
    SELECT COUNT(*) AS valid_checks
    FROM (
        VALUES
            ('grievance_feedback', 'grievance_feedback_cycle_check', '^\(?resolution_cycle >= 1\)?$'),
            ('grievance_feedback', 'grievance_feedback_decision_check', '^\(?decision = ANY \(ARRAY\[''CONFIRM''::text, ''DISPUTE''::text\]\)\)?$'),
            ('grievance_feedback', 'grievance_feedback_confirmation_comment_check', '^\(?\(?confirmation_comment IS NULL\)? OR \(?\(?\(?char_length\(btrim\(\(?confirmation_comment(?:\)::text|\))?\)\) >= 1\)? AND \(?char_length\(btrim\(\(?confirmation_comment(?:\)::text|\))?\)\) <= 1000\)?\)? AND \(?\(?confirmation_comment(?:\)::text|\))? = btrim\(\(?confirmation_comment(?:\)::text|\))?\)\)?\)?\)?$'),
            ('grievance_feedback', 'grievance_feedback_dispute_reason_check', '^\(?\(?dispute_reason IS NULL\)? OR \(?\(?\(?char_length\(btrim\(\(?dispute_reason(?:\)::text|\))?\)\) >= 10\)? AND \(?char_length\(btrim\(\(?dispute_reason(?:\)::text|\))?\)\) <= 2000\)?\)? AND \(?\(?dispute_reason(?:\)::text|\))? = btrim\(\(?dispute_reason(?:\)::text|\))?\)\)?\)?\)?$'),
            ('grievance_feedback', 'grievance_feedback_rating_check', '^\(?\(?satisfaction_rating IS NULL\)? OR \(?\(?satisfaction_rating >= 1\)? AND \(?satisfaction_rating <= 5\)?\)?\)?$'),
            ('grievance_feedback', 'grievance_feedback_previous_status_check', '^\(?(?:previous_status = ''RESOLVED''::text|previous_status = ANY \(ARRAY\[''RESOLVED''::text\]\))\)?$'),
            ('grievance_feedback', 'grievance_feedback_resulting_status_check', '^\(?resulting_status = ANY \(ARRAY\[''CLOSED''::text, ''REOPENED''::text\]\)\)?$'),
            ('grievance_feedback', 'grievance_feedback_resulting_version_check', '^\(?resulting_version >= 2\)?$'),
            ('grievance_feedback', 'grievance_feedback_decision_consistency_check', '^\(?\(?\(?decision = ''CONFIRM''::text\)? AND \(?resulting_status = ''CLOSED''::text\)? AND \(?dispute_reason IS NULL\)?\)? OR \(?\(?decision = ''DISPUTE''::text\)? AND \(?resulting_status = ''REOPENED''::text\)? AND \(?dispute_reason IS NOT NULL\)? AND \(?confirmation_comment IS NULL\)? AND \(?satisfaction_rating IS NULL\)?\)?\)?$'),
            ('grievance_feedback', 'grievance_feedback_created_at_finite_check', '^\(?(?:pg_catalog\.)?isfinite\(created_at\)\)?$'),
            ('grievance_reopenings', 'grievance_reopenings_cycle_check', '^\(?resolution_cycle >= 1\)?$'),
            ('grievance_reopenings', 'grievance_reopenings_source_check', '^\(?reopening_source = ANY \(ARRAY\[''RESOLUTION_DISPUTE''::text, ''CLOSED_GRIEVANCE_REOPEN''::text\]\)\)?$'),
            ('grievance_reopenings', 'grievance_reopenings_reason_check', '^\(?\(?reopen_reason IS NULL\)? OR \(?\(?\(?char_length\(btrim\(\(?reopen_reason(?:\)::text|\))?\)\) >= 10\)? AND \(?char_length\(btrim\(\(?reopen_reason(?:\)::text|\))?\)\) <= 2000\)?\)? AND \(?\(?reopen_reason(?:\)::text|\))? = btrim\(\(?reopen_reason(?:\)::text|\))?\)\)?\)?\)?$'),
            ('grievance_reopenings', 'grievance_reopenings_previous_status_check', '^\(?previous_status = ANY \(ARRAY\[''RESOLVED''::text, ''CLOSED''::text\]\)\)?$'),
            ('grievance_reopenings', 'grievance_reopenings_resulting_status_check', '^\(?(?:resulting_status = ''REOPENED''::text|resulting_status = ANY \(ARRAY\[''REOPENED''::text\]\))\)?$'),
            ('grievance_reopenings', 'grievance_reopenings_resulting_version_check', '^\(?resulting_version >= 2\)?$'),
            ('grievance_reopenings', 'grievance_reopenings_source_consistency_check', '^\(?\(?\(?reopening_source = ''RESOLUTION_DISPUTE''::text\)? AND \(?previous_status = ''RESOLVED''::text\)? AND \(?reopen_reason IS NULL\)?\)? OR \(?\(?reopening_source = ''CLOSED_GRIEVANCE_REOPEN''::text\)? AND \(?previous_status = ''CLOSED''::text\)? AND \(?reopen_reason IS NOT NULL\)?\)?\)?$'),
            ('grievance_reopenings', 'grievance_reopenings_reopened_at_finite_check', '^\(?(?:pg_catalog\.)?isfinite\(reopened_at\)\)?$'),
            ('grievance_feedback_requests', 'grievance_feedback_requests_action_type_check', '^\(?action_type = ANY \(ARRAY\[''CONFIRM_RESOLUTION''::text, ''DISPUTE_RESOLUTION''::text, ''REOPEN_CLOSED_GRIEVANCE''::text\]\)\)?$'),
            ('grievance_feedback_requests', 'grievance_feedback_requests_fingerprint_check', '^\(?request_fingerprint ~ ''\^\[0-9a-f\]\{64\}\$''::text\)?$'),
            ('grievance_feedback_requests', 'grievance_feedback_requests_previous_status_check', '^\(?previous_status = ANY \(ARRAY\[''RESOLVED''::text, ''CLOSED''::text\]\)\)?$'),
            ('grievance_feedback_requests', 'grievance_feedback_requests_resulting_status_check', '^\(?resulting_status = ANY \(ARRAY\[''CLOSED''::text, ''REOPENED''::text\]\)\)?$'),
            ('grievance_feedback_requests', 'grievance_feedback_requests_version_check', '^\(?resulting_version >= 2\)?$'),
            ('grievance_feedback_requests', 'grievance_feedback_requests_transition_consistency_check', '^\(?\(?\(?action_type = ''CONFIRM_RESOLUTION''::text\)? AND \(?previous_status = ''RESOLVED''::text\)? AND \(?resulting_status = ''CLOSED''::text\)?\)? OR \(?\(?action_type = ''DISPUTE_RESOLUTION''::text\)? AND \(?previous_status = ''RESOLVED''::text\)? AND \(?resulting_status = ''REOPENED''::text\)?\)? OR \(?\(?action_type = ''REOPEN_CLOSED_GRIEVANCE''::text\)? AND \(?previous_status = ''CLOSED''::text\)? AND \(?resulting_status = ''REOPENED''::text\)?\)?\)?$'),
            ('grievance_feedback_requests', 'grievance_feedback_requests_created_at_finite_check', '^\(?(?:pg_catalog\.)?isfinite\(created_at\)\)?$')
    ) AS ec(tbl, cname, pattern)
    CROSS JOIN app_nsp n
    JOIN pg_catalog.pg_class c ON c.relname = ec.tbl AND c.relnamespace = n.nsp_oid
    JOIN pg_catalog.pg_constraint con ON con.conrelid = c.oid AND con.conname = ec.cname AND con.contype = 'c'
    WHERE con.convalidated IS TRUE
      AND regexp_replace(pg_catalog.pg_get_expr(con.conbin, con.conrelid), '\s+', ' ', 'g') !~* '(^|\W)or\s+true\M'
      AND regexp_replace(pg_catalog.pg_get_expr(con.conbin, con.conrelid), '\s+', ' ', 'g') NOT IN ('true', '(true)')
      AND regexp_replace(pg_catalog.pg_get_expr(con.conbin, con.conrelid), '\s+', ' ', 'g') ~ ec.pattern
),
trig_check AS (
    SELECT COUNT(*) FILTER (WHERE
        t.oid IS NULL OR t.tgenabled NOT IN ('O', 'A') OR t.tgtype <> et.exp_tgtype
        OR pg_catalog.cardinality(t.tgattr) <> 0 OR t.tgqual IS NOT NULL
        OR coalesce(octet_length(t.tgargs), 0) > 0 OR p.proname IS DISTINCT FROM et.exp_fn
    ) AS invalid_triggers
    FROM (
        VALUES
            ('grievance_feedback', 'grievance_feedback_enforce_integrity', 7, 'enforce_grievance_feedback_integrity'),
            ('grievance_feedback', 'grievance_feedback_append_only_row', 27, 'prevent_grievance_feedback_history_mutation'),
            ('grievance_feedback', 'grievance_feedback_append_only_truncate', 34, 'prevent_grievance_feedback_history_mutation'),
            ('grievance_reopenings', 'grievance_reopenings_enforce_integrity', 7, 'enforce_grievance_reopening_integrity'),
            ('grievance_reopenings', 'grievance_reopenings_append_only_row', 27, 'prevent_grievance_feedback_history_mutation'),
            ('grievance_reopenings', 'grievance_reopenings_append_only_truncate', 34, 'prevent_grievance_feedback_history_mutation'),
            ('grievance_feedback_requests', 'grievance_feedback_requests_enforce_integrity', 7, 'enforce_grievance_feedback_request_integrity'),
            ('grievance_feedback_requests', 'grievance_feedback_requests_append_only_row', 27, 'prevent_grievance_feedback_history_mutation'),
            ('grievance_feedback_requests', 'grievance_feedback_requests_append_only_truncate', 34, 'prevent_grievance_feedback_history_mutation')
    ) AS et(tbl, tname, exp_tgtype, exp_fn)
    CROSS JOIN app_nsp n
    LEFT JOIN pg_catalog.pg_class c ON c.relname = et.tbl AND c.relnamespace = n.nsp_oid
    LEFT JOIN pg_catalog.pg_trigger t ON t.tgrelid = c.oid AND t.tgname = et.tname AND NOT t.tgisinternal
    LEFT JOIN pg_catalog.pg_proc p ON p.oid = t.tgfoid AND p.pronamespace = n.nsp_oid
),
fn_check AS (
    SELECT COUNT(*) FILTER (WHERE
        p.oid IS NULL OR (p.prosecdef IS TRUE) OR p.pronargs <> 0 OR rt.typname IS DISTINCT FROM 'trigger'
        OR l.lanname IS DISTINCT FROM 'plpgsql'
        OR ARRAY(SELECT replace(cfg, ' ', '') FROM unnest(coalesce(p.proconfig, ARRAY[]::text[])) AS cfg) IS DISTINCT FROM ARRAY['search_path=""']::text[]
        OR p.proacl IS NULL
        OR EXISTS (SELECT 1 FROM pg_catalog.aclexplode(p.proacl) ax WHERE ax.grantee = 0 AND ax.privilege_type = 'EXECUTE')
        OR EXISTS (SELECT 1 FROM pg_catalog.pg_roles pr WHERE pr.rolname IN ('anon', 'authenticated') AND pg_catalog.has_function_privilege(pr.rolname, p.oid, 'EXECUTE'))
    ) AS invalid_functions
    FROM (
        VALUES
            ('enforce_grievance_feedback_integrity'),
            ('enforce_grievance_reopening_integrity'),
            ('enforce_grievance_feedback_request_integrity'),
            ('prevent_grievance_feedback_history_mutation')
    ) AS ef(fn_name)
    CROSS JOIN app_nsp n
    LEFT JOIN pg_catalog.pg_proc p ON p.proname = ef.fn_name AND p.pronamespace = n.nsp_oid
    LEFT JOIN pg_catalog.pg_type rt ON rt.oid = p.prorettype
    LEFT JOIN pg_catalog.pg_language l ON l.oid = p.prolang
),
priv_check AS (
    SELECT
        (2 - (SELECT COUNT(*) FROM pg_catalog.pg_roles WHERE rolname IN ('anon', 'authenticated'))) AS missing_roles,
        (3 - (SELECT COUNT(*) FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
              WHERE n.nspname = 'app' AND c.relname IN ('grievance_feedback', 'grievance_reopenings', 'grievance_feedback_requests')
                AND c.relrowsecurity IS TRUE)) AS rls_disabled_tables,
        (SELECT COUNT(*) FROM pg_catalog.pg_policies WHERE schemaname = 'app'
            AND tablename IN ('grievance_feedback', 'grievance_reopenings', 'grievance_feedback_requests')) AS unexpected_policies,
        (
            SELECT COUNT(*)
            FROM pg_catalog.pg_roles pr
            CROSS JOIN (VALUES ('app.grievance_feedback'), ('app.grievance_reopenings'), ('app.grievance_feedback_requests')) tt(table_name)
            CROSS JOIN (VALUES ('SELECT'), ('INSERT'), ('UPDATE'), ('DELETE'), ('TRUNCATE'), ('REFERENCES'), ('TRIGGER')) priv(p)
            WHERE pr.rolname IN ('anon', 'authenticated')
              AND pg_catalog.to_regclass(tt.table_name) IS NOT NULL
              AND pg_catalog.has_table_privilege(pr.rolname, tt.table_name, priv.p)
        ) + CASE
            WHEN pg_catalog.current_setting('server_version_num')::integer >= 170000 THEN (
                SELECT COUNT(*) FROM pg_catalog.pg_roles pr
                CROSS JOIN (VALUES ('app.grievance_feedback'), ('app.grievance_reopenings'), ('app.grievance_feedback_requests')) tt(table_name)
                WHERE pr.rolname IN ('anon', 'authenticated') AND pg_catalog.to_regclass(tt.table_name) IS NOT NULL AND pg_catalog.has_table_privilege(pr.rolname, tt.table_name, 'MAINTAIN')
            ) ELSE 0
        END + coalesce((
            SELECT COUNT(*) FROM information_schema.role_table_grants
            WHERE table_schema = 'app' AND table_name IN ('grievance_feedback', 'grievance_reopenings', 'grievance_feedback_requests')
              AND grantee = 'PUBLIC'
        ), 0) AS exposed_table_privileges,
        (
            SELECT COUNT(*)
            FROM pg_catalog.pg_roles pr
            CROSS JOIN (VALUES ('app.grievance_feedback'), ('app.grievance_reopenings'), ('app.grievance_feedback_requests')) tt(table_name)
            CROSS JOIN (VALUES ('SELECT'), ('INSERT'), ('UPDATE'), ('REFERENCES')) priv(p)
            WHERE pr.rolname IN ('anon', 'authenticated')
              AND pg_catalog.to_regclass(tt.table_name) IS NOT NULL
              AND pg_catalog.has_any_column_privilege(pr.rolname, tt.table_name, priv.p)
        ) + coalesce((
            SELECT COUNT(*) FROM information_schema.role_column_grants
            WHERE table_schema = 'app' AND table_name IN ('grievance_feedback', 'grievance_reopenings', 'grievance_feedback_requests')
              AND grantee = 'PUBLIC'
        ), 0) AS exposed_column_privileges
),
ref_check AS (
    SELECT (
        (SELECT COUNT(*) FROM app.department_directory) = 20
        AND (SELECT COUNT(*) FROM app.grievance_category_master) = 30
        AND (SELECT COUNT(*) FROM app.mock_grievance_history) = 800
        AND (SELECT COUNT(*) FROM app.talukas) = 16
        AND pg_catalog.to_regclass('app.grievances') IS NOT NULL
        AND pg_catalog.to_regclass('app.grievance_events') IS NOT NULL
        AND pg_catalog.to_regclass('app.grievance_assignments') IS NOT NULL
        AND pg_catalog.to_regclass('app.grievance_resolutions') IS NOT NULL
        AND pg_catalog.to_regclass('app.grievance_workflow_audit') IS NOT NULL
        AND pg_catalog.to_regclass('app.grievance_workflow_requests') IS NOT NULL
    ) AS prerequisites_intact
)
SELECT
    (tc.fb_oid IS NOT NULL) AS feedback_present,
    (tc.reopen_oid IS NOT NULL) AS reopenings_present,
    (tc.req_oid IS NOT NULL) AS feedback_requests_present,
    cc.bad_columns,
    fk.valid_fks,
    ic.valid_indexes,
    chc.valid_checks,
    trc.invalid_triggers,
    fnc.invalid_functions,
    pc.missing_roles,
    pc.rls_disabled_tables,
    pc.unexpected_policies,
    pc.exposed_table_privileges,
    pc.exposed_column_privileges,
    rc.prerequisites_intact,
    (
        tc.fb_oid IS NOT NULL
        AND tc.reopen_oid IS NOT NULL
        AND tc.req_oid IS NOT NULL
        AND cc.bad_columns = 0
        AND fk.valid_fks = 11
        AND ic.valid_indexes = 15
        AND chc.valid_checks = 25
        AND trc.invalid_triggers = 0
        AND fnc.invalid_functions = 0
        AND pc.missing_roles = 0
        AND pc.rls_disabled_tables = 0
        AND pc.unexpected_policies = 0
        AND pc.exposed_table_privileges = 0
        AND pc.exposed_column_privileges = 0
        AND rc.prerequisites_intact IS TRUE
    ) AS phase_5c_schema_and_security_ready
FROM table_check tc
CROSS JOIN col_check cc
CROSS JOIN fk_check fk
CROSS JOIN index_check ic
CROSS JOIN chk_check chc
CROSS JOIN trig_check trc
CROSS JOIN fn_check fnc
CROSS JOIN priv_check pc
CROSS JOIN ref_check rc;

-- 05. Safe accountability & operational integrity summary (query_to_xml when present)
WITH tables_present AS (
    SELECT
        pg_catalog.to_regclass('app.grievances') IS NOT NULL
        AND pg_catalog.to_regclass('app.grievance_events') IS NOT NULL
        AND pg_catalog.to_regclass('app.grievance_assignments') IS NOT NULL
        AND pg_catalog.to_regclass('app.grievance_resolutions') IS NOT NULL
        AND pg_catalog.to_regclass('app.grievance_feedback') IS NOT NULL
        AND pg_catalog.to_regclass('app.grievance_reopenings') IS NOT NULL
        AND pg_catalog.to_regclass('app.grievance_feedback_requests') IS NOT NULL AS all_present
),
counts_xml AS (
    SELECT
        tp.all_present,
        CASE
            WHEN tp.all_present THEN
                pg_catalog.query_to_xml(
                    'SELECT
                        (SELECT COUNT(*) FROM app.grievance_feedback) AS total_feedback,
                        (SELECT COUNT(*) FROM app.grievance_reopenings) AS total_reopenings,
                        (SELECT COUNT(*) FROM app.grievance_feedback_requests) AS total_feedback_requests,
                        (SELECT COUNT(*) FROM app.grievance_feedback fb LEFT JOIN app.grievance_resolutions r ON r.id = fb.resolution_id WHERE r.id IS NULL OR r.grievance_id <> fb.grievance_id OR r.resolution_cycle <> fb.resolution_cycle) AS orphan_feedback,
                        (SELECT COUNT(*) FROM app.grievance_reopenings ro LEFT JOIN app.grievance_feedback fb ON fb.id = ro.related_feedback_id WHERE fb.id IS NULL OR fb.grievance_id IS DISTINCT FROM ro.grievance_id OR fb.resolution_id IS DISTINCT FROM ro.resolution_id OR fb.citizen_id IS DISTINCT FROM ro.citizen_id OR fb.resolution_cycle IS DISTINCT FROM ro.resolution_cycle OR (ro.reopening_source = ''RESOLUTION_DISPUTE'' AND (fb.decision IS DISTINCT FROM ''DISPUTE'' OR fb.resulting_version IS DISTINCT FROM ro.resulting_version)) OR (ro.reopening_source = ''CLOSED_GRIEVANCE_REOPEN'' AND (fb.decision IS DISTINCT FROM ''CONFIRM'' OR fb.resulting_version IS NULL OR ro.resulting_version IS NULL OR fb.resulting_version >= ro.resulting_version))) AS invalid_reopenings,
                        (SELECT COUNT(*) FROM app.grievance_feedback fb JOIN app.grievances g ON g.id = fb.grievance_id WHERE g.citizen_id <> fb.citizen_id) AS cross_citizen_feedback,
                        (SELECT COUNT(*) FROM (SELECT resolution_id FROM app.grievance_feedback GROUP BY resolution_id HAVING COUNT(*) > 1) d1) AS duplicate_feedback,
                        (SELECT COUNT(*) FROM (SELECT resolution_id FROM app.grievance_reopenings GROUP BY resolution_id HAVING COUNT(*) > 1) d2) AS duplicate_reopenings,
                        (SELECT COUNT(*) FROM app.grievance_feedback_requests rq LEFT JOIN app.grievance_feedback fb ON fb.id = rq.result_reference WHERE rq.action_type IN (''CONFIRM_RESOLUTION'', ''DISPUTE_RESOLUTION'') AND fb.id IS NULL) AS missing_feedback_request_outcomes,
                        (SELECT COUNT(*) FROM app.grievance_feedback_requests rq LEFT JOIN app.grievance_reopenings ro ON ro.id = rq.result_reference WHERE rq.action_type = ''REOPEN_CLOSED_GRIEVANCE'' AND ro.id IS NULL) AS missing_reopening_request_outcomes,
                        (SELECT COUNT(*) FROM app.grievance_feedback_requests rq LEFT JOIN app.grievance_resolutions r ON r.id = rq.resolution_id LEFT JOIN app.grievance_feedback fb ON fb.id = rq.result_reference AND rq.action_type IN (''CONFIRM_RESOLUTION'', ''DISPUTE_RESOLUTION'') LEFT JOIN app.grievance_reopenings ro ON ro.id = rq.result_reference AND rq.action_type = ''REOPEN_CLOSED_GRIEVANCE'' WHERE r.id IS NULL OR r.grievance_id IS DISTINCT FROM rq.grievance_id OR (rq.action_type IN (''CONFIRM_RESOLUTION'', ''DISPUTE_RESOLUTION'') AND fb.id IS NOT NULL AND (fb.grievance_id IS DISTINCT FROM rq.grievance_id OR fb.resolution_id IS DISTINCT FROM rq.resolution_id OR fb.citizen_id IS DISTINCT FROM rq.actor_user_id OR fb.resolution_cycle IS DISTINCT FROM r.resolution_cycle)) OR (rq.action_type = ''REOPEN_CLOSED_GRIEVANCE'' AND ro.id IS NOT NULL AND (ro.grievance_id IS DISTINCT FROM rq.grievance_id OR ro.resolution_id IS DISTINCT FROM rq.resolution_id OR ro.citizen_id IS DISTINCT FROM rq.actor_user_id OR ro.resolution_cycle IS DISTINCT FROM r.resolution_cycle))) AS cross_scope_request_outcomes,
                        (SELECT COUNT(*) FROM app.grievance_feedback_requests rq LEFT JOIN app.grievance_feedback fb ON fb.id = rq.result_reference AND rq.action_type IN (''CONFIRM_RESOLUTION'', ''DISPUTE_RESOLUTION'') LEFT JOIN app.grievance_reopenings ro ON ro.id = rq.result_reference AND rq.action_type = ''REOPEN_CLOSED_GRIEVANCE'' WHERE (rq.action_type = ''CONFIRM_RESOLUTION'' AND fb.id IS NOT NULL AND (fb.decision IS DISTINCT FROM ''CONFIRM'' OR rq.previous_status IS DISTINCT FROM ''RESOLVED'' OR rq.resulting_status IS DISTINCT FROM ''CLOSED'' OR fb.previous_status IS DISTINCT FROM rq.previous_status OR fb.resulting_status IS DISTINCT FROM rq.resulting_status OR fb.resulting_version IS DISTINCT FROM rq.resulting_version)) OR (rq.action_type = ''DISPUTE_RESOLUTION'' AND fb.id IS NOT NULL AND (fb.decision IS DISTINCT FROM ''DISPUTE'' OR rq.previous_status IS DISTINCT FROM ''RESOLVED'' OR rq.resulting_status IS DISTINCT FROM ''REOPENED'' OR fb.previous_status IS DISTINCT FROM rq.previous_status OR fb.resulting_status IS DISTINCT FROM rq.resulting_status OR fb.resulting_version IS DISTINCT FROM rq.resulting_version)) OR (rq.action_type = ''REOPEN_CLOSED_GRIEVANCE'' AND ro.id IS NOT NULL AND (ro.reopening_source IS DISTINCT FROM ''CLOSED_GRIEVANCE_REOPEN'' OR rq.previous_status IS DISTINCT FROM ''CLOSED'' OR rq.resulting_status IS DISTINCT FROM ''REOPENED'' OR ro.previous_status IS DISTINCT FROM rq.previous_status OR ro.resulting_status IS DISTINCT FROM rq.resulting_status OR ro.resulting_version IS DISTINCT FROM rq.resulting_version))) AS mismatched_request_outcomes,
                        (SELECT COUNT(*) FROM app.grievance_feedback_requests rq LEFT JOIN app.grievance_resolutions r ON r.id = rq.resolution_id LEFT JOIN app.grievance_reopenings ro ON ro.related_feedback_id = rq.result_reference WHERE rq.action_type = ''DISPUTE_RESOLUTION'' AND (ro.id IS NULL OR ro.grievance_id IS DISTINCT FROM rq.grievance_id OR ro.resolution_id IS DISTINCT FROM rq.resolution_id OR ro.citizen_id IS DISTINCT FROM rq.actor_user_id OR r.id IS NULL OR ro.resolution_cycle IS DISTINCT FROM r.resolution_cycle OR ro.reopening_source IS DISTINCT FROM ''RESOLUTION_DISPUTE'' OR ro.previous_status IS DISTINCT FROM ''RESOLVED'' OR ro.resulting_status IS DISTINCT FROM ''REOPENED'' OR ro.resulting_version IS DISTINCT FROM rq.resulting_version)) AS dispute_requests_missing_reopening,
                        (SELECT COUNT(*) FROM app.grievance_feedback_requests rq JOIN app.grievance_reopenings ro ON ro.id = rq.result_reference LEFT JOIN app.grievance_resolutions r ON r.id = rq.resolution_id LEFT JOIN app.grievance_feedback fb ON fb.id = ro.related_feedback_id WHERE rq.action_type = ''REOPEN_CLOSED_GRIEVANCE'' AND (fb.id IS NULL OR fb.grievance_id IS DISTINCT FROM rq.grievance_id OR fb.resolution_id IS DISTINCT FROM rq.resolution_id OR fb.citizen_id IS DISTINCT FROM rq.actor_user_id OR r.id IS NULL OR fb.resolution_cycle IS DISTINCT FROM r.resolution_cycle OR fb.decision IS DISTINCT FROM ''CONFIRM'' OR fb.previous_status IS DISTINCT FROM ''RESOLVED'' OR fb.resulting_status IS DISTINCT FROM ''CLOSED'' OR fb.resulting_version IS NULL OR ro.resulting_version IS NULL OR fb.resulting_version >= ro.resulting_version)) AS reopen_requests_invalid_feedback,
                        (SELECT COUNT(*) FROM app.grievances g WHERE g.status IN (''RESOLVED'', ''CLOSED'') AND EXISTS (SELECT 1 FROM app.grievance_assignments a WHERE a.grievance_id = g.id AND a.is_active IS TRUE)) AS terminal_with_active_assignment,
                        (SELECT COUNT(*) FROM app.grievances g WHERE g.status = ''REOPENED'' AND EXISTS (SELECT 1 FROM app.grievance_assignments a WHERE a.grievance_id = g.id AND a.is_active IS TRUE)) AS reopened_with_active_assignment,
                        (SELECT COUNT(*) FROM app.grievances g WHERE g.sla_due_at <> g.submitted_at + (g.sla_days * interval ''24 hours'')) AS sla_violations',
                    false,
                    true,
                    ''
                )
            ELSE NULL
        END AS xdoc
    FROM tables_present AS tp
)
SELECT
    cx.all_present AS feedback_tables_present,
    (xpath('/row/total_feedback/text()', cx.xdoc))[1]::text::bigint AS total_feedback,
    (xpath('/row/total_reopenings/text()', cx.xdoc))[1]::text::bigint AS total_reopenings,
    (xpath('/row/total_feedback_requests/text()', cx.xdoc))[1]::text::bigint AS total_feedback_requests,
    (xpath('/row/orphan_feedback/text()', cx.xdoc))[1]::text::bigint AS orphan_feedback,
    (xpath('/row/invalid_reopenings/text()', cx.xdoc))[1]::text::bigint AS invalid_reopenings,
    (xpath('/row/cross_citizen_feedback/text()', cx.xdoc))[1]::text::bigint AS cross_citizen_feedback,
    (xpath('/row/duplicate_feedback/text()', cx.xdoc))[1]::text::bigint AS duplicate_feedback,
    (xpath('/row/duplicate_reopenings/text()', cx.xdoc))[1]::text::bigint AS duplicate_reopenings,
    (xpath('/row/missing_feedback_request_outcomes/text()', cx.xdoc))[1]::text::bigint AS missing_feedback_request_outcomes,
    (xpath('/row/missing_reopening_request_outcomes/text()', cx.xdoc))[1]::text::bigint AS missing_reopening_request_outcomes,
    (xpath('/row/cross_scope_request_outcomes/text()', cx.xdoc))[1]::text::bigint AS cross_scope_request_outcomes,
    (xpath('/row/mismatched_request_outcomes/text()', cx.xdoc))[1]::text::bigint AS mismatched_request_outcomes,
    (xpath('/row/dispute_requests_missing_reopening/text()', cx.xdoc))[1]::text::bigint AS dispute_requests_missing_reopening,
    (xpath('/row/reopen_requests_invalid_feedback/text()', cx.xdoc))[1]::text::bigint AS reopen_requests_invalid_feedback,
    (xpath('/row/terminal_with_active_assignment/text()', cx.xdoc))[1]::text::bigint AS terminal_with_active_assignment,
    (xpath('/row/reopened_with_active_assignment/text()', cx.xdoc))[1]::text::bigint AS reopened_with_active_assignment,
    (xpath('/row/sla_violations/text()', cx.xdoc))[1]::text::bigint AS sla_violations,
    (
        cx.all_present
        AND coalesce((xpath('/row/orphan_feedback/text()', cx.xdoc))[1]::text::bigint, 1) = 0
        AND coalesce((xpath('/row/invalid_reopenings/text()', cx.xdoc))[1]::text::bigint, 1) = 0
        AND coalesce((xpath('/row/cross_citizen_feedback/text()', cx.xdoc))[1]::text::bigint, 1) = 0
        AND coalesce((xpath('/row/duplicate_feedback/text()', cx.xdoc))[1]::text::bigint, 1) = 0
        AND coalesce((xpath('/row/duplicate_reopenings/text()', cx.xdoc))[1]::text::bigint, 1) = 0
        AND coalesce((xpath('/row/missing_feedback_request_outcomes/text()', cx.xdoc))[1]::text::bigint, 1) = 0
        AND coalesce((xpath('/row/missing_reopening_request_outcomes/text()', cx.xdoc))[1]::text::bigint, 1) = 0
        AND coalesce((xpath('/row/cross_scope_request_outcomes/text()', cx.xdoc))[1]::text::bigint, 1) = 0
        AND coalesce((xpath('/row/mismatched_request_outcomes/text()', cx.xdoc))[1]::text::bigint, 1) = 0
        AND coalesce((xpath('/row/dispute_requests_missing_reopening/text()', cx.xdoc))[1]::text::bigint, 1) = 0
        AND coalesce((xpath('/row/reopen_requests_invalid_feedback/text()', cx.xdoc))[1]::text::bigint, 1) = 0
        AND coalesce((xpath('/row/terminal_with_active_assignment/text()', cx.xdoc))[1]::text::bigint, 1) = 0
        AND coalesce((xpath('/row/reopened_with_active_assignment/text()', cx.xdoc))[1]::text::bigint, 1) = 0
        AND coalesce((xpath('/row/sla_violations/text()', cx.xdoc))[1]::text::bigint, 1) = 0
    ) AS phase_5c_feedback_integrity_ready
FROM counts_xml AS cx;

ROLLBACK;
