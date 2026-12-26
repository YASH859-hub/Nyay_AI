-- Phase 4A.1 rollback. MANUAL, REVIEWED, AND DESTRUCTIVE.
-- Before running:
--   SET app.allow_embeddings_rollback = 'true';
-- This guard is session-local and fails closed if missing, empty, false, or invalid.
-- Refuses to drop a populated table unless app.allow_populated_embeddings_rollback = 'true'
-- is also explicitly set in the current session.
-- Does NOT drop pgvector, app.mock_grievance_history, reference tables, or identity tables.

BEGIN;

DO $$
BEGIN
    IF pg_catalog.current_setting(
        'app.allow_embeddings_rollback',
        true
    ) IS DISTINCT FROM 'true' THEN
        RAISE EXCEPTION
            'Rollback blocked: explicit session authorization app.allow_embeddings_rollback = true is required';
    END IF;

    IF to_regclass('app.grievance_history_embeddings') IS NOT NULL
       AND EXISTS (SELECT 1 FROM app.grievance_history_embeddings LIMIT 1)
       AND pg_catalog.current_setting(
           'app.allow_populated_embeddings_rollback',
           true
       ) IS DISTINCT FROM 'true' THEN
        RAISE EXCEPTION
            'Rollback blocked: app.grievance_history_embeddings contains rows';
    END IF;
END;
$$;

DROP INDEX IF EXISTS app.grievance_history_embeddings_hnsw_cosine_idx;

DO $$
BEGIN
    IF to_regclass('app.grievance_history_embeddings') IS NOT NULL THEN
        DROP TRIGGER IF EXISTS grievance_history_embeddings_set_updated_at
            ON app.grievance_history_embeddings;
    END IF;
END;
$$;

DROP TABLE IF EXISTS app.grievance_history_embeddings;
DROP FUNCTION IF EXISTS app.set_history_embeddings_updated_at();

COMMIT;
