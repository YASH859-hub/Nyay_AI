-- ============================================================
-- NYAY SAATHI
-- PHASE 6.3 — GUARDED ROLLBACK FOR MIGRATION 011 (DISPOSABLE DATABASES ONLY)
--
-- NEVER run on hosted Supabase without reviewing Storage cleanup first.
-- NOTE: PostgreSQL rollback removes database metadata only; it NEVER deletes
-- externally stored Supabase Storage objects (run scripts/cleanup_grievance_evidence.py
-- or inspect Storage manually if cleaning disposable test buckets).
--
-- Refuses execution unless app.allow_evidence_rollback = 'true'
-- and both evidence tables are completely empty.
-- ============================================================

BEGIN;

SET LOCAL lock_timeout = '10s';
SET LOCAL statement_timeout = '60s';
SET LOCAL search_path = pg_catalog;

DO $guard$
DECLARE
    tbl_name text;
    att_cnt bigint := 0;
    aud_cnt bigint := 0;
BEGIN
    IF pg_catalog.current_setting('app.allow_evidence_rollback', true) IS DISTINCT FROM 'true' THEN
        RAISE EXCEPTION 'Rollback blocked: set app.allow_evidence_rollback = ''true'' explicitly in a disposable test database.';
    END IF;

    FOREACH tbl_name IN ARRAY ARRAY[
        'grievance_attachment_audit',
        'grievance_attachments'
    ]
    LOOP
        IF pg_catalog.to_regclass('app.' || tbl_name) IS NOT NULL THEN
            EXECUTE pg_catalog.format('LOCK TABLE app.%I IN ACCESS EXCLUSIVE MODE', tbl_name);
        END IF;
    END LOOP;

    IF pg_catalog.to_regclass('app.grievance_attachments') IS NOT NULL THEN
        SELECT COUNT(*) INTO att_cnt FROM app.grievance_attachments;
    END IF;
    IF pg_catalog.to_regclass('app.grievance_attachment_audit') IS NOT NULL THEN
        SELECT COUNT(*) INTO aud_cnt FROM app.grievance_attachment_audit;
    END IF;

    IF att_cnt > 0 OR aud_cnt > 0 THEN
        RAISE EXCEPTION 'Rollback blocked: evidence attachment or audit tables contain existing records.';
    END IF;
END;
$guard$;

DROP TRIGGER IF EXISTS trg_grievance_attachment_audit_prevent_delete ON app.grievance_attachment_audit;
DROP TRIGGER IF EXISTS trg_grievance_attachment_audit_prevent_update ON app.grievance_attachment_audit;
DROP TRIGGER IF EXISTS trg_grievance_attachments_prevent_delete ON app.grievance_attachments;
DROP TRIGGER IF EXISTS trg_grievance_attachments_integrity ON app.grievance_attachments;

DROP TABLE IF EXISTS app.grievance_attachment_audit;
DROP TABLE IF EXISTS app.grievance_attachments;

DROP FUNCTION IF EXISTS app.enforce_grievance_attachment_audit_append_only();
DROP FUNCTION IF EXISTS app.prevent_grievance_evidence_delete();
DROP FUNCTION IF EXISTS app.enforce_grievance_attachment_integrity();

COMMIT;
