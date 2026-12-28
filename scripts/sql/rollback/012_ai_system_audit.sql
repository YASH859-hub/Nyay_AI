-- ============================================================
-- NYAY SAATHI
-- PHASE 6.5 — GUARDED ROLLBACK FOR MIGRATION 012 (DISPOSABLE DATABASES ONLY)
--
-- NEVER run on hosted Supabase.
-- Refuses execution unless app.allow_ai_audit_rollback = 'true'
-- and both AI audit tables are completely empty.
-- Does not use CASCADE.
-- ============================================================

BEGIN;

SET LOCAL lock_timeout = '10s';
SET LOCAL statement_timeout = '60s';
SET LOCAL search_path = pg_catalog;

DO $guard$
DECLARE
    tbl_name text;
    runs_cnt bigint := 0;
    events_cnt bigint := 0;
BEGIN
    IF pg_catalog.current_setting('app.allow_ai_audit_rollback', true) IS DISTINCT FROM 'true' THEN
        RAISE EXCEPTION 'Rollback blocked: set app.allow_ai_audit_rollback = ''true'' explicitly in a disposable test database.';
    END IF;

    FOREACH tbl_name IN ARRAY ARRAY[
        'ai_execution_events',
        'ai_execution_runs'
    ]
    LOOP
        IF pg_catalog.to_regclass('app.' || tbl_name) IS NOT NULL THEN
            EXECUTE pg_catalog.format('LOCK TABLE app.%I IN ACCESS EXCLUSIVE MODE', tbl_name);
        END IF;
    END LOOP;

    IF pg_catalog.to_regclass('app.ai_execution_events') IS NOT NULL THEN
        SELECT COUNT(*) INTO events_cnt FROM app.ai_execution_events;
    END IF;
    IF pg_catalog.to_regclass('app.ai_execution_runs') IS NOT NULL THEN
        SELECT COUNT(*) INTO runs_cnt FROM app.ai_execution_runs;
    END IF;

    IF runs_cnt > 0 OR events_cnt > 0 THEN
        RAISE EXCEPTION 'Rollback blocked: AI_SYSTEM audit tables contain existing records (runs=%, events=%).', runs_cnt, events_cnt;
    END IF;
END;
$guard$;

DROP TRIGGER IF EXISTS trg_ai_execution_events_prevent_truncate ON app.ai_execution_events;
DROP TRIGGER IF EXISTS trg_ai_execution_events_prevent_delete ON app.ai_execution_events;
DROP TRIGGER IF EXISTS trg_ai_execution_events_prevent_update ON app.ai_execution_events;
DROP TRIGGER IF EXISTS trg_ai_execution_events_prepare_insert ON app.ai_execution_events;

DROP TRIGGER IF EXISTS trg_ai_execution_runs_prevent_truncate ON app.ai_execution_runs;
DROP TRIGGER IF EXISTS trg_ai_execution_runs_prevent_delete ON app.ai_execution_runs;
DROP TRIGGER IF EXISTS trg_ai_execution_runs_prevent_update ON app.ai_execution_runs;

DROP TABLE IF EXISTS app.ai_execution_events;
DROP TABLE IF EXISTS app.ai_execution_runs;

DROP FUNCTION IF EXISTS app.prepare_ai_execution_event_insert();
DROP FUNCTION IF EXISTS app.prevent_ai_audit_mutation();

COMMIT;
