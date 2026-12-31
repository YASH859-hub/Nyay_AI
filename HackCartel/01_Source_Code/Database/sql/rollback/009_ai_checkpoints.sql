-- ============================================================
-- NYAY SAATHI
-- PHASE 6 — GUARDED ROLLBACK FOR MIGRATION 009 (DISPOSABLE DATABASES ONLY)
--
-- NEVER run on hosted Supabase.
-- Refuses execution unless app.allow_ai_checkpoint_rollback = 'true'
-- and checkpoint tables are empty.
-- ============================================================

BEGIN;

SET LOCAL lock_timeout = '10s';
SET LOCAL statement_timeout = '60s';
SET LOCAL search_path = pg_catalog;

DO $guard$
DECLARE
    cp_cnt bigint := 0;
    blob_cnt bigint := 0;
    write_cnt bigint := 0;
BEGIN
    IF pg_catalog.current_setting('app.allow_ai_checkpoint_rollback', true) IS DISTINCT FROM 'true' THEN
        RAISE EXCEPTION 'Rollback blocked: set app.allow_ai_checkpoint_rollback = ''true'' explicitly in a disposable test database.';
    END IF;

    IF pg_catalog.to_regclass('app.checkpoints') IS NOT NULL THEN
        SELECT COUNT(*) INTO cp_cnt FROM app.checkpoints;
    END IF;
    IF pg_catalog.to_regclass('app.checkpoint_blobs') IS NOT NULL THEN
        SELECT COUNT(*) INTO blob_cnt FROM app.checkpoint_blobs;
    END IF;
    IF pg_catalog.to_regclass('app.checkpoint_writes') IS NOT NULL THEN
        SELECT COUNT(*) INTO write_cnt FROM app.checkpoint_writes;
    END IF;

    IF cp_cnt > 0 OR blob_cnt > 0 OR write_cnt > 0 THEN
        RAISE EXCEPTION 'Rollback blocked: AI checkpoint tables contain existing records.';
    END IF;
END;
$guard$;

DROP TABLE IF EXISTS app.checkpoint_writes;
DROP TABLE IF EXISTS app.checkpoint_blobs;
DROP TABLE IF EXISTS app.checkpoints;
DROP TABLE IF EXISTS app.checkpoint_migrations;

COMMIT;
