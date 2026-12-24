-- ============================================================
-- NYAY SAATHI
-- PHASE 5B — READ-ONLY GRIEVANCE WORKFLOW VERIFICATION
-- Compatible with PostgreSQL 17 and Supabase SQL Editor.
-- Executes strictly inside READ ONLY transaction and rolls back.
-- Uses pg_catalog.to_regclass() and query_to_xml safely; never emits
-- PII, raw grievance text, internal notes, tokens, or secret URLs.
-- ============================================================

BEGIN TRANSACTION READ ONLY;

-- 01. Migration prerequisites & Phase 5B workflow table preflight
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
        ('table', 'app.talukas'),
        ('table', 'app.profiles'),
        ('table', 'app.department_memberships'),
        ('table', 'app.grievances'),
        ('table', 'app.grievance_events'),
        ('table', 'app.grievance_assignments'),
        ('table', 'app.grievance_resolutions'),
        ('table', 'app.grievance_workflow_audit'),
        ('table', 'app.grievance_workflow_requests')
) AS req(object_kind, object_name)
ORDER BY req.object_kind, req.object_name;

-- 02. Workflow table identity and relation kind
SELECT
    req.table_name,
    c.oid IS NOT NULL AS exists_in_db,
    c.relkind AS relation_kind
FROM (
    VALUES
        ('grievance_assignments'),
        ('grievance_resolutions'),
        ('grievance_workflow_audit'),
        ('grievance_workflow_requests')
) AS req(table_name)
LEFT JOIN pg_catalog.pg_class AS c
  ON c.relname = req.table_name
 AND c.relnamespace = (SELECT oid FROM pg_catalog.pg_namespace WHERE nspname = 'app')
ORDER BY req.table_name;

-- 03. Exact column contracts (types, nullability, generated, defaults)
WITH expected_columns(table_name, column_name, expected_type, expected_notnull, expected_default_kind) AS (
    VALUES
        ('grievance_assignments', 'id', 'uuid', true, 'gen_random_uuid'),
        ('grievance_assignments', 'grievance_id', 'uuid', true, NULL),
        ('grievance_assignments', 'department_id', 'text', true, NULL),
        ('grievance_assignments', 'officer_membership_id', 'uuid', true, NULL),
        ('grievance_assignments', 'assigned_by_membership_id', 'uuid', true, NULL),
        ('grievance_assignments', 'officer_role_snapshot', 'text', true, 'officer_default'),
        ('grievance_assignments', 'assigned_by_role_snapshot', 'text', true, 'supervisor_default'),
        ('grievance_assignments', 'assigned_at', 'timestamp with time zone', true, 'now_default'),
        ('grievance_assignments', 'assignment_reason', 'character varying(500)', false, NULL),
        ('grievance_assignments', 'is_active', 'boolean', true, 'true_default'),
        ('grievance_assignments', 'ended_at', 'timestamp with time zone', false, NULL),
        ('grievance_assignments', 'ended_by_membership_id', 'uuid', false, NULL),
        ('grievance_assignments', 'end_reason', 'character varying(500)', false, NULL),
        ('grievance_assignments', 'created_at', 'timestamp with time zone', true, 'now_default'),
        ('grievance_assignments', 'updated_at', 'timestamp with time zone', true, 'now_default'),
        ('grievance_resolutions', 'id', 'uuid', true, 'gen_random_uuid'),
        ('grievance_resolutions', 'grievance_id', 'uuid', true, NULL),
        ('grievance_resolutions', 'assignment_id', 'uuid', true, NULL),
        ('grievance_resolutions', 'resolved_by_membership_id', 'uuid', true, NULL),
        ('grievance_resolutions', 'department_id', 'text', true, NULL),
        ('grievance_resolutions', 'resolution_cycle', 'integer', true, 'one_default'),
        ('grievance_resolutions', 'public_resolution_summary', 'text', true, NULL),
        ('grievance_resolutions', 'internal_resolution_notes', 'text', false, NULL),
        ('grievance_resolutions', 'resolved_at', 'timestamp with time zone', true, 'now_default'),
        ('grievance_resolutions', 'created_at', 'timestamp with time zone', true, 'now_default'),
        ('grievance_workflow_audit', 'id', 'uuid', true, 'gen_random_uuid'),
        ('grievance_workflow_audit', 'grievance_id', 'uuid', true, NULL),
        ('grievance_workflow_audit', 'assignment_id', 'uuid', false, NULL),
        ('grievance_workflow_audit', 'action_type', 'text', true, NULL),
        ('grievance_workflow_audit', 'previous_status', 'text', true, NULL),
        ('grievance_workflow_audit', 'new_status', 'text', true, NULL),
        ('grievance_workflow_audit', 'actor_membership_id', 'uuid', true, NULL),
        ('grievance_workflow_audit', 'actor_role_snapshot', 'text', true, NULL),
        ('grievance_workflow_audit', 'department_id', 'text', true, NULL),
        ('grievance_workflow_audit', 'target_officer_membership_id', 'uuid', false, NULL),
        ('grievance_workflow_audit', 'internal_reason', 'character varying(500)', false, NULL),
        ('grievance_workflow_audit', 'grievance_version', 'integer', true, NULL),
        ('grievance_workflow_audit', 'occurred_at', 'timestamp with time zone', true, 'now_default'),
        ('grievance_workflow_requests', 'id', 'uuid', true, 'gen_random_uuid'),
        ('grievance_workflow_requests', 'actor_user_id', 'uuid', true, NULL),
        ('grievance_workflow_requests', 'grievance_id', 'uuid', true, NULL),
        ('grievance_workflow_requests', 'action_type', 'text', true, NULL),
        ('grievance_workflow_requests', 'idempotency_key', 'uuid', true, NULL),
        ('grievance_workflow_requests', 'request_fingerprint', 'text', true, NULL),
        ('grievance_workflow_requests', 'resulting_version', 'integer', true, NULL),
        ('grievance_workflow_requests', 'result_status', 'text', true, NULL),
        ('grievance_workflow_requests', 'result_reference', 'uuid', false, NULL),
        ('grievance_workflow_requests', 'created_at', 'timestamp with time zone', true, 'now_default')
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
      AND c.relname IN ('grievance_assignments', 'grievance_resolutions', 'grievance_workflow_audit', 'grievance_workflow_requests')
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
            (ec.expected_default_kind IS NULL AND ac.default_expr IS NULL)
            OR (ec.expected_default_kind = 'gen_random_uuid' AND coalesce(ac.default_expr, '') IN ('gen_random_uuid()', 'pg_catalog.gen_random_uuid()'))
            OR (ec.expected_default_kind = 'now_default' AND coalesce(ac.default_expr, '') IN ('now()', 'pg_catalog.now()'))
            OR (ec.expected_default_kind = 'officer_default' AND replace(coalesce(ac.default_expr, ''), '::text', '') = '''OFFICER''')
            OR (ec.expected_default_kind = 'supervisor_default' AND replace(coalesce(ac.default_expr, ''), '::text', '') = '''SUPERVISOR''')
            OR (ec.expected_default_kind = 'true_default' AND coalesce(ac.default_expr, '') = 'true')
            OR (ec.expected_default_kind = 'one_default' AND coalesce(ac.default_expr, '') = '1')
        )
    ) AS contract_valid
FROM expected_columns AS ec
LEFT JOIN actual_columns AS ac
  ON ac.table_name = ec.table_name AND ac.column_name = ec.column_name
ORDER BY ec.table_name, ec.column_name;

-- 04. Foreign key RESTRICT integrity contract
WITH expected_fks(table_name, constraint_name, src_cols, dst_rel, dst_cols) AS (
    VALUES
        ('grievance_assignments', 'grievance_assignments_grievance_id_fkey', ARRAY['grievance_id'], 'app.grievances', ARRAY['id']),
        ('grievance_assignments', 'grievance_assignments_department_id_fkey', ARRAY['department_id'], 'app.department_directory', ARRAY['department_id']),
        ('grievance_assignments', 'grievance_assignments_officer_membership_id_fkey', ARRAY['officer_membership_id'], 'app.department_memberships', ARRAY['id']),
        ('grievance_assignments', 'grievance_assignments_assigned_by_membership_id_fkey', ARRAY['assigned_by_membership_id'], 'app.department_memberships', ARRAY['id']),
        ('grievance_assignments', 'grievance_assignments_ended_by_membership_id_fkey', ARRAY['ended_by_membership_id'], 'app.department_memberships', ARRAY['id']),
        ('grievance_resolutions', 'grievance_resolutions_grievance_id_fkey', ARRAY['grievance_id'], 'app.grievances', ARRAY['id']),
        ('grievance_resolutions', 'grievance_resolutions_assignment_id_fkey', ARRAY['assignment_id'], 'app.grievance_assignments', ARRAY['id']),
        ('grievance_resolutions', 'grievance_resolutions_resolved_by_membership_id_fkey', ARRAY['resolved_by_membership_id'], 'app.department_memberships', ARRAY['id']),
        ('grievance_resolutions', 'grievance_resolutions_department_id_fkey', ARRAY['department_id'], 'app.department_directory', ARRAY['department_id']),
        ('grievance_workflow_audit', 'grievance_workflow_audit_grievance_id_fkey', ARRAY['grievance_id'], 'app.grievances', ARRAY['id']),
        ('grievance_workflow_audit', 'grievance_workflow_audit_assignment_id_fkey', ARRAY['assignment_id'], 'app.grievance_assignments', ARRAY['id']),
        ('grievance_workflow_audit', 'grievance_workflow_audit_actor_membership_id_fkey', ARRAY['actor_membership_id'], 'app.department_memberships', ARRAY['id']),
        ('grievance_workflow_audit', 'grievance_workflow_audit_department_id_fkey', ARRAY['department_id'], 'app.department_directory', ARRAY['department_id']),
        ('grievance_workflow_audit', 'grievance_workflow_audit_target_officer_id_fkey', ARRAY['target_officer_membership_id'], 'app.department_memberships', ARRAY['id']),
        ('grievance_workflow_requests', 'grievance_workflow_requests_actor_user_id_fkey', ARRAY['actor_user_id'], 'app.profiles', ARRAY['id']),
        ('grievance_workflow_requests', 'grievance_workflow_requests_grievance_id_fkey', ARRAY['grievance_id'], 'app.grievances', ARRAY['id'])
)
SELECT
    ef.table_name,
    ef.constraint_name,
    con.oid IS NOT NULL AS present,
    con.convalidated AS validated,
    con.confdeltype::text AS delete_action,
    (
        con.oid IS NOT NULL
        AND con.contype = 'f'
        AND con.convalidated IS TRUE
        AND NOT con.condeferrable
        AND con.confdeltype = 'r'
        AND con.confupdtype = 'a'
        AND con.confrelid = pg_catalog.to_regclass(ef.dst_rel)
        AND ARRAY(
            SELECT a.attname::text FROM unnest(con.conkey) WITH ORDINALITY k(attnum, ord)
            JOIN pg_catalog.pg_attribute a ON a.attrelid = con.conrelid AND a.attnum = k.attnum
            ORDER BY k.ord
        ) = ef.src_cols
        AND ARRAY(
            SELECT a.attname::text FROM unnest(con.confkey) WITH ORDINALITY k(attnum, ord)
            JOIN pg_catalog.pg_attribute a ON a.attrelid = con.confrelid AND a.attnum = k.attnum
            ORDER BY k.ord
        ) = ef.dst_cols
    ) AS contract_valid
FROM expected_fks AS ef
LEFT JOIN pg_catalog.pg_class AS c
  ON c.relname = ef.table_name
 AND c.relnamespace = (SELECT oid FROM pg_catalog.pg_namespace WHERE nspname = 'app')
LEFT JOIN pg_catalog.pg_constraint AS con
  ON con.conrelid = c.oid AND con.conname = ef.constraint_name
ORDER BY ef.table_name, ef.constraint_name;

-- 05. Unique & partial unique / btree index contract
WITH expected_indexes(table_name, index_name, exp_unique, exp_cols, exp_dirs, exp_pred_pattern) AS (
    VALUES
        ('grievance_assignments', 'grievance_assignments_one_active_per_grievance_idx', true, ARRAY['grievance_id'], ARRAY['ASC'], '^\(?is_active IS TRUE\)?$'),
        ('grievance_assignments', 'grievance_assignments_officer_active_idx', false, ARRAY['officer_membership_id', 'assigned_at', 'id'], ARRAY['ASC', 'DESC', 'DESC'], '^\(?is_active IS TRUE\)?$'),
        ('grievance_assignments', 'grievance_assignments_grievance_history_idx', false, ARRAY['grievance_id', 'assigned_at', 'id'], ARRAY['ASC', 'ASC', 'ASC'], NULL),
        ('grievance_assignments', 'grievance_assignments_department_active_idx', false, ARRAY['department_id', 'assigned_at', 'id'], ARRAY['ASC', 'DESC', 'DESC'], '^\(?is_active IS TRUE\)?$'),
        ('grievance_resolutions', 'grievance_resolutions_assignment_key', true, ARRAY['assignment_id'], ARRAY['ASC'], NULL),
        ('grievance_resolutions', 'grievance_resolutions_grievance_cycle_key', true, ARRAY['grievance_id', 'resolution_cycle'], ARRAY['ASC', 'ASC'], NULL),
        ('grievance_resolutions', 'grievance_resolutions_grievance_resolved_idx', false, ARRAY['grievance_id', 'resolution_cycle', 'resolved_at'], ARRAY['ASC', 'DESC', 'DESC'], NULL),
        ('grievance_resolutions', 'grievance_resolutions_department_resolved_idx', false, ARRAY['department_id', 'resolved_at'], ARRAY['ASC', 'DESC'], NULL),
        ('grievance_workflow_audit', 'grievance_workflow_audit_grievance_idx', false, ARRAY['grievance_id', 'occurred_at', 'id'], ARRAY['ASC', 'ASC', 'ASC'], NULL),
        ('grievance_workflow_requests', 'grievance_workflow_requests_actor_action_key', true, ARRAY['actor_user_id', 'grievance_id', 'action_type', 'idempotency_key'], ARRAY['ASC', 'ASC', 'ASC', 'ASC'], NULL),
        ('grievance_workflow_requests', 'grievance_workflow_requests_lookup_idx', false, ARRAY['actor_user_id', 'grievance_id', 'action_type', 'created_at'], ARRAY['ASC', 'ASC', 'ASC', 'DESC'], NULL)
)
SELECT
    ei.table_name,
    ei.index_name,
    ic.oid IS NOT NULL AS present,
    (
        idx.indexrelid IS NOT NULL
        AND am.amname = 'btree'
        AND idx.indisunique IS NOT DISTINCT FROM ei.exp_unique
        AND idx.indnkeyatts = pg_catalog.cardinality(ei.exp_cols)
        AND idx.indisvalid IS TRUE
        AND idx.indisready IS TRUE
        AND ARRAY(
            SELECT a.attname::text
            FROM unnest(idx.indkey::smallint[]) WITH ORDINALITY k(attnum, ord)
            JOIN pg_catalog.pg_attribute a ON a.attrelid = idx.indrelid AND a.attnum = k.attnum
            ORDER BY k.ord
        ) = ei.exp_cols
        AND ARRAY(
            SELECT CASE WHEN (opt & 1) <> 0 THEN 'DESC' ELSE 'ASC' END
            FROM unnest(idx.indoption::smallint[]) WITH ORDINALITY o(opt, ord)
            ORDER BY o.ord
        ) = ei.exp_dirs
        AND (
            (ei.exp_pred_pattern IS NULL AND pg_catalog.pg_get_expr(idx.indpred, idx.indrelid) IS NULL)
            OR (
                ei.exp_pred_pattern IS NOT NULL
                AND regexp_replace(coalesce(pg_catalog.pg_get_expr(idx.indpred, idx.indrelid), ''), '\s+', ' ', 'g') ~ ei.exp_pred_pattern
            )
        )
    ) AS contract_valid
FROM expected_indexes AS ei
LEFT JOIN pg_catalog.pg_class AS c
  ON c.relname = ei.table_name
 AND c.relnamespace = (SELECT oid FROM pg_catalog.pg_namespace WHERE nspname = 'app')
LEFT JOIN pg_catalog.pg_class AS ic
  ON ic.relname = ei.index_name
 AND ic.relnamespace = c.relnamespace
LEFT JOIN pg_catalog.pg_index AS idx
  ON idx.indexrelid = ic.oid AND idx.indrelid = c.oid
LEFT JOIN pg_catalog.pg_am AS am
  ON am.oid = ic.relam
ORDER BY ei.table_name, ei.index_name;

-- 06. Semantic CHECK constraints (anti-tautology & exact canonical PG 17 expressions)
WITH expected_checks(table_name, constraint_name, pattern) AS (
    VALUES
        ('grievance_assignments', 'grievance_assignments_officer_role_snapshot_check', '^\(?(?:officer_role_snapshot = ''OFFICER''::text|officer_role_snapshot = ANY \(ARRAY\[''OFFICER''::text\]\))\)?$'),
        ('grievance_assignments', 'grievance_assignments_assigned_by_role_snapshot_check', '^\(?(?:assigned_by_role_snapshot = ''SUPERVISOR''::text|assigned_by_role_snapshot = ANY \(ARRAY\[''SUPERVISOR''::text\]\))\)?$'),
        ('grievance_assignments', 'grievance_assignments_distinct_memberships_check', '^\(?officer_membership_id <> assigned_by_membership_id\)?$'),
        ('grievance_assignments', 'grievance_assignments_assigned_at_finite_check', '^\(?(?:pg_catalog\.)?isfinite\(assigned_at\)\)?$'),
        ('grievance_assignments', 'grievance_assignments_reason_check', '^\(?\(?assignment_reason IS NULL\)? OR \(?\(?\(?char_length\(btrim\(\(assignment_reason\)::text\)\) >= 1\)? AND \(?char_length\(btrim\(\(assignment_reason\)::text\)\) <= 500\)?\)? AND \(?\(assignment_reason\)::text = btrim\(\(assignment_reason\)::text\)\)?\)?\)?$'),
        ('grievance_assignments', 'grievance_assignments_end_reason_check', '^\(?\(?end_reason IS NULL\)? OR \(?\(?\(?char_length\(btrim\(\(end_reason\)::text\)\) >= 1\)? AND \(?char_length\(btrim\(\(end_reason\)::text\)\) <= 500\)?\)? AND \(?\(end_reason\)::text = btrim\(\(end_reason\)::text\)\)?\)?\)?$'),
        ('grievance_assignments', 'grievance_assignments_lifecycle_consistency_check', '^\(?\(?\(?is_active IS TRUE\)? AND \(?ended_at IS NULL\)? AND \(?ended_by_membership_id IS NULL\)? AND \(?end_reason IS NULL\)?\)? OR \(?\(?is_active IS FALSE\)? AND \(?ended_at IS NOT NULL\)? AND \(?(?:pg_catalog\.)?isfinite\(ended_at\)\)? AND \(?ended_at >= assigned_at\)? AND \(?ended_by_membership_id IS NOT NULL\)? AND \(?end_reason IS NOT NULL\)?\)?\)?$'),
        ('grievance_resolutions', 'grievance_resolutions_cycle_check', '^\(?resolution_cycle >= 1\)?$'),
        ('grievance_resolutions', 'grievance_resolutions_public_summary_check', '^\(?\(?\(?char_length\(btrim\(public_resolution_summary\)\) >= 20\)? AND \(?char_length\(btrim\(public_resolution_summary\)\) <= 2000\)?\)? AND \(?public_resolution_summary = btrim\(public_resolution_summary\)\)?\)?$'),
        ('grievance_resolutions', 'grievance_resolutions_internal_notes_check', '^\(?\(?internal_resolution_notes IS NULL\)? OR \(?\(?\(?char_length\(btrim\(internal_resolution_notes\)\) >= 1\)? AND \(?char_length\(btrim\(internal_resolution_notes\)\) <= 2000\)?\)? AND \(?internal_resolution_notes = btrim\(internal_resolution_notes\)\)?\)?\)?$'),
        ('grievance_resolutions', 'grievance_resolutions_resolved_at_finite_check', '^\(?(?:pg_catalog\.)?isfinite\(resolved_at\)\)?$'),
        ('grievance_workflow_audit', 'grievance_workflow_audit_action_type_check', '^\(?action_type = ANY \(ARRAY\[''ASSIGN''::text, ''REASSIGN''::text, ''START_WORK''::text, ''RESOLVE''::text\]\)\)?$'),
        ('grievance_workflow_audit', 'grievance_workflow_audit_previous_status_check', '^\(?previous_status = ANY \(ARRAY\[''SUBMITTED''::text, ''ASSIGNED''::text, ''IN_PROGRESS''::text, ''RESOLVED''::text, ''CLOSED''::text, ''REOPENED''::text\]\)\)?$'),
        ('grievance_workflow_audit', 'grievance_workflow_audit_new_status_check', '^\(?new_status = ANY \(ARRAY\[''SUBMITTED''::text, ''ASSIGNED''::text, ''IN_PROGRESS''::text, ''RESOLVED''::text, ''CLOSED''::text, ''REOPENED''::text\]\)\)?$'),
        ('grievance_workflow_audit', 'grievance_workflow_audit_actor_role_check', '^\(?actor_role_snapshot = ANY \(ARRAY\[''OFFICER''::text, ''SUPERVISOR''::text\]\)\)?$'),
        ('grievance_workflow_audit', 'grievance_workflow_audit_internal_reason_check', '^\(?\(?internal_reason IS NULL\)? OR \(?\(?\(?char_length\(btrim\(\(internal_reason\)::text\)\) >= 1\)? AND \(?char_length\(btrim\(\(internal_reason\)::text\)\) <= 500\)?\)? AND \(?\(internal_reason\)::text = btrim\(\(internal_reason\)::text\)\)?\)?\)?$'),
        ('grievance_workflow_audit', 'grievance_workflow_audit_version_check', '^\(?grievance_version >= 2\)?$'),
        ('grievance_workflow_audit', 'grievance_workflow_audit_occurred_at_finite_check', '^\(?(?:pg_catalog\.)?isfinite\(occurred_at\)\)?$'),
        ('grievance_workflow_requests', 'grievance_workflow_requests_action_type_check', '^\(?action_type = ANY \(ARRAY\[''ASSIGN''::text, ''REASSIGN''::text, ''START_WORK''::text, ''RESOLVE''::text\]\)\)?$'),
        ('grievance_workflow_requests', 'grievance_workflow_requests_fingerprint_check', '^\(?request_fingerprint ~ ''\^\[0-9a-f\]\{64\}\$''::text\)?$'),
        ('grievance_workflow_requests', 'grievance_workflow_requests_version_check', '^\(?resulting_version >= 2\)?$'),
        ('grievance_workflow_requests', 'grievance_workflow_requests_result_status_check', '^\(?result_status = ANY \(ARRAY\[''ASSIGNED''::text, ''IN_PROGRESS''::text, ''RESOLVED''::text\]\)\)?$')
)
SELECT
    ec.table_name,
    ec.constraint_name,
    con.oid IS NOT NULL AS present,
    con.convalidated AS validated,
    (
        con.oid IS NOT NULL
        AND con.contype = 'c'
        AND con.convalidated IS TRUE
        AND regexp_replace(pg_catalog.pg_get_expr(con.conbin, con.conrelid), '\s+', ' ', 'g') !~* '(^|\W)or\s+true\M'
        AND regexp_replace(pg_catalog.pg_get_expr(con.conbin, con.conrelid), '\s+', ' ', 'g') NOT IN ('true', '(true)')
        AND regexp_replace(pg_catalog.pg_get_expr(con.conbin, con.conrelid), '\s+', ' ', 'g') ~ ec.pattern
    ) AS contract_valid
FROM expected_checks AS ec
LEFT JOIN pg_catalog.pg_class AS c
  ON c.relname = ec.table_name
 AND c.relnamespace = (SELECT oid FROM pg_catalog.pg_namespace WHERE nspname = 'app')
LEFT JOIN pg_catalog.pg_constraint AS con
  ON con.conrelid = c.oid AND con.conname = ec.constraint_name
ORDER BY ec.table_name, ec.constraint_name;

-- 07. Workflow triggers and SECURITY INVOKER functions
WITH expected_triggers(table_name, trig_name, exp_tgtype, exp_fn) AS (
    VALUES
        ('grievance_assignments', 'grievance_assignments_set_updated_at', 19, 'set_grievance_workflow_updated_at'),
        ('grievance_assignments', 'grievance_assignments_enforce_integrity', 23, 'enforce_grievance_assignment_integrity'),
        ('grievance_assignments', 'grievance_assignments_preserve_history_row', 11, 'prevent_grievance_workflow_history_mutation'),
        ('grievance_assignments', 'grievance_assignments_preserve_history_truncate', 34, 'prevent_grievance_workflow_history_mutation'),
        ('grievance_resolutions', 'grievance_resolutions_enforce_integrity', 7, 'enforce_grievance_resolution_integrity'),
        ('grievance_resolutions', 'grievance_resolutions_append_only_row', 27, 'prevent_grievance_workflow_history_mutation'),
        ('grievance_resolutions', 'grievance_resolutions_append_only_truncate', 34, 'prevent_grievance_workflow_history_mutation'),
        ('grievance_workflow_audit', 'grievance_workflow_audit_append_only_row', 27, 'prevent_grievance_workflow_history_mutation'),
        ('grievance_workflow_audit', 'grievance_workflow_audit_append_only_truncate', 34, 'prevent_grievance_workflow_history_mutation'),
        ('grievance_workflow_requests', 'grievance_workflow_requests_append_only_row', 27, 'prevent_grievance_workflow_history_mutation'),
        ('grievance_workflow_requests', 'grievance_workflow_requests_append_only_truncate', 34, 'prevent_grievance_workflow_history_mutation')
)
SELECT
    et.table_name,
    et.trig_name,
    t.oid IS NOT NULL AS present,
    (
        t.oid IS NOT NULL
        AND t.tgenabled IN ('O', 'A')
        AND t.tgtype = et.exp_tgtype
        AND pg_catalog.cardinality(t.tgattr) = 0
        AND t.tgqual IS NULL
        AND coalesce(octet_length(t.tgargs), 0) = 0
        AND p.proname IS NOT DISTINCT FROM et.exp_fn
    ) AS contract_valid
FROM expected_triggers AS et
LEFT JOIN pg_catalog.pg_class AS c
  ON c.relname = et.table_name
 AND c.relnamespace = (SELECT oid FROM pg_catalog.pg_namespace WHERE nspname = 'app')
LEFT JOIN pg_catalog.pg_trigger AS t
  ON t.tgrelid = c.oid AND t.tgname = et.trig_name AND NOT t.tgisinternal
LEFT JOIN pg_catalog.pg_proc AS p
  ON p.oid = t.tgfoid AND p.pronamespace = c.relnamespace
ORDER BY et.table_name, et.trig_name;

SELECT
    ef.fn_name,
    p.oid IS NOT NULL AS present,
    p.prosecdef AS is_security_definer,
    p.proconfig,
    (
        p.oid IS NOT NULL
        AND (p.prosecdef IS NOT TRUE)
        AND p.pronargs = 0
        AND rt.typname = 'trigger'
        AND l.lanname = 'plpgsql'
        AND ARRAY(SELECT replace(cfg, ' ', '') FROM unnest(coalesce(p.proconfig, ARRAY[]::text[])) AS cfg) = ARRAY['search_path=""']::text[]
        AND p.proacl IS NOT NULL
        AND NOT EXISTS (
            SELECT 1 FROM pg_catalog.aclexplode(p.proacl) ax
            WHERE ax.grantee = 0 AND ax.privilege_type = 'EXECUTE'
        )
        AND NOT EXISTS (
            SELECT 1 FROM pg_catalog.pg_roles pr
            WHERE pr.rolname IN ('anon', 'authenticated')
              AND pg_catalog.has_function_privilege(pr.rolname, p.oid, 'EXECUTE')
        )
    ) AS contract_valid
FROM (
    VALUES
        ('set_grievance_workflow_updated_at'),
        ('enforce_grievance_assignment_integrity'),
        ('enforce_grievance_resolution_integrity'),
        ('prevent_grievance_workflow_history_mutation')
) AS ef(fn_name)
LEFT JOIN pg_catalog.pg_proc AS p
  ON p.proname = ef.fn_name
 AND p.pronamespace = (SELECT oid FROM pg_catalog.pg_namespace WHERE nspname = 'app')
LEFT JOIN pg_catalog.pg_type AS rt ON rt.oid = p.prorettype
LEFT JOIN pg_catalog.pg_language AS l ON l.oid = p.prolang
ORDER BY ef.fn_name;

-- 08. RLS and client/PUBLIC table & column privilege isolation
SELECT
    tt.table_name,
    c.relrowsecurity AS rls_enabled,
    (
        SELECT COUNT(*) FROM pg_catalog.pg_policies pol
        WHERE pol.schemaname = 'app' AND pol.tablename = tt.table_name
    ) AS policy_count,
    (
        SELECT COUNT(*)
        FROM pg_catalog.pg_roles pr
        CROSS JOIN (
            VALUES ('SELECT'), ('INSERT'), ('UPDATE'), ('DELETE'),
                   ('TRUNCATE'), ('REFERENCES'), ('TRIGGER'), ('MAINTAIN')
        ) AS priv(p)
        WHERE pr.rolname IN ('anon', 'authenticated')
          AND c.oid IS NOT NULL
          AND (priv.p <> 'MAINTAIN' OR pg_catalog.current_setting('server_version_num')::integer >= 170000)
          AND pg_catalog.has_table_privilege(pr.rolname, c.oid, priv.p)
    ) AS client_table_privileges,
    (
        SELECT COUNT(*)
        FROM pg_catalog.pg_roles pr
        CROSS JOIN (VALUES ('SELECT'), ('INSERT'), ('UPDATE'), ('REFERENCES')) AS priv(p)
        WHERE pr.rolname IN ('anon', 'authenticated')
          AND c.oid IS NOT NULL
          AND pg_catalog.has_any_column_privilege(pr.rolname, c.oid, priv.p)
    ) AS client_column_privileges,
    coalesce((
        SELECT COUNT(*) FROM information_schema.role_table_grants rtg
        WHERE rtg.table_schema = 'app' AND rtg.table_name = tt.table_name AND rtg.grantee = 'PUBLIC'
    ), 0) AS public_table_grants
FROM (
    VALUES
        ('grievance_assignments'),
        ('grievance_resolutions'),
        ('grievance_workflow_audit'),
        ('grievance_workflow_requests')
) AS tt(table_name)
LEFT JOIN pg_catalog.pg_class AS c
  ON c.relname = tt.table_name
 AND c.relnamespace = (SELECT oid FROM pg_catalog.pg_namespace WHERE nspname = 'app')
ORDER BY tt.table_name;

-- 09. Consolidated Phase 5B schema and security readiness
WITH table_check AS (
    SELECT
        pg_catalog.to_regclass('app.grievance_assignments') AS assign_oid,
        pg_catalog.to_regclass('app.grievance_resolutions') AS res_oid,
        pg_catalog.to_regclass('app.grievance_workflow_audit') AS audit_oid,
        pg_catalog.to_regclass('app.grievance_workflow_requests') AS req_oid
),
col_check AS (
    WITH expected_columns(table_name, column_name, expected_type, expected_notnull, expected_default_kind) AS (
        VALUES
            ('grievance_assignments', 'id', 'uuid', true, 'gen_random_uuid'),
            ('grievance_assignments', 'grievance_id', 'uuid', true, NULL),
            ('grievance_assignments', 'department_id', 'text', true, NULL),
            ('grievance_assignments', 'officer_membership_id', 'uuid', true, NULL),
            ('grievance_assignments', 'assigned_by_membership_id', 'uuid', true, NULL),
            ('grievance_assignments', 'officer_role_snapshot', 'text', true, 'officer_default'),
            ('grievance_assignments', 'assigned_by_role_snapshot', 'text', true, 'supervisor_default'),
            ('grievance_assignments', 'assigned_at', 'timestamp with time zone', true, 'now_default'),
            ('grievance_assignments', 'assignment_reason', 'character varying(500)', false, NULL),
            ('grievance_assignments', 'is_active', 'boolean', true, 'true_default'),
            ('grievance_assignments', 'ended_at', 'timestamp with time zone', false, NULL),
            ('grievance_assignments', 'ended_by_membership_id', 'uuid', false, NULL),
            ('grievance_assignments', 'end_reason', 'character varying(500)', false, NULL),
            ('grievance_assignments', 'created_at', 'timestamp with time zone', true, 'now_default'),
            ('grievance_assignments', 'updated_at', 'timestamp with time zone', true, 'now_default'),
            ('grievance_resolutions', 'id', 'uuid', true, 'gen_random_uuid'),
            ('grievance_resolutions', 'grievance_id', 'uuid', true, NULL),
            ('grievance_resolutions', 'assignment_id', 'uuid', true, NULL),
            ('grievance_resolutions', 'resolved_by_membership_id', 'uuid', true, NULL),
            ('grievance_resolutions', 'department_id', 'text', true, NULL),
            ('grievance_resolutions', 'resolution_cycle', 'integer', true, 'one_default'),
            ('grievance_resolutions', 'public_resolution_summary', 'text', true, NULL),
            ('grievance_resolutions', 'internal_resolution_notes', 'text', false, NULL),
            ('grievance_resolutions', 'resolved_at', 'timestamp with time zone', true, 'now_default'),
            ('grievance_resolutions', 'created_at', 'timestamp with time zone', true, 'now_default'),
            ('grievance_workflow_audit', 'id', 'uuid', true, 'gen_random_uuid'),
            ('grievance_workflow_audit', 'grievance_id', 'uuid', true, NULL),
            ('grievance_workflow_audit', 'assignment_id', 'uuid', false, NULL),
            ('grievance_workflow_audit', 'action_type', 'text', true, NULL),
            ('grievance_workflow_audit', 'previous_status', 'text', true, NULL),
            ('grievance_workflow_audit', 'new_status', 'text', true, NULL),
            ('grievance_workflow_audit', 'actor_membership_id', 'uuid', true, NULL),
            ('grievance_workflow_audit', 'actor_role_snapshot', 'text', true, NULL),
            ('grievance_workflow_audit', 'department_id', 'text', true, NULL),
            ('grievance_workflow_audit', 'target_officer_membership_id', 'uuid', false, NULL),
            ('grievance_workflow_audit', 'internal_reason', 'character varying(500)', false, NULL),
            ('grievance_workflow_audit', 'grievance_version', 'integer', true, NULL),
            ('grievance_workflow_audit', 'occurred_at', 'timestamp with time zone', true, 'now_default'),
            ('grievance_workflow_requests', 'id', 'uuid', true, 'gen_random_uuid'),
            ('grievance_workflow_requests', 'actor_user_id', 'uuid', true, NULL),
            ('grievance_workflow_requests', 'grievance_id', 'uuid', true, NULL),
            ('grievance_workflow_requests', 'action_type', 'text', true, NULL),
            ('grievance_workflow_requests', 'idempotency_key', 'uuid', true, NULL),
            ('grievance_workflow_requests', 'request_fingerprint', 'text', true, NULL),
            ('grievance_workflow_requests', 'resulting_version', 'integer', true, NULL),
            ('grievance_workflow_requests', 'result_status', 'text', true, NULL),
            ('grievance_workflow_requests', 'result_reference', 'uuid', false, NULL),
            ('grievance_workflow_requests', 'created_at', 'timestamp with time zone', true, 'now_default')
    )
    SELECT COUNT(*) FILTER (WHERE NOT (
        a.attname IS NOT NULL
        AND pg_catalog.format_type(a.atttypid, a.atttypmod) IS NOT DISTINCT FROM ec.expected_type
        AND a.attnotnull IS NOT DISTINCT FROM ec.expected_notnull
        AND coalesce(a.attgenerated::text, '') = ''
        AND (
            (ec.expected_default_kind IS NULL AND pg_catalog.pg_get_expr(ad.adbin, ad.adrelid) IS NULL)
            OR (ec.expected_default_kind = 'gen_random_uuid' AND coalesce(pg_catalog.pg_get_expr(ad.adbin, ad.adrelid), '') IN ('gen_random_uuid()', 'pg_catalog.gen_random_uuid()'))
            OR (ec.expected_default_kind = 'now_default' AND coalesce(pg_catalog.pg_get_expr(ad.adbin, ad.adrelid), '') IN ('now()', 'pg_catalog.now()'))
            OR (ec.expected_default_kind = 'officer_default' AND replace(coalesce(pg_catalog.pg_get_expr(ad.adbin, ad.adrelid), ''), '::text', '') = '''OFFICER''')
            OR (ec.expected_default_kind = 'supervisor_default' AND replace(coalesce(pg_catalog.pg_get_expr(ad.adbin, ad.adrelid), ''), '::text', '') = '''SUPERVISOR''')
            OR (ec.expected_default_kind = 'true_default' AND coalesce(pg_catalog.pg_get_expr(ad.adbin, ad.adrelid), '') = 'true')
            OR (ec.expected_default_kind = 'one_default' AND coalesce(pg_catalog.pg_get_expr(ad.adbin, ad.adrelid), '') = '1')
        )
    )) AS bad_columns
    FROM expected_columns ec
    LEFT JOIN pg_catalog.pg_class c ON c.relname = ec.table_name AND c.relnamespace = (SELECT oid FROM pg_catalog.pg_namespace WHERE nspname = 'app')
    LEFT JOIN pg_catalog.pg_attribute a ON a.attrelid = c.oid AND a.attname = ec.column_name AND a.attnum > 0 AND NOT a.attisdropped
    LEFT JOIN pg_catalog.pg_attrdef ad ON ad.adrelid = a.attrelid AND ad.adnum = a.attnum
),
fk_check AS (
    SELECT COUNT(*) AS valid_fks
    FROM (
        VALUES
            ('grievance_assignments', 'grievance_assignments_grievance_id_fkey', 'r', 'a', ARRAY['grievance_id'], 'app.grievances', ARRAY['id']),
            ('grievance_assignments', 'grievance_assignments_department_id_fkey', 'r', 'a', ARRAY['department_id'], 'app.department_directory', ARRAY['department_id']),
            ('grievance_assignments', 'grievance_assignments_officer_membership_id_fkey', 'r', 'a', ARRAY['officer_membership_id'], 'app.department_memberships', ARRAY['id']),
            ('grievance_assignments', 'grievance_assignments_assigned_by_membership_id_fkey', 'r', 'a', ARRAY['assigned_by_membership_id'], 'app.department_memberships', ARRAY['id']),
            ('grievance_assignments', 'grievance_assignments_ended_by_membership_id_fkey', 'r', 'a', ARRAY['ended_by_membership_id'], 'app.department_memberships', ARRAY['id']),
            ('grievance_resolutions', 'grievance_resolutions_grievance_id_fkey', 'r', 'a', ARRAY['grievance_id'], 'app.grievances', ARRAY['id']),
            ('grievance_resolutions', 'grievance_resolutions_assignment_id_fkey', 'r', 'a', ARRAY['assignment_id'], 'app.grievance_assignments', ARRAY['id']),
            ('grievance_resolutions', 'grievance_resolutions_resolved_by_membership_id_fkey', 'r', 'a', ARRAY['resolved_by_membership_id'], 'app.department_memberships', ARRAY['id']),
            ('grievance_resolutions', 'grievance_resolutions_department_id_fkey', 'r', 'a', ARRAY['department_id'], 'app.department_directory', ARRAY['department_id']),
            ('grievance_workflow_audit', 'grievance_workflow_audit_grievance_id_fkey', 'r', 'a', ARRAY['grievance_id'], 'app.grievances', ARRAY['id']),
            ('grievance_workflow_audit', 'grievance_workflow_audit_assignment_id_fkey', 'r', 'a', ARRAY['assignment_id'], 'app.grievance_assignments', ARRAY['id']),
            ('grievance_workflow_audit', 'grievance_workflow_audit_actor_membership_id_fkey', 'r', 'a', ARRAY['actor_membership_id'], 'app.department_memberships', ARRAY['id']),
            ('grievance_workflow_audit', 'grievance_workflow_audit_department_id_fkey', 'r', 'a', ARRAY['department_id'], 'app.department_directory', ARRAY['department_id']),
            ('grievance_workflow_audit', 'grievance_workflow_audit_target_officer_id_fkey', 'r', 'a', ARRAY['target_officer_membership_id'], 'app.department_memberships', ARRAY['id']),
            ('grievance_workflow_requests', 'grievance_workflow_requests_actor_user_id_fkey', 'r', 'a', ARRAY['actor_user_id'], 'app.profiles', ARRAY['id']),
            ('grievance_workflow_requests', 'grievance_workflow_requests_grievance_id_fkey', 'r', 'a', ARRAY['grievance_id'], 'app.grievances', ARRAY['id'])
    ) AS ef(tbl, cname, deltype, updtype, src_cols, dst_rel, dst_cols)
    JOIN pg_catalog.pg_class c ON c.relname = ef.tbl AND c.relnamespace = (SELECT oid FROM pg_catalog.pg_namespace WHERE nspname = 'app')
    JOIN pg_catalog.pg_constraint con ON con.conrelid = c.oid AND con.conname = ef.cname AND con.contype = 'f'
    WHERE con.convalidated IS TRUE AND NOT con.condeferrable AND con.confdeltype = ef.deltype AND con.confupdtype = ef.updtype
      AND con.confrelid = pg_catalog.to_regclass(ef.dst_rel)
      AND ARRAY(SELECT a.attname::text FROM unnest(con.conkey) WITH ORDINALITY k(attnum, ord) JOIN pg_catalog.pg_attribute a ON a.attrelid = con.conrelid AND a.attnum = k.attnum ORDER BY k.ord) = ef.src_cols
      AND ARRAY(SELECT a.attname::text FROM unnest(con.confkey) WITH ORDINALITY k(attnum, ord) JOIN pg_catalog.pg_attribute a ON a.attrelid = con.confrelid AND a.attnum = k.attnum ORDER BY k.ord) = ef.dst_cols
),
index_check AS (
    SELECT COUNT(*) AS valid_indexes
    FROM (
        VALUES
            ('grievance_assignments', 'grievance_assignments_one_active_per_grievance_idx', true, ARRAY['grievance_id'], ARRAY['ASC'], '^\(?is_active IS TRUE\)?$'),
            ('grievance_assignments', 'grievance_assignments_officer_active_idx', false, ARRAY['officer_membership_id', 'assigned_at', 'id'], ARRAY['ASC', 'DESC', 'DESC'], '^\(?is_active IS TRUE\)?$'),
            ('grievance_assignments', 'grievance_assignments_grievance_history_idx', false, ARRAY['grievance_id', 'assigned_at', 'id'], ARRAY['ASC', 'ASC', 'ASC'], NULL),
            ('grievance_assignments', 'grievance_assignments_department_active_idx', false, ARRAY['department_id', 'assigned_at', 'id'], ARRAY['ASC', 'DESC', 'DESC'], '^\(?is_active IS TRUE\)?$'),
            ('grievance_resolutions', 'grievance_resolutions_assignment_key', true, ARRAY['assignment_id'], ARRAY['ASC'], NULL),
            ('grievance_resolutions', 'grievance_resolutions_grievance_cycle_key', true, ARRAY['grievance_id', 'resolution_cycle'], ARRAY['ASC', 'ASC'], NULL),
            ('grievance_resolutions', 'grievance_resolutions_grievance_resolved_idx', false, ARRAY['grievance_id', 'resolution_cycle', 'resolved_at'], ARRAY['ASC', 'DESC', 'DESC'], NULL),
            ('grievance_resolutions', 'grievance_resolutions_department_resolved_idx', false, ARRAY['department_id', 'resolved_at'], ARRAY['ASC', 'DESC'], NULL),
            ('grievance_workflow_audit', 'grievance_workflow_audit_grievance_idx', false, ARRAY['grievance_id', 'occurred_at', 'id'], ARRAY['ASC', 'ASC', 'ASC'], NULL),
            ('grievance_workflow_requests', 'grievance_workflow_requests_actor_action_key', true, ARRAY['actor_user_id', 'grievance_id', 'action_type', 'idempotency_key'], ARRAY['ASC', 'ASC', 'ASC', 'ASC'], NULL),
            ('grievance_workflow_requests', 'grievance_workflow_requests_lookup_idx', false, ARRAY['actor_user_id', 'grievance_id', 'action_type', 'created_at'], ARRAY['ASC', 'ASC', 'ASC', 'DESC'], NULL)
    ) AS ei(tbl, iname, exp_unique, exp_cols, exp_dirs, exp_pred_pattern)
    JOIN pg_catalog.pg_class c ON c.relname = ei.tbl AND c.relnamespace = (SELECT oid FROM pg_catalog.pg_namespace WHERE nspname = 'app')
    JOIN pg_catalog.pg_class ic ON ic.relname = ei.iname AND ic.relnamespace = c.relnamespace
    JOIN pg_catalog.pg_index idx ON idx.indexrelid = ic.oid AND idx.indrelid = c.oid
    JOIN pg_catalog.pg_am am ON am.oid = ic.relam
    WHERE am.amname = 'btree'
      AND idx.indisunique IS NOT DISTINCT FROM ei.exp_unique
      AND idx.indnkeyatts = pg_catalog.cardinality(ei.exp_cols)
      AND idx.indisvalid IS TRUE AND idx.indisready IS TRUE
      AND ARRAY(SELECT a.attname::text FROM unnest(idx.indkey::smallint[]) WITH ORDINALITY k(attnum, ord) JOIN pg_catalog.pg_attribute a ON a.attrelid = idx.indrelid AND a.attnum = k.attnum ORDER BY k.ord) = ei.exp_cols
      AND ARRAY(SELECT CASE WHEN (opt & 1) <> 0 THEN 'DESC' ELSE 'ASC' END FROM unnest(idx.indoption::smallint[]) WITH ORDINALITY o(opt, ord) ORDER BY o.ord) = ei.exp_dirs
      AND ((ei.exp_pred_pattern IS NULL AND pg_catalog.pg_get_expr(idx.indpred, idx.indrelid) IS NULL)
           OR (ei.exp_pred_pattern IS NOT NULL AND regexp_replace(coalesce(pg_catalog.pg_get_expr(idx.indpred, idx.indrelid), ''), '\s+', ' ', 'g') ~ ei.exp_pred_pattern))
),
chk_check AS (
    SELECT COUNT(*) AS valid_checks
    FROM (
        VALUES
            ('grievance_assignments', 'grievance_assignments_officer_role_snapshot_check', '^\(?(?:officer_role_snapshot = ''OFFICER''::text|officer_role_snapshot = ANY \(ARRAY\[''OFFICER''::text\]\))\)?$'),
            ('grievance_assignments', 'grievance_assignments_assigned_by_role_snapshot_check', '^\(?(?:assigned_by_role_snapshot = ''SUPERVISOR''::text|assigned_by_role_snapshot = ANY \(ARRAY\[''SUPERVISOR''::text\]\))\)?$'),
            ('grievance_assignments', 'grievance_assignments_distinct_memberships_check', '^\(?officer_membership_id <> assigned_by_membership_id\)?$'),
            ('grievance_assignments', 'grievance_assignments_assigned_at_finite_check', '^\(?(?:pg_catalog\.)?isfinite\(assigned_at\)\)?$'),
            ('grievance_assignments', 'grievance_assignments_reason_check', '^\(?\(?assignment_reason IS NULL\)? OR \(?\(?\(?char_length\(btrim\(\(assignment_reason\)::text\)\) >= 1\)? AND \(?char_length\(btrim\(\(assignment_reason\)::text\)\) <= 500\)?\)? AND \(?\(assignment_reason\)::text = btrim\(\(assignment_reason\)::text\)\)?\)?\)?$'),
            ('grievance_assignments', 'grievance_assignments_end_reason_check', '^\(?\(?end_reason IS NULL\)? OR \(?\(?\(?char_length\(btrim\(\(end_reason\)::text\)\) >= 1\)? AND \(?char_length\(btrim\(\(end_reason\)::text\)\) <= 500\)?\)? AND \(?\(end_reason\)::text = btrim\(\(end_reason\)::text\)\)?\)?\)?$'),
            ('grievance_assignments', 'grievance_assignments_lifecycle_consistency_check', '^\(?\(?\(?is_active IS TRUE\)? AND \(?ended_at IS NULL\)? AND \(?ended_by_membership_id IS NULL\)? AND \(?end_reason IS NULL\)?\)? OR \(?\(?is_active IS FALSE\)? AND \(?ended_at IS NOT NULL\)? AND \(?(?:pg_catalog\.)?isfinite\(ended_at\)\)? AND \(?ended_at >= assigned_at\)? AND \(?ended_by_membership_id IS NOT NULL\)? AND \(?end_reason IS NOT NULL\)?\)?\)?$'),
            ('grievance_resolutions', 'grievance_resolutions_cycle_check', '^\(?resolution_cycle >= 1\)?$'),
            ('grievance_resolutions', 'grievance_resolutions_public_summary_check', '^\(?\(?\(?char_length\(btrim\(public_resolution_summary\)\) >= 20\)? AND \(?char_length\(btrim\(public_resolution_summary\)\) <= 2000\)?\)? AND \(?public_resolution_summary = btrim\(public_resolution_summary\)\)?\)?$'),
            ('grievance_resolutions', 'grievance_resolutions_internal_notes_check', '^\(?\(?internal_resolution_notes IS NULL\)? OR \(?\(?\(?char_length\(btrim\(internal_resolution_notes\)\) >= 1\)? AND \(?char_length\(btrim\(internal_resolution_notes\)\) <= 2000\)?\)? AND \(?internal_resolution_notes = btrim\(internal_resolution_notes\)\)?\)?\)?$'),
            ('grievance_resolutions', 'grievance_resolutions_resolved_at_finite_check', '^\(?(?:pg_catalog\.)?isfinite\(resolved_at\)\)?$'),
            ('grievance_workflow_audit', 'grievance_workflow_audit_action_type_check', '^\(?action_type = ANY \(ARRAY\[''ASSIGN''::text, ''REASSIGN''::text, ''START_WORK''::text, ''RESOLVE''::text\]\)\)?$'),
            ('grievance_workflow_audit', 'grievance_workflow_audit_previous_status_check', '^\(?previous_status = ANY \(ARRAY\[''SUBMITTED''::text, ''ASSIGNED''::text, ''IN_PROGRESS''::text, ''RESOLVED''::text, ''CLOSED''::text, ''REOPENED''::text\]\)\)?$'),
            ('grievance_workflow_audit', 'grievance_workflow_audit_new_status_check', '^\(?new_status = ANY \(ARRAY\[''SUBMITTED''::text, ''ASSIGNED''::text, ''IN_PROGRESS''::text, ''RESOLVED''::text, ''CLOSED''::text, ''REOPENED''::text\]\)\)?$'),
            ('grievance_workflow_audit', 'grievance_workflow_audit_actor_role_check', '^\(?actor_role_snapshot = ANY \(ARRAY\[''OFFICER''::text, ''SUPERVISOR''::text\]\)\)?$'),
            ('grievance_workflow_audit', 'grievance_workflow_audit_internal_reason_check', '^\(?\(?internal_reason IS NULL\)? OR \(?\(?\(?char_length\(btrim\(\(internal_reason\)::text\)\) >= 1\)? AND \(?char_length\(btrim\(\(internal_reason\)::text\)\) <= 500\)?\)? AND \(?\(internal_reason\)::text = btrim\(\(internal_reason\)::text\)\)?\)?\)?$'),
            ('grievance_workflow_audit', 'grievance_workflow_audit_version_check', '^\(?grievance_version >= 2\)?$'),
            ('grievance_workflow_audit', 'grievance_workflow_audit_occurred_at_finite_check', '^\(?(?:pg_catalog\.)?isfinite\(occurred_at\)\)?$'),
            ('grievance_workflow_requests', 'grievance_workflow_requests_action_type_check', '^\(?action_type = ANY \(ARRAY\[''ASSIGN''::text, ''REASSIGN''::text, ''START_WORK''::text, ''RESOLVE''::text\]\)\)?$'),
            ('grievance_workflow_requests', 'grievance_workflow_requests_fingerprint_check', '^\(?request_fingerprint ~ ''\^\[0-9a-f\]\{64\}\$''::text\)?$'),
            ('grievance_workflow_requests', 'grievance_workflow_requests_version_check', '^\(?resulting_version >= 2\)?$'),
            ('grievance_workflow_requests', 'grievance_workflow_requests_result_status_check', '^\(?result_status = ANY \(ARRAY\[''ASSIGNED''::text, ''IN_PROGRESS''::text, ''RESOLVED''::text\]\)\)?$')
    ) AS ec(tbl, cname, pattern)
    JOIN pg_catalog.pg_class c ON c.relname = ec.tbl AND c.relnamespace = (SELECT oid FROM pg_catalog.pg_namespace WHERE nspname = 'app')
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
            ('grievance_assignments', 'grievance_assignments_set_updated_at', 19, 'set_grievance_workflow_updated_at'),
            ('grievance_assignments', 'grievance_assignments_enforce_integrity', 23, 'enforce_grievance_assignment_integrity'),
            ('grievance_assignments', 'grievance_assignments_preserve_history_row', 11, 'prevent_grievance_workflow_history_mutation'),
            ('grievance_assignments', 'grievance_assignments_preserve_history_truncate', 34, 'prevent_grievance_workflow_history_mutation'),
            ('grievance_resolutions', 'grievance_resolutions_enforce_integrity', 7, 'enforce_grievance_resolution_integrity'),
            ('grievance_resolutions', 'grievance_resolutions_append_only_row', 27, 'prevent_grievance_workflow_history_mutation'),
            ('grievance_resolutions', 'grievance_resolutions_append_only_truncate', 34, 'prevent_grievance_workflow_history_mutation'),
            ('grievance_workflow_audit', 'grievance_workflow_audit_append_only_row', 27, 'prevent_grievance_workflow_history_mutation'),
            ('grievance_workflow_audit', 'grievance_workflow_audit_append_only_truncate', 34, 'prevent_grievance_workflow_history_mutation'),
            ('grievance_workflow_requests', 'grievance_workflow_requests_append_only_row', 27, 'prevent_grievance_workflow_history_mutation'),
            ('grievance_workflow_requests', 'grievance_workflow_requests_append_only_truncate', 34, 'prevent_grievance_workflow_history_mutation')
    ) AS et(tbl, tname, exp_tgtype, exp_fn)
    LEFT JOIN pg_catalog.pg_class c ON c.relname = et.tbl AND c.relnamespace = (SELECT oid FROM pg_catalog.pg_namespace WHERE nspname = 'app')
    LEFT JOIN pg_catalog.pg_trigger t ON t.tgrelid = c.oid AND t.tgname = et.tname AND NOT t.tgisinternal
    LEFT JOIN pg_catalog.pg_proc p ON p.oid = t.tgfoid AND p.pronamespace = c.relnamespace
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
            ('set_grievance_workflow_updated_at'),
            ('enforce_grievance_assignment_integrity'),
            ('enforce_grievance_resolution_integrity'),
            ('prevent_grievance_workflow_history_mutation')
    ) AS ef(fn_name)
    LEFT JOIN pg_catalog.pg_proc p ON p.proname = ef.fn_name AND p.pronamespace = (SELECT oid FROM pg_catalog.pg_namespace WHERE nspname = 'app')
    LEFT JOIN pg_catalog.pg_type rt ON rt.oid = p.prorettype
    LEFT JOIN pg_catalog.pg_language l ON l.oid = p.prolang
),
priv_check AS (
    SELECT
        (2 - (SELECT COUNT(*) FROM pg_catalog.pg_roles WHERE rolname IN ('anon', 'authenticated'))) AS missing_roles,
        (4 - (SELECT COUNT(*) FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
              WHERE n.nspname = 'app' AND c.relname IN ('grievance_assignments', 'grievance_resolutions', 'grievance_workflow_audit', 'grievance_workflow_requests')
                AND c.relrowsecurity IS TRUE)) AS rls_disabled_tables,
        (SELECT COUNT(*) FROM pg_catalog.pg_policies WHERE schemaname = 'app'
            AND tablename IN ('grievance_assignments', 'grievance_resolutions', 'grievance_workflow_audit', 'grievance_workflow_requests')) AS unexpected_policies,
        (
            SELECT COUNT(*)
            FROM pg_catalog.pg_roles pr
            CROSS JOIN (VALUES ('app.grievance_assignments'), ('app.grievance_resolutions'), ('app.grievance_workflow_audit'), ('app.grievance_workflow_requests')) tt(table_name)
            CROSS JOIN (VALUES ('SELECT'), ('INSERT'), ('UPDATE'), ('DELETE'), ('TRUNCATE'), ('REFERENCES'), ('TRIGGER')) priv(p)
            WHERE pr.rolname IN ('anon', 'authenticated')
              AND pg_catalog.to_regclass(tt.table_name) IS NOT NULL
              AND pg_catalog.has_table_privilege(pr.rolname, tt.table_name, priv.p)
        ) + CASE
            WHEN pg_catalog.current_setting('server_version_num')::integer >= 170000 THEN (
                SELECT COUNT(*) FROM pg_catalog.pg_roles pr
                CROSS JOIN (VALUES ('app.grievance_assignments'), ('app.grievance_resolutions'), ('app.grievance_workflow_audit'), ('app.grievance_workflow_requests')) tt(table_name)
                WHERE pr.rolname IN ('anon', 'authenticated') AND pg_catalog.to_regclass(tt.table_name) IS NOT NULL AND pg_catalog.has_table_privilege(pr.rolname, tt.table_name, 'MAINTAIN')
            ) ELSE 0
        END + coalesce((
            SELECT COUNT(*) FROM information_schema.role_table_grants
            WHERE table_schema = 'app' AND table_name IN ('grievance_assignments', 'grievance_resolutions', 'grievance_workflow_audit', 'grievance_workflow_requests')
              AND grantee = 'PUBLIC'
        ), 0) AS exposed_table_privileges,
        (
            SELECT COUNT(*)
            FROM pg_catalog.pg_roles pr
            CROSS JOIN (VALUES ('app.grievance_assignments'), ('app.grievance_resolutions'), ('app.grievance_workflow_audit'), ('app.grievance_workflow_requests')) tt(table_name)
            CROSS JOIN (VALUES ('SELECT'), ('INSERT'), ('UPDATE'), ('REFERENCES')) priv(p)
            WHERE pr.rolname IN ('anon', 'authenticated')
              AND pg_catalog.to_regclass(tt.table_name) IS NOT NULL
              AND pg_catalog.has_any_column_privilege(pr.rolname, tt.table_name, priv.p)
        ) + coalesce((
            SELECT COUNT(*) FROM information_schema.role_column_grants
            WHERE table_schema = 'app' AND table_name IN ('grievance_assignments', 'grievance_resolutions', 'grievance_workflow_audit', 'grievance_workflow_requests')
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
    ) AS prerequisites_intact
)
SELECT
    (tc.assign_oid IS NOT NULL) AS assignments_present,
    (tc.res_oid IS NOT NULL) AS resolutions_present,
    (tc.audit_oid IS NOT NULL) AS workflow_audit_present,
    (tc.req_oid IS NOT NULL) AS workflow_requests_present,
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
        tc.assign_oid IS NOT NULL
        AND tc.res_oid IS NOT NULL
        AND tc.audit_oid IS NOT NULL
        AND tc.req_oid IS NOT NULL
        AND cc.bad_columns = 0
        AND fk.valid_fks = 16
        AND ic.valid_indexes = 11
        AND chc.valid_checks = 22
        AND trc.invalid_triggers = 0
        AND fnc.invalid_functions = 0
        AND pc.missing_roles = 0
        AND pc.rls_disabled_tables = 0
        AND pc.unexpected_policies = 0
        AND pc.exposed_table_privileges = 0
        AND pc.exposed_column_privileges = 0
        AND rc.prerequisites_intact IS TRUE
    ) AS phase_5b_schema_and_security_ready
FROM table_check tc
CROSS JOIN col_check cc
CROSS JOIN fk_check fk
CROSS JOIN index_check ic
CROSS JOIN chk_check chc
CROSS JOIN trig_check trc
CROSS JOIN fn_check fnc
CROSS JOIN priv_check pc
CROSS JOIN ref_check rc;

-- 10. Safe workflow data integrity summary (uses dynamic query_to_xml only when all
-- Phase 5A + 5B operational tables exist; zero parse errors if dropped in fault injection)
WITH tables_present AS (
    SELECT
        pg_catalog.to_regclass('app.grievances') IS NOT NULL
        AND pg_catalog.to_regclass('app.grievance_events') IS NOT NULL
        AND pg_catalog.to_regclass('app.grievance_assignments') IS NOT NULL
        AND pg_catalog.to_regclass('app.grievance_resolutions') IS NOT NULL
        AND pg_catalog.to_regclass('app.grievance_workflow_audit') IS NOT NULL
        AND pg_catalog.to_regclass('app.grievance_workflow_requests') IS NOT NULL AS all_present
),
counts_xml AS (
    SELECT
        tp.all_present,
        CASE
            WHEN tp.all_present THEN
                pg_catalog.query_to_xml(
                    'SELECT
                        (SELECT COUNT(*) FROM app.grievance_assignments) AS total_assignments,
                        (SELECT COUNT(*) FROM app.grievance_assignments WHERE is_active IS TRUE) AS active_assignments,
                        (SELECT COUNT(*) FROM app.grievance_resolutions) AS total_resolutions,
                        (SELECT COUNT(*) FROM app.grievance_workflow_audit) AS total_audit_rows,
                        (SELECT COUNT(*) FROM app.grievance_workflow_requests) AS total_request_rows,
                        (SELECT COUNT(*) FROM (SELECT grievance_id FROM app.grievance_assignments WHERE is_active IS TRUE GROUP BY grievance_id HAVING COUNT(*) > 1) dup) AS multiple_active_assignments,
                        (SELECT COUNT(*) FROM app.grievances g WHERE g.status IN (''ASSIGNED'', ''IN_PROGRESS'') AND NOT EXISTS (SELECT 1 FROM app.grievance_assignments a WHERE a.grievance_id = g.id AND a.is_active IS TRUE AND a.department_id = g.department_id)) AS missing_active_assignment_for_status,
                        (SELECT COUNT(*) FROM app.grievances g WHERE g.status IN (''RESOLVED'', ''CLOSED'') AND EXISTS (SELECT 1 FROM app.grievance_assignments a WHERE a.grievance_id = g.id AND a.is_active IS TRUE)) AS active_assignment_on_terminal_grievance,
                        (SELECT COUNT(*) FROM app.grievances g WHERE g.status = ''RESOLVED'' AND NOT EXISTS (SELECT 1 FROM app.grievance_resolutions r WHERE r.grievance_id = g.id)) AS resolved_without_resolution,
                        (SELECT COUNT(*) FROM app.grievance_resolutions r JOIN app.grievances g ON g.id = r.grievance_id WHERE g.is_sensitive IS TRUE OR g.identity_hiding IS TRUE) AS sensitive_resolutions,
                        (SELECT COUNT(*) FROM app.grievance_assignments a JOIN app.department_memberships dm ON dm.id = a.officer_membership_id WHERE a.department_id <> dm.department_id OR dm.department_role <> ''OFFICER'') AS invalid_officer_assignments',
                    false,
                    true,
                    ''
                )
            ELSE NULL
        END AS xdoc
    FROM tables_present AS tp
)
SELECT
    cx.all_present AS workflow_tables_present,
    (xpath('/row/total_assignments/text()', cx.xdoc))[1]::text::bigint AS total_assignments,
    (xpath('/row/active_assignments/text()', cx.xdoc))[1]::text::bigint AS active_assignments,
    (xpath('/row/total_resolutions/text()', cx.xdoc))[1]::text::bigint AS total_resolutions,
    (xpath('/row/total_audit_rows/text()', cx.xdoc))[1]::text::bigint AS total_audit_rows,
    (xpath('/row/total_request_rows/text()', cx.xdoc))[1]::text::bigint AS total_request_rows,
    (xpath('/row/multiple_active_assignments/text()', cx.xdoc))[1]::text::bigint AS multiple_active_assignments,
    (xpath('/row/missing_active_assignment_for_status/text()', cx.xdoc))[1]::text::bigint AS missing_active_assignment_for_status,
    (xpath('/row/active_assignment_on_terminal_grievance/text()', cx.xdoc))[1]::text::bigint AS active_assignment_on_terminal_grievance,
    (xpath('/row/resolved_without_resolution/text()', cx.xdoc))[1]::text::bigint AS resolved_without_resolution,
    (xpath('/row/sensitive_resolutions/text()', cx.xdoc))[1]::text::bigint AS sensitive_resolutions,
    (xpath('/row/invalid_officer_assignments/text()', cx.xdoc))[1]::text::bigint AS invalid_officer_assignments,
    (
        cx.all_present
        AND coalesce((xpath('/row/multiple_active_assignments/text()', cx.xdoc))[1]::text::bigint, 1) = 0
        AND coalesce((xpath('/row/missing_active_assignment_for_status/text()', cx.xdoc))[1]::text::bigint, 1) = 0
        AND coalesce((xpath('/row/active_assignment_on_terminal_grievance/text()', cx.xdoc))[1]::text::bigint, 1) = 0
        AND coalesce((xpath('/row/resolved_without_resolution/text()', cx.xdoc))[1]::text::bigint, 1) = 0
        AND coalesce((xpath('/row/sensitive_resolutions/text()', cx.xdoc))[1]::text::bigint, 1) = 0
        AND coalesce((xpath('/row/invalid_officer_assignments/text()', cx.xdoc))[1]::text::bigint, 1) = 0
    ) AS phase_5b_workflow_integrity_ready
FROM counts_xml AS cx;

ROLLBACK;
