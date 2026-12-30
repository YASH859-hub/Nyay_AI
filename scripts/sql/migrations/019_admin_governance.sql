-- ============================================================
-- NYAY SAATHI
-- ADMIN GOVERNANCE & AUDIT FOUNDATION
-- MIGRATION 019 (ADDITIVE SCHEMA EXTENSION)
--
-- Database: PostgreSQL 17 / Supabase PostgreSQL
-- Schema: app
--
-- Adds:
--   1. Append-only app.admin_audit_events table (RLS forced, no anon/authenticated access)
--   2. Explicit ADMIN attribution columns on app.grievance_assignments and
--      app.grievance_workflow_audit so ADMIN can assign/reassign without
--      impersonating a department SUPERVISOR.
--
-- Preserves all migrations 004-018, existing rows, triggers, and security rules.
-- ============================================================

BEGIN;

SET LOCAL lock_timeout = '10s';
SET LOCAL statement_timeout = '120s';
SET LOCAL search_path = pg_catalog;

DO $prereq$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_namespace WHERE nspname = 'app') THEN
        RAISE EXCEPTION 'Required schema app is missing';
    END IF;
    IF pg_catalog.to_regclass('app.profiles') IS NULL THEN
        RAISE EXCEPTION 'Required table app.profiles is missing';
    END IF;
    IF pg_catalog.to_regclass('app.grievance_assignments') IS NULL THEN
        RAISE EXCEPTION 'Required table app.grievance_assignments is missing';
    END IF;
    IF pg_catalog.to_regclass('app.grievance_workflow_audit') IS NULL THEN
        RAISE EXCEPTION 'Required table app.grievance_workflow_audit is missing';
    END IF;
END;
$prereq$;

-- ============================================================
-- 1. APPEND-ONLY ADMINISTRATIVE AUDIT TABLE
-- ============================================================

CREATE TABLE IF NOT EXISTS app.admin_audit_events (
    id uuid PRIMARY KEY DEFAULT pg_catalog.gen_random_uuid(),
    actor_user_id uuid NOT NULL
        REFERENCES app.profiles(id) ON DELETE RESTRICT ON UPDATE NO ACTION,
    action text NOT NULL,
    target_entity_type text NOT NULL,
    target_entity_id text NOT NULL,
    reason text NOT NULL,
    previous_state jsonb NOT NULL DEFAULT '{}'::jsonb,
    new_state jsonb NOT NULL DEFAULT '{}'::jsonb,
    outcome text NOT NULL,
    correlation_id text NOT NULL,
    occurred_at timestamptz NOT NULL DEFAULT pg_catalog.clock_timestamp(),
    CONSTRAINT admin_audit_events_action_check
        CHECK (action ~ '^[A-Z0-9_]{3,64}$'),
    CONSTRAINT admin_audit_events_target_type_check
        CHECK (target_entity_type IN ('PROFILE', 'DEPARTMENT_MEMBERSHIP', 'GRIEVANCE', 'POLICY_SNAPSHOT')),
    CONSTRAINT admin_audit_events_target_id_check
        CHECK (pg_catalog.char_length(pg_catalog.btrim(target_entity_id)) BETWEEN 1 AND 128),
    CONSTRAINT admin_audit_events_reason_check
        CHECK (pg_catalog.char_length(pg_catalog.btrim(reason)) BETWEEN 3 AND 500),
    CONSTRAINT admin_audit_events_outcome_check
        CHECK (outcome IN ('SUCCEEDED', 'DENIED', 'CONFLICT', 'FAILED')),
    CONSTRAINT admin_audit_events_correlation_id_check
        CHECK (pg_catalog.char_length(pg_catalog.btrim(correlation_id)) BETWEEN 4 AND 128),
    CONSTRAINT admin_audit_events_occurred_at_finite_check
        CHECK (pg_catalog.isfinite(occurred_at))
);

CREATE INDEX IF NOT EXISTS admin_audit_events_occurred_idx
    ON app.admin_audit_events (occurred_at DESC, id);

CREATE INDEX IF NOT EXISTS admin_audit_events_target_idx
    ON app.admin_audit_events (target_entity_type, target_entity_id, occurred_at DESC);

CREATE INDEX IF NOT EXISTS admin_audit_events_actor_idx
    ON app.admin_audit_events (actor_user_id, occurred_at DESC);

CREATE OR REPLACE FUNCTION app.prevent_admin_audit_events_mutation()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = ''
AS $$
BEGIN
    RAISE EXCEPTION 'app.admin_audit_events is append-only; UPDATE, DELETE, and TRUNCATE are forbidden';
END;
$$;

REVOKE EXECUTE ON FUNCTION app.prevent_admin_audit_events_mutation() FROM PUBLIC;
DO $revoke_audit_fn$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'anon') THEN
        REVOKE EXECUTE ON FUNCTION app.prevent_admin_audit_events_mutation() FROM anon;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'authenticated') THEN
        REVOKE EXECUTE ON FUNCTION app.prevent_admin_audit_events_mutation() FROM authenticated;
    END IF;
END;
$revoke_audit_fn$;

DROP TRIGGER IF EXISTS trg_prevent_admin_audit_events_mutation ON app.admin_audit_events;
CREATE TRIGGER trg_prevent_admin_audit_events_mutation
    BEFORE UPDATE OR DELETE ON app.admin_audit_events
    FOR EACH ROW
    EXECUTE FUNCTION app.prevent_admin_audit_events_mutation();

DROP TRIGGER IF EXISTS trg_prevent_admin_audit_events_truncate ON app.admin_audit_events;
CREATE TRIGGER trg_prevent_admin_audit_events_truncate
    BEFORE TRUNCATE ON app.admin_audit_events
    FOR EACH STATEMENT
    EXECUTE FUNCTION app.prevent_admin_audit_events_mutation();

ALTER TABLE app.admin_audit_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.admin_audit_events FORCE ROW LEVEL SECURITY;

REVOKE ALL ON TABLE app.admin_audit_events FROM PUBLIC;
DO $revoke_audit_tbl$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'anon') THEN
        REVOKE ALL ON TABLE app.admin_audit_events FROM anon;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'authenticated') THEN
        REVOKE ALL ON TABLE app.admin_audit_events FROM authenticated;
    END IF;
END;
$revoke_audit_tbl$;

-- ============================================================
-- 2. EXPLICIT ADMIN ATTRIBUTION ON app.grievance_assignments
-- ============================================================

ALTER TABLE app.grievance_assignments
    ALTER COLUMN assigned_by_membership_id DROP NOT NULL;

ALTER TABLE app.grievance_assignments
    ADD COLUMN IF NOT EXISTS assigned_by_admin_user_id uuid NULL
        REFERENCES app.profiles(id) ON DELETE RESTRICT ON UPDATE NO ACTION;

ALTER TABLE app.grievance_assignments
    ADD COLUMN IF NOT EXISTS ended_by_admin_user_id uuid NULL
        REFERENCES app.profiles(id) ON DELETE RESTRICT ON UPDATE NO ACTION;

ALTER TABLE app.grievance_assignments
    DROP CONSTRAINT IF EXISTS grievance_assignments_assigned_by_role_snapshot_check;
ALTER TABLE app.grievance_assignments
    ADD CONSTRAINT grievance_assignments_assigned_by_role_snapshot_check
        CHECK (assigned_by_role_snapshot IN ('SUPERVISOR', 'ADMIN'));

ALTER TABLE app.grievance_assignments
    DROP CONSTRAINT IF EXISTS grievance_assignments_actor_attribution_check;
ALTER TABLE app.grievance_assignments
    ADD CONSTRAINT grievance_assignments_actor_attribution_check
        CHECK (
            (
                assigned_by_role_snapshot = 'SUPERVISOR'
                AND assigned_by_membership_id IS NOT NULL
                AND assigned_by_admin_user_id IS NULL
            )
            OR (
                assigned_by_role_snapshot = 'ADMIN'
                AND assigned_by_membership_id IS NULL
                AND assigned_by_admin_user_id IS NOT NULL
            )
        );

ALTER TABLE app.grievance_assignments
    DROP CONSTRAINT IF EXISTS grievance_assignments_distinct_memberships_check;
ALTER TABLE app.grievance_assignments
    ADD CONSTRAINT grievance_assignments_distinct_memberships_check
        CHECK (
            assigned_by_membership_id IS NULL
            OR officer_membership_id <> assigned_by_membership_id
        );

ALTER TABLE app.grievance_assignments
    DROP CONSTRAINT IF EXISTS grievance_assignments_lifecycle_consistency_check;
ALTER TABLE app.grievance_assignments
    ADD CONSTRAINT grievance_assignments_lifecycle_consistency_check
        CHECK (
            (
                is_active IS TRUE
                AND ended_at IS NULL
                AND ended_by_membership_id IS NULL
                AND ended_by_admin_user_id IS NULL
                AND end_reason IS NULL
            )
            OR (
                is_active IS FALSE
                AND ended_at IS NOT NULL
                AND ended_at >= assigned_at
                AND (
                    (ended_by_membership_id IS NOT NULL AND ended_by_admin_user_id IS NULL)
                    OR (ended_by_membership_id IS NULL AND ended_by_admin_user_id IS NOT NULL)
                )
                AND end_reason IS NOT NULL
            )
        );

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
    adm_row record;
    end_row record;
    end_adm_row record;
BEGIN
    IF TG_OP = 'UPDATE' THEN
        IF NEW.id IS DISTINCT FROM OLD.id
           OR NEW.grievance_id IS DISTINCT FROM OLD.grievance_id
           OR NEW.department_id IS DISTINCT FROM OLD.department_id
           OR NEW.officer_membership_id IS DISTINCT FROM OLD.officer_membership_id
           OR NEW.assigned_by_membership_id IS DISTINCT FROM OLD.assigned_by_membership_id
           OR NEW.assigned_by_admin_user_id IS DISTINCT FROM OLD.assigned_by_admin_user_id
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

        IF NEW.ended_by_membership_id IS NOT NULL AND NEW.ended_by_admin_user_id IS NOT NULL THEN
            RAISE EXCEPTION 'Assignment end attribution must specify either supervisor membership or admin user';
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

        IF NEW.ended_by_admin_user_id IS NOT NULL THEN
            SELECT p.id, p.platform_role, p.is_active
              INTO end_adm_row
              FROM app.profiles AS p
             WHERE p.id = NEW.ended_by_admin_user_id;
            IF NOT FOUND
               OR end_adm_row.platform_role IS DISTINCT FROM 'ADMIN'
               OR end_adm_row.is_active IS NOT TRUE THEN
                RAISE EXCEPTION 'ended_by_admin_user_id must be an active ADMIN profile';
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

    IF NEW.assigned_by_role_snapshot = 'SUPERVISOR' THEN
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
    ELSIF NEW.assigned_by_role_snapshot = 'ADMIN' THEN
        SELECT p.id, p.platform_role, p.is_active
          INTO adm_row
          FROM app.profiles AS p
         WHERE p.id = NEW.assigned_by_admin_user_id;
        IF NOT FOUND
           OR adm_row.platform_role IS DISTINCT FROM 'ADMIN'
           OR adm_row.is_active IS NOT TRUE THEN
            RAISE EXCEPTION 'assigned_by_admin_user_id must be an active ADMIN profile';
        END IF;
    ELSE
        RAISE EXCEPTION 'Unsupported assigned_by_role_snapshot';
    END IF;

    RETURN NEW;
END;
$$;

REVOKE EXECUTE ON FUNCTION app.enforce_grievance_assignment_integrity() FROM PUBLIC;
DO $revoke_assign_fn$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'anon') THEN
        REVOKE EXECUTE ON FUNCTION app.enforce_grievance_assignment_integrity() FROM anon;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'authenticated') THEN
        REVOKE EXECUTE ON FUNCTION app.enforce_grievance_assignment_integrity() FROM authenticated;
    END IF;
END;
$revoke_assign_fn$;

-- ============================================================
-- 3. EXPLICIT ADMIN ATTRIBUTION ON app.grievance_workflow_audit
-- ============================================================

ALTER TABLE app.grievance_workflow_audit
    ALTER COLUMN actor_membership_id DROP NOT NULL;

ALTER TABLE app.grievance_workflow_audit
    ADD COLUMN IF NOT EXISTS actor_admin_user_id uuid NULL
        REFERENCES app.profiles(id) ON DELETE RESTRICT ON UPDATE NO ACTION;

ALTER TABLE app.grievance_workflow_audit
    DROP CONSTRAINT IF EXISTS grievance_workflow_audit_actor_role_check;
ALTER TABLE app.grievance_workflow_audit
    ADD CONSTRAINT grievance_workflow_audit_actor_role_check
        CHECK (actor_role_snapshot IN ('OFFICER', 'SUPERVISOR', 'ADMIN'));

ALTER TABLE app.grievance_workflow_audit
    DROP CONSTRAINT IF EXISTS grievance_workflow_audit_actor_attribution_check;
ALTER TABLE app.grievance_workflow_audit
    ADD CONSTRAINT grievance_workflow_audit_actor_attribution_check
        CHECK (
            (
                actor_role_snapshot IN ('OFFICER', 'SUPERVISOR')
                AND actor_membership_id IS NOT NULL
                AND actor_admin_user_id IS NULL
            )
            OR (
                actor_role_snapshot = 'ADMIN'
                AND actor_membership_id IS NULL
                AND actor_admin_user_id IS NOT NULL
            )
        );

COMMIT;
