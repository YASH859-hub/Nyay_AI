-- ============================================================
-- NYAY SAATHI
-- PHASE 6.3 — READ-ONLY EVIDENCE INFRASTRUCTURE VERIFICATION (MIGRATION 011)
-- Compatible with PostgreSQL 17 and Supabase SQL Editor.
-- Executes strictly inside a READ ONLY transaction and emits zero
-- PII, private object keys, captions, or signed URLs.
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
        ('table', 'app.grievances'),
        ('table', 'app.grievance_assignments'),
        ('table', 'app.grievance_resolutions'),
        ('table', 'app.grievance_feedback'),
        ('table', 'app.grievance_reopenings'),
        ('table', 'app.grievance_attachments'),
        ('table', 'app.grievance_attachment_audit'),
        ('absent_public_table', 'grievance_attachments'),
        ('absent_public_table', 'grievance_attachment_audit')
) AS req(object_kind, object_name)
ORDER BY req.object_kind, req.object_name;

-- 02. Exact column type and nullability contracts (48 columns)
WITH expected_columns(table_name, column_name, expected_type, expected_notnull) AS (
    VALUES
        ('grievance_attachments', 'id', 'uuid', true),
        ('grievance_attachments', 'grievance_id', 'uuid', true),
        ('grievance_attachments', 'uploaded_by', 'uuid', true),
        ('grievance_attachments', 'evidence_type', 'text', true),
        ('grievance_attachments', 'assignment_id', 'uuid', false),
        ('grievance_attachments', 'resolution_id', 'uuid', false),
        ('grievance_attachments', 'feedback_id', 'uuid', false),
        ('grievance_attachments', 'reopening_id', 'uuid', false),
        ('grievance_attachments', 'storage_bucket', 'text', true),
        ('grievance_attachments', 'storage_object_key', 'text', true),
        ('grievance_attachments', 'thumbnail_object_key', 'text', true),
        ('grievance_attachments', 'source_mime_type', 'text', true),
        ('grievance_attachments', 'source_size_bytes', 'integer', true),
        ('grievance_attachments', 'source_sha256', 'text', true),
        ('grievance_attachments', 'mime_type', 'text', true),
        ('grievance_attachments', 'file_size_bytes', 'integer', true),
        ('grievance_attachments', 'thumbnail_size_bytes', 'integer', true),
        ('grievance_attachments', 'width', 'integer', true),
        ('grievance_attachments', 'height', 'integer', true),
        ('grievance_attachments', 'thumbnail_width', 'integer', true),
        ('grievance_attachments', 'thumbnail_height', 'integer', true),
        ('grievance_attachments', 'content_sha256', 'text', true),
        ('grievance_attachments', 'thumbnail_sha256', 'text', true),
        ('grievance_attachments', 'caption', 'text', false),
        ('grievance_attachments', 'upload_status', 'text', true),
        ('grievance_attachments', 'idempotency_key', 'uuid', false),
        ('grievance_attachments', 'request_fingerprint', 'text', true),
        ('grievance_attachments', 'failure_code', 'text', false),
        ('grievance_attachments', 'storage_object_written', 'boolean', true),
        ('grievance_attachments', 'thumbnail_object_written', 'boolean', true),
        ('grievance_attachments', 'upload_attempt_id', 'uuid', false),
        ('grievance_attachments', 'processing_lease_expires_at', 'timestamp with time zone', false),
        ('grievance_attachments', 'pending_expires_at', 'timestamp with time zone', true),
        ('grievance_attachments', 'created_at', 'timestamp with time zone', true),
        ('grievance_attachments', 'updated_at', 'timestamp with time zone', true),
        ('grievance_attachments', 'finalized_at', 'timestamp with time zone', false),
        ('grievance_attachments', 'deleted_at', 'timestamp with time zone', false),
        ('grievance_attachments', 'deleted_by', 'uuid', false),
        ('grievance_attachments', 'version', 'integer', true),
        ('grievance_attachment_audit', 'id', 'uuid', true),
        ('grievance_attachment_audit', 'attachment_id', 'uuid', true),
        ('grievance_attachment_audit', 'grievance_id', 'uuid', true),
        ('grievance_attachment_audit', 'event_type', 'text', true),
        ('grievance_attachment_audit', 'actor_user_id', 'uuid', false),
        ('grievance_attachment_audit', 'actor_role', 'text', true),
        ('grievance_attachment_audit', 'variant', 'text', false),
        ('grievance_attachment_audit', 'detail_code', 'text', false),
        ('grievance_attachment_audit', 'occurred_at', 'timestamp with time zone', true)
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
      AND c.relname IN ('grievance_attachments', 'grievance_attachment_audit')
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

-- 03. Primary keys, ON DELETE RESTRICT foreign keys, unique constraints, and semantic CHECK contracts (42 constraints)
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
          AND (
              req.conname <> 'grievance_attachments_status_check'
              OR (
                  lower(pg_catalog.pg_get_constraintdef(con.oid)) LIKE '%pending%'
                  AND lower(pg_catalog.pg_get_constraintdef(con.oid)) LIKE '%ready%'
                  AND lower(pg_catalog.pg_get_constraintdef(con.oid)) LIKE '%linked%'
                  AND lower(pg_catalog.pg_get_constraintdef(con.oid)) LIKE '%failed%'
                  AND lower(pg_catalog.pg_get_constraintdef(con.oid)) LIKE '%delete_pending%'
                  AND lower(pg_catalog.pg_get_constraintdef(con.oid)) LIKE '%deleted%'
                  AND lower(pg_catalog.pg_get_constraintdef(con.oid)) LIKE '%expired%'
              )
          )
          AND (
              req.conname <> 'grievance_attachments_timestamps_check'
              OR (
                  lower(pg_catalog.pg_get_constraintdef(con.oid)) LIKE '%processing_lease_expires_at%'
                  AND lower(pg_catalog.pg_get_constraintdef(con.oid)) LIKE '%pending_expires_at%'
                  AND lower(pg_catalog.pg_get_constraintdef(con.oid)) LIKE '%updated_at%'
              )
          )
          AND (
              req.conname <> 'grievance_attachments_file_size_check'
              OR lower(pg_catalog.pg_get_constraintdef(con.oid)) LIKE '%5242880%'
          )
          AND (
              req.conname <> 'grievance_attachments_source_size_check'
              OR lower(pg_catalog.pg_get_constraintdef(con.oid)) LIKE '%20971520%'
          )
          AND (
              req.conname <> 'grievance_attachments_state_fields_check'
              OR (
                  lower(pg_catalog.pg_get_constraintdef(con.oid)) LIKE '%storage_object_written%'
                  AND lower(pg_catalog.pg_get_constraintdef(con.oid)) LIKE '%thumbnail_object_written%'
                  AND lower(pg_catalog.pg_get_constraintdef(con.oid)) LIKE '%finalized_at%'
                  AND lower(pg_catalog.pg_get_constraintdef(con.oid)) LIKE '%deleted_at%'
              )
          )
          AND (
              req.conname <> 'grievance_attachments_workflow_scope_check'
              OR (
                  lower(pg_catalog.pg_get_constraintdef(con.oid)) LIKE '%officer_resolution%'
                  AND lower(pg_catalog.pg_get_constraintdef(con.oid)) LIKE '%citizen_dispute%'
                  AND lower(pg_catalog.pg_get_constraintdef(con.oid)) LIKE '%citizen_reopen%'
              )
          )
          AND (
              req.conname <> 'grievance_attachments_caption_check'
              OR (
                  lower(pg_catalog.pg_get_constraintdef(con.oid)) LIKE '%strpos%'
                  AND lower(pg_catalog.pg_get_constraintdef(con.oid)) LIKE '%300%'
              )
          )
    ) AS constraint_ok
FROM (
    VALUES
        ('grievance_attachments', 'grievance_attachments_pkey', 'p'),
        ('grievance_attachment_audit', 'grievance_attachment_audit_pkey', 'p'),
        ('grievance_attachments', 'grievance_attachments_grievance_id_fkey', 'f'),
        ('grievance_attachments', 'grievance_attachments_uploaded_by_fkey', 'f'),
        ('grievance_attachments', 'grievance_attachments_assignment_id_fkey', 'f'),
        ('grievance_attachments', 'grievance_attachments_resolution_id_fkey', 'f'),
        ('grievance_attachments', 'grievance_attachments_feedback_id_fkey', 'f'),
        ('grievance_attachments', 'grievance_attachments_reopening_id_fkey', 'f'),
        ('grievance_attachments', 'grievance_attachments_deleted_by_fkey', 'f'),
        ('grievance_attachment_audit', 'grievance_attachment_audit_attachment_id_fkey', 'f'),
        ('grievance_attachment_audit', 'grievance_attachment_audit_grievance_id_fkey', 'f'),
        ('grievance_attachment_audit', 'grievance_attachment_audit_attachment_grievance_fkey', 'f'),
        ('grievance_attachment_audit', 'grievance_attachment_audit_actor_user_id_fkey', 'f'),
        ('grievance_attachments', 'grievance_attachments_id_grievance_key', 'u'),
        ('grievance_attachments', 'grievance_attachments_storage_object_key_key', 'u'),
        ('grievance_attachments', 'grievance_attachments_thumbnail_object_key_key', 'u'),
        ('grievance_attachments', 'grievance_attachments_evidence_type_check', 'c'),
        ('grievance_attachments', 'grievance_attachments_bucket_check', 'c'),
        ('grievance_attachments', 'grievance_attachments_object_key_check', 'c'),
        ('grievance_attachments', 'grievance_attachments_thumb_key_check', 'c'),
        ('grievance_attachments', 'grievance_attachments_distinct_keys_check', 'c'),
        ('grievance_attachments', 'grievance_attachments_source_mime_check', 'c'),
        ('grievance_attachments', 'grievance_attachments_source_size_check', 'c'),
        ('grievance_attachments', 'grievance_attachments_source_sha256_check', 'c'),
        ('grievance_attachments', 'grievance_attachments_mime_check', 'c'),
        ('grievance_attachments', 'grievance_attachments_file_size_check', 'c'),
        ('grievance_attachments', 'grievance_attachments_thumb_size_check', 'c'),
        ('grievance_attachments', 'grievance_attachments_dimensions_check', 'c'),
        ('grievance_attachments', 'grievance_attachments_content_sha256_check', 'c'),
        ('grievance_attachments', 'grievance_attachments_thumb_sha256_check', 'c'),
        ('grievance_attachments', 'grievance_attachments_caption_check', 'c'),
        ('grievance_attachments', 'grievance_attachments_status_check', 'c'),
        ('grievance_attachments', 'grievance_attachments_fingerprint_check', 'c'),
        ('grievance_attachments', 'grievance_attachments_failure_code_check', 'c'),
        ('grievance_attachments', 'grievance_attachments_timestamps_check', 'c'),
        ('grievance_attachments', 'grievance_attachments_state_fields_check', 'c'),
        ('grievance_attachments', 'grievance_attachments_workflow_scope_check', 'c'),
        ('grievance_attachments', 'grievance_attachments_version_check', 'c'),
        ('grievance_attachment_audit', 'grievance_attachment_audit_event_type_check', 'c'),
        ('grievance_attachment_audit', 'grievance_attachment_audit_actor_role_check', 'c'),
        ('grievance_attachment_audit', 'grievance_attachment_audit_variant_check', 'c'),
        ('grievance_attachment_audit', 'grievance_attachment_audit_detail_code_check', 'c')
) AS req(table_name, conname, contype)
ORDER BY req.table_name, req.contype, req.conname;

-- 04. Required indexes (13 indexes, exact btree/uniqueness/predicate semantics)
SELECT
    req.table_name,
    req.index_name,
    EXISTS (
        SELECT 1
        FROM pg_catalog.pg_class idx
        JOIN pg_catalog.pg_index i ON i.indexrelid = idx.oid
        JOIN pg_catalog.pg_class tbl ON tbl.oid = i.indrelid
        JOIN pg_catalog.pg_namespace n ON n.oid = idx.relnamespace
        JOIN pg_catalog.pg_am am ON am.oid = idx.relam
        WHERE n.nspname = 'app'
          AND tbl.relname = req.table_name
          AND idx.relname = req.index_name
          AND am.amname = 'btree'
          AND i.indisunique = req.is_unique
          AND i.indisvalid
          AND i.indisready
          AND (
              req.index_name <> 'grievance_attachments_pending_cleanup_idx'
              OR (
                  lower(COALESCE(pg_catalog.pg_get_expr(i.indpred, i.indrelid), '')) LIKE '%pending%'
                  AND lower(COALESCE(pg_catalog.pg_get_expr(i.indpred, i.indrelid), '')) LIKE '%failed%'
                  AND lower(COALESCE(pg_catalog.pg_get_expr(i.indpred, i.indrelid), '')) LIKE '%expired%'
                  AND lower(COALESCE(pg_catalog.pg_get_expr(i.indpred, i.indrelid), '')) LIKE '%delete_pending%'
              )
          )
          AND (
              req.index_name <> 'grievance_attachments_ready_cleanup_idx'
              OR lower(COALESCE(pg_catalog.pg_get_expr(i.indpred, i.indrelid), '')) LIKE '%ready%'
          )
          AND (
              req.index_name <> 'grievance_attachments_idempotency_uidx'
              OR (
                  lower(COALESCE(pg_catalog.pg_get_expr(i.indpred, i.indrelid), '')) LIKE '%idempotency_key is not null%'
                  AND lower(pg_catalog.pg_get_indexdef(idx.oid)) LIKE '%(uploaded_by, idempotency_key)%'
              )
          )
          AND (
              req.index_name <> 'grievance_attachments_active_dedup_uidx'
              OR (
                  lower(COALESCE(pg_catalog.pg_get_expr(i.indpred, i.indrelid), '')) LIKE '%pending%'
                  AND lower(COALESCE(pg_catalog.pg_get_expr(i.indpred, i.indrelid), '')) LIKE '%ready%'
                  AND lower(COALESCE(pg_catalog.pg_get_expr(i.indpred, i.indrelid), '')) LIKE '%linked%'
                  AND lower(pg_catalog.pg_get_indexdef(idx.oid)) LIKE '%content_sha256%'
              )
          )
    ) AS index_ok
FROM (
    VALUES
        ('grievance_attachments', 'grievance_attachments_grievance_list_idx', false),
        ('grievance_attachments', 'grievance_attachments_status_idx', false),
        ('grievance_attachments', 'grievance_attachments_assignment_idx', false),
        ('grievance_attachments', 'grievance_attachments_resolution_idx', false),
        ('grievance_attachments', 'grievance_attachments_feedback_idx', false),
        ('grievance_attachments', 'grievance_attachments_reopening_idx', false),
        ('grievance_attachments', 'grievance_attachments_uploader_idx', false),
        ('grievance_attachments', 'grievance_attachments_pending_cleanup_idx', false),
        ('grievance_attachments', 'grievance_attachments_ready_cleanup_idx', false),
        ('grievance_attachments', 'grievance_attachments_idempotency_uidx', true),
        ('grievance_attachments', 'grievance_attachments_active_dedup_uidx', true),
        ('grievance_attachment_audit', 'grievance_attachment_audit_att_chronology_idx', false),
        ('grievance_attachment_audit', 'grievance_attachment_audit_grv_chronology_idx', false)
) AS req(table_name, index_name, is_unique)
ORDER BY req.table_name, req.index_name;

-- 05. Integrity triggers (timing, event, row-level) and hardened SECURITY INVOKER functions
SELECT
    req.table_name,
    req.trigger_name,
    req.function_name,
    EXISTS (
        SELECT 1
        FROM pg_catalog.pg_trigger tg
        JOIN pg_catalog.pg_class c ON c.oid = tg.tgrelid
        JOIN pg_catalog.pg_namespace nc ON nc.oid = c.relnamespace
        JOIN pg_catalog.pg_proc p ON p.oid = tg.tgfoid
        JOIN pg_catalog.pg_namespace pn ON pn.oid = p.pronamespace
        WHERE nc.nspname = 'app'
          AND c.relname = req.table_name
          AND tg.tgname = req.trigger_name
          AND NOT tg.tgisinternal
          AND tg.tgenabled <> 'D'
          AND tg.tgtype = req.expected_tgtype
          AND pn.nspname = 'app'
          AND p.proname = req.function_name
          AND NOT p.prosecdef
          AND 'search_path=pg_catalog' = ANY (COALESCE(p.proconfig, ARRAY[]::text[]))
    ) AS trigger_ok
FROM (
    VALUES
        ('grievance_attachments', 'trg_grievance_attachments_integrity', 'enforce_grievance_attachment_integrity', 23),
        ('grievance_attachments', 'trg_grievance_attachments_prevent_delete', 'prevent_grievance_evidence_delete', 11),
        ('grievance_attachment_audit', 'trg_grievance_attachment_audit_prevent_update', 'enforce_grievance_attachment_audit_append_only', 19),
        ('grievance_attachment_audit', 'trg_grievance_attachment_audit_prevent_delete', 'prevent_grievance_evidence_delete', 11)
) AS req(table_name, trigger_name, function_name, expected_tgtype)
ORDER BY req.table_name, req.trigger_name;

-- 06. Row-Level Security & zero PUBLIC/anon/authenticated effective privileges audit (all 7 table privileges)
SELECT
    c.relname AS table_name,
    c.relrowsecurity AS rls_enabled,
    (
        SELECT COUNT(*)
        FROM pg_catalog.pg_policies pol
        WHERE pol.schemaname = 'app'
          AND pol.tablename = c.relname
          AND pol.roles && ARRAY['public', 'anon', 'authenticated']::name[]
    ) AS client_policy_count,
    (
        EXISTS (
            SELECT 1
            FROM pg_catalog.pg_roles r
            WHERE r.rolname IN ('anon', 'authenticated')
              AND (
                  pg_catalog.has_table_privilege(r.rolname, 'app.' || c.relname, 'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')
                  OR pg_catalog.has_any_column_privilege(r.rolname, 'app.' || c.relname, 'SELECT,INSERT,UPDATE,REFERENCES')
              )
        )
        OR EXISTS (
            SELECT 1
            FROM pg_catalog.aclexplode(c.relacl) AS acl
            WHERE acl.grantee = 0
        )
        OR EXISTS (
            SELECT 1
            FROM information_schema.table_privileges tp
            WHERE tp.table_schema = 'app'
              AND tp.table_name = c.relname
              AND tp.grantee IN ('PUBLIC', 'anon', 'authenticated')
        )
    ) AS client_has_table_or_col_priv
FROM pg_catalog.pg_class AS c
JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
WHERE n.nspname = 'app'
  AND c.relname IN ('grievance_attachments', 'grievance_attachment_audit')
ORDER BY c.relname;

-- 07. Read-only operational aggregate & integrity audits (zero PII / keys / URLs)
SELECT
    COUNT(*) AS total_attachments,
    COUNT(*) FILTER (WHERE upload_status = 'PENDING') AS pending_count,
    COUNT(*) FILTER (WHERE upload_status = 'READY') AS ready_count,
    COUNT(*) FILTER (WHERE upload_status = 'LINKED') AS linked_count,
    COUNT(*) FILTER (WHERE upload_status IN ('FAILED', 'EXPIRED', 'DELETE_PENDING', 'DELETED')) AS inactive_count,
    COUNT(*) FILTER (
        WHERE upload_status IN ('READY', 'LINKED')
          AND (NOT storage_object_written OR NOT thumbnail_object_written)
    ) AS inconsistent_written_flags_count,
    COUNT(*) FILTER (
        WHERE assignment_id IS NOT NULL
          AND NOT EXISTS (
              SELECT 1 FROM app.grievance_assignments a
              WHERE a.id = assignment_id AND a.grievance_id = app.grievance_attachments.grievance_id
          )
    ) AS cross_grievance_assignment_count,
    COUNT(*) FILTER (
        WHERE resolution_id IS NOT NULL
          AND NOT EXISTS (
              SELECT 1 FROM app.grievance_resolutions r
              WHERE r.id = resolution_id AND r.grievance_id = app.grievance_attachments.grievance_id
          )
    ) AS cross_grievance_resolution_count,
    COUNT(*) FILTER (
        WHERE feedback_id IS NOT NULL
          AND NOT EXISTS (
              SELECT 1 FROM app.grievance_feedback f
              WHERE f.id = feedback_id AND f.grievance_id = app.grievance_attachments.grievance_id
                AND f.resolution_id = app.grievance_attachments.resolution_id
          )
    ) AS cross_scope_feedback_count,
    COUNT(*) FILTER (
        WHERE reopening_id IS NOT NULL
          AND NOT EXISTS (
              SELECT 1 FROM app.grievance_reopenings ro
              WHERE ro.id = reopening_id AND ro.grievance_id = app.grievance_attachments.grievance_id
                AND ro.resolution_id = app.grievance_attachments.resolution_id
          )
    ) AS cross_scope_reopening_count,
    (
        SELECT COUNT(*)
        FROM (
            SELECT 1
            FROM app.grievance_attachments
            WHERE upload_status IN ('PENDING', 'READY', 'LINKED')
            GROUP BY
                grievance_id,
                evidence_type,
                COALESCE(assignment_id, '00000000-0000-0000-0000-000000000000'::uuid),
                COALESCE(resolution_id, '00000000-0000-0000-0000-000000000000'::uuid),
                content_sha256
            HAVING COUNT(*) > 1
        ) dupes
    ) AS active_duplicate_count,
    (
        SELECT COUNT(*)
        FROM app.grievance_attachment_audit aud
        LEFT JOIN app.grievance_attachments att
          ON att.id = aud.attachment_id AND att.grievance_id = aud.grievance_id
        WHERE att.id IS NULL
    ) AS orphan_audit_count,
    (
        SELECT COUNT(*)
        FROM app.grievance_attachment_audit
    ) AS total_audit_rows
FROM app.grievance_attachments;

COMMIT;
