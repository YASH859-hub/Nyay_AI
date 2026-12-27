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

-- 03. Exact PK, UNIQUE, FK (source/target schemas, tables, ordered columns, RESTRICT/NO ACTION), and CHECK semantics (42 constraints)
SELECT
    req.table_name,
    req.conname,
    req.contype,
    EXISTS (
        SELECT 1
        FROM pg_catalog.pg_constraint con
        JOIN pg_catalog.pg_class c ON c.oid = con.conrelid
        JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
        LEFT JOIN pg_catalog.pg_class rc ON rc.oid = con.confrelid
        LEFT JOIN pg_catalog.pg_namespace rn ON rn.oid = rc.relnamespace
        WHERE n.nspname = 'app'
          AND c.relname = req.table_name
          AND con.conname = req.conname
          AND con.contype = req.contype
          AND con.convalidated
          AND (
              req.contype NOT IN ('p', 'u', 'f')
              OR (
                  SELECT pg_catalog.array_agg(a.attname::text ORDER BY u.ord)
                  FROM unnest(con.conkey) WITH ORDINALITY AS u(attnum, ord)
                  JOIN pg_catalog.pg_attribute a ON a.attrelid = con.conrelid AND a.attnum = u.attnum
              ) = req.src_cols
          )
          AND (
              req.contype <> 'f'
              OR (
                  con.confdeltype = 'r'
                  AND con.confupdtype = 'a'
                  AND rn.nspname = 'app'
                  AND rc.relname = req.ref_table
                  AND (
                      SELECT pg_catalog.array_agg(a.attname::text ORDER BY u.ord)
                      FROM unnest(con.confkey) WITH ORDINALITY AS u(attnum, ord)
                      JOIN pg_catalog.pg_attribute a ON a.attrelid = con.confrelid AND a.attnum = u.attnum
                  ) = req.ref_cols
              )
          )
          AND (
              req.contype <> 'c'
              OR pg_catalog.btrim(
                  pg_catalog.regexp_replace(
                      pg_catalog.replace(
                          pg_catalog.replace(
                              pg_catalog.replace(
                                  pg_catalog.pg_get_constraintdef(con.oid, true),
                                  'pg_catalog.', ''
                              ),
                              '::text[]', ''
                          ),
                          '::text', ''
                      ),
                      '\s+', ' ', 'g'
                  )
              ) IN (req.expected_check_1, req.expected_check_2)
          )
    ) AS constraint_ok
FROM (
    VALUES
        ('grievance_attachments', 'grievance_attachments_pkey', 'p', ARRAY['id']::text[], NULL::text, NULL::text[], NULL::text, NULL::text),
        ('grievance_attachment_audit', 'grievance_attachment_audit_pkey', 'p', ARRAY['id']::text[], NULL::text, NULL::text[], NULL::text, NULL::text),
        ('grievance_attachments', 'grievance_attachments_id_grievance_key', 'u', ARRAY['id', 'grievance_id']::text[], NULL::text, NULL::text[], NULL::text, NULL::text),
        ('grievance_attachments', 'grievance_attachments_storage_object_key_key', 'u', ARRAY['storage_object_key']::text[], NULL::text, NULL::text[], NULL::text, NULL::text),
        ('grievance_attachments', 'grievance_attachments_thumbnail_object_key_key', 'u', ARRAY['thumbnail_object_key']::text[], NULL::text, NULL::text[], NULL::text, NULL::text),
        ('grievance_attachments', 'grievance_attachments_grievance_id_fkey', 'f', ARRAY['grievance_id']::text[], 'grievances', ARRAY['id']::text[], NULL::text, NULL::text),
        ('grievance_attachments', 'grievance_attachments_uploaded_by_fkey', 'f', ARRAY['uploaded_by']::text[], 'profiles', ARRAY['id']::text[], NULL::text, NULL::text),
        ('grievance_attachments', 'grievance_attachments_assignment_id_fkey', 'f', ARRAY['assignment_id']::text[], 'grievance_assignments', ARRAY['id']::text[], NULL::text, NULL::text),
        ('grievance_attachments', 'grievance_attachments_resolution_id_fkey', 'f', ARRAY['resolution_id']::text[], 'grievance_resolutions', ARRAY['id']::text[], NULL::text, NULL::text),
        ('grievance_attachments', 'grievance_attachments_feedback_id_fkey', 'f', ARRAY['feedback_id']::text[], 'grievance_feedback', ARRAY['id']::text[], NULL::text, NULL::text),
        ('grievance_attachments', 'grievance_attachments_reopening_id_fkey', 'f', ARRAY['reopening_id']::text[], 'grievance_reopenings', ARRAY['id']::text[], NULL::text, NULL::text),
        ('grievance_attachments', 'grievance_attachments_deleted_by_fkey', 'f', ARRAY['deleted_by']::text[], 'profiles', ARRAY['id']::text[], NULL::text, NULL::text),
        ('grievance_attachment_audit', 'grievance_attachment_audit_attachment_id_fkey', 'f', ARRAY['attachment_id']::text[], 'grievance_attachments', ARRAY['id']::text[], NULL::text, NULL::text),
        ('grievance_attachment_audit', 'grievance_attachment_audit_grievance_id_fkey', 'f', ARRAY['grievance_id']::text[], 'grievances', ARRAY['id']::text[], NULL::text, NULL::text),
        ('grievance_attachment_audit', 'grievance_attachment_audit_attachment_grievance_fkey', 'f', ARRAY['attachment_id', 'grievance_id']::text[], 'grievance_attachments', ARRAY['id', 'grievance_id']::text[], NULL::text, NULL::text),
        ('grievance_attachment_audit', 'grievance_attachment_audit_actor_user_id_fkey', 'f', ARRAY['actor_user_id']::text[], 'profiles', ARRAY['id']::text[], NULL::text, NULL::text),
        ('grievance_attachments', 'grievance_attachments_evidence_type_check', 'c', NULL::text[], NULL::text, NULL::text[], 'CHECK (evidence_type = ANY (ARRAY[''CITIZEN_INITIAL'', ''CITIZEN_ADDITIONAL'', ''OFFICER_RESOLUTION'', ''CITIZEN_DISPUTE'', ''CITIZEN_REOPEN'']))', 'CHECK (evidence_type = ANY (ARRAY[''CITIZEN_INITIAL'', ''CITIZEN_ADDITIONAL'', ''OFFICER_RESOLUTION'', ''CITIZEN_DISPUTE'', ''CITIZEN_REOPEN'']))'),
        ('grievance_attachments', 'grievance_attachments_bucket_check', 'c', NULL::text[], NULL::text, NULL::text[], 'CHECK (storage_bucket ~ ''^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$'')', 'CHECK (storage_bucket ~ ''^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$'')'),
        ('grievance_attachments', 'grievance_attachments_object_key_check', 'c', NULL::text[], NULL::text, NULL::text[], 'CHECK (storage_object_key ~ ''^v1/[0-9a-f]{4}/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/image\.webp$'')', 'CHECK (storage_object_key ~ ''^v1/[0-9a-f]{4}/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/image\.webp$'')'),
        ('grievance_attachments', 'grievance_attachments_thumb_key_check', 'c', NULL::text[], NULL::text, NULL::text[], 'CHECK (thumbnail_object_key ~ ''^v1/[0-9a-f]{4}/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/thumbnail\.webp$'')', 'CHECK (thumbnail_object_key ~ ''^v1/[0-9a-f]{4}/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/thumbnail\.webp$'')'),
        ('grievance_attachments', 'grievance_attachments_distinct_keys_check', 'c', NULL::text[], NULL::text, NULL::text[], 'CHECK (storage_object_key <> thumbnail_object_key)', 'CHECK (storage_object_key <> thumbnail_object_key)'),
        ('grievance_attachments', 'grievance_attachments_source_mime_check', 'c', NULL::text[], NULL::text, NULL::text[], 'CHECK (source_mime_type = ANY (ARRAY[''image/jpeg'', ''image/png'', ''image/webp'']))', 'CHECK (source_mime_type = ANY (ARRAY[''image/jpeg'', ''image/png'', ''image/webp'']))'),
        ('grievance_attachments', 'grievance_attachments_source_size_check', 'c', NULL::text[], NULL::text, NULL::text[], 'CHECK (source_size_bytes > 0 AND source_size_bytes <= 20971520)', 'CHECK (source_size_bytes > 0 AND source_size_bytes <= 20971520)'),
        ('grievance_attachments', 'grievance_attachments_source_sha256_check', 'c', NULL::text[], NULL::text, NULL::text[], 'CHECK (source_sha256 ~ ''^[0-9a-f]{64}$'')', 'CHECK (source_sha256 ~ ''^[0-9a-f]{64}$'')'),
        ('grievance_attachments', 'grievance_attachments_mime_check', 'c', NULL::text[], NULL::text, NULL::text[], 'CHECK (mime_type = ANY (ARRAY[''image/webp'', ''image/jpeg'', ''image/png'']))', 'CHECK (mime_type = ANY (ARRAY[''image/webp'', ''image/jpeg'', ''image/png'']))'),
        ('grievance_attachments', 'grievance_attachments_file_size_check', 'c', NULL::text[], NULL::text, NULL::text[], 'CHECK (file_size_bytes > 0 AND file_size_bytes <= 5242880)', 'CHECK (file_size_bytes > 0 AND file_size_bytes <= 5242880)'),
        ('grievance_attachments', 'grievance_attachments_thumb_size_check', 'c', NULL::text[], NULL::text, NULL::text[], 'CHECK (thumbnail_size_bytes > 0 AND thumbnail_size_bytes <= 5242880)', 'CHECK (thumbnail_size_bytes > 0 AND thumbnail_size_bytes <= 5242880)'),
        ('grievance_attachments', 'grievance_attachments_dimensions_check', 'c', NULL::text[], NULL::text, NULL::text[], 'CHECK (width > 0 AND width <= 8192 AND height > 0 AND height <= 8192 AND thumbnail_width > 0 AND thumbnail_width <= 1024 AND thumbnail_height > 0 AND thumbnail_height <= 1024)', 'CHECK (width > 0 AND width <= 8192 AND height > 0 AND height <= 8192 AND thumbnail_width > 0 AND thumbnail_width <= 1024 AND thumbnail_height > 0 AND thumbnail_height <= 1024)'),
        ('grievance_attachments', 'grievance_attachments_content_sha256_check', 'c', NULL::text[], NULL::text, NULL::text[], 'CHECK (content_sha256 ~ ''^[0-9a-f]{64}$'')', 'CHECK (content_sha256 ~ ''^[0-9a-f]{64}$'')'),
        ('grievance_attachments', 'grievance_attachments_thumb_sha256_check', 'c', NULL::text[], NULL::text, NULL::text[], 'CHECK (thumbnail_sha256 ~ ''^[0-9a-f]{64}$'')', 'CHECK (thumbnail_sha256 ~ ''^[0-9a-f]{64}$'')'),
        ('grievance_attachments', 'grievance_attachments_caption_check', 'c', NULL::text[], NULL::text, NULL::text[], 'CHECK (caption IS NULL OR (length(btrim(caption)) >= 1 AND length(btrim(caption)) <= 300 AND caption = btrim(caption) AND strpos(caption, ''<'') = 0 AND strpos(caption, ''>'') = 0))', 'CHECK (caption IS NULL OR length(btrim(caption)) >= 1 AND length(btrim(caption)) <= 300 AND caption = btrim(caption) AND strpos(caption, ''<'') = 0 AND strpos(caption, ''>'') = 0)'),
        ('grievance_attachments', 'grievance_attachments_status_check', 'c', NULL::text[], NULL::text, NULL::text[], 'CHECK (upload_status = ANY (ARRAY[''PENDING'', ''READY'', ''LINKED'', ''FAILED'', ''DELETE_PENDING'', ''DELETED'', ''EXPIRED'']))', 'CHECK (upload_status = ANY (ARRAY[''PENDING'', ''READY'', ''LINKED'', ''FAILED'', ''DELETE_PENDING'', ''DELETED'', ''EXPIRED'']))'),
        ('grievance_attachments', 'grievance_attachments_fingerprint_check', 'c', NULL::text[], NULL::text, NULL::text[], 'CHECK (request_fingerprint ~ ''^[0-9a-f]{64}$'')', 'CHECK (request_fingerprint ~ ''^[0-9a-f]{64}$'')'),
        ('grievance_attachments', 'grievance_attachments_failure_code_check', 'c', NULL::text[], NULL::text, NULL::text[], 'CHECK (failure_code IS NULL OR (length(btrim(failure_code)) >= 1 AND length(btrim(failure_code)) <= 64 AND failure_code = btrim(failure_code)))', 'CHECK (failure_code IS NULL OR length(btrim(failure_code)) >= 1 AND length(btrim(failure_code)) <= 64 AND failure_code = btrim(failure_code))'),
        ('grievance_attachments', 'grievance_attachments_timestamps_check', 'c', NULL::text[], NULL::text, NULL::text[], 'CHECK (updated_at >= created_at AND pending_expires_at >= created_at AND (processing_lease_expires_at IS NULL OR processing_lease_expires_at >= created_at) AND (finalized_at IS NULL OR finalized_at >= created_at) AND (deleted_at IS NULL OR deleted_at >= created_at))', 'CHECK (updated_at >= created_at AND pending_expires_at >= created_at AND (processing_lease_expires_at IS NULL OR processing_lease_expires_at >= created_at) AND (finalized_at IS NULL OR finalized_at >= created_at) AND (deleted_at IS NULL OR deleted_at >= created_at))'),
        ('grievance_attachments', 'grievance_attachments_state_fields_check', 'c', NULL::text[], NULL::text, NULL::text[], 'CHECK ((upload_status = ''PENDING'' AND deleted_at IS NULL AND deleted_by IS NULL) OR (upload_status = ''READY'' AND storage_object_written IS TRUE AND thumbnail_object_written IS TRUE AND finalized_at IS NOT NULL AND deleted_at IS NULL AND deleted_by IS NULL) OR (upload_status = ''LINKED'' AND storage_object_written IS TRUE AND thumbnail_object_written IS TRUE AND finalized_at IS NOT NULL AND deleted_at IS NULL AND deleted_by IS NULL) OR (upload_status = ''FAILED'' AND deleted_at IS NULL AND deleted_by IS NULL) OR (upload_status = ''EXPIRED'' AND deleted_at IS NULL AND deleted_by IS NULL) OR upload_status = ''DELETE_PENDING'' OR (upload_status = ''DELETED'' AND deleted_at IS NOT NULL AND storage_object_written IS FALSE AND thumbnail_object_written IS FALSE))', 'CHECK (upload_status = ''PENDING'' AND deleted_at IS NULL AND deleted_by IS NULL OR upload_status = ''READY'' AND storage_object_written IS TRUE AND thumbnail_object_written IS TRUE AND finalized_at IS NOT NULL AND deleted_at IS NULL AND deleted_by IS NULL OR upload_status = ''LINKED'' AND storage_object_written IS TRUE AND thumbnail_object_written IS TRUE AND finalized_at IS NOT NULL AND deleted_at IS NULL AND deleted_by IS NULL OR upload_status = ''FAILED'' AND deleted_at IS NULL AND deleted_by IS NULL OR upload_status = ''EXPIRED'' AND deleted_at IS NULL AND deleted_by IS NULL OR upload_status = ''DELETE_PENDING'' OR upload_status = ''DELETED'' AND deleted_at IS NOT NULL AND storage_object_written IS FALSE AND thumbnail_object_written IS FALSE)'),
        ('grievance_attachments', 'grievance_attachments_workflow_scope_check', 'c', NULL::text[], NULL::text, NULL::text[], 'CHECK ((evidence_type = ANY (ARRAY[''CITIZEN_INITIAL'', ''CITIZEN_ADDITIONAL'']) AND assignment_id IS NULL AND resolution_id IS NULL AND feedback_id IS NULL AND reopening_id IS NULL) OR (evidence_type = ''OFFICER_RESOLUTION'' AND assignment_id IS NOT NULL AND feedback_id IS NULL AND reopening_id IS NULL AND (upload_status <> ''LINKED'' OR resolution_id IS NOT NULL)) OR (evidence_type = ''CITIZEN_DISPUTE'' AND assignment_id IS NULL AND resolution_id IS NOT NULL AND (upload_status <> ''LINKED'' OR (feedback_id IS NOT NULL AND reopening_id IS NOT NULL))) OR (evidence_type = ''CITIZEN_REOPEN'' AND assignment_id IS NULL AND resolution_id IS NOT NULL AND feedback_id IS NULL AND (upload_status <> ''LINKED'' OR reopening_id IS NOT NULL)))', 'CHECK ((evidence_type = ANY (ARRAY[''CITIZEN_INITIAL'', ''CITIZEN_ADDITIONAL''])) AND assignment_id IS NULL AND resolution_id IS NULL AND feedback_id IS NULL AND reopening_id IS NULL OR evidence_type = ''OFFICER_RESOLUTION'' AND assignment_id IS NOT NULL AND feedback_id IS NULL AND reopening_id IS NULL AND (upload_status <> ''LINKED'' OR resolution_id IS NOT NULL) OR evidence_type = ''CITIZEN_DISPUTE'' AND assignment_id IS NULL AND resolution_id IS NOT NULL AND (upload_status <> ''LINKED'' OR feedback_id IS NOT NULL AND reopening_id IS NOT NULL) OR evidence_type = ''CITIZEN_REOPEN'' AND assignment_id IS NULL AND resolution_id IS NOT NULL AND feedback_id IS NULL AND (upload_status <> ''LINKED'' OR reopening_id IS NOT NULL))'),
        ('grievance_attachments', 'grievance_attachments_version_check', 'c', NULL::text[], NULL::text, NULL::text[], 'CHECK (version >= 1)', 'CHECK (version >= 1)'),
        ('grievance_attachment_audit', 'grievance_attachment_audit_event_type_check', 'c', NULL::text[], NULL::text, NULL::text[], 'CHECK (event_type = ANY (ARRAY[''UPLOAD_RESERVED'', ''UPLOAD_COMPLETED'', ''UPLOAD_FAILED'', ''EVIDENCE_LINKED'', ''EVIDENCE_DELETED'', ''ACCESS_AUTHORIZED'', ''ACCESS_DENIED'', ''SIGNED_ACCESS_ISSUED'', ''CLEANUP_COMPLETED'']))', 'CHECK (event_type = ANY (ARRAY[''UPLOAD_RESERVED'', ''UPLOAD_COMPLETED'', ''UPLOAD_FAILED'', ''EVIDENCE_LINKED'', ''EVIDENCE_DELETED'', ''ACCESS_AUTHORIZED'', ''ACCESS_DENIED'', ''SIGNED_ACCESS_ISSUED'', ''CLEANUP_COMPLETED'']))'),
        ('grievance_attachment_audit', 'grievance_attachment_audit_actor_role_check', 'c', NULL::text[], NULL::text, NULL::text[], 'CHECK (actor_role = ANY (ARRAY[''CITIZEN'', ''OFFICER'', ''SUPERVISOR'', ''ADMIN'', ''SYSTEM'', ''ANONYMOUS'']))', 'CHECK (actor_role = ANY (ARRAY[''CITIZEN'', ''OFFICER'', ''SUPERVISOR'', ''ADMIN'', ''SYSTEM'', ''ANONYMOUS'']))'),
        ('grievance_attachment_audit', 'grievance_attachment_audit_variant_check', 'c', NULL::text[], NULL::text, NULL::text[], 'CHECK (variant IS NULL OR (variant = ANY (ARRAY[''thumbnail'', ''full''])))', 'CHECK (variant IS NULL OR variant = ANY (ARRAY[''thumbnail'', ''full'']))'),
        ('grievance_attachment_audit', 'grievance_attachment_audit_detail_code_check', 'c', NULL::text[], NULL::text, NULL::text[], 'CHECK (detail_code IS NULL OR (length(btrim(detail_code)) >= 1 AND length(btrim(detail_code)) <= 64 AND detail_code = btrim(detail_code)))', 'CHECK (detail_code IS NULL OR length(btrim(detail_code)) >= 1 AND length(btrim(detail_code)) <= 64 AND detail_code = btrim(detail_code))')
) AS req(table_name, conname, contype, src_cols, ref_table, ref_cols, expected_check_1, expected_check_2)
ORDER BY req.table_name, req.contype, req.conname;

-- 04. Required indexes (13 indexes, exact btree/uniqueness/ordered key expressions & directions/case-sensitive & precedence-preserving predicate)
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
              SELECT pg_catalog.array_agg(
                  pg_catalog.btrim(
                      pg_catalog.regexp_replace(
                          pg_catalog.replace(
                              pg_catalog.replace(
                                  pg_catalog.replace(
                                      pg_catalog.pg_get_indexdef(i.indexrelid, u.ord::integer, true),
                                      'pg_catalog.', ''
                                  ),
                                  '::uuid', ''
                              ),
                              '::text', ''
                          ),
                          '\s+', ' ', 'g'
                      )
                  ) || CASE WHEN (u.opt & 1) = 1 THEN ' DESC' ELSE ' ASC' END
                  ORDER BY u.ord
              )
              FROM unnest(i.indoption::int2[]) WITH ORDINALITY AS u(opt, ord)
              WHERE u.ord <= i.indnkeyatts
          ) = req.expected_keys
          AND pg_catalog.btrim(
              pg_catalog.regexp_replace(
                  pg_catalog.replace(
                      pg_catalog.replace(
                          pg_catalog.replace(
                              COALESCE(pg_catalog.pg_get_expr(i.indpred, i.indrelid, true), ''),
                              'pg_catalog.', ''
                          ),
                          '::text[]', ''
                      ),
                      '::text', ''
                  ),
                  '\s+', ' ', 'g'
              )
          ) = req.expected_pred
    ) AS index_ok
FROM (
    VALUES
        ('grievance_attachments', 'grievance_attachments_grievance_list_idx', false, ARRAY['grievance_id ASC', 'evidence_type ASC', 'created_at DESC', 'id ASC']::text[], ''),
        ('grievance_attachments', 'grievance_attachments_status_idx', false, ARRAY['upload_status ASC', 'created_at DESC', 'id ASC']::text[], ''),
        ('grievance_attachments', 'grievance_attachments_assignment_idx', false, ARRAY['assignment_id ASC', 'upload_status ASC', 'id ASC']::text[], 'assignment_id IS NOT NULL'),
        ('grievance_attachments', 'grievance_attachments_resolution_idx', false, ARRAY['resolution_id ASC', 'evidence_type ASC', 'id ASC']::text[], 'resolution_id IS NOT NULL'),
        ('grievance_attachments', 'grievance_attachments_feedback_idx', false, ARRAY['feedback_id ASC', 'id ASC']::text[], 'feedback_id IS NOT NULL'),
        ('grievance_attachments', 'grievance_attachments_reopening_idx', false, ARRAY['reopening_id ASC', 'id ASC']::text[], 'reopening_id IS NOT NULL'),
        ('grievance_attachments', 'grievance_attachments_uploader_idx', false, ARRAY['uploaded_by ASC', 'created_at DESC', 'id ASC']::text[], ''),
        ('grievance_attachments', 'grievance_attachments_pending_cleanup_idx', false, ARRAY['pending_expires_at ASC', 'id ASC']::text[], 'upload_status = ANY (ARRAY[''PENDING'', ''FAILED'', ''EXPIRED'', ''DELETE_PENDING''])'),
        ('grievance_attachments', 'grievance_attachments_ready_cleanup_idx', false, ARRAY['finalized_at ASC', 'id ASC']::text[], 'upload_status = ''READY'''),
        ('grievance_attachments', 'grievance_attachments_idempotency_uidx', true, ARRAY['uploaded_by ASC', 'idempotency_key ASC']::text[], 'idempotency_key IS NOT NULL'),
        ('grievance_attachments', 'grievance_attachments_active_dedup_uidx', true, ARRAY['grievance_id ASC', 'evidence_type ASC', 'COALESCE(assignment_id, ''00000000-0000-0000-0000-000000000000'') ASC', 'COALESCE(resolution_id, ''00000000-0000-0000-0000-000000000000'') ASC', 'content_sha256 ASC']::text[], 'upload_status = ANY (ARRAY[''PENDING'', ''READY'', ''LINKED''])'),
        ('grievance_attachment_audit', 'grievance_attachment_audit_att_chronology_idx', false, ARRAY['attachment_id ASC', 'occurred_at DESC', 'id ASC']::text[], ''),
        ('grievance_attachment_audit', 'grievance_attachment_audit_grv_chronology_idx', false, ARRAY['grievance_id ASC', 'occurred_at DESC', 'id ASC']::text[], '')
) AS req(table_name, index_name, is_unique, expected_keys, expected_pred)
ORDER BY req.table_name, req.index_name;

-- 05. Integrity triggers (ordinary mode tgenabled='O', timing, event, row-level) and hardened SECURITY INVOKER functions with revoked client EXECUTE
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
          AND tg.tgenabled = 'O'
          AND tg.tgtype = req.expected_tgtype
          AND pn.nspname = 'app'
          AND p.proname = req.function_name
          AND NOT p.prosecdef
          AND 'search_path=pg_catalog' = ANY (COALESCE(p.proconfig, ARRAY[]::text[]))
          AND NOT EXISTS (
              SELECT 1
              FROM pg_catalog.pg_roles r
              WHERE r.rolname IN ('anon', 'authenticated')
                AND pg_catalog.has_function_privilege(r.rolname, p.oid, 'EXECUTE')
          )
          AND NOT EXISTS (
              SELECT 1
              FROM pg_catalog.aclexplode(COALESCE(p.proacl, pg_catalog.acldefault('f', p.proowner))) AS acl
              WHERE acl.grantee = 0
          )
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
