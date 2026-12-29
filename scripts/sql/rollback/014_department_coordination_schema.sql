-- ============================================================
-- NYAY SAATHI
-- EXTENSION 03 — GUARDED ROLLBACK FOR MIGRATION 014 (DISPOSABLE DATABASES ONLY)
--
-- NEVER run on hosted Supabase.
-- Refuses execution unless app.allow_department_coordination_rollback = 'true'
-- and all E03 department coordination tables are empty. Does not use CASCADE.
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
    IF pg_catalog.current_setting('app.allow_department_coordination_rollback', true) IS DISTINCT FROM 'true' THEN
        RAISE EXCEPTION 'Rollback blocked: set app.allow_department_coordination_rollback = ''true'' explicitly in a disposable test database.';
    END IF;

    FOREACH tbl_name IN ARRAY ARRAY[
        'task_policy_reconciliations',
        'task_audit_events',
        'task_transfer_history',
        'task_progress_entries',
        'task_dependencies',
        'grievance_department_tasks'
    ]
    LOOP
        IF pg_catalog.to_regclass('app.' || tbl_name) IS NOT NULL THEN
            EXECUTE pg_catalog.format('LOCK TABLE app.%I IN ACCESS EXCLUSIVE MODE', tbl_name);
            EXECUTE pg_catalog.format('SELECT COUNT(*) FROM app.%I', tbl_name) INTO row_cnt;
            total_cnt := total_cnt + row_cnt;
        END IF;
    END LOOP;

    IF total_cnt > 0 THEN
        RAISE EXCEPTION 'Rollback blocked: department coordination tables contain % existing rows.', total_cnt;
    END IF;
END;
$guard$;

DROP TRIGGER IF EXISTS trg_task_policy_reconciliations_prevent_truncate ON app.task_policy_reconciliations;
DROP TRIGGER IF EXISTS trg_task_policy_reconciliations_prevent_delete ON app.task_policy_reconciliations;
DROP TRIGGER IF EXISTS trg_task_policy_reconciliations_prevent_update ON app.task_policy_reconciliations;

DROP TRIGGER IF EXISTS trg_task_audit_events_prevent_truncate ON app.task_audit_events;
DROP TRIGGER IF EXISTS trg_task_audit_events_prevent_delete ON app.task_audit_events;
DROP TRIGGER IF EXISTS trg_task_audit_events_prevent_update ON app.task_audit_events;

DROP TRIGGER IF EXISTS trg_task_transfer_history_prevent_truncate ON app.task_transfer_history;
DROP TRIGGER IF EXISTS trg_task_transfer_history_prevent_delete ON app.task_transfer_history;
DROP TRIGGER IF EXISTS trg_task_transfer_history_prevent_update ON app.task_transfer_history;

DROP TRIGGER IF EXISTS trg_task_progress_entries_prevent_truncate ON app.task_progress_entries;
DROP TRIGGER IF EXISTS trg_task_progress_entries_prevent_delete ON app.task_progress_entries;
DROP TRIGGER IF EXISTS trg_task_progress_entries_prevent_update ON app.task_progress_entries;

DROP TRIGGER IF EXISTS trg_grievance_department_tasks_updated_at ON app.grievance_department_tasks;

DROP TABLE IF EXISTS app.task_policy_reconciliations;
DROP TABLE IF EXISTS app.task_audit_events;
DROP TABLE IF EXISTS app.task_transfer_history;
DROP TABLE IF EXISTS app.task_progress_entries;
DROP TABLE IF EXISTS app.task_dependencies;
DROP TABLE IF EXISTS app.grievance_department_tasks;

DROP FUNCTION IF EXISTS app.prevent_dept_coord_append_only_mutation();
DROP FUNCTION IF EXISTS app.set_dept_coord_updated_at();

COMMIT;
