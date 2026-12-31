-- ============================================================
-- NYAY SAATHI
-- GUARDED ROLLBACK FOR MIGRATION 019 (ADMIN GOVERNANCE)
-- Refuses to drop data if ADMIN assignments or audit records exist.
-- ============================================================

BEGIN;

SET LOCAL lock_timeout = '10s';
SET LOCAL statement_timeout = '120s';
SET LOCAL search_path = pg_catalog;

DO $guard$
DECLARE
    audit_count bigint := 0;
    admin_assign_count bigint := 0;
    admin_workflow_count bigint := 0;
BEGIN
    IF pg_catalog.to_regclass('app.admin_audit_events') IS NOT NULL THEN
        SELECT COUNT(*) INTO audit_count FROM app.admin_audit_events;
        IF audit_count > 0 THEN
            RAISE EXCEPTION 'Refusing rollback: % rows exist in app.admin_audit_events', audit_count;
        END IF;
    END IF;

    IF EXISTS (
        SELECT 1 FROM information_schema.columns
         WHERE table_schema = 'app' AND table_name = 'grievance_assignments'
           AND column_name = 'assigned_by_admin_user_id'
    ) THEN
        SELECT COUNT(*) INTO admin_assign_count
          FROM app.grievance_assignments
         WHERE assigned_by_admin_user_id IS NOT NULL
            OR ended_by_admin_user_id IS NOT NULL;
        IF admin_assign_count > 0 THEN
            RAISE EXCEPTION 'Refusing rollback: % ADMIN-attributed rows exist in app.grievance_assignments', admin_assign_count;
        END IF;
    END IF;

    IF EXISTS (
        SELECT 1 FROM information_schema.columns
         WHERE table_schema = 'app' AND table_name = 'grievance_workflow_audit'
           AND column_name = 'actor_admin_user_id'
    ) THEN
        SELECT COUNT(*) INTO admin_workflow_count
          FROM app.grievance_workflow_audit
         WHERE actor_admin_user_id IS NOT NULL;
        IF admin_workflow_count > 0 THEN
            RAISE EXCEPTION 'Refusing rollback: % ADMIN-attributed rows exist in app.grievance_workflow_audit', admin_workflow_count;
        END IF;
    END IF;
END;
$guard$;

ALTER TABLE app.grievance_workflow_audit
    DROP CONSTRAINT IF EXISTS grievance_workflow_audit_actor_attribution_check;
ALTER TABLE app.grievance_workflow_audit
    DROP CONSTRAINT IF EXISTS grievance_workflow_audit_actor_role_check;
ALTER TABLE app.grievance_workflow_audit
    ADD CONSTRAINT grievance_workflow_audit_actor_role_check
        CHECK (actor_role_snapshot IN ('OFFICER', 'SUPERVISOR'));
ALTER TABLE app.grievance_workflow_audit
    DROP COLUMN IF EXISTS actor_admin_user_id;
ALTER TABLE app.grievance_workflow_audit
    ALTER COLUMN actor_membership_id SET NOT NULL;

ALTER TABLE app.grievance_assignments
    DROP CONSTRAINT IF EXISTS grievance_assignments_actor_attribution_check;
ALTER TABLE app.grievance_assignments
    DROP CONSTRAINT IF EXISTS grievance_assignments_assigned_by_role_snapshot_check;
ALTER TABLE app.grievance_assignments
    ADD CONSTRAINT grievance_assignments_assigned_by_role_snapshot_check
        CHECK (assigned_by_role_snapshot IN ('SUPERVISOR'));
ALTER TABLE app.grievance_assignments
    DROP CONSTRAINT IF EXISTS grievance_assignments_distinct_memberships_check;
ALTER TABLE app.grievance_assignments
    ADD CONSTRAINT grievance_assignments_distinct_memberships_check
        CHECK (officer_membership_id <> assigned_by_membership_id);
ALTER TABLE app.grievance_assignments
    DROP CONSTRAINT IF EXISTS grievance_assignments_lifecycle_consistency_check;
ALTER TABLE app.grievance_assignments
    ADD CONSTRAINT grievance_assignments_lifecycle_consistency_check
        CHECK (
            (is_active IS TRUE AND ended_at IS NULL AND ended_by_membership_id IS NULL AND end_reason IS NULL)
            OR (is_active IS FALSE AND ended_at IS NOT NULL AND ended_at >= assigned_at
                AND ended_by_membership_id IS NOT NULL AND end_reason IS NOT NULL)
        );
ALTER TABLE app.grievance_assignments
    DROP COLUMN IF EXISTS ended_by_admin_user_id;
ALTER TABLE app.grievance_assignments
    DROP COLUMN IF EXISTS assigned_by_admin_user_id;
ALTER TABLE app.grievance_assignments
    ALTER COLUMN assigned_by_membership_id SET NOT NULL;

CREATE OR REPLACE FUNCTION app.enforce_grievance_assignment_integrity()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = ''
AS $$
DECLARE
    griev_dept text;
    off_row record;
    sup_row record;
    end_row record;
BEGIN
    IF TG_OP = 'UPDATE' THEN
        IF NEW.id IS DISTINCT FROM OLD.id
           OR NEW.grievance_id IS DISTINCT FROM OLD.grievance_id
           OR NEW.department_id IS DISTINCT FROM OLD.department_id
           OR NEW.officer_membership_id IS DISTINCT FROM OLD.officer_membership_id
           OR NEW.assigned_by_membership_id IS DISTINCT FROM OLD.assigned_by_membership_id
           OR NEW.officer_role_snapshot IS DISTINCT FROM OLD.officer_role_snapshot
           OR NEW.assigned_by_role_snapshot IS DISTINCT FROM OLD.assigned_by_role_snapshot
           OR NEW.assigned_at IS DISTINCT FROM OLD.assigned_at
           OR NEW.assignment_reason IS DISTINCT FROM OLD.assignment_reason
           OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
            RAISE EXCEPTION 'Historical grievance assignment attribution fields are immutable';
        END IF;

        IF OLD.is_active IS FALSE THEN
            RAISE EXCEPTION 'Ended grievance assignment history record cannot be modified';
        END IF;

        IF NEW.ended_by_membership_id IS NOT NULL THEN
            SELECT dm.id, dm.department_id, dm.department_role
              INTO end_row
              FROM app.department_memberships AS dm
             WHERE dm.id = NEW.ended_by_membership_id;
            IF NOT FOUND
               OR end_row.department_id IS DISTINCT FROM NEW.department_id
               OR (end_row.department_role <> 'SUPERVISOR' AND end_row.id <> NEW.officer_membership_id) THEN
                RAISE EXCEPTION 'ended_by_membership_id is invalid for grievance assignment';
            END IF;
        END IF;
        RETURN NEW;
    END IF;

    SELECT g.department_id
      INTO griev_dept
      FROM app.grievances AS g
     WHERE g.id = NEW.grievance_id;
    IF NOT FOUND OR griev_dept IS DISTINCT FROM NEW.department_id THEN
        RAISE EXCEPTION 'Assignment department_id does not match grievance department';
    END IF;

    SELECT dm.id, dm.department_id, dm.department_role, dm.is_active AS mem_active,
           p.platform_role, p.is_active AS prof_active
      INTO off_row
      FROM app.department_memberships AS dm
      JOIN app.profiles AS p ON p.id = dm.user_id
     WHERE dm.id = NEW.officer_membership_id;
    IF NOT FOUND
       OR off_row.department_id IS DISTINCT FROM NEW.department_id
       OR off_row.department_role IS DISTINCT FROM 'OFFICER'
       OR off_row.mem_active IS NOT TRUE
       OR off_row.platform_role IS DISTINCT FROM 'STAFF'
       OR off_row.prof_active IS NOT TRUE THEN
        RAISE EXCEPTION 'Target officer_membership_id is not an active officer in the grievance department';
    END IF;

    SELECT dm.id, dm.department_id, dm.department_role, dm.is_active AS mem_active,
           p.platform_role, p.is_active AS prof_active
      INTO sup_row
      FROM app.department_memberships AS dm
      JOIN app.profiles AS p ON p.id = dm.user_id
     WHERE dm.id = NEW.assigned_by_membership_id;
    IF NOT FOUND
       OR sup_row.department_id IS DISTINCT FROM NEW.department_id
       OR sup_row.department_role IS DISTINCT FROM 'SUPERVISOR'
       OR sup_row.mem_active IS NOT TRUE
       OR sup_row.platform_role IS DISTINCT FROM 'STAFF'
       OR sup_row.prof_active IS NOT TRUE THEN
        RAISE EXCEPTION 'assigned_by_membership_id is not an active supervisor in the grievance department';
    END IF;

    RETURN NEW;
END;
$$;

REVOKE EXECUTE ON FUNCTION app.enforce_grievance_assignment_integrity() FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION app.enforce_grievance_assignment_integrity() FROM anon;
REVOKE EXECUTE ON FUNCTION app.enforce_grievance_assignment_integrity() FROM authenticated;

DROP TRIGGER IF EXISTS trg_prevent_admin_audit_events_truncate ON app.admin_audit_events;
DROP TRIGGER IF EXISTS trg_prevent_admin_audit_events_mutation ON app.admin_audit_events;
DROP TABLE IF EXISTS app.admin_audit_events;
DROP FUNCTION IF EXISTS app.prevent_admin_audit_events_mutation();

COMMIT;
