-- ============================================================
-- NYAY SAATHI
-- PHASE 5C — GUARDED ROLLBACK FOR MIGRATION 008 (DISPOSABLE DATABASES ONLY)
--
-- NEVER run on hosted Supabase.
-- Preserves all Phase 5A and Phase 5B tables and data intact.
-- Refuses execution unless app.allow_feedback_rollback = 'true'
-- and all Phase 5C tables are empty.
-- ============================================================

BEGIN;

SET LOCAL lock_timeout = '10s';
SET LOCAL statement_timeout = '60s';
SET LOCAL search_path = pg_catalog;

DO $guard$
DECLARE
    fb_cnt bigint := 0;
    reopen_cnt bigint := 0;
    req_cnt bigint := 0;
BEGIN
    IF pg_catalog.current_setting('app.allow_feedback_rollback', true) IS DISTINCT FROM 'true' THEN
        RAISE EXCEPTION 'Rollback blocked: set app.allow_feedback_rollback = ''true'' explicitly in a disposable test database.';
    END IF;

    IF pg_catalog.to_regclass('app.grievance_feedback') IS NOT NULL THEN
        SELECT COUNT(*) INTO fb_cnt FROM app.grievance_feedback;
    END IF;
    IF pg_catalog.to_regclass('app.grievance_reopenings') IS NOT NULL THEN
        SELECT COUNT(*) INTO reopen_cnt FROM app.grievance_reopenings;
    END IF;
    IF pg_catalog.to_regclass('app.grievance_feedback_requests') IS NOT NULL THEN
        SELECT COUNT(*) INTO req_cnt FROM app.grievance_feedback_requests;
    END IF;

    IF fb_cnt > 0 OR reopen_cnt > 0 OR req_cnt > 0 THEN
        RAISE EXCEPTION 'Rollback blocked: Phase 5C feedback tables contain existing records.';
    END IF;
END;
$guard$;

DO $drop_triggers$
BEGIN
    IF pg_catalog.to_regclass('app.grievance_feedback_requests') IS NOT NULL THEN
        DROP TRIGGER IF EXISTS grievance_feedback_requests_append_only_truncate ON app.grievance_feedback_requests;
        DROP TRIGGER IF EXISTS grievance_feedback_requests_append_only_row ON app.grievance_feedback_requests;
        DROP TRIGGER IF EXISTS grievance_feedback_requests_enforce_integrity ON app.grievance_feedback_requests;
    END IF;
    IF pg_catalog.to_regclass('app.grievance_reopenings') IS NOT NULL THEN
        DROP TRIGGER IF EXISTS grievance_reopenings_append_only_truncate ON app.grievance_reopenings;
        DROP TRIGGER IF EXISTS grievance_reopenings_append_only_row ON app.grievance_reopenings;
        DROP TRIGGER IF EXISTS grievance_reopenings_enforce_integrity ON app.grievance_reopenings;
    END IF;
    IF pg_catalog.to_regclass('app.grievance_feedback') IS NOT NULL THEN
        DROP TRIGGER IF EXISTS grievance_feedback_append_only_truncate ON app.grievance_feedback;
        DROP TRIGGER IF EXISTS grievance_feedback_append_only_row ON app.grievance_feedback;
        DROP TRIGGER IF EXISTS grievance_feedback_enforce_integrity ON app.grievance_feedback;
    END IF;
END;
$drop_triggers$;

DROP TABLE IF EXISTS app.grievance_feedback_requests;
DROP TABLE IF EXISTS app.grievance_reopenings;
DROP TABLE IF EXISTS app.grievance_feedback;

DROP FUNCTION IF EXISTS app.prevent_grievance_feedback_history_mutation();
DROP FUNCTION IF EXISTS app.enforce_grievance_feedback_request_integrity();
DROP FUNCTION IF EXISTS app.enforce_grievance_reopening_integrity();
DROP FUNCTION IF EXISTS app.enforce_grievance_feedback_integrity();

COMMIT;
