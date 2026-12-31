-- ============================================================
-- NYAY SAATHI
-- PHASE 5B — GRIEVANCE ASSIGNMENT AND RESOLUTION WORKFLOW
-- MIGRATION 007 (ADDITIVE WORKFLOW TABLES)
--
-- Database: PostgreSQL 17 / Supabase PostgreSQL
-- Schema: app
--
-- Preserves all Phase 5A tables, constraints, triggers, indexes,
-- and data intact. Transactional, safely re-applicable only when
-- existing objects match the exact Phase 5B security/schema contract,
-- and fails closed on pre-existing security or schema drift.
-- ============================================================

BEGIN;

SET LOCAL lock_timeout = '10s';
SET LOCAL statement_timeout = '120s';
SET LOCAL search_path = pg_catalog;

-- ============================================================
-- SECTION 01 — DEPENDENCY AND PREREQUISITE VALIDATION
-- ============================================================

DO $prereq$
DECLARE
    col_type text;
    col_nullable text;
    pk_count integer;
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_namespace WHERE nspname = 'app') THEN
        RAISE EXCEPTION 'Required schema app is missing';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_namespace WHERE nspname = 'auth') THEN
        RAISE EXCEPTION 'Required schema auth is missing';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'anon') THEN
        RAISE EXCEPTION 'Required database role anon is missing';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'authenticated') THEN
        RAISE EXCEPTION 'Required database role authenticated is missing';
    END IF;

    IF pg_catalog.to_regclass('app.department_directory') IS NULL THEN
        RAISE EXCEPTION 'Required table app.department_directory is missing';
    END IF;
    IF pg_catalog.to_regclass('app.grievance_category_master') IS NULL THEN
        RAISE EXCEPTION 'Required table app.grievance_category_master is missing';
    END IF;
    IF pg_catalog.to_regclass('app.talukas') IS NULL THEN
        RAISE EXCEPTION 'Required table app.talukas is missing';
    END IF;
    IF pg_catalog.to_regclass('app.profiles') IS NULL THEN
        RAISE EXCEPTION 'Required table app.profiles is missing';
    END IF;
    IF pg_catalog.to_regclass('app.department_memberships') IS NULL THEN
        RAISE EXCEPTION 'Required table app.department_memberships is missing';
    END IF;
    IF pg_catalog.to_regclass('app.grievances') IS NULL THEN
        RAISE EXCEPTION 'Required Phase 5A table app.grievances is missing';
    END IF;
    IF pg_catalog.to_regclass('app.grievance_events') IS NULL THEN
        RAISE EXCEPTION 'Required Phase 5A table app.grievance_events is missing';
    END IF;

    SELECT c.data_type, c.is_nullable
      INTO col_type, col_nullable
      FROM information_schema.columns AS c
     WHERE c.table_schema = 'app' AND c.table_name = 'grievances' AND c.column_name = 'id';
    IF col_type IS DISTINCT FROM 'uuid' OR col_nullable <> 'NO' THEN
        RAISE EXCEPTION 'app.grievances.id must be NOT NULL uuid';
    END IF;

    SELECT COUNT(*) INTO pk_count
      FROM information_schema.table_constraints tc
      JOIN information_schema.key_column_usage kc
        ON kc.constraint_name = tc.constraint_name AND kc.constraint_schema = tc.constraint_schema
     WHERE tc.table_schema = 'app' AND tc.table_name = 'grievances'
       AND tc.constraint_type = 'PRIMARY KEY' AND kc.column_name = 'id';
    IF pk_count <> 1 THEN
        RAISE EXCEPTION 'app.grievances.id must be the PRIMARY KEY';
    END IF;

    SELECT c.data_type, c.is_nullable
      INTO col_type, col_nullable
      FROM information_schema.columns AS c
     WHERE c.table_schema = 'app' AND c.table_name = 'department_memberships' AND c.column_name = 'id';
    IF col_type IS DISTINCT FROM 'uuid' OR col_nullable <> 'NO' THEN
        RAISE EXCEPTION 'app.department_memberships.id must be NOT NULL uuid';
    END IF;

    SELECT COUNT(*) INTO pk_count
      FROM information_schema.table_constraints tc
      JOIN information_schema.key_column_usage kc
        ON kc.constraint_name = tc.constraint_name AND kc.constraint_schema = tc.constraint_schema
     WHERE tc.table_schema = 'app' AND tc.table_name = 'department_memberships'
       AND tc.constraint_type = 'PRIMARY KEY' AND kc.column_name = 'id';
    IF pk_count <> 1 THEN
        RAISE EXCEPTION 'app.department_memberships.id must be the PRIMARY KEY';
    END IF;
END;
$prereq$;

-- ============================================================
-- SECTION 01B — EXISTING-OBJECT SECURITY PREFLIGHT
-- Rejects pre-existing security drift before any CREATE OR REPLACE
-- FUNCTION, ENABLE ROW LEVEL SECURITY, or REVOKE executes.
-- ============================================================

DO $preflight_security$
DECLARE
    app_nsp oid;
    fn_spec record;
    existing_fn record;
    tbl_spec record;
    existing_tbl record;
    exposed_detail text;
BEGIN
    SELECT oid INTO app_nsp FROM pg_catalog.pg_namespace WHERE nspname = 'app';
    IF app_nsp IS NULL THEN
        RAISE EXCEPTION 'Required schema app is missing';
    END IF;

    FOR fn_spec IN
        SELECT * FROM (
            VALUES
                ('set_grievance_workflow_updated_at', '', 0, 'trigger', false),
                ('enforce_grievance_assignment_integrity', '', 0, 'trigger', false),
                ('enforce_grievance_resolution_integrity', '', 0, 'trigger', false),
                ('prevent_grievance_workflow_history_mutation', '', 0, 'trigger', false)
        ) AS expected_fn(fn_name, arg_types, exp_nargs, exp_ret, exp_secdef)
    LOOP
        SELECT p.oid, p.prosecdef, p.pronargs, p.proconfig, p.proacl,
               rt.typname AS ret_type, l.lanname
          INTO existing_fn
          FROM pg_catalog.pg_proc AS p
          JOIN pg_catalog.pg_type AS rt ON rt.oid = p.prorettype
          JOIN pg_catalog.pg_language AS l ON l.oid = p.prolang
         WHERE p.pronamespace = app_nsp
           AND p.proname = fn_spec.fn_name
           AND pg_catalog.oidvectortypes(p.proargtypes) = fn_spec.arg_types;

        IF FOUND THEN
            IF existing_fn.prosecdef IS DISTINCT FROM fn_spec.exp_secdef THEN
                RAISE EXCEPTION 'Security drift: existing function app.%(%) has unexpected SECURITY DEFINER configuration',
                    fn_spec.fn_name, fn_spec.arg_types;
            END IF;
            IF existing_fn.pronargs <> fn_spec.exp_nargs
               OR existing_fn.ret_type IS DISTINCT FROM fn_spec.exp_ret
               OR existing_fn.lanname IS DISTINCT FROM 'plpgsql' THEN
                RAISE EXCEPTION 'Schema drift: existing function app.%(%) has incompatible signature or language',
                    fn_spec.fn_name, fn_spec.arg_types;
            END IF;
            IF ARRAY(
                SELECT replace(cfg, ' ', '')
                FROM unnest(coalesce(existing_fn.proconfig, ARRAY[]::text[])) AS cfg
            ) IS DISTINCT FROM ARRAY['search_path=""']::text[] THEN
                RAISE EXCEPTION 'Security drift: existing function app.%(%) has unsafe or missing search_path configuration',
                    fn_spec.fn_name, fn_spec.arg_types;
            END IF;
            IF existing_fn.proacl IS NULL
               OR EXISTS (
                   SELECT 1 FROM pg_catalog.aclexplode(existing_fn.proacl) AS ax
                   WHERE ax.grantee = 0 AND ax.privilege_type = 'EXECUTE'
               )
               OR EXISTS (
                   SELECT 1 FROM pg_catalog.pg_roles AS pr
                   WHERE pr.rolname IN ('anon', 'authenticated')
                     AND pg_catalog.has_function_privilege(pr.rolname, existing_fn.oid, 'EXECUTE')
               ) THEN
                RAISE EXCEPTION 'Security drift: existing function app.%(%) exposes unauthorized EXECUTE privilege',
                    fn_spec.fn_name, fn_spec.arg_types;
            END IF;
        END IF;
    END LOOP;

    FOR tbl_spec IN
        SELECT * FROM (
            VALUES
                ('grievance_assignments', 'app.grievance_assignments'),
                ('grievance_resolutions', 'app.grievance_resolutions'),
                ('grievance_workflow_audit', 'app.grievance_workflow_audit'),
                ('grievance_workflow_requests', 'app.grievance_workflow_requests')
        ) AS expected_tbl(rel_name, qual_name)
    LOOP
        SELECT c.oid, c.relkind, c.relrowsecurity, c.relacl
          INTO existing_tbl
          FROM pg_catalog.pg_class AS c
         WHERE c.relnamespace = app_nsp
           AND c.relname = tbl_spec.rel_name;

        IF FOUND THEN
            IF existing_tbl.relkind IS DISTINCT FROM 'r' THEN
                RAISE EXCEPTION 'Schema drift: existing relation % is not an ordinary table', tbl_spec.qual_name;
            END IF;
            IF existing_tbl.relrowsecurity IS NOT TRUE THEN
                RAISE EXCEPTION 'Security drift: existing table % has Row Level Security disabled', tbl_spec.qual_name;
            END IF;
            IF EXISTS (
                SELECT 1 FROM pg_catalog.pg_policies AS pol
                WHERE pol.schemaname = 'app' AND pol.tablename = tbl_spec.rel_name
            ) THEN
                RAISE EXCEPTION 'Security drift: unexpected RLS policies detected on existing table %', tbl_spec.qual_name;
            END IF;

            exposed_detail := NULL;
            SELECT string_agg(pr.rolname || ':' || priv.priv_name, ', ' ORDER BY pr.rolname, priv.priv_name)
              INTO exposed_detail
              FROM pg_catalog.pg_roles AS pr
              CROSS JOIN (
                  VALUES ('SELECT'), ('INSERT'), ('UPDATE'), ('DELETE'),
                         ('TRUNCATE'), ('REFERENCES'), ('TRIGGER'), ('MAINTAIN')
              ) AS priv(priv_name)
             WHERE pr.rolname IN ('anon', 'authenticated')
               AND (priv.priv_name <> 'MAINTAIN' OR pg_catalog.current_setting('server_version_num')::integer >= 170000)
               AND pg_catalog.has_table_privilege(pr.rolname, existing_tbl.oid, priv.priv_name);
            IF exposed_detail IS NOT NULL THEN
                RAISE EXCEPTION 'Security drift: existing table % exposes table privileges (%) to client roles',
                    tbl_spec.qual_name, exposed_detail;
            END IF;

            IF (
                existing_tbl.relacl IS NOT NULL
                AND EXISTS (
                    SELECT 1 FROM pg_catalog.aclexplode(existing_tbl.relacl) AS ax
                    WHERE ax.grantee = 0
                )
            ) OR EXISTS (
                SELECT 1 FROM information_schema.role_table_grants AS rtg
                WHERE rtg.table_schema = 'app'
                  AND rtg.table_name = tbl_spec.rel_name
                  AND rtg.grantee = 'PUBLIC'
            ) THEN
                RAISE EXCEPTION 'Security drift: existing table % exposes explicit PUBLIC table grant', tbl_spec.qual_name;
            END IF;

            exposed_detail := NULL;
            SELECT string_agg(pr.rolname || ':' || priv.priv_name, ', ' ORDER BY pr.rolname, priv.priv_name)
              INTO exposed_detail
              FROM pg_catalog.pg_roles AS pr
              CROSS JOIN (VALUES ('SELECT'), ('INSERT'), ('UPDATE'), ('REFERENCES')) AS priv(priv_name)
             WHERE pr.rolname IN ('anon', 'authenticated')
               AND pg_catalog.has_any_column_privilege(pr.rolname, existing_tbl.oid, priv.priv_name);
            IF exposed_detail IS NOT NULL THEN
                RAISE EXCEPTION 'Security drift: existing table % exposes column privileges (%) to client roles',
                    tbl_spec.qual_name, exposed_detail;
            END IF;

            IF EXISTS (
                SELECT 1 FROM pg_catalog.pg_attribute AS a
                WHERE a.attrelid = existing_tbl.oid
                  AND a.attnum > 0
                  AND NOT a.attisdropped
                  AND a.attacl IS NOT NULL
                  AND EXISTS (
                      SELECT 1 FROM pg_catalog.aclexplode(a.attacl) AS ax WHERE ax.grantee = 0
                  )
            ) OR EXISTS (
                SELECT 1 FROM information_schema.role_column_grants AS rcg
                WHERE rcg.table_schema = 'app'
                  AND rcg.table_name = tbl_spec.rel_name
                  AND rcg.grantee = 'PUBLIC'
            ) THEN
                RAISE EXCEPTION 'Security drift: existing table % exposes explicit PUBLIC column grant', tbl_spec.qual_name;
            END IF;
        END IF;
    END LOOP;
END;
$preflight_security$;

-- ============================================================
-- SECTION 02 — WORKFLOW TABLES
-- ============================================================

CREATE TABLE IF NOT EXISTS app.grievance_assignments (
    id uuid PRIMARY KEY DEFAULT pg_catalog.gen_random_uuid(),
    grievance_id uuid NOT NULL,
    department_id text NOT NULL,
    officer_membership_id uuid NOT NULL,
    assigned_by_membership_id uuid NOT NULL,
    officer_role_snapshot text NOT NULL DEFAULT 'OFFICER',
    assigned_by_role_snapshot text NOT NULL DEFAULT 'SUPERVISOR',
    assigned_at timestamptz NOT NULL DEFAULT pg_catalog.now(),
    assignment_reason varchar(500),
    is_active boolean NOT NULL DEFAULT true,
    ended_at timestamptz,
    ended_by_membership_id uuid,
    end_reason varchar(500),
    created_at timestamptz NOT NULL DEFAULT pg_catalog.now(),
    updated_at timestamptz NOT NULL DEFAULT pg_catalog.now(),
    CONSTRAINT grievance_assignments_grievance_id_fkey
        FOREIGN KEY (grievance_id)
        REFERENCES app.grievances(id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT grievance_assignments_department_id_fkey
        FOREIGN KEY (department_id)
        REFERENCES app.department_directory(department_id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT grievance_assignments_officer_membership_id_fkey
        FOREIGN KEY (officer_membership_id)
        REFERENCES app.department_memberships(id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT grievance_assignments_assigned_by_membership_id_fkey
        FOREIGN KEY (assigned_by_membership_id)
        REFERENCES app.department_memberships(id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT grievance_assignments_ended_by_membership_id_fkey
        FOREIGN KEY (ended_by_membership_id)
        REFERENCES app.department_memberships(id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT grievance_assignments_officer_role_snapshot_check
        CHECK (officer_role_snapshot IN ('OFFICER')),
    CONSTRAINT grievance_assignments_assigned_by_role_snapshot_check
        CHECK (assigned_by_role_snapshot IN ('SUPERVISOR')),
    CONSTRAINT grievance_assignments_distinct_memberships_check
        CHECK (officer_membership_id <> assigned_by_membership_id),
    CONSTRAINT grievance_assignments_assigned_at_finite_check
        CHECK (pg_catalog.isfinite(assigned_at)),
    CONSTRAINT grievance_assignments_reason_check
        CHECK (
            assignment_reason IS NULL
            OR (
                char_length(btrim(assignment_reason)) BETWEEN 1 AND 500
                AND assignment_reason = btrim(assignment_reason)
            )
        ),
    CONSTRAINT grievance_assignments_end_reason_check
        CHECK (
            end_reason IS NULL
            OR (
                char_length(btrim(end_reason)) BETWEEN 1 AND 500
                AND end_reason = btrim(end_reason)
            )
        ),
    CONSTRAINT grievance_assignments_lifecycle_consistency_check
        CHECK (
            (
                is_active IS TRUE
                AND ended_at IS NULL
                AND ended_by_membership_id IS NULL
                AND end_reason IS NULL
            )
            OR (
                is_active IS FALSE
                AND ended_at IS NOT NULL
                AND pg_catalog.isfinite(ended_at)
                AND ended_at >= assigned_at
                AND ended_by_membership_id IS NOT NULL
                AND end_reason IS NOT NULL
            )
        )
);

CREATE TABLE IF NOT EXISTS app.grievance_resolutions (
    id uuid PRIMARY KEY DEFAULT pg_catalog.gen_random_uuid(),
    grievance_id uuid NOT NULL,
    assignment_id uuid NOT NULL,
    resolved_by_membership_id uuid NOT NULL,
    department_id text NOT NULL,
    resolution_cycle integer NOT NULL DEFAULT 1,
    public_resolution_summary text NOT NULL,
    internal_resolution_notes text,
    resolved_at timestamptz NOT NULL DEFAULT pg_catalog.now(),
    created_at timestamptz NOT NULL DEFAULT pg_catalog.now(),
    CONSTRAINT grievance_resolutions_grievance_id_fkey
        FOREIGN KEY (grievance_id)
        REFERENCES app.grievances(id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT grievance_resolutions_assignment_id_fkey
        FOREIGN KEY (assignment_id)
        REFERENCES app.grievance_assignments(id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT grievance_resolutions_resolved_by_membership_id_fkey
        FOREIGN KEY (resolved_by_membership_id)
        REFERENCES app.department_memberships(id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT grievance_resolutions_department_id_fkey
        FOREIGN KEY (department_id)
        REFERENCES app.department_directory(department_id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT grievance_resolutions_assignment_key
        UNIQUE (assignment_id),
    CONSTRAINT grievance_resolutions_grievance_cycle_key
        UNIQUE (grievance_id, resolution_cycle),
    CONSTRAINT grievance_resolutions_cycle_check
        CHECK (resolution_cycle >= 1),
    CONSTRAINT grievance_resolutions_public_summary_check
        CHECK (
            char_length(btrim(public_resolution_summary)) BETWEEN 20 AND 2000
            AND public_resolution_summary = btrim(public_resolution_summary)
        ),
    CONSTRAINT grievance_resolutions_internal_notes_check
        CHECK (
            internal_resolution_notes IS NULL
            OR (
                char_length(btrim(internal_resolution_notes)) BETWEEN 1 AND 2000
                AND internal_resolution_notes = btrim(internal_resolution_notes)
            )
        ),
    CONSTRAINT grievance_resolutions_resolved_at_finite_check
        CHECK (pg_catalog.isfinite(resolved_at))
);

CREATE TABLE IF NOT EXISTS app.grievance_workflow_audit (
    id uuid PRIMARY KEY DEFAULT pg_catalog.gen_random_uuid(),
    grievance_id uuid NOT NULL,
    assignment_id uuid,
    action_type text NOT NULL,
    previous_status text NOT NULL,
    new_status text NOT NULL,
    actor_membership_id uuid NOT NULL,
    actor_role_snapshot text NOT NULL,
    department_id text NOT NULL,
    target_officer_membership_id uuid,
    internal_reason varchar(500),
    grievance_version integer NOT NULL,
    occurred_at timestamptz NOT NULL DEFAULT pg_catalog.now(),
    CONSTRAINT grievance_workflow_audit_grievance_id_fkey
        FOREIGN KEY (grievance_id)
        REFERENCES app.grievances(id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT grievance_workflow_audit_assignment_id_fkey
        FOREIGN KEY (assignment_id)
        REFERENCES app.grievance_assignments(id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT grievance_workflow_audit_actor_membership_id_fkey
        FOREIGN KEY (actor_membership_id)
        REFERENCES app.department_memberships(id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT grievance_workflow_audit_department_id_fkey
        FOREIGN KEY (department_id)
        REFERENCES app.department_directory(department_id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT grievance_workflow_audit_target_officer_id_fkey
        FOREIGN KEY (target_officer_membership_id)
        REFERENCES app.department_memberships(id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT grievance_workflow_audit_action_type_check
        CHECK (action_type IN ('ASSIGN', 'REASSIGN', 'START_WORK', 'RESOLVE')),
    CONSTRAINT grievance_workflow_audit_previous_status_check
        CHECK (previous_status IN ('SUBMITTED', 'ASSIGNED', 'IN_PROGRESS', 'RESOLVED', 'CLOSED', 'REOPENED')),
    CONSTRAINT grievance_workflow_audit_new_status_check
        CHECK (new_status IN ('SUBMITTED', 'ASSIGNED', 'IN_PROGRESS', 'RESOLVED', 'CLOSED', 'REOPENED')),
    CONSTRAINT grievance_workflow_audit_actor_role_check
        CHECK (actor_role_snapshot IN ('OFFICER', 'SUPERVISOR')),
    CONSTRAINT grievance_workflow_audit_internal_reason_check
        CHECK (
            internal_reason IS NULL
            OR (
                char_length(btrim(internal_reason)) BETWEEN 1 AND 500
                AND internal_reason = btrim(internal_reason)
            )
        ),
    CONSTRAINT grievance_workflow_audit_version_check
        CHECK (grievance_version >= 2),
    CONSTRAINT grievance_workflow_audit_occurred_at_finite_check
        CHECK (pg_catalog.isfinite(occurred_at))
);

CREATE TABLE IF NOT EXISTS app.grievance_workflow_requests (
    id uuid PRIMARY KEY DEFAULT pg_catalog.gen_random_uuid(),
    actor_user_id uuid NOT NULL,
    grievance_id uuid NOT NULL,
    action_type text NOT NULL,
    idempotency_key uuid NOT NULL,
    request_fingerprint text NOT NULL,
    resulting_version integer NOT NULL,
    result_status text NOT NULL,
    result_reference uuid,
    created_at timestamptz NOT NULL DEFAULT pg_catalog.now(),
    CONSTRAINT grievance_workflow_requests_actor_user_id_fkey
        FOREIGN KEY (actor_user_id)
        REFERENCES app.profiles(id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT grievance_workflow_requests_grievance_id_fkey
        FOREIGN KEY (grievance_id)
        REFERENCES app.grievances(id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT grievance_workflow_requests_actor_action_key
        UNIQUE (actor_user_id, grievance_id, action_type, idempotency_key),
    CONSTRAINT grievance_workflow_requests_action_type_check
        CHECK (action_type IN ('ASSIGN', 'REASSIGN', 'START_WORK', 'RESOLVE')),
    CONSTRAINT grievance_workflow_requests_fingerprint_check
        CHECK (request_fingerprint ~ '^[0-9a-f]{64}$'),
    CONSTRAINT grievance_workflow_requests_version_check
        CHECK (resulting_version >= 2),
    CONSTRAINT grievance_workflow_requests_result_status_check
        CHECK (result_status IN ('ASSIGNED', 'IN_PROGRESS', 'RESOLVED'))
);

-- ============================================================
-- SECTION 03 — WORKFLOW INDEXES (INCLUDING ONE ACTIVE ASSIGNMENT)
-- ============================================================

CREATE UNIQUE INDEX IF NOT EXISTS grievance_assignments_one_active_per_grievance_idx
    ON app.grievance_assignments (grievance_id)
    WHERE is_active IS TRUE;

CREATE INDEX IF NOT EXISTS grievance_assignments_officer_active_idx
    ON app.grievance_assignments (officer_membership_id, assigned_at DESC, id DESC)
    WHERE is_active IS TRUE;

CREATE INDEX IF NOT EXISTS grievance_assignments_grievance_history_idx
    ON app.grievance_assignments (grievance_id, assigned_at ASC, id ASC);

CREATE INDEX IF NOT EXISTS grievance_assignments_department_active_idx
    ON app.grievance_assignments (department_id, assigned_at DESC, id DESC)
    WHERE is_active IS TRUE;

CREATE INDEX IF NOT EXISTS grievance_resolutions_grievance_resolved_idx
    ON app.grievance_resolutions (grievance_id, resolution_cycle DESC, resolved_at DESC);

CREATE INDEX IF NOT EXISTS grievance_resolutions_department_resolved_idx
    ON app.grievance_resolutions (department_id, resolved_at DESC);

CREATE INDEX IF NOT EXISTS grievance_workflow_audit_grievance_idx
    ON app.grievance_workflow_audit (grievance_id, occurred_at ASC, id ASC);

CREATE INDEX IF NOT EXISTS grievance_workflow_requests_lookup_idx
    ON app.grievance_workflow_requests (actor_user_id, grievance_id, action_type, created_at DESC);

-- ============================================================
-- SECTION 04 — WORKFLOW INTEGRITY FUNCTIONS AND TRIGGERS
-- ============================================================

CREATE OR REPLACE FUNCTION app.set_grievance_workflow_updated_at()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = ''
AS $$
BEGIN
    NEW.updated_at := pg_catalog.now();
    RETURN NEW;
END;
$$;

REVOKE EXECUTE ON FUNCTION app.set_grievance_workflow_updated_at() FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION app.set_grievance_workflow_updated_at() FROM anon;
REVOKE EXECUTE ON FUNCTION app.set_grievance_workflow_updated_at() FROM authenticated;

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

CREATE OR REPLACE FUNCTION app.enforce_grievance_resolution_integrity()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = ''
AS $$
DECLARE
    griev_row record;
    assign_row record;
    off_row record;
BEGIN
    SELECT g.id, g.department_id, g.status, g.is_sensitive, g.identity_hiding
      INTO griev_row
      FROM app.grievances AS g
     WHERE g.id = NEW.grievance_id;
    IF NOT FOUND
       OR griev_row.department_id IS DISTINCT FROM NEW.department_id
       OR griev_row.status IS DISTINCT FROM 'IN_PROGRESS' THEN
        RAISE EXCEPTION 'Resolution requires an IN_PROGRESS grievance in matching department';
    END IF;

    IF griev_row.is_sensitive IS TRUE OR griev_row.identity_hiding IS TRUE THEN
        RAISE EXCEPTION 'Sensitive grievances cannot be resolved through standard workflow';
    END IF;

    SELECT a.id, a.grievance_id, a.department_id, a.officer_membership_id, a.is_active
      INTO assign_row
      FROM app.grievance_assignments AS a
     WHERE a.id = NEW.assignment_id;
    IF NOT FOUND
       OR assign_row.grievance_id IS DISTINCT FROM NEW.grievance_id
       OR assign_row.department_id IS DISTINCT FROM NEW.department_id
       OR assign_row.officer_membership_id IS DISTINCT FROM NEW.resolved_by_membership_id
       OR assign_row.is_active IS NOT TRUE THEN
        RAISE EXCEPTION 'Resolution must be submitted by the currently active assigned officer';
    END IF;

    SELECT dm.id, dm.department_id, dm.department_role, dm.is_active AS mem_active,
           p.platform_role, p.is_active AS prof_active
      INTO off_row
      FROM app.department_memberships AS dm
      JOIN app.profiles AS p ON p.id = dm.user_id
     WHERE dm.id = NEW.resolved_by_membership_id;
    IF NOT FOUND
       OR off_row.department_id IS DISTINCT FROM NEW.department_id
       OR off_row.department_role IS DISTINCT FROM 'OFFICER'
       OR off_row.mem_active IS NOT TRUE
       OR off_row.platform_role IS DISTINCT FROM 'STAFF'
       OR off_row.prof_active IS NOT TRUE THEN
        RAISE EXCEPTION 'Resolving officer membership must be active in the grievance department';
    END IF;

    RETURN NEW;
END;
$$;

REVOKE EXECUTE ON FUNCTION app.enforce_grievance_resolution_integrity() FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION app.enforce_grievance_resolution_integrity() FROM anon;
REVOKE EXECUTE ON FUNCTION app.enforce_grievance_resolution_integrity() FROM authenticated;

CREATE OR REPLACE FUNCTION app.prevent_grievance_workflow_history_mutation()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = ''
AS $$
BEGIN
    IF pg_catalog.current_setting('app.allow_workflow_maintenance', true) IS DISTINCT FROM 'true' THEN
        RAISE EXCEPTION 'Workflow history table %.% is immutable for %', TG_TABLE_SCHEMA, TG_TABLE_NAME, TG_OP;
    END IF;
    IF TG_OP = 'DELETE' THEN
        RETURN OLD;
    END IF;
    RETURN NEW;
END;
$$;

REVOKE EXECUTE ON FUNCTION app.prevent_grievance_workflow_history_mutation() FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION app.prevent_grievance_workflow_history_mutation() FROM anon;
REVOKE EXECUTE ON FUNCTION app.prevent_grievance_workflow_history_mutation() FROM authenticated;

DO $triggers$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_trigger t
        WHERE t.tgrelid = 'app.grievance_assignments'::regclass AND NOT t.tgisinternal
          AND t.tgname = 'grievance_assignments_set_updated_at'
    ) THEN
        CREATE TRIGGER grievance_assignments_set_updated_at
        BEFORE UPDATE ON app.grievance_assignments
        FOR EACH ROW EXECUTE FUNCTION app.set_grievance_workflow_updated_at();
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_trigger t
        WHERE t.tgrelid = 'app.grievance_assignments'::regclass AND NOT t.tgisinternal
          AND t.tgname = 'grievance_assignments_enforce_integrity'
    ) THEN
        CREATE TRIGGER grievance_assignments_enforce_integrity
        BEFORE INSERT OR UPDATE ON app.grievance_assignments
        FOR EACH ROW EXECUTE FUNCTION app.enforce_grievance_assignment_integrity();
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_trigger t
        WHERE t.tgrelid = 'app.grievance_assignments'::regclass AND NOT t.tgisinternal
          AND t.tgname = 'grievance_assignments_preserve_history_row'
    ) THEN
        CREATE TRIGGER grievance_assignments_preserve_history_row
        BEFORE DELETE ON app.grievance_assignments
        FOR EACH ROW EXECUTE FUNCTION app.prevent_grievance_workflow_history_mutation();
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_trigger t
        WHERE t.tgrelid = 'app.grievance_assignments'::regclass AND NOT t.tgisinternal
          AND t.tgname = 'grievance_assignments_preserve_history_truncate'
    ) THEN
        CREATE TRIGGER grievance_assignments_preserve_history_truncate
        BEFORE TRUNCATE ON app.grievance_assignments
        FOR EACH STATEMENT EXECUTE FUNCTION app.prevent_grievance_workflow_history_mutation();
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_trigger t
        WHERE t.tgrelid = 'app.grievance_resolutions'::regclass AND NOT t.tgisinternal
          AND t.tgname = 'grievance_resolutions_enforce_integrity'
    ) THEN
        CREATE TRIGGER grievance_resolutions_enforce_integrity
        BEFORE INSERT ON app.grievance_resolutions
        FOR EACH ROW EXECUTE FUNCTION app.enforce_grievance_resolution_integrity();
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_trigger t
        WHERE t.tgrelid = 'app.grievance_resolutions'::regclass AND NOT t.tgisinternal
          AND t.tgname = 'grievance_resolutions_append_only_row'
    ) THEN
        CREATE TRIGGER grievance_resolutions_append_only_row
        BEFORE UPDATE OR DELETE ON app.grievance_resolutions
        FOR EACH ROW EXECUTE FUNCTION app.prevent_grievance_workflow_history_mutation();
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_trigger t
        WHERE t.tgrelid = 'app.grievance_resolutions'::regclass AND NOT t.tgisinternal
          AND t.tgname = 'grievance_resolutions_append_only_truncate'
    ) THEN
        CREATE TRIGGER grievance_resolutions_append_only_truncate
        BEFORE TRUNCATE ON app.grievance_resolutions
        FOR EACH STATEMENT EXECUTE FUNCTION app.prevent_grievance_workflow_history_mutation();
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_trigger t
        WHERE t.tgrelid = 'app.grievance_workflow_audit'::regclass AND NOT t.tgisinternal
          AND t.tgname = 'grievance_workflow_audit_append_only_row'
    ) THEN
        CREATE TRIGGER grievance_workflow_audit_append_only_row
        BEFORE UPDATE OR DELETE ON app.grievance_workflow_audit
        FOR EACH ROW EXECUTE FUNCTION app.prevent_grievance_workflow_history_mutation();
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_trigger t
        WHERE t.tgrelid = 'app.grievance_workflow_audit'::regclass AND NOT t.tgisinternal
          AND t.tgname = 'grievance_workflow_audit_append_only_truncate'
    ) THEN
        CREATE TRIGGER grievance_workflow_audit_append_only_truncate
        BEFORE TRUNCATE ON app.grievance_workflow_audit
        FOR EACH STATEMENT EXECUTE FUNCTION app.prevent_grievance_workflow_history_mutation();
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_trigger t
        WHERE t.tgrelid = 'app.grievance_workflow_requests'::regclass AND NOT t.tgisinternal
          AND t.tgname = 'grievance_workflow_requests_append_only_row'
    ) THEN
        CREATE TRIGGER grievance_workflow_requests_append_only_row
        BEFORE UPDATE OR DELETE ON app.grievance_workflow_requests
        FOR EACH ROW EXECUTE FUNCTION app.prevent_grievance_workflow_history_mutation();
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_trigger t
        WHERE t.tgrelid = 'app.grievance_workflow_requests'::regclass AND NOT t.tgisinternal
          AND t.tgname = 'grievance_workflow_requests_append_only_truncate'
    ) THEN
        CREATE TRIGGER grievance_workflow_requests_append_only_truncate
        BEFORE TRUNCATE ON app.grievance_workflow_requests
        FOR EACH STATEMENT EXECUTE FUNCTION app.prevent_grievance_workflow_history_mutation();
    END IF;
END;
$triggers$;

-- ============================================================
-- SECTION 05 — ROW LEVEL SECURITY AND PRIVILEGES
-- ============================================================

ALTER TABLE app.grievance_assignments ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.grievance_resolutions ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.grievance_workflow_audit ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.grievance_workflow_requests ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON TABLE app.grievance_assignments FROM PUBLIC, anon, authenticated;
REVOKE ALL ON TABLE app.grievance_resolutions FROM PUBLIC, anon, authenticated;
REVOKE ALL ON TABLE app.grievance_workflow_audit FROM PUBLIC, anon, authenticated;
REVOKE ALL ON TABLE app.grievance_workflow_requests FROM PUBLIC, anon, authenticated;

-- ============================================================
-- SECTION 06 — STRICT POST-MIGRATION CATALOG & SECURITY ASSERTIONS
-- ============================================================

DO $verify$
DECLARE
    app_nsp oid;
    assign_oid oid;
    res_oid oid;
    audit_oid oid;
    req_oid oid;
    bad_count integer;
    spec record;
    actual_cols text[];
    actual_dirs text[];
    actual_pred text;
    actual_col_type text;
    actual_not_null boolean;
    actual_generated text;
    actual_expr text;
    fn_row record;
BEGIN
    SELECT oid INTO app_nsp FROM pg_catalog.pg_namespace WHERE nspname = 'app';
    SELECT oid INTO assign_oid FROM pg_catalog.pg_class WHERE relnamespace = app_nsp AND relname = 'grievance_assignments' AND relkind = 'r';
    SELECT oid INTO res_oid FROM pg_catalog.pg_class WHERE relnamespace = app_nsp AND relname = 'grievance_resolutions' AND relkind = 'r';
    SELECT oid INTO audit_oid FROM pg_catalog.pg_class WHERE relnamespace = app_nsp AND relname = 'grievance_workflow_audit' AND relkind = 'r';
    SELECT oid INTO req_oid FROM pg_catalog.pg_class WHERE relnamespace = app_nsp AND relname = 'grievance_workflow_requests' AND relkind = 'r';

    IF assign_oid IS NULL OR res_oid IS NULL OR audit_oid IS NULL OR req_oid IS NULL THEN
        RAISE EXCEPTION 'Schema drift: one or more Phase 5B workflow tables are missing';
    END IF;

    -- 6.1 Exact column, nullability, generated, and default contract
    FOR spec IN
        SELECT * FROM (
            VALUES
                (assign_oid, 'app.grievance_assignments', 'id', 'uuid', true, 'gen_random_uuid'),
                (assign_oid, 'app.grievance_assignments', 'grievance_id', 'uuid', true, NULL),
                (assign_oid, 'app.grievance_assignments', 'department_id', 'text', true, NULL),
                (assign_oid, 'app.grievance_assignments', 'officer_membership_id', 'uuid', true, NULL),
                (assign_oid, 'app.grievance_assignments', 'assigned_by_membership_id', 'uuid', true, NULL),
                (assign_oid, 'app.grievance_assignments', 'officer_role_snapshot', 'text', true, 'officer_default'),
                (assign_oid, 'app.grievance_assignments', 'assigned_by_role_snapshot', 'text', true, 'supervisor_default'),
                (assign_oid, 'app.grievance_assignments', 'assigned_at', 'timestamp with time zone', true, 'now_default'),
                (assign_oid, 'app.grievance_assignments', 'assignment_reason', 'character varying(500)', false, NULL),
                (assign_oid, 'app.grievance_assignments', 'is_active', 'boolean', true, 'true_default'),
                (assign_oid, 'app.grievance_assignments', 'ended_at', 'timestamp with time zone', false, NULL),
                (assign_oid, 'app.grievance_assignments', 'ended_by_membership_id', 'uuid', false, NULL),
                (assign_oid, 'app.grievance_assignments', 'end_reason', 'character varying(500)', false, NULL),
                (assign_oid, 'app.grievance_assignments', 'created_at', 'timestamp with time zone', true, 'now_default'),
                (assign_oid, 'app.grievance_assignments', 'updated_at', 'timestamp with time zone', true, 'now_default'),
                (res_oid, 'app.grievance_resolutions', 'id', 'uuid', true, 'gen_random_uuid'),
                (res_oid, 'app.grievance_resolutions', 'grievance_id', 'uuid', true, NULL),
                (res_oid, 'app.grievance_resolutions', 'assignment_id', 'uuid', true, NULL),
                (res_oid, 'app.grievance_resolutions', 'resolved_by_membership_id', 'uuid', true, NULL),
                (res_oid, 'app.grievance_resolutions', 'department_id', 'text', true, NULL),
                (res_oid, 'app.grievance_resolutions', 'resolution_cycle', 'integer', true, 'one_default'),
                (res_oid, 'app.grievance_resolutions', 'public_resolution_summary', 'text', true, NULL),
                (res_oid, 'app.grievance_resolutions', 'internal_resolution_notes', 'text', false, NULL),
                (res_oid, 'app.grievance_resolutions', 'resolved_at', 'timestamp with time zone', true, 'now_default'),
                (res_oid, 'app.grievance_resolutions', 'created_at', 'timestamp with time zone', true, 'now_default'),
                (audit_oid, 'app.grievance_workflow_audit', 'id', 'uuid', true, 'gen_random_uuid'),
                (audit_oid, 'app.grievance_workflow_audit', 'grievance_id', 'uuid', true, NULL),
                (audit_oid, 'app.grievance_workflow_audit', 'assignment_id', 'uuid', false, NULL),
                (audit_oid, 'app.grievance_workflow_audit', 'action_type', 'text', true, NULL),
                (audit_oid, 'app.grievance_workflow_audit', 'previous_status', 'text', true, NULL),
                (audit_oid, 'app.grievance_workflow_audit', 'new_status', 'text', true, NULL),
                (audit_oid, 'app.grievance_workflow_audit', 'actor_membership_id', 'uuid', true, NULL),
                (audit_oid, 'app.grievance_workflow_audit', 'actor_role_snapshot', 'text', true, NULL),
                (audit_oid, 'app.grievance_workflow_audit', 'department_id', 'text', true, NULL),
                (audit_oid, 'app.grievance_workflow_audit', 'target_officer_membership_id', 'uuid', false, NULL),
                (audit_oid, 'app.grievance_workflow_audit', 'internal_reason', 'character varying(500)', false, NULL),
                (audit_oid, 'app.grievance_workflow_audit', 'grievance_version', 'integer', true, NULL),
                (audit_oid, 'app.grievance_workflow_audit', 'occurred_at', 'timestamp with time zone', true, 'now_default'),
                (req_oid, 'app.grievance_workflow_requests', 'id', 'uuid', true, 'gen_random_uuid'),
                (req_oid, 'app.grievance_workflow_requests', 'actor_user_id', 'uuid', true, NULL),
                (req_oid, 'app.grievance_workflow_requests', 'grievance_id', 'uuid', true, NULL),
                (req_oid, 'app.grievance_workflow_requests', 'action_type', 'text', true, NULL),
                (req_oid, 'app.grievance_workflow_requests', 'idempotency_key', 'uuid', true, NULL),
                (req_oid, 'app.grievance_workflow_requests', 'request_fingerprint', 'text', true, NULL),
                (req_oid, 'app.grievance_workflow_requests', 'resulting_version', 'integer', true, NULL),
                (req_oid, 'app.grievance_workflow_requests', 'result_status', 'text', true, NULL),
                (req_oid, 'app.grievance_workflow_requests', 'result_reference', 'uuid', false, NULL),
                (req_oid, 'app.grievance_workflow_requests', 'created_at', 'timestamp with time zone', true, 'now_default')
        ) AS col_spec(rel_oid, rel_label, col_name, expected_type, expected_notnull, expected_default_kind)
    LOOP
        actual_col_type := NULL;
        actual_not_null := NULL;
        actual_generated := NULL;
        actual_expr := NULL;

        SELECT pg_catalog.format_type(a.atttypid, a.atttypmod),
               a.attnotnull,
               a.attgenerated::text,
               pg_catalog.pg_get_expr(ad.adbin, ad.adrelid)
          INTO actual_col_type, actual_not_null, actual_generated, actual_expr
          FROM pg_catalog.pg_attribute AS a
          LEFT JOIN pg_catalog.pg_attrdef AS ad
            ON ad.adrelid = a.attrelid AND ad.adnum = a.attnum
         WHERE a.attrelid = spec.rel_oid
           AND a.attname = spec.col_name
           AND NOT a.attisdropped;

        IF actual_col_type IS DISTINCT FROM spec.expected_type
           OR actual_not_null IS DISTINCT FROM spec.expected_notnull
           OR coalesce(actual_generated, '') <> '' THEN
            RAISE EXCEPTION 'Schema drift on %.%: expected type=% notnull=%, got type=% notnull=%',
                spec.rel_label, spec.col_name, spec.expected_type, spec.expected_notnull, actual_col_type, actual_not_null;
        END IF;

        IF spec.expected_default_kind IS NULL AND actual_expr IS NOT NULL THEN
            RAISE EXCEPTION 'Schema drift: unexpected default expression on %.%', spec.rel_label, spec.col_name;
        ELSIF spec.expected_default_kind = 'gen_random_uuid'
              AND coalesce(actual_expr, '') NOT IN ('gen_random_uuid()', 'pg_catalog.gen_random_uuid()') THEN
            RAISE EXCEPTION 'Schema drift: invalid UUID default on %.%', spec.rel_label, spec.col_name;
        ELSIF spec.expected_default_kind = 'now_default'
              AND coalesce(actual_expr, '') NOT IN ('now()', 'pg_catalog.now()') THEN
            RAISE EXCEPTION 'Schema drift: invalid timestamp default on %.%', spec.rel_label, spec.col_name;
        ELSIF spec.expected_default_kind = 'officer_default'
              AND replace(coalesce(actual_expr, ''), '::text', '') <> '''OFFICER''' THEN
            RAISE EXCEPTION 'Schema drift: invalid role snapshot default on %.%', spec.rel_label, spec.col_name;
        ELSIF spec.expected_default_kind = 'supervisor_default'
              AND replace(coalesce(actual_expr, ''), '::text', '') <> '''SUPERVISOR''' THEN
            RAISE EXCEPTION 'Schema drift: invalid supervisor snapshot default on %.%', spec.rel_label, spec.col_name;
        ELSIF spec.expected_default_kind = 'true_default'
              AND coalesce(actual_expr, '') <> 'true' THEN
            RAISE EXCEPTION 'Schema drift: invalid boolean default on %.%', spec.rel_label, spec.col_name;
        ELSIF spec.expected_default_kind = 'one_default'
              AND coalesce(actual_expr, '') <> '1' THEN
            RAISE EXCEPTION 'Schema drift: invalid integer default on %.%', spec.rel_label, spec.col_name;
        END IF;
    END LOOP;

    -- 6.2 Foreign key RESTRICT integrity
    FOR spec IN
        SELECT * FROM (
            VALUES
                (assign_oid, 'grievance_assignments_grievance_id_fkey', ARRAY['grievance_id'], 'app.grievances', ARRAY['id']),
                (assign_oid, 'grievance_assignments_department_id_fkey', ARRAY['department_id'], 'app.department_directory', ARRAY['department_id']),
                (assign_oid, 'grievance_assignments_officer_membership_id_fkey', ARRAY['officer_membership_id'], 'app.department_memberships', ARRAY['id']),
                (assign_oid, 'grievance_assignments_assigned_by_membership_id_fkey', ARRAY['assigned_by_membership_id'], 'app.department_memberships', ARRAY['id']),
                (assign_oid, 'grievance_assignments_ended_by_membership_id_fkey', ARRAY['ended_by_membership_id'], 'app.department_memberships', ARRAY['id']),
                (res_oid, 'grievance_resolutions_grievance_id_fkey', ARRAY['grievance_id'], 'app.grievances', ARRAY['id']),
                (res_oid, 'grievance_resolutions_assignment_id_fkey', ARRAY['assignment_id'], 'app.grievance_assignments', ARRAY['id']),
                (res_oid, 'grievance_resolutions_resolved_by_membership_id_fkey', ARRAY['resolved_by_membership_id'], 'app.department_memberships', ARRAY['id']),
                (res_oid, 'grievance_resolutions_department_id_fkey', ARRAY['department_id'], 'app.department_directory', ARRAY['department_id']),
                (audit_oid, 'grievance_workflow_audit_grievance_id_fkey', ARRAY['grievance_id'], 'app.grievances', ARRAY['id']),
                (audit_oid, 'grievance_workflow_audit_assignment_id_fkey', ARRAY['assignment_id'], 'app.grievance_assignments', ARRAY['id']),
                (audit_oid, 'grievance_workflow_audit_actor_membership_id_fkey', ARRAY['actor_membership_id'], 'app.department_memberships', ARRAY['id']),
                (audit_oid, 'grievance_workflow_audit_department_id_fkey', ARRAY['department_id'], 'app.department_directory', ARRAY['department_id']),
                (audit_oid, 'grievance_workflow_audit_target_officer_id_fkey', ARRAY['target_officer_membership_id'], 'app.department_memberships', ARRAY['id']),
                (req_oid, 'grievance_workflow_requests_actor_user_id_fkey', ARRAY['actor_user_id'], 'app.profiles', ARRAY['id']),
                (req_oid, 'grievance_workflow_requests_grievance_id_fkey', ARRAY['grievance_id'], 'app.grievances', ARRAY['id'])
        ) AS fk_spec(rel_oid, fk_name, src_cols, dst_rel, dst_cols)
    LOOP
        IF NOT EXISTS (
            SELECT 1
            FROM pg_catalog.pg_constraint AS con
            WHERE con.conrelid = spec.rel_oid
              AND con.conname = spec.fk_name
              AND con.contype = 'f'
              AND con.convalidated IS TRUE
              AND NOT con.condeferrable
              AND con.confdeltype = 'r'
              AND con.confupdtype = 'a'
              AND con.confrelid = pg_catalog.to_regclass(spec.dst_rel)
              AND ARRAY(
                  SELECT a.attname::text FROM unnest(con.conkey) WITH ORDINALITY k(attnum, ord)
                  JOIN pg_catalog.pg_attribute a ON a.attrelid = con.conrelid AND a.attnum = k.attnum
                  ORDER BY k.ord
              ) = spec.src_cols
              AND ARRAY(
                  SELECT a.attname::text FROM unnest(con.confkey) WITH ORDINALITY k(attnum, ord)
                  JOIN pg_catalog.pg_attribute a ON a.attrelid = con.confrelid AND a.attnum = k.attnum
                  ORDER BY k.ord
              ) = spec.dst_cols
        ) THEN
            RAISE EXCEPTION 'Schema drift: foreign key % failed column/target/restrict check', spec.fk_name;
        END IF;
    END LOOP;

    -- 6.3 Exact unique constraints & partial unique / btree indexes
    FOR spec IN
        SELECT * FROM (
            VALUES
                (assign_oid, 'grievance_assignments_one_active_per_grievance_idx', true, ARRAY['grievance_id'], ARRAY['ASC'], '^\(?is_active IS TRUE\)?$'),
                (assign_oid, 'grievance_assignments_officer_active_idx', false, ARRAY['officer_membership_id', 'assigned_at', 'id'], ARRAY['ASC', 'DESC', 'DESC'], '^\(?is_active IS TRUE\)?$'),
                (assign_oid, 'grievance_assignments_grievance_history_idx', false, ARRAY['grievance_id', 'assigned_at', 'id'], ARRAY['ASC', 'ASC', 'ASC'], NULL),
                (assign_oid, 'grievance_assignments_department_active_idx', false, ARRAY['department_id', 'assigned_at', 'id'], ARRAY['ASC', 'DESC', 'DESC'], '^\(?is_active IS TRUE\)?$'),
                (res_oid, 'grievance_resolutions_assignment_key', true, ARRAY['assignment_id'], ARRAY['ASC'], NULL),
                (res_oid, 'grievance_resolutions_grievance_cycle_key', true, ARRAY['grievance_id', 'resolution_cycle'], ARRAY['ASC', 'ASC'], NULL),
                (res_oid, 'grievance_resolutions_grievance_resolved_idx', false, ARRAY['grievance_id', 'resolution_cycle', 'resolved_at'], ARRAY['ASC', 'DESC', 'DESC'], NULL),
                (res_oid, 'grievance_resolutions_department_resolved_idx', false, ARRAY['department_id', 'resolved_at'], ARRAY['ASC', 'DESC'], NULL),
                (audit_oid, 'grievance_workflow_audit_grievance_idx', false, ARRAY['grievance_id', 'occurred_at', 'id'], ARRAY['ASC', 'ASC', 'ASC'], NULL),
                (req_oid, 'grievance_workflow_requests_actor_action_key', true, ARRAY['actor_user_id', 'grievance_id', 'action_type', 'idempotency_key'], ARRAY['ASC', 'ASC', 'ASC', 'ASC'], NULL),
                (req_oid, 'grievance_workflow_requests_lookup_idx', false, ARRAY['actor_user_id', 'grievance_id', 'action_type', 'created_at'], ARRAY['ASC', 'ASC', 'ASC', 'DESC'], NULL)
        ) AS idx_spec(rel_oid, idx_name, exp_unique, exp_cols, exp_dirs, exp_pred_pattern)
    LOOP
        actual_cols := NULL;
        actual_dirs := NULL;
        actual_pred := NULL;
        SELECT
            ARRAY(
                SELECT a.attname::text
                FROM unnest(idx.indkey::smallint[]) WITH ORDINALITY k(attnum, ord)
                JOIN pg_catalog.pg_attribute a ON a.attrelid = idx.indrelid AND a.attnum = k.attnum
                ORDER BY k.ord
            ),
            ARRAY(
                SELECT CASE WHEN (opt & 1) <> 0 THEN 'DESC' ELSE 'ASC' END
                FROM unnest(idx.indoption::smallint[]) WITH ORDINALITY o(opt, ord)
                ORDER BY o.ord
            ),
            pg_catalog.pg_get_expr(idx.indpred, idx.indrelid)
          INTO actual_cols, actual_dirs, actual_pred
          FROM pg_catalog.pg_index AS idx
          JOIN pg_catalog.pg_class AS ic ON ic.oid = idx.indexrelid
          JOIN pg_catalog.pg_am AS am ON am.oid = ic.relam
         WHERE idx.indrelid = spec.rel_oid
           AND ic.relnamespace = app_nsp
           AND ic.relname = spec.idx_name
           AND am.amname = 'btree'
           AND idx.indisunique IS NOT DISTINCT FROM spec.exp_unique
           AND idx.indnkeyatts = pg_catalog.cardinality(spec.exp_cols)
           AND idx.indisvalid IS TRUE
           AND idx.indisready IS TRUE;

        IF NOT FOUND
           OR actual_cols IS DISTINCT FROM spec.exp_cols
           OR actual_dirs IS DISTINCT FROM spec.exp_dirs
           OR (spec.exp_pred_pattern IS NULL AND actual_pred IS NOT NULL)
           OR (spec.exp_pred_pattern IS NOT NULL AND regexp_replace(coalesce(actual_pred, ''), '\s+', ' ', 'g') !~ spec.exp_pred_pattern) THEN
            RAISE EXCEPTION 'Schema drift: index % failed exact definition check', spec.idx_name;
        END IF;
    END LOOP;

    -- 6.4 Semantic CHECK constraints present, validated, and exact canonical PG 17 semantics
    FOR spec IN
        SELECT * FROM (
            VALUES
                (assign_oid, 'grievance_assignments_officer_role_snapshot_check', '^\(?(?:officer_role_snapshot = ''OFFICER''::text|officer_role_snapshot = ANY \(ARRAY\[''OFFICER''::text\]\))\)?$'),
                (assign_oid, 'grievance_assignments_assigned_by_role_snapshot_check', '^\(?(?:assigned_by_role_snapshot = ''SUPERVISOR''::text|assigned_by_role_snapshot = ANY \(ARRAY\[''SUPERVISOR''::text\]\))\)?$'),
                (assign_oid, 'grievance_assignments_distinct_memberships_check', '^\(?officer_membership_id <> assigned_by_membership_id\)?$'),
                (assign_oid, 'grievance_assignments_assigned_at_finite_check', '^\(?(?:pg_catalog\.)?isfinite\(assigned_at\)\)?$'),
                (assign_oid, 'grievance_assignments_reason_check', '^\(?\(?assignment_reason IS NULL\)? OR \(?\(?\(?char_length\(btrim\(\(assignment_reason\)::text\)\) >= 1\)? AND \(?char_length\(btrim\(\(assignment_reason\)::text\)\) <= 500\)?\)? AND \(?\(assignment_reason\)::text = btrim\(\(assignment_reason\)::text\)\)?\)?\)?$'),
                (assign_oid, 'grievance_assignments_end_reason_check', '^\(?\(?end_reason IS NULL\)? OR \(?\(?\(?char_length\(btrim\(\(end_reason\)::text\)\) >= 1\)? AND \(?char_length\(btrim\(\(end_reason\)::text\)\) <= 500\)?\)? AND \(?\(end_reason\)::text = btrim\(\(end_reason\)::text\)\)?\)?\)?$'),
                (assign_oid, 'grievance_assignments_lifecycle_consistency_check', '^\(?\(?\(?is_active IS TRUE\)? AND \(?ended_at IS NULL\)? AND \(?ended_by_membership_id IS NULL\)? AND \(?end_reason IS NULL\)?\)? OR \(?\(?is_active IS FALSE\)? AND \(?ended_at IS NOT NULL\)? AND \(?(?:pg_catalog\.)?isfinite\(ended_at\)\)? AND \(?ended_at >= assigned_at\)? AND \(?ended_by_membership_id IS NOT NULL\)? AND \(?end_reason IS NOT NULL\)?\)?\)?$'),
                (res_oid, 'grievance_resolutions_cycle_check', '^\(?resolution_cycle >= 1\)?$'),
                (res_oid, 'grievance_resolutions_public_summary_check', '^\(?\(?\(?char_length\(btrim\(public_resolution_summary\)\) >= 20\)? AND \(?char_length\(btrim\(public_resolution_summary\)\) <= 2000\)?\)? AND \(?public_resolution_summary = btrim\(public_resolution_summary\)\)?\)?$'),
                (res_oid, 'grievance_resolutions_internal_notes_check', '^\(?\(?internal_resolution_notes IS NULL\)? OR \(?\(?\(?char_length\(btrim\(internal_resolution_notes\)\) >= 1\)? AND \(?char_length\(btrim\(internal_resolution_notes\)\) <= 2000\)?\)? AND \(?internal_resolution_notes = btrim\(internal_resolution_notes\)\)?\)?\)?$'),
                (res_oid, 'grievance_resolutions_resolved_at_finite_check', '^\(?(?:pg_catalog\.)?isfinite\(resolved_at\)\)?$'),
                (audit_oid, 'grievance_workflow_audit_action_type_check', '^\(?action_type = ANY \(ARRAY\[''ASSIGN''::text, ''REASSIGN''::text, ''START_WORK''::text, ''RESOLVE''::text\]\)\)?$'),
                (audit_oid, 'grievance_workflow_audit_previous_status_check', '^\(?previous_status = ANY \(ARRAY\[''SUBMITTED''::text, ''ASSIGNED''::text, ''IN_PROGRESS''::text, ''RESOLVED''::text, ''CLOSED''::text, ''REOPENED''::text\]\)\)?$'),
                (audit_oid, 'grievance_workflow_audit_new_status_check', '^\(?new_status = ANY \(ARRAY\[''SUBMITTED''::text, ''ASSIGNED''::text, ''IN_PROGRESS''::text, ''RESOLVED''::text, ''CLOSED''::text, ''REOPENED''::text\]\)\)?$'),
                (audit_oid, 'grievance_workflow_audit_actor_role_check', '^\(?actor_role_snapshot = ANY \(ARRAY\[''OFFICER''::text, ''SUPERVISOR''::text\]\)\)?$'),
                (audit_oid, 'grievance_workflow_audit_internal_reason_check', '^\(?\(?internal_reason IS NULL\)? OR \(?\(?\(?char_length\(btrim\(\(internal_reason\)::text\)\) >= 1\)? AND \(?char_length\(btrim\(\(internal_reason\)::text\)\) <= 500\)?\)? AND \(?\(internal_reason\)::text = btrim\(\(internal_reason\)::text\)\)?\)?\)?$'),
                (audit_oid, 'grievance_workflow_audit_version_check', '^\(?grievance_version >= 2\)?$'),
                (audit_oid, 'grievance_workflow_audit_occurred_at_finite_check', '^\(?(?:pg_catalog\.)?isfinite\(occurred_at\)\)?$'),
                (req_oid, 'grievance_workflow_requests_action_type_check', '^\(?action_type = ANY \(ARRAY\[''ASSIGN''::text, ''REASSIGN''::text, ''START_WORK''::text, ''RESOLVE''::text\]\)\)?$'),
                (req_oid, 'grievance_workflow_requests_fingerprint_check', '^\(?request_fingerprint ~ ''\^\[0-9a-f\]\{64\}\$''::text\)?$'),
                (req_oid, 'grievance_workflow_requests_version_check', '^\(?resulting_version >= 2\)?$'),
                (req_oid, 'grievance_workflow_requests_result_status_check', '^\(?result_status = ANY \(ARRAY\[''ASSIGNED''::text, ''IN_PROGRESS''::text, ''RESOLVED''::text\]\)\)?$')
        ) AS expected_chk(rel_oid, chk_name, pattern)
    LOOP
        actual_expr := NULL;
        SELECT pg_catalog.pg_get_expr(con.conbin, con.conrelid)
          INTO actual_expr
          FROM pg_catalog.pg_constraint AS con
         WHERE con.conrelid = spec.rel_oid
           AND con.conname = spec.chk_name
           AND con.contype = 'c'
           AND con.convalidated IS TRUE;
        IF actual_expr IS NULL THEN
            RAISE EXCEPTION 'Schema drift: CHECK constraint % missing or unvalidated', spec.chk_name;
        END IF;
        actual_expr := regexp_replace(actual_expr, '\s+', ' ', 'g');
        IF actual_expr ~* '(^|\W)or\s+true\M'
           OR actual_expr IN ('true', '(true)')
           OR actual_expr !~ spec.pattern THEN
            RAISE EXCEPTION 'Schema drift: CHECK constraint % failed semantic validation: %', spec.chk_name, actual_expr;
        END IF;
    END LOOP;

    -- 6.5 Triggers and functions (unambiguous alias trig_contract)
    SELECT COUNT(*)
      INTO bad_count
      FROM (
          VALUES
              (assign_oid, 'grievance_assignments_set_updated_at', 19, 'set_grievance_workflow_updated_at'),
              (assign_oid, 'grievance_assignments_enforce_integrity', 23, 'enforce_grievance_assignment_integrity'),
              (assign_oid, 'grievance_assignments_preserve_history_row', 11, 'prevent_grievance_workflow_history_mutation'),
              (assign_oid, 'grievance_assignments_preserve_history_truncate', 34, 'prevent_grievance_workflow_history_mutation'),
              (res_oid, 'grievance_resolutions_enforce_integrity', 7, 'enforce_grievance_resolution_integrity'),
              (res_oid, 'grievance_resolutions_append_only_row', 27, 'prevent_grievance_workflow_history_mutation'),
              (res_oid, 'grievance_resolutions_append_only_truncate', 34, 'prevent_grievance_workflow_history_mutation'),
              (audit_oid, 'grievance_workflow_audit_append_only_row', 27, 'prevent_grievance_workflow_history_mutation'),
              (audit_oid, 'grievance_workflow_audit_append_only_truncate', 34, 'prevent_grievance_workflow_history_mutation'),
              (req_oid, 'grievance_workflow_requests_append_only_row', 27, 'prevent_grievance_workflow_history_mutation'),
              (req_oid, 'grievance_workflow_requests_append_only_truncate', 34, 'prevent_grievance_workflow_history_mutation')
      ) AS trig_contract(rel_oid, trig_name, exp_tgtype, exp_fn)
      LEFT JOIN pg_catalog.pg_trigger AS t
        ON t.tgrelid = trig_contract.rel_oid
       AND t.tgname = trig_contract.trig_name
       AND NOT t.tgisinternal
      LEFT JOIN pg_catalog.pg_proc AS p
        ON p.oid = t.tgfoid AND p.pronamespace = app_nsp
     WHERE t.oid IS NULL
        OR t.tgenabled NOT IN ('O', 'A')
        OR t.tgtype <> trig_contract.exp_tgtype
        OR pg_catalog.cardinality(t.tgattr) <> 0
        OR t.tgqual IS NOT NULL
        OR coalesce(octet_length(t.tgargs), 0) > 0
        OR p.proname IS DISTINCT FROM trig_contract.exp_fn;
    IF bad_count > 0 THEN
        RAISE EXCEPTION 'Schema drift: required Phase 5B workflow triggers failed contract validation';
    END IF;

    SELECT COUNT(*)
      INTO bad_count
      FROM pg_catalog.pg_proc p
     WHERE p.pronamespace = app_nsp
       AND p.proname IN (
           'set_grievance_workflow_updated_at',
           'enforce_grievance_assignment_integrity',
           'enforce_grievance_resolution_integrity',
           'prevent_grievance_workflow_history_mutation'
       );
    IF bad_count <> 4 THEN
        RAISE EXCEPTION 'Schema drift: expected 4 Phase 5B workflow functions, found %', bad_count;
    END IF;

    FOR fn_row IN
        SELECT p.oid, p.proname, p.prosecdef, p.pronargs, p.proconfig, p.proacl,
               rt.typname AS ret_type, l.lanname
          FROM pg_catalog.pg_proc p
          JOIN pg_catalog.pg_type rt ON rt.oid = p.prorettype
          JOIN pg_catalog.pg_language l ON l.oid = p.prolang
         WHERE p.pronamespace = app_nsp
           AND p.proname IN (
               'set_grievance_workflow_updated_at',
               'enforce_grievance_assignment_integrity',
               'enforce_grievance_resolution_integrity',
               'prevent_grievance_workflow_history_mutation'
           )
    LOOP
        IF (fn_row.prosecdef IS TRUE)
           OR fn_row.pronargs <> 0
           OR fn_row.ret_type IS DISTINCT FROM 'trigger'
           OR ARRAY(SELECT replace(cfg, ' ', '') FROM unnest(coalesce(fn_row.proconfig, ARRAY[]::text[])) AS cfg)
              IS DISTINCT FROM ARRAY['search_path=""']::text[]
           OR fn_row.lanname IS DISTINCT FROM 'plpgsql'
           OR fn_row.proacl IS NULL
           OR EXISTS (
               SELECT 1 FROM pg_catalog.aclexplode(fn_row.proacl) ax
               WHERE ax.grantee = 0 AND ax.privilege_type = 'EXECUTE'
           )
           OR EXISTS (
               SELECT 1 FROM pg_catalog.pg_roles pr
               WHERE pr.rolname IN ('anon', 'authenticated')
                 AND pg_catalog.has_function_privilege(pr.rolname, fn_row.oid, 'EXECUTE')
           ) THEN
            RAISE EXCEPTION 'Security drift on Phase 5B workflow function app.%', fn_row.proname;
        END IF;
    END LOOP;

    -- 6.6 RLS and zero direct/inherited/PUBLIC client grants
    IF (
        SELECT COUNT(*)
        FROM pg_catalog.pg_class c
        WHERE c.oid IN (assign_oid, res_oid, audit_oid, req_oid)
          AND c.relrowsecurity IS TRUE
    ) <> 4 THEN
        RAISE EXCEPTION 'RLS must be enabled on all Phase 5B workflow tables';
    END IF;

    IF EXISTS (
        SELECT 1 FROM pg_catalog.pg_policies
        WHERE schemaname = 'app'
          AND tablename IN ('grievance_assignments', 'grievance_resolutions', 'grievance_workflow_audit', 'grievance_workflow_requests')
    ) THEN
        RAISE EXCEPTION 'Unexpected RLS policies detected on Phase 5B workflow tables';
    END IF;

    IF EXISTS (
        SELECT 1 FROM pg_catalog.pg_roles AS pr
        CROSS JOIN (
            VALUES ('app.grievance_assignments'), ('app.grievance_resolutions'),
                   ('app.grievance_workflow_audit'), ('app.grievance_workflow_requests')
        ) AS tt(table_name)
        CROSS JOIN (
            VALUES ('SELECT'), ('INSERT'), ('UPDATE'), ('DELETE'),
                   ('TRUNCATE'), ('REFERENCES'), ('TRIGGER'), ('MAINTAIN')
        ) AS p(priv_name)
        WHERE pr.rolname IN ('anon', 'authenticated')
          AND (p.priv_name <> 'MAINTAIN' OR pg_catalog.current_setting('server_version_num')::integer >= 170000)
          AND pg_catalog.has_table_privilege(pr.rolname, tt.table_name, p.priv_name)
    ) OR EXISTS (
        SELECT 1 FROM pg_catalog.pg_roles AS pr
        CROSS JOIN (
            VALUES ('app.grievance_assignments'), ('app.grievance_resolutions'),
                   ('app.grievance_workflow_audit'), ('app.grievance_workflow_requests')
        ) AS tt(table_name)
        CROSS JOIN (VALUES ('SELECT'), ('INSERT'), ('UPDATE'), ('REFERENCES')) AS p(priv_name)
        WHERE pr.rolname IN ('anon', 'authenticated')
          AND pg_catalog.has_any_column_privilege(pr.rolname, tt.table_name, p.priv_name)
    ) OR EXISTS (
        SELECT 1 FROM information_schema.role_table_grants
        WHERE table_schema = 'app'
          AND table_name IN ('grievance_assignments', 'grievance_resolutions', 'grievance_workflow_audit', 'grievance_workflow_requests')
          AND grantee = 'PUBLIC'
    ) OR EXISTS (
        SELECT 1 FROM information_schema.role_column_grants
        WHERE table_schema = 'app'
          AND table_name IN ('grievance_assignments', 'grievance_resolutions', 'grievance_workflow_audit', 'grievance_workflow_requests')
          AND grantee = 'PUBLIC'
    ) THEN
        RAISE EXCEPTION 'Prohibited client or PUBLIC privileges detected on Phase 5B workflow tables';
    END IF;
END;
$verify$;

COMMIT;
