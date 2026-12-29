-- ============================================================
-- NYAY SAATHI
-- EXTENSION 03 — DEPARTMENTAL TASKS, DEPENDENCIES & HAND-OFF LOOP PROTECTION
-- MIGRATION 014 (HARDENED CONTRACT)
--
-- Database: PostgreSQL 17 / Supabase PostgreSQL
-- Schema: app
--
-- Transactional, idempotent, RLS-locked, least-privilege schema
-- supporting multi-department task DAGs under a single grievance,
-- append-only progress entries, append-only transfer history & loop
-- detection locks, append-only redacted audit events, and idempotent
-- E01 policy-reconciliation markers.
-- Never execute automatically during application startup.
-- ============================================================

BEGIN;

SET LOCAL lock_timeout = '10s';
SET LOCAL statement_timeout = '120s';
SET LOCAL search_path = pg_catalog;

-- ============================================================
-- SECTION 01 — PREREQUISITE VALIDATION
-- ============================================================

DO $prereq$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_namespace WHERE nspname = 'app') THEN
        RAISE EXCEPTION 'Required schema app is missing';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'anon') THEN
        RAISE EXCEPTION 'Required role anon is missing';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'authenticated') THEN
        RAISE EXCEPTION 'Required role authenticated is missing';
    END IF;
    IF pg_catalog.to_regclass('app.profiles') IS NULL THEN
        RAISE EXCEPTION 'Required table app.profiles is missing';
    END IF;
    IF pg_catalog.to_regclass('app.department_directory') IS NULL THEN
        RAISE EXCEPTION 'Required table app.department_directory is missing';
    END IF;
    IF pg_catalog.to_regclass('app.grievances') IS NULL THEN
        RAISE EXCEPTION 'Required table app.grievances is missing (run migration 006 first)';
    END IF;
    IF pg_catalog.to_regclass('app.grievance_attachments') IS NULL THEN
        RAISE EXCEPTION 'Required table app.grievance_attachments is missing (run migration 011 first)';
    END IF;
    IF pg_catalog.to_regclass('app.policy_reconciliation_deliveries') IS NULL THEN
        RAISE EXCEPTION 'Required table app.policy_reconciliation_deliveries is missing (run migration 013 first)';
    END IF;
END;
$prereq$;

-- ============================================================
-- SECTION 02 — TRIGGER FUNCTIONS (SECURITY INVOKER)
-- ============================================================

CREATE OR REPLACE FUNCTION app.set_dept_coord_updated_at()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog
AS $$
BEGIN
    NEW.updated_at := pg_catalog.now();
    RETURN NEW;
END;
$$;

REVOKE EXECUTE ON FUNCTION app.set_dept_coord_updated_at() FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION app.set_dept_coord_updated_at() FROM anon;
REVOKE EXECUTE ON FUNCTION app.set_dept_coord_updated_at() FROM authenticated;

CREATE OR REPLACE FUNCTION app.prevent_dept_coord_append_only_mutation()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog
AS $$
BEGIN
    RAISE EXCEPTION 'Department coordination audit table %.% is append-only (% forbidden)',
        TG_TABLE_SCHEMA, TG_TABLE_NAME, TG_OP
        USING ERRCODE = 'P0001';
END;
$$;

REVOKE EXECUTE ON FUNCTION app.prevent_dept_coord_append_only_mutation() FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION app.prevent_dept_coord_append_only_mutation() FROM anon;
REVOKE EXECUTE ON FUNCTION app.prevent_dept_coord_append_only_mutation() FROM authenticated;

-- ============================================================
-- SECTION 03 — CORE COORDINATION TABLES
-- ============================================================

CREATE TABLE IF NOT EXISTS app.grievance_department_tasks (
    id uuid PRIMARY KEY DEFAULT pg_catalog.gen_random_uuid(),
    task_key text NOT NULL,
    grievance_id uuid NOT NULL,
    title_redacted text NOT NULL,
    department_id text NOT NULL,
    owner_user_id uuid NOT NULL,
    owner_role text NOT NULL,
    deadline_at timestamptz NOT NULL,
    is_required boolean NOT NULL DEFAULT true,
    status text NOT NULL DEFAULT 'READY',
    transfers_locked boolean NOT NULL DEFAULT false,
    responsible_owner_user_id uuid,
    responsible_owner_role text,
    responsible_department_id text,
    human_intervention_required boolean NOT NULL DEFAULT false,
    progress_count integer NOT NULL DEFAULT 0,
    progress_count_at_last_hop integer NOT NULL DEFAULT 0,
    transfer_leg_sequence integer NOT NULL DEFAULT 1,
    version integer NOT NULL DEFAULT 1,
    created_at timestamptz NOT NULL DEFAULT pg_catalog.now(),
    updated_at timestamptz NOT NULL DEFAULT pg_catalog.now(),
    completed_at timestamptz,
    CONSTRAINT gdt_task_key_unique UNIQUE (task_key),
    CONSTRAINT gdt_grievance_fkey
        FOREIGN KEY (grievance_id)
        REFERENCES app.grievances(id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT gdt_department_fkey
        FOREIGN KEY (department_id)
        REFERENCES app.department_directory(department_id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT gdt_owner_user_fkey
        FOREIGN KEY (owner_user_id)
        REFERENCES app.profiles(id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT gdt_responsible_owner_user_fkey
        FOREIGN KEY (responsible_owner_user_id)
        REFERENCES app.profiles(id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT gdt_responsible_department_fkey
        FOREIGN KEY (responsible_department_id)
        REFERENCES app.department_directory(department_id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT gdt_task_key_nonempty_check
        CHECK (pg_catalog.length(pg_catalog.btrim(task_key)) BETWEEN 1 AND 120),
    CONSTRAINT gdt_title_redacted_check
        CHECK (pg_catalog.length(pg_catalog.btrim(title_redacted)) BETWEEN 1 AND 240),
    CONSTRAINT gdt_owner_role_check
        CHECK (owner_role IN ('OFFICER', 'SUPERVISOR', 'ADMIN')),
    CONSTRAINT gdt_responsible_owner_role_check
        CHECK (
            responsible_owner_role IS NULL
            OR responsible_owner_role IN ('OFFICER', 'SUPERVISOR', 'ADMIN')
        ),
    CONSTRAINT gdt_status_check
        CHECK (
            status IN (
                'READY',
                'BLOCKED',
                'IN_PROGRESS',
                'COMPLETED',
                'ESCALATED_LOOP_BLOCKED'
            )
        ),
    CONSTRAINT gdt_progress_counts_check
        CHECK (progress_count >= 0 AND progress_count_at_last_hop >= 0),
    CONSTRAINT gdt_transfer_leg_check
        CHECK (transfer_leg_sequence >= 1),
    CONSTRAINT gdt_version_check
        CHECK (version >= 1),
    CONSTRAINT gdt_completed_at_consistency_check
        CHECK (
            (status = 'COMPLETED' AND completed_at IS NOT NULL)
            OR (status <> 'COMPLETED' AND completed_at IS NULL)
        )
);

CREATE INDEX IF NOT EXISTS gdt_grievance_status_idx
    ON app.grievance_department_tasks (grievance_id, status, id);

CREATE INDEX IF NOT EXISTS gdt_department_deadline_idx
    ON app.grievance_department_tasks (department_id, status, deadline_at);

CREATE INDEX IF NOT EXISTS gdt_grievance_required_status_idx
    ON app.grievance_department_tasks (grievance_id, is_required, status);

CREATE TABLE IF NOT EXISTS app.task_dependencies (
    task_id uuid NOT NULL,
    prerequisite_task_id uuid NOT NULL,
    created_at timestamptz NOT NULL DEFAULT pg_catalog.now(),
    PRIMARY KEY (task_id, prerequisite_task_id),
    CONSTRAINT td_task_fkey
        FOREIGN KEY (task_id)
        REFERENCES app.grievance_department_tasks(id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT td_prerequisite_fkey
        FOREIGN KEY (prerequisite_task_id)
        REFERENCES app.grievance_department_tasks(id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT td_no_self_dependency_check
        CHECK (task_id <> prerequisite_task_id)
);

CREATE INDEX IF NOT EXISTS td_prerequisite_lookup_idx
    ON app.task_dependencies (prerequisite_task_id, task_id);

-- ============================================================
-- SECTION 04 — APPEND-ONLY PROGRESS, TRANSFER, AUDIT & RECONCILIATION TABLES
-- ============================================================

CREATE TABLE IF NOT EXISTS app.task_progress_entries (
    id uuid PRIMARY KEY DEFAULT pg_catalog.gen_random_uuid(),
    task_id uuid NOT NULL,
    grievance_id uuid NOT NULL,
    department_id text NOT NULL,
    actor_user_id uuid NOT NULL,
    actor_role text NOT NULL,
    summary_redacted text NOT NULL,
    evidence_attachment_id uuid,
    created_at timestamptz NOT NULL DEFAULT pg_catalog.now(),
    CONSTRAINT tpe_task_fkey
        FOREIGN KEY (task_id)
        REFERENCES app.grievance_department_tasks(id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT tpe_grievance_fkey
        FOREIGN KEY (grievance_id)
        REFERENCES app.grievances(id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT tpe_department_fkey
        FOREIGN KEY (department_id)
        REFERENCES app.department_directory(department_id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT tpe_actor_user_fkey
        FOREIGN KEY (actor_user_id)
        REFERENCES app.profiles(id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT tpe_evidence_attachment_fkey
        FOREIGN KEY (evidence_attachment_id)
        REFERENCES app.grievance_attachments(id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT tpe_actor_role_check
        CHECK (actor_role IN ('OFFICER', 'SUPERVISOR', 'ADMIN')),
    CONSTRAINT tpe_summary_redacted_check
        CHECK (pg_catalog.length(pg_catalog.btrim(summary_redacted)) BETWEEN 1 AND 500)
);

CREATE INDEX IF NOT EXISTS tpe_task_created_idx
    ON app.task_progress_entries (task_id, created_at, id);

CREATE TABLE IF NOT EXISTS app.task_transfer_history (
    id uuid PRIMARY KEY DEFAULT pg_catalog.gen_random_uuid(),
    task_id uuid NOT NULL,
    grievance_id uuid NOT NULL,
    sequence_no integer NOT NULL,
    transfer_leg integer NOT NULL DEFAULT 1,
    entry_type text NOT NULL,
    from_department_id text NOT NULL,
    to_department_id text NOT NULL,
    actor_user_id uuid,
    actor_role text NOT NULL,
    reason_redacted text NOT NULL,
    meaningful_progress_verified boolean NOT NULL DEFAULT false,
    progress_evidence_attachment_id uuid,
    progress_fingerprint text NOT NULL,
    blocked boolean NOT NULL DEFAULT false,
    loop_detected boolean NOT NULL DEFAULT false,
    loop_path_json jsonb,
    occurred_at timestamptz NOT NULL DEFAULT pg_catalog.now(),
    CONSTRAINT tth_task_sequence_unique UNIQUE (task_id, sequence_no),
    CONSTRAINT tth_task_fkey
        FOREIGN KEY (task_id)
        REFERENCES app.grievance_department_tasks(id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT tth_grievance_fkey
        FOREIGN KEY (grievance_id)
        REFERENCES app.grievances(id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT tth_from_dept_fkey
        FOREIGN KEY (from_department_id)
        REFERENCES app.department_directory(department_id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT tth_to_dept_fkey
        FOREIGN KEY (to_department_id)
        REFERENCES app.department_directory(department_id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT tth_actor_user_fkey
        FOREIGN KEY (actor_user_id)
        REFERENCES app.profiles(id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT tth_evidence_attachment_fkey
        FOREIGN KEY (progress_evidence_attachment_id)
        REFERENCES app.grievance_attachments(id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT tth_sequence_no_check
        CHECK (sequence_no >= 1),
    CONSTRAINT tth_transfer_leg_check
        CHECK (transfer_leg >= 1),
    CONSTRAINT tth_entry_type_check
        CHECK (entry_type IN ('TRANSFER', 'SENIOR_REASSIGNMENT', 'POLICY_RECONCILIATION')),
    CONSTRAINT tth_actor_role_check
        CHECK (actor_role IN ('OFFICER', 'SUPERVISOR', 'ADMIN', 'AI_SYSTEM')),
    CONSTRAINT tth_reason_redacted_check
        CHECK (pg_catalog.length(pg_catalog.btrim(reason_redacted)) BETWEEN 1 AND 500),
    CONSTRAINT tth_progress_fingerprint_check
        CHECK (pg_catalog.length(pg_catalog.btrim(progress_fingerprint)) BETWEEN 1 AND 128)
);

CREATE INDEX IF NOT EXISTS tth_task_leg_seq_idx
    ON app.task_transfer_history (task_id, transfer_leg, sequence_no);

CREATE TABLE IF NOT EXISTS app.task_audit_events (
    id uuid PRIMARY KEY DEFAULT pg_catalog.gen_random_uuid(),
    grievance_id uuid NOT NULL,
    task_id uuid NOT NULL,
    event_type text NOT NULL,
    actor_type text NOT NULL,
    actor_user_id uuid,
    summary_redacted text NOT NULL,
    metadata_json jsonb NOT NULL DEFAULT '{}'::jsonb,
    occurred_at timestamptz NOT NULL DEFAULT pg_catalog.now(),
    CONSTRAINT tae_grievance_fkey
        FOREIGN KEY (grievance_id)
        REFERENCES app.grievances(id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT tae_task_fkey
        FOREIGN KEY (task_id)
        REFERENCES app.grievance_department_tasks(id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT tae_actor_user_fkey
        FOREIGN KEY (actor_user_id)
        REFERENCES app.profiles(id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT tae_event_type_check
        CHECK (pg_catalog.length(pg_catalog.btrim(event_type)) BETWEEN 1 AND 80),
    CONSTRAINT tae_actor_type_check
        CHECK (actor_type IN ('AI_SYSTEM', 'STAFF', 'SUPERVISOR', 'ADMIN')),
    CONSTRAINT tae_summary_redacted_check
        CHECK (pg_catalog.length(pg_catalog.btrim(summary_redacted)) BETWEEN 1 AND 500),
    CONSTRAINT tae_metadata_object_check
        CHECK (pg_catalog.jsonb_typeof(metadata_json) = 'object')
);

CREATE INDEX IF NOT EXISTS tae_grievance_occurred_idx
    ON app.task_audit_events (grievance_id, occurred_at, id);

CREATE INDEX IF NOT EXISTS tae_task_occurred_idx
    ON app.task_audit_events (task_id, occurred_at, id);

CREATE TABLE IF NOT EXISTS app.task_policy_reconciliations (
    event_id uuid PRIMARY KEY,
    grievance_id uuid NOT NULL,
    previous_department_id text NOT NULL,
    effective_department_id text NOT NULL,
    policy_version text NOT NULL,
    policy_revision text NOT NULL,
    affected_task_count integer NOT NULL DEFAULT 0,
    reconciled_at timestamptz NOT NULL DEFAULT pg_catalog.now(),
    CONSTRAINT tpr_grievance_fkey
        FOREIGN KEY (grievance_id)
        REFERENCES app.grievances(id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT tpr_affected_task_count_check
        CHECK (affected_task_count >= 0),
    CONSTRAINT tpr_policy_version_check
        CHECK (pg_catalog.length(pg_catalog.btrim(policy_version)) BETWEEN 1 AND 64),
    CONSTRAINT tpr_policy_revision_check
        CHECK (pg_catalog.length(pg_catalog.btrim(policy_revision)) BETWEEN 1 AND 128)
);

CREATE INDEX IF NOT EXISTS tpr_grievance_reconciled_idx
    ON app.task_policy_reconciliations (grievance_id, reconciled_at);

-- ============================================================
-- SECTION 05 — TRIGGERS
-- ============================================================

DROP TRIGGER IF EXISTS trg_grievance_department_tasks_updated_at ON app.grievance_department_tasks;
CREATE TRIGGER trg_grievance_department_tasks_updated_at
    BEFORE UPDATE ON app.grievance_department_tasks
    FOR EACH ROW
    EXECUTE FUNCTION app.set_dept_coord_updated_at();

-- Append-only triggers on task_progress_entries
DROP TRIGGER IF EXISTS trg_task_progress_entries_prevent_update ON app.task_progress_entries;
CREATE TRIGGER trg_task_progress_entries_prevent_update
    BEFORE UPDATE ON app.task_progress_entries
    FOR EACH ROW
    EXECUTE FUNCTION app.prevent_dept_coord_append_only_mutation();

DROP TRIGGER IF EXISTS trg_task_progress_entries_prevent_delete ON app.task_progress_entries;
CREATE TRIGGER trg_task_progress_entries_prevent_delete
    BEFORE DELETE ON app.task_progress_entries
    FOR EACH ROW
    EXECUTE FUNCTION app.prevent_dept_coord_append_only_mutation();

DROP TRIGGER IF EXISTS trg_task_progress_entries_prevent_truncate ON app.task_progress_entries;
CREATE TRIGGER trg_task_progress_entries_prevent_truncate
    BEFORE TRUNCATE ON app.task_progress_entries
    FOR EACH STATEMENT
    EXECUTE FUNCTION app.prevent_dept_coord_append_only_mutation();

-- Append-only triggers on task_transfer_history
DROP TRIGGER IF EXISTS trg_task_transfer_history_prevent_update ON app.task_transfer_history;
CREATE TRIGGER trg_task_transfer_history_prevent_update
    BEFORE UPDATE ON app.task_transfer_history
    FOR EACH ROW
    EXECUTE FUNCTION app.prevent_dept_coord_append_only_mutation();

DROP TRIGGER IF EXISTS trg_task_transfer_history_prevent_delete ON app.task_transfer_history;
CREATE TRIGGER trg_task_transfer_history_prevent_delete
    BEFORE DELETE ON app.task_transfer_history
    FOR EACH ROW
    EXECUTE FUNCTION app.prevent_dept_coord_append_only_mutation();

DROP TRIGGER IF EXISTS trg_task_transfer_history_prevent_truncate ON app.task_transfer_history;
CREATE TRIGGER trg_task_transfer_history_prevent_truncate
    BEFORE TRUNCATE ON app.task_transfer_history
    FOR EACH STATEMENT
    EXECUTE FUNCTION app.prevent_dept_coord_append_only_mutation();

-- Append-only triggers on task_audit_events
DROP TRIGGER IF EXISTS trg_task_audit_events_prevent_update ON app.task_audit_events;
CREATE TRIGGER trg_task_audit_events_prevent_update
    BEFORE UPDATE ON app.task_audit_events
    FOR EACH ROW
    EXECUTE FUNCTION app.prevent_dept_coord_append_only_mutation();

DROP TRIGGER IF EXISTS trg_task_audit_events_prevent_delete ON app.task_audit_events;
CREATE TRIGGER trg_task_audit_events_prevent_delete
    BEFORE DELETE ON app.task_audit_events
    FOR EACH ROW
    EXECUTE FUNCTION app.prevent_dept_coord_append_only_mutation();

DROP TRIGGER IF EXISTS trg_task_audit_events_prevent_truncate ON app.task_audit_events;
CREATE TRIGGER trg_task_audit_events_prevent_truncate
    BEFORE TRUNCATE ON app.task_audit_events
    FOR EACH STATEMENT
    EXECUTE FUNCTION app.prevent_dept_coord_append_only_mutation();

-- Append-only triggers on task_policy_reconciliations
DROP TRIGGER IF EXISTS trg_task_policy_reconciliations_prevent_update ON app.task_policy_reconciliations;
CREATE TRIGGER trg_task_policy_reconciliations_prevent_update
    BEFORE UPDATE ON app.task_policy_reconciliations
    FOR EACH ROW
    EXECUTE FUNCTION app.prevent_dept_coord_append_only_mutation();

DROP TRIGGER IF EXISTS trg_task_policy_reconciliations_prevent_delete ON app.task_policy_reconciliations;
CREATE TRIGGER trg_task_policy_reconciliations_prevent_delete
    BEFORE DELETE ON app.task_policy_reconciliations
    FOR EACH ROW
    EXECUTE FUNCTION app.prevent_dept_coord_append_only_mutation();

DROP TRIGGER IF EXISTS trg_task_policy_reconciliations_prevent_truncate ON app.task_policy_reconciliations;
CREATE TRIGGER trg_task_policy_reconciliations_prevent_truncate
    BEFORE TRUNCATE ON app.task_policy_reconciliations
    FOR EACH STATEMENT
    EXECUTE FUNCTION app.prevent_dept_coord_append_only_mutation();

-- ============================================================
-- SECTION 06 — ROW-LEVEL SECURITY & LEAST-PRIVILEGE GRANTS
-- ============================================================

DO $rls$
DECLARE
    tbl_name text;
BEGIN
    FOREACH tbl_name IN ARRAY ARRAY[
        'grievance_department_tasks',
        'task_dependencies',
        'task_progress_entries',
        'task_transfer_history',
        'task_audit_events',
        'task_policy_reconciliations'
    ]
    LOOP
        EXECUTE pg_catalog.format('ALTER TABLE app.%I ENABLE ROW LEVEL SECURITY', tbl_name);
        EXECUTE pg_catalog.format('ALTER TABLE app.%I FORCE ROW LEVEL SECURITY', tbl_name);
        EXECUTE pg_catalog.format('REVOKE ALL ON TABLE app.%I FROM PUBLIC', tbl_name);
        EXECUTE pg_catalog.format('REVOKE ALL ON TABLE app.%I FROM anon', tbl_name);
        EXECUTE pg_catalog.format('REVOKE ALL ON TABLE app.%I FROM authenticated', tbl_name);
    END LOOP;
END;
$rls$;

-- ============================================================
-- SECTION 07 — POST-MIGRATION DRIFT VALIDATION
-- ============================================================

DO $validate$
DECLARE
    missing_tables integer;
    rls_disabled integer;
    leaked_policies integer;
    leaked_privs integer;
    bad_functions integer;
    missing_triggers integer;
BEGIN
    SELECT COUNT(*) INTO missing_tables
    FROM (
        VALUES
            ('grievance_department_tasks'),
            ('task_dependencies'),
            ('task_progress_entries'),
            ('task_transfer_history'),
            ('task_audit_events'),
            ('task_policy_reconciliations')
    ) AS e(tbl)
    WHERE pg_catalog.to_regclass('app.' || e.tbl) IS NULL;

    IF missing_tables > 0 THEN
        RAISE EXCEPTION 'Migration 014 drift: % expected E03 tables missing.', missing_tables;
    END IF;

    SELECT COUNT(*) INTO rls_disabled
    FROM pg_catalog.pg_class AS c
    JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
    WHERE n.nspname = 'app'
      AND c.relname IN (
          'grievance_department_tasks',
          'task_dependencies',
          'task_progress_entries',
          'task_transfer_history',
          'task_audit_events',
          'task_policy_reconciliations'
      )
      AND (NOT c.relrowsecurity OR NOT c.relforcerowsecurity);

    IF rls_disabled > 0 THEN
        RAISE EXCEPTION 'Migration 014 drift: RLS or FORCE RLS disabled on % E03 tables.', rls_disabled;
    END IF;

    SELECT COUNT(*) INTO leaked_policies
    FROM pg_catalog.pg_policy AS pol
    JOIN pg_catalog.pg_class AS c ON c.oid = pol.polrelid
    JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
    WHERE n.nspname = 'app'
      AND c.relname IN (
          'grievance_department_tasks',
          'task_dependencies',
          'task_progress_entries',
          'task_transfer_history',
          'task_audit_events',
          'task_policy_reconciliations'
      );

    IF leaked_policies > 0 THEN
        RAISE EXCEPTION 'Migration 014 drift: unexpected RLS policies on E03 tables.';
    END IF;

    SELECT COUNT(*) INTO leaked_privs
    FROM (
        VALUES
            ('grievance_department_tasks'),
            ('task_dependencies'),
            ('task_progress_entries'),
            ('task_transfer_history'),
            ('task_audit_events'),
            ('task_policy_reconciliations')
    ) AS t(tbl)
    CROSS JOIN pg_catalog.pg_roles AS r
    WHERE r.rolname IN ('anon', 'authenticated')
      AND (
          pg_catalog.has_table_privilege(r.rolname, 'app.' || t.tbl, 'SELECT')
          OR pg_catalog.has_table_privilege(r.rolname, 'app.' || t.tbl, 'INSERT')
          OR pg_catalog.has_table_privilege(r.rolname, 'app.' || t.tbl, 'UPDATE')
          OR pg_catalog.has_table_privilege(r.rolname, 'app.' || t.tbl, 'DELETE')
      );

    IF leaked_privs > 0 THEN
        RAISE EXCEPTION 'Migration 014 drift: client roles have unauthorized privileges on E03 tables.';
    END IF;

    SELECT COUNT(*) INTO bad_functions
    FROM pg_catalog.pg_proc AS p
    JOIN pg_catalog.pg_namespace AS n ON n.oid = p.pronamespace
    WHERE n.nspname = 'app'
      AND p.proname IN ('set_dept_coord_updated_at', 'prevent_dept_coord_append_only_mutation')
      AND (
          p.prosecdef
          OR NOT ('search_path=pg_catalog' = ANY(COALESCE(p.proconfig, ARRAY[]::text[])))
      );

    IF bad_functions > 0 THEN
        RAISE EXCEPTION 'Migration 014 drift: trigger functions must be SECURITY INVOKER with search_path=pg_catalog.';
    END IF;

    WITH expected_trg(tbl, tgname) AS (
        VALUES
            ('task_progress_entries', 'trg_task_progress_entries_prevent_update'),
            ('task_progress_entries', 'trg_task_progress_entries_prevent_delete'),
            ('task_progress_entries', 'trg_task_progress_entries_prevent_truncate'),
            ('task_transfer_history', 'trg_task_transfer_history_prevent_update'),
            ('task_transfer_history', 'trg_task_transfer_history_prevent_delete'),
            ('task_transfer_history', 'trg_task_transfer_history_prevent_truncate'),
            ('task_audit_events', 'trg_task_audit_events_prevent_update'),
            ('task_audit_events', 'trg_task_audit_events_prevent_delete'),
            ('task_audit_events', 'trg_task_audit_events_prevent_truncate'),
            ('task_policy_reconciliations', 'trg_task_policy_reconciliations_prevent_update'),
            ('task_policy_reconciliations', 'trg_task_policy_reconciliations_prevent_delete'),
            ('task_policy_reconciliations', 'trg_task_policy_reconciliations_prevent_truncate')
    )
    SELECT COUNT(*) INTO missing_triggers
    FROM expected_trg AS e
    WHERE NOT EXISTS (
        SELECT 1
        FROM pg_catalog.pg_trigger AS t
        JOIN pg_catalog.pg_class AS c ON c.oid = t.tgrelid
        JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
        WHERE n.nspname = 'app'
          AND c.relname = e.tbl
          AND t.tgname = e.tgname
          AND NOT t.tgisinternal
          AND t.tgenabled = 'O'
    );

    IF missing_triggers > 0 THEN
        RAISE EXCEPTION 'Migration 014 drift: % append-only triggers missing.', missing_triggers;
    END IF;
END;
$validate$;

COMMIT;
