-- ============================================================
-- NYAY SAATHI
-- PHASE 5B — GRIEVANCE WORKFLOW ROLLBACK (MANUAL & DESTRUCTIVE)
--
-- Before executing in a reviewed maintenance window:
--   SET app.allow_workflow_rollback = 'true';
--
-- Fails closed if authorization is missing/false/invalid, if any
-- workflow history exists, or if grievances are already in
-- workflow statuses (ASSIGNED / IN_PROGRESS / RESOLVED).
-- Does NOT use CASCADE. Preserves all Phase 1-5A tables and data.
-- ============================================================

BEGIN;

SET LOCAL lock_timeout = '10s';
SET LOCAL statement_timeout = '60s';

DO $guard$
BEGIN
    IF pg_catalog.current_setting('app.allow_workflow_rollback', true) IS DISTINCT FROM 'true' THEN
        RAISE EXCEPTION
            'Rollback blocked: explicit session authorization app.allow_workflow_rollback = true is required';
    END IF;

    IF pg_catalog.to_regclass('app.grievance_workflow_requests') IS NOT NULL
       AND EXISTS (SELECT 1 FROM app.grievance_workflow_requests LIMIT 1) THEN
        RAISE EXCEPTION 'Rollback blocked: app.grievance_workflow_requests contains records';
    END IF;

    IF pg_catalog.to_regclass('app.grievance_workflow_audit') IS NOT NULL
       AND EXISTS (SELECT 1 FROM app.grievance_workflow_audit LIMIT 1) THEN
        RAISE EXCEPTION 'Rollback blocked: app.grievance_workflow_audit contains records';
    END IF;

    IF pg_catalog.to_regclass('app.grievance_resolutions') IS NOT NULL
       AND EXISTS (SELECT 1 FROM app.grievance_resolutions LIMIT 1) THEN
        RAISE EXCEPTION 'Rollback blocked: app.grievance_resolutions contains resolution records';
    END IF;

    IF pg_catalog.to_regclass('app.grievance_assignments') IS NOT NULL
       AND EXISTS (SELECT 1 FROM app.grievance_assignments LIMIT 1) THEN
        RAISE EXCEPTION 'Rollback blocked: app.grievance_assignments contains assignment records';
    END IF;

    IF pg_catalog.to_regclass('app.grievances') IS NOT NULL
       AND EXISTS (
           SELECT 1 FROM app.grievances
           WHERE status IN ('ASSIGNED', 'IN_PROGRESS', 'RESOLVED', 'CLOSED', 'REOPENED')
           LIMIT 1
       ) THEN
        RAISE EXCEPTION 'Rollback blocked: existing grievances have post-submission workflow statuses';
    END IF;

    IF EXISTS (
        SELECT 1
        FROM pg_catalog.pg_constraint AS con
        WHERE con.contype = 'f'
          AND con.confrelid IN (
              pg_catalog.to_regclass('app.grievance_assignments'),
              pg_catalog.to_regclass('app.grievance_resolutions'),
              pg_catalog.to_regclass('app.grievance_workflow_audit'),
              pg_catalog.to_regclass('app.grievance_workflow_requests')
          )
          AND con.conrelid NOT IN (
              pg_catalog.to_regclass('app.grievance_assignments'),
              pg_catalog.to_regclass('app.grievance_resolutions'),
              pg_catalog.to_regclass('app.grievance_workflow_audit'),
              pg_catalog.to_regclass('app.grievance_workflow_requests')
          )
    ) THEN
        RAISE EXCEPTION 'Rollback blocked: unexpected external foreign key references depend on workflow tables';
    END IF;
END;
$guard$;

DO $drop_triggers$
BEGIN
    IF pg_catalog.to_regclass('app.grievance_workflow_requests') IS NOT NULL THEN
        DROP TRIGGER IF EXISTS grievance_workflow_requests_append_only_truncate ON app.grievance_workflow_requests;
        DROP TRIGGER IF EXISTS grievance_workflow_requests_append_only_row ON app.grievance_workflow_requests;
    END IF;

    IF pg_catalog.to_regclass('app.grievance_workflow_audit') IS NOT NULL THEN
        DROP TRIGGER IF EXISTS grievance_workflow_audit_append_only_truncate ON app.grievance_workflow_audit;
        DROP TRIGGER IF EXISTS grievance_workflow_audit_append_only_row ON app.grievance_workflow_audit;
    END IF;

    IF pg_catalog.to_regclass('app.grievance_resolutions') IS NOT NULL THEN
        DROP TRIGGER IF EXISTS grievance_resolutions_append_only_truncate ON app.grievance_resolutions;
        DROP TRIGGER IF EXISTS grievance_resolutions_append_only_row ON app.grievance_resolutions;
        DROP TRIGGER IF EXISTS grievance_resolutions_enforce_integrity ON app.grievance_resolutions;
    END IF;

    IF pg_catalog.to_regclass('app.grievance_assignments') IS NOT NULL THEN
        DROP TRIGGER IF EXISTS grievance_assignments_preserve_history_truncate ON app.grievance_assignments;
        DROP TRIGGER IF EXISTS grievance_assignments_preserve_history_row ON app.grievance_assignments;
        DROP TRIGGER IF EXISTS grievance_assignments_enforce_integrity ON app.grievance_assignments;
        DROP TRIGGER IF EXISTS grievance_assignments_set_updated_at ON app.grievance_assignments;
    END IF;
END;
$drop_triggers$;

DROP INDEX IF EXISTS app.grievance_workflow_requests_lookup_idx;
DROP INDEX IF EXISTS app.grievance_workflow_audit_grievance_idx;
DROP INDEX IF EXISTS app.grievance_resolutions_department_resolved_idx;
DROP INDEX IF EXISTS app.grievance_resolutions_grievance_resolved_idx;
DROP INDEX IF EXISTS app.grievance_assignments_department_active_idx;
DROP INDEX IF EXISTS app.grievance_assignments_grievance_history_idx;
DROP INDEX IF EXISTS app.grievance_assignments_officer_active_idx;
DROP INDEX IF EXISTS app.grievance_assignments_one_active_per_grievance_idx;

DROP TABLE IF EXISTS app.grievance_workflow_requests;
DROP TABLE IF EXISTS app.grievance_workflow_audit;
DROP TABLE IF EXISTS app.grievance_resolutions;
DROP TABLE IF EXISTS app.grievance_assignments;

DROP FUNCTION IF EXISTS app.prevent_grievance_workflow_history_mutation();
DROP FUNCTION IF EXISTS app.enforce_grievance_resolution_integrity();
DROP FUNCTION IF EXISTS app.enforce_grievance_assignment_integrity();
DROP FUNCTION IF EXISTS app.set_grievance_workflow_updated_at();

COMMIT;
