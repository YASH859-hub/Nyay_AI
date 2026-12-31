-- ============================================================
-- NYAY SAATHI
-- E07 — GUARDED ROLLBACK FOR MIGRATION 020
--
-- Disposable databases only. Requires explicit opt-in and refuses
-- to drop either escalation table if it contains any rows.
-- Drops only the two E07 tables and their dedicated trigger function.
-- Does not use CASCADE.
-- ============================================================

BEGIN;

SET LOCAL lock_timeout = '10s';
SET LOCAL statement_timeout = '60s';
SET LOCAL search_path = pg_catalog;

DO $guard$
DECLARE
    state_count bigint := 0;
    history_count bigint := 0;
    history_function oid;
BEGIN
    IF pg_catalog.current_setting(
        'app.allow_grievance_escalation_rollback',
        true
    ) IS DISTINCT FROM 'true' THEN
        RAISE EXCEPTION
            'Rollback blocked: explicitly set app.allow_grievance_escalation_rollback = ''true'' in a disposable database.';
    END IF;

    IF pg_catalog.to_regclass('app.grievance_escalation_state') IS NOT NULL THEN
        LOCK TABLE app.grievance_escalation_state IN ACCESS EXCLUSIVE MODE;
        SELECT COUNT(*) INTO state_count
        FROM app.grievance_escalation_state;
    END IF;
    IF pg_catalog.to_regclass('app.grievance_escalation_history') IS NOT NULL THEN
        LOCK TABLE app.grievance_escalation_history IN ACCESS EXCLUSIVE MODE;
        SELECT COUNT(*) INTO history_count
        FROM app.grievance_escalation_history;
    END IF;

    IF state_count > 0 OR history_count > 0 THEN
        RAISE EXCEPTION
            'Rollback blocked: E07 escalation tables contain rows (state=%, history=%).',
            state_count,
            history_count;
    END IF;

    history_function := pg_catalog.to_regprocedure(
        'app.prevent_grievance_escalation_history_mutation()'
    )::oid;
    IF EXISTS (
        SELECT 1
        FROM pg_catalog.pg_trigger AS t
        JOIN pg_catalog.pg_class AS c ON c.oid = t.tgrelid
        JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
        WHERE n.nspname = 'app'
          AND c.relname IN (
              'grievance_escalation_state',
              'grievance_escalation_history'
          )
          AND NOT t.tgisinternal
          AND (
              c.relname = 'grievance_escalation_state'
              OR t.tgname NOT IN (
                  'trg_grievance_escalation_history_prevent_update',
                  'trg_grievance_escalation_history_prevent_delete',
                  'trg_grievance_escalation_history_prevent_truncate'
              )
          )
    ) THEN
        RAISE EXCEPTION
            'Rollback blocked: unexpected trigger exists on an E07 escalation table.';
    END IF;

    IF EXISTS (
        SELECT 1
        FROM (
            VALUES
                ('trg_grievance_escalation_history_prevent_update', 19),
                ('trg_grievance_escalation_history_prevent_delete', 11),
                ('trg_grievance_escalation_history_prevent_truncate', 34)
        ) AS expected(trigger_name, trigger_type)
        JOIN pg_catalog.pg_trigger AS t ON t.tgname = expected.trigger_name
        JOIN pg_catalog.pg_class AS c ON c.oid = t.tgrelid
        JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
        WHERE n.nspname = 'app'
          AND c.relname = 'grievance_escalation_history'
          AND NOT t.tgisinternal
          AND (
              t.tgfoid IS DISTINCT FROM history_function
              OR t.tgtype <> expected.trigger_type
              OR t.tgenabled <> 'O'
          )
    ) THEN
        RAISE EXCEPTION
            'Rollback blocked: an E07 history trigger differs from its migration definition.';
    END IF;

    IF EXISTS (
        SELECT 1
        FROM pg_catalog.pg_index AS i
        JOIN pg_catalog.pg_class AS tbl ON tbl.oid = i.indrelid
        JOIN pg_catalog.pg_namespace AS n ON n.oid = tbl.relnamespace
        JOIN pg_catalog.pg_class AS idx ON idx.oid = i.indexrelid
        WHERE n.nspname = 'app'
          AND tbl.relname IN (
              'grievance_escalation_state',
              'grievance_escalation_history'
          )
          AND NOT (
              (
                  tbl.relname = 'grievance_escalation_state'
                  AND idx.relname IN (
                      'grievance_escalation_state_pkey',
                      'grievance_escalation_state_status_stage_idx'
                  )
              )
              OR (
                  tbl.relname = 'grievance_escalation_history'
                  AND idx.relname IN (
                      'grievance_escalation_history_pkey',
                      'grievance_escalation_history_grievance_transition_key_key',
                      'grievance_escalation_history_grievance_time_idx',
                      'grievance_escalation_history_source_event_idx'
                  )
              )
          )
    ) THEN
        RAISE EXCEPTION
            'Rollback blocked: unexpected index exists on an E07 escalation table.';
    END IF;

    IF history_function IS NOT NULL AND EXISTS (
        SELECT 1
        FROM pg_catalog.pg_trigger AS t
        JOIN pg_catalog.pg_class AS c ON c.oid = t.tgrelid
        JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
        WHERE t.tgfoid = history_function
          AND NOT t.tgisinternal
          AND (n.nspname <> 'app' OR c.relname <> 'grievance_escalation_history')
    ) THEN
        RAISE EXCEPTION
            'Rollback blocked: the E07 trigger function is attached to another object.';
    END IF;
END;
$guard$;

DROP TABLE IF EXISTS app.grievance_escalation_history;
DROP TABLE IF EXISTS app.grievance_escalation_state;
DROP FUNCTION IF EXISTS app.prevent_grievance_escalation_history_mutation();

COMMIT;
