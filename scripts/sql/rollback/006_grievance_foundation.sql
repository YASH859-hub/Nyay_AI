-- ============================================================
-- NYAY SAATHI
-- PHASE 5A — GRIEVANCE FOUNDATION ROLLBACK (MANUAL & DESTRUCTIVE)
--
-- Before executing in a reviewed maintenance window:
--   SET app.allow_grievance_rollback = 'true';
--
-- This guard fails closed if the setting is NULL, missing, empty, false,
-- or anything other than exact 'true'.
-- Refuses rollback if any operational grievance or event rows exist.
-- Does NOT use CASCADE. Preserves all Phase 1-4C tables and data.
-- ============================================================

BEGIN;

SET LOCAL lock_timeout = '10s';
SET LOCAL statement_timeout = '60s';

DO $guard$
BEGIN
    IF pg_catalog.current_setting('app.allow_grievance_rollback', true) IS DISTINCT FROM 'true' THEN
        RAISE EXCEPTION
            'Rollback blocked: explicit session authorization app.allow_grievance_rollback = true is required';
    END IF;

    IF pg_catalog.to_regclass('app.grievance_events') IS NOT NULL
       AND EXISTS (SELECT 1 FROM app.grievance_events LIMIT 1) THEN
        RAISE EXCEPTION
            'Rollback blocked: app.grievance_events contains audit records';
    END IF;

    IF pg_catalog.to_regclass('app.grievances') IS NOT NULL
       AND EXISTS (SELECT 1 FROM app.grievances LIMIT 1) THEN
        RAISE EXCEPTION
            'Rollback blocked: app.grievances contains operational grievance records';
    END IF;

    -- Refuse unsafe unexpected foreign-key dependents targeting grievance tables
    IF EXISTS (
        SELECT 1
        FROM pg_catalog.pg_constraint AS con
        WHERE con.contype = 'f'
          AND con.confrelid IN (
              pg_catalog.to_regclass('app.grievances'),
              pg_catalog.to_regclass('app.grievance_events')
          )
          AND con.conrelid NOT IN (
              pg_catalog.to_regclass('app.grievances'),
              pg_catalog.to_regclass('app.grievance_events')
          )
    ) THEN
        RAISE EXCEPTION
            'Rollback blocked: unexpected foreign key references depend on grievance tables';
    END IF;
END;
$guard$;

DO $drop_triggers$
BEGIN
    IF pg_catalog.to_regclass('app.grievance_events') IS NOT NULL THEN
        DROP TRIGGER IF EXISTS grievance_events_append_only_truncate_guard ON app.grievance_events;
        DROP TRIGGER IF EXISTS grievance_events_append_only_row_guard ON app.grievance_events;
    END IF;

    IF pg_catalog.to_regclass('app.grievances') IS NOT NULL THEN
        DROP TRIGGER IF EXISTS grievances_protect_immutable_fields ON app.grievances;
        DROP TRIGGER IF EXISTS grievances_set_updated_at ON app.grievances;
    END IF;
END;
$drop_triggers$;

DROP INDEX IF EXISTS app.grievance_events_citizen_timeline_idx;
DROP INDEX IF EXISTS app.grievances_department_sla_due_idx;
DROP INDEX IF EXISTS app.grievances_department_status_submitted_idx;
DROP INDEX IF EXISTS app.grievances_citizen_submitted_idx;

DROP TABLE IF EXISTS app.grievance_events;
DROP TABLE IF EXISTS app.grievances;

DROP FUNCTION IF EXISTS app.prevent_grievance_event_mutation();
DROP FUNCTION IF EXISTS app.protect_grievance_immutability();
DROP FUNCTION IF EXISTS app.set_grievance_updated_at();
DROP FUNCTION IF EXISTS app.is_valid_grievance_event_metadata(text, jsonb);

COMMIT;
