-- ============================================================
-- NYAY SAATHI
-- EXTENSION 01 — GUARDED ROLLBACK FOR MIGRATION 013 (DISPOSABLE DATABASES ONLY)
--
-- NEVER run on hosted Supabase.
-- Refuses execution unless app.allow_live_policy_rollback = 'true'
-- and all live policy tables are empty. Does not use CASCADE.
-- ============================================================

BEGIN;

SET LOCAL lock_timeout = '10s';
SET LOCAL statement_timeout = '60s';
SET LOCAL search_path = pg_catalog;

DO $guard$
DECLARE
    tbl_name text;
    row_cnt bigint := 0;
    total_cnt bigint := 0;
BEGIN
    IF pg_catalog.current_setting('app.allow_live_policy_rollback', true) IS DISTINCT FROM 'true' THEN
        RAISE EXCEPTION 'Rollback blocked: set app.allow_live_policy_rollback = ''true'' explicitly in a disposable test database.';
    END IF;

    FOREACH tbl_name IN ARRAY ARRAY[
        'policy_reconciliation_deliveries',
        'grievance_policy_history',
        'grievance_field_answers',
        'grievance_effective_policies',
        'policy_activation_events',
        'policy_local_rules',
        'policy_categories',
        'policy_fields',
        'policy_departments',
        'policy_versions'
    ]
    LOOP
        IF pg_catalog.to_regclass('app.' || tbl_name) IS NOT NULL THEN
            EXECUTE pg_catalog.format('LOCK TABLE app.%I IN ACCESS EXCLUSIVE MODE', tbl_name);
            EXECUTE pg_catalog.format('SELECT COUNT(*) FROM app.%I', tbl_name) INTO row_cnt;
            total_cnt := total_cnt + row_cnt;
        END IF;
    END LOOP;

    IF total_cnt > 0 THEN
        RAISE EXCEPTION 'Rollback blocked: live policy tables contain % existing rows.', total_cnt;
    END IF;
END;
$guard$;

DROP TRIGGER IF EXISTS trg_grievance_policy_history_prevent_truncate ON app.grievance_policy_history;
DROP TRIGGER IF EXISTS trg_grievance_policy_history_prevent_delete ON app.grievance_policy_history;
DROP TRIGGER IF EXISTS trg_grievance_policy_history_prevent_update ON app.grievance_policy_history;

DROP TRIGGER IF EXISTS trg_policy_activation_events_prevent_truncate ON app.policy_activation_events;
DROP TRIGGER IF EXISTS trg_policy_activation_events_prevent_delete ON app.policy_activation_events;
DROP TRIGGER IF EXISTS trg_policy_activation_events_prevent_update ON app.policy_activation_events;

DROP TRIGGER IF EXISTS trg_policy_reconciliation_deliveries_updated_at ON app.policy_reconciliation_deliveries;
DROP TRIGGER IF EXISTS trg_grievance_field_answers_updated_at ON app.grievance_field_answers;
DROP TRIGGER IF EXISTS trg_grievance_effective_policies_updated_at ON app.grievance_effective_policies;
DROP TRIGGER IF EXISTS trg_policy_versions_updated_at ON app.policy_versions;

DROP TABLE IF EXISTS app.policy_reconciliation_deliveries;
DROP TABLE IF EXISTS app.grievance_policy_history;
DROP TABLE IF EXISTS app.grievance_field_answers;
DROP TABLE IF EXISTS app.grievance_effective_policies;
DROP TABLE IF EXISTS app.policy_activation_events;
DROP TABLE IF EXISTS app.policy_local_rules;
DROP TABLE IF EXISTS app.policy_categories;
DROP TABLE IF EXISTS app.policy_fields;
DROP TABLE IF EXISTS app.policy_departments;
DROP TABLE IF EXISTS app.policy_versions;

DROP FUNCTION IF EXISTS app.prevent_live_policy_history_mutation();
DROP FUNCTION IF EXISTS app.set_live_policy_updated_at();

COMMIT;
