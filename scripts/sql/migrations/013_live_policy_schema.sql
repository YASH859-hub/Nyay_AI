-- ============================================================
-- NYAY SAATHI
-- EXTENSION 01 — LIVE POLICY AND DYNAMIC SCHEMA PERSISTENCE
-- MIGRATION 013 (HARDENED CONTRACT)
--
-- Database: PostgreSQL 17 / Supabase PostgreSQL
-- Schema: app
--
-- Transactional, idempotent, RLS-locked, least-privilege schema
-- supporting atomic V1 -> V2 -> V3 -> V4 replacement snapshots,
-- effective grievance policies (preserving immutable 006 snapshots),
-- dynamic field answers, and append-only activation & policy history.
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
    IF pg_catalog.to_regclass('app.grievance_category_master') IS NULL THEN
        RAISE EXCEPTION 'Required table app.grievance_category_master is missing';
    END IF;
    IF pg_catalog.to_regclass('app.talukas') IS NULL THEN
        RAISE EXCEPTION 'Required table app.talukas is missing';
    END IF;
    IF pg_catalog.to_regclass('app.grievances') IS NULL THEN
        RAISE EXCEPTION 'Required table app.grievances is missing (run migration 006 first)';
    END IF;
END;
$prereq$;

-- ============================================================
-- SECTION 02 — TRIGGER FUNCTIONS (SECURITY INVOKER)
-- ============================================================

CREATE OR REPLACE FUNCTION app.set_live_policy_updated_at()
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

REVOKE EXECUTE ON FUNCTION app.set_live_policy_updated_at() FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION app.set_live_policy_updated_at() FROM anon;
REVOKE EXECUTE ON FUNCTION app.set_live_policy_updated_at() FROM authenticated;

CREATE OR REPLACE FUNCTION app.prevent_live_policy_history_mutation()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog
AS $$
BEGIN
    RAISE EXCEPTION 'Live policy audit table %.% is append-only (% forbidden)',
        TG_TABLE_SCHEMA, TG_TABLE_NAME, TG_OP
        USING ERRCODE = 'P0001';
END;
$$;

REVOKE EXECUTE ON FUNCTION app.prevent_live_policy_history_mutation() FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION app.prevent_live_policy_history_mutation() FROM anon;
REVOKE EXECUTE ON FUNCTION app.prevent_live_policy_history_mutation() FROM authenticated;

-- ============================================================
-- SECTION 03 — VERSIONED POLICY SNAPSHOT TABLES
-- ============================================================

CREATE TABLE IF NOT EXISTS app.policy_versions (
    id uuid PRIMARY KEY DEFAULT pg_catalog.gen_random_uuid(),
    policy_version text NOT NULL,
    policy_revision text NOT NULL,
    snapshot_fingerprint text NOT NULL,
    status text NOT NULL DEFAULT 'VALIDATED',
    is_active boolean NOT NULL DEFAULT false,
    department_count integer NOT NULL DEFAULT 0,
    category_count integer NOT NULL DEFAULT 0,
    local_rule_count integer NOT NULL DEFAULT 0,
    field_count integer NOT NULL DEFAULT 0,
    activated_by_user_id uuid,
    activated_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT pg_catalog.now(),
    updated_at timestamptz NOT NULL DEFAULT pg_catalog.now(),
    CONSTRAINT policy_versions_version_key UNIQUE (policy_version),
    CONSTRAINT policy_versions_revision_key UNIQUE (policy_revision),
    CONSTRAINT policy_versions_activated_by_fkey
        FOREIGN KEY (activated_by_user_id)
        REFERENCES app.profiles(id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT policy_versions_version_format_check
        CHECK (policy_version ~ '^V[1-9][0-9]*$'),
    CONSTRAINT policy_versions_fingerprint_check
        CHECK (snapshot_fingerprint ~ '^[0-9a-f]{64}$'),
    CONSTRAINT policy_versions_status_check
        CHECK (status IN ('ACTIVE', 'SUPERSEDED', 'VALIDATED', 'FAILED')),
    CONSTRAINT policy_versions_active_consistency_check
        CHECK (
            (is_active IS TRUE AND status = 'ACTIVE' AND activated_at IS NOT NULL)
            OR (is_active IS FALSE AND status <> 'ACTIVE')
        ),
    CONSTRAINT policy_versions_counts_check
        CHECK (
            department_count >= 0
            AND category_count >= 0
            AND local_rule_count >= 0
            AND field_count >= 0
        )
);

CREATE UNIQUE INDEX IF NOT EXISTS policy_versions_single_active_uidx
    ON app.policy_versions ((1))
    WHERE is_active IS TRUE;

CREATE TABLE IF NOT EXISTS app.policy_departments (
    policy_version_id uuid NOT NULL,
    department_id text NOT NULL,
    department_name text NOT NULL,
    service_scope text NOT NULL,
    jurisdiction_type text NOT NULL,
    jurisdiction_mapping text NOT NULL,
    contact_email_demo text,
    contact_channel text,
    mock_webhook_id text,
    is_real_contact boolean NOT NULL DEFAULT false,
    notes text,
    PRIMARY KEY (policy_version_id, department_id),
    CONSTRAINT policy_departments_version_fkey
        FOREIGN KEY (policy_version_id)
        REFERENCES app.policy_versions(id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT policy_departments_version_name_key
        UNIQUE (policy_version_id, department_name),
    CONSTRAINT policy_departments_is_real_contact_check
        CHECK (is_real_contact IS FALSE)
);

CREATE TABLE IF NOT EXISTS app.policy_fields (
    policy_version_id uuid NOT NULL,
    field_id text NOT NULL,
    prompt text NOT NULL,
    field_type text NOT NULL,
    minimum_value integer,
    maximum_value integer,
    enum_options jsonb NOT NULL DEFAULT '[]'::jsonb,
    display_order integer NOT NULL DEFAULT 0,
    PRIMARY KEY (policy_version_id, field_id),
    CONSTRAINT policy_fields_version_fkey
        FOREIGN KEY (policy_version_id)
        REFERENCES app.policy_versions(id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT policy_fields_id_format_check
        CHECK (field_id ~ '^[a-z][a-z0-9_]{0,63}$'),
    CONSTRAINT policy_fields_type_check
        CHECK (field_type IN ('text', 'integer', 'boolean', 'enum')),
    CONSTRAINT policy_fields_options_array_check
        CHECK (pg_catalog.jsonb_typeof(enum_options) = 'array'),
    CONSTRAINT policy_fields_bounds_check
        CHECK (
            (field_type = 'integer' AND minimum_value IS NOT NULL AND maximum_value IS NOT NULL AND minimum_value <= maximum_value)
            OR (field_type = 'enum' AND minimum_value IS NULL AND maximum_value IS NULL AND pg_catalog.jsonb_array_length(enum_options) >= 1)
            OR (field_type IN ('text', 'boolean') AND minimum_value IS NULL AND maximum_value IS NULL AND pg_catalog.jsonb_array_length(enum_options) = 0)
        )
);

CREATE TABLE IF NOT EXISTS app.policy_categories (
    policy_version_id uuid NOT NULL,
    category_id text NOT NULL,
    category text NOT NULL,
    subcategory text NOT NULL,
    responsible_department_id text NOT NULL,
    responsible_department text NOT NULL,
    default_assignee text NOT NULL,
    sla_days integer NOT NULL,
    sensitive boolean NOT NULL,
    identity_hiding boolean NOT NULL,
    default_priority text NOT NULL,
    auto_resolution_allowed boolean NOT NULL,
    policy_note text NOT NULL,
    required_field_ids jsonb NOT NULL DEFAULT '[]'::jsonb,
    evidence_mode text NOT NULL DEFAULT 'ORIGINAL',
    supervisor_hours integer NOT NULL DEFAULT 24,
    senior_officer_hours integer NOT NULL DEFAULT 12,
    PRIMARY KEY (policy_version_id, category_id),
    CONSTRAINT policy_categories_version_fkey
        FOREIGN KEY (policy_version_id)
        REFERENCES app.policy_versions(id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT policy_categories_dept_fkey
        FOREIGN KEY (policy_version_id, responsible_department_id)
        REFERENCES app.policy_departments(policy_version_id, department_id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT policy_categories_sla_check
        CHECK (sla_days > 0),
    CONSTRAINT policy_categories_priority_check
        CHECK (default_priority IN ('LOW', 'MEDIUM', 'HIGH', 'CRITICAL')),
    CONSTRAINT policy_categories_safe_auto_res_check
        CHECK (NOT ((sensitive OR identity_hiding) AND auto_resolution_allowed)),
    CONSTRAINT policy_categories_required_fields_array_check
        CHECK (pg_catalog.jsonb_typeof(required_field_ids) = 'array'),
    CONSTRAINT policy_categories_evidence_mode_check
        CHECK (evidence_mode IN ('ORIGINAL', 'before_after', 'officer_note')),
    CONSTRAINT policy_categories_escalation_hours_check
        CHECK (supervisor_hours > 0 AND senior_officer_hours > 0)
);

CREATE TABLE IF NOT EXISTS app.policy_local_rules (
    policy_version_id uuid NOT NULL,
    category_id text NOT NULL,
    taluka_name text NOT NULL,
    department_id text NOT NULL,
    sla_days integer NOT NULL,
    require_review boolean NOT NULL,
    PRIMARY KEY (policy_version_id, category_id, taluka_name),
    CONSTRAINT policy_local_rules_category_fkey
        FOREIGN KEY (policy_version_id, category_id)
        REFERENCES app.policy_categories(policy_version_id, category_id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT policy_local_rules_dept_fkey
        FOREIGN KEY (policy_version_id, department_id)
        REFERENCES app.policy_departments(policy_version_id, department_id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT policy_local_rules_taluka_fkey
        FOREIGN KEY (taluka_name)
        REFERENCES app.talukas(name)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT policy_local_rules_sla_check
        CHECK (sla_days > 0)
);

-- ============================================================
-- SECTION 04 — ACTIVATION AUDIT & GRIEVANCE EFFECTIVE POLICY
-- ============================================================

CREATE TABLE IF NOT EXISTS app.policy_activation_events (
    id uuid PRIMARY KEY DEFAULT pg_catalog.gen_random_uuid(),
    policy_version_id uuid,
    policy_version text NOT NULL,
    policy_revision text NOT NULL,
    previous_version text,
    previous_revision text,
    snapshot_fingerprint text NOT NULL,
    event_status text NOT NULL,
    actor_user_id uuid,
    affected_open_cases integer NOT NULL DEFAULT 0,
    routing_changes integer NOT NULL DEFAULT 0,
    deadline_changes integer NOT NULL DEFAULT 0,
    follow_ups_required integer NOT NULL DEFAULT 0,
    review_changes integer NOT NULL DEFAULT 0,
    details jsonb NOT NULL DEFAULT '{}'::jsonb,
    occurred_at timestamptz NOT NULL DEFAULT pg_catalog.now(),
    CONSTRAINT policy_activation_events_version_fkey
        FOREIGN KEY (policy_version_id)
        REFERENCES app.policy_versions(id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT policy_activation_events_actor_fkey
        FOREIGN KEY (actor_user_id)
        REFERENCES app.profiles(id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT policy_activation_events_status_check
        CHECK (event_status IN ('ACTIVATED', 'IDEMPOTENT_REPLAY', 'VALIDATION_FAILED', 'ACTIVATION_FAILED')),
    CONSTRAINT policy_activation_events_counts_check
        CHECK (
            affected_open_cases >= 0
            AND routing_changes >= 0
            AND deadline_changes >= 0
            AND follow_ups_required >= 0
            AND review_changes >= 0
        ),
    CONSTRAINT policy_activation_events_details_obj_check
        CHECK (pg_catalog.jsonb_typeof(details) = 'object')
);

CREATE TABLE IF NOT EXISTS app.grievance_effective_policies (
    grievance_id uuid PRIMARY KEY,
    policy_version_id uuid NOT NULL,
    policy_version text NOT NULL,
    policy_revision text NOT NULL,
    effective_department_id text NOT NULL,
    effective_department_name text NOT NULL,
    effective_assignee text NOT NULL,
    mock_webhook_id text,
    effective_sla_days integer NOT NULL,
    original_submitted_at timestamptz NOT NULL,
    original_deadline timestamptz NOT NULL,
    effective_deadline timestamptz NOT NULL,
    local_rule_applied boolean NOT NULL DEFAULT false,
    sensitive boolean NOT NULL,
    identity_hiding boolean NOT NULL,
    identity_protected boolean NOT NULL,
    master_auto_resolution_allowed boolean NOT NULL,
    human_review_required boolean NOT NULL,
    auto_resolution_eligible boolean NOT NULL,
    review_reasons jsonb NOT NULL DEFAULT '[]'::jsonb,
    missing_fields jsonb NOT NULL DEFAULT '[]'::jsonb,
    invalid_fields jsonb NOT NULL DEFAULT '[]'::jsonb,
    requires_follow_up boolean NOT NULL DEFAULT false,
    evidence_mode text NOT NULL DEFAULT 'ORIGINAL',
    supervisor_hours integer NOT NULL DEFAULT 24,
    senior_officer_hours integer NOT NULL DEFAULT 12,
    resolved_at timestamptz NOT NULL DEFAULT pg_catalog.now(),
    updated_at timestamptz NOT NULL DEFAULT pg_catalog.now(),
    version integer NOT NULL DEFAULT 1,
    CONSTRAINT grievance_effective_policies_grievance_fkey
        FOREIGN KEY (grievance_id)
        REFERENCES app.grievances(id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT grievance_effective_policies_version_fkey
        FOREIGN KEY (policy_version_id)
        REFERENCES app.policy_versions(id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT grievance_effective_policies_dept_fkey
        FOREIGN KEY (effective_department_id)
        REFERENCES app.department_directory(department_id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT grievance_effective_policies_sla_check
        CHECK (effective_sla_days > 0),
    CONSTRAINT grievance_effective_policies_privacy_check
        CHECK (
            identity_protected = (sensitive OR identity_hiding)
            AND NOT (identity_protected AND auto_resolution_eligible)
            AND NOT (identity_protected AND NOT human_review_required)
            AND NOT (human_review_required AND auto_resolution_eligible)
        ),
    CONSTRAINT grievance_effective_policies_evidence_check
        CHECK (evidence_mode IN ('ORIGINAL', 'before_after', 'officer_note')),
    CONSTRAINT grievance_effective_policies_escalation_check
        CHECK (supervisor_hours > 0 AND senior_officer_hours > 0),
    CONSTRAINT grievance_effective_policies_version_check
        CHECK (version >= 1)
);

CREATE TABLE IF NOT EXISTS app.grievance_field_answers (
    grievance_id uuid NOT NULL,
    field_id text NOT NULL,
    answer_value jsonb NOT NULL,
    submitted_policy_version text NOT NULL,
    is_valid boolean NOT NULL DEFAULT true,
    validation_code text,
    updated_by_user_id uuid,
    created_at timestamptz NOT NULL DEFAULT pg_catalog.now(),
    updated_at timestamptz NOT NULL DEFAULT pg_catalog.now(),
    PRIMARY KEY (grievance_id, field_id),
    CONSTRAINT grievance_field_answers_grievance_fkey
        FOREIGN KEY (grievance_id)
        REFERENCES app.grievances(id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT grievance_field_answers_user_fkey
        FOREIGN KEY (updated_by_user_id)
        REFERENCES app.profiles(id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT grievance_field_answers_id_format_check
        CHECK (field_id ~ '^[a-z][a-z0-9_]{0,63}$')
);

CREATE TABLE IF NOT EXISTS app.grievance_policy_history (
    id uuid PRIMARY KEY DEFAULT pg_catalog.gen_random_uuid(),
    event_id uuid NOT NULL,
    grievance_id uuid NOT NULL,
    previous_policy_version text NOT NULL,
    policy_version text NOT NULL,
    previous_policy_revision text NOT NULL,
    policy_revision text NOT NULL,
    previous_department_id text NOT NULL,
    effective_department_id text NOT NULL,
    previous_deadline timestamptz,
    effective_deadline timestamptz NOT NULL,
    routing_changed boolean NOT NULL,
    deadline_changed boolean NOT NULL,
    review_changed boolean NOT NULL,
    follow_up_required boolean NOT NULL,
    evidence_mode text NOT NULL DEFAULT 'ORIGINAL',
    supervisor_hours integer NOT NULL DEFAULT 24,
    senior_officer_hours integer NOT NULL DEFAULT 12,
    occurred_at timestamptz NOT NULL DEFAULT pg_catalog.now(),
    CONSTRAINT grievance_policy_history_event_id_key UNIQUE (event_id),
    CONSTRAINT grievance_policy_history_grievance_fkey
        FOREIGN KEY (grievance_id)
        REFERENCES app.grievances(id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT grievance_policy_history_evidence_check
        CHECK (evidence_mode IN ('ORIGINAL', 'before_after', 'officer_note')),
    CONSTRAINT grievance_policy_history_escalation_check
        CHECK (supervisor_hours > 0 AND senior_officer_hours > 0)
);

CREATE TABLE IF NOT EXISTS app.policy_reconciliation_deliveries (
    id uuid PRIMARY KEY DEFAULT pg_catalog.gen_random_uuid(),
    history_event_id uuid NOT NULL,
    grievance_id uuid NOT NULL,
    consumer_name text NOT NULL,
    idempotency_key text NOT NULL,
    delivery_status text NOT NULL DEFAULT 'PENDING',
    attempt_count integer NOT NULL DEFAULT 0,
    max_attempts integer NOT NULL DEFAULT 5,
    last_error_code text,
    payload jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT pg_catalog.now(),
    updated_at timestamptz NOT NULL DEFAULT pg_catalog.now(),
    completed_at timestamptz,
    CONSTRAINT policy_reconciliation_deliveries_idem_key UNIQUE (idempotency_key),
    CONSTRAINT policy_reconciliation_deliveries_event_consumer_key UNIQUE (history_event_id, consumer_name),
    CONSTRAINT policy_reconciliation_deliveries_history_fkey
        FOREIGN KEY (history_event_id)
        REFERENCES app.grievance_policy_history(event_id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT policy_reconciliation_deliveries_grievance_fkey
        FOREIGN KEY (grievance_id)
        REFERENCES app.grievances(id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT policy_reconciliation_deliveries_consumer_check
        CHECK (consumer_name ~ '^[a-z0-9_]{3,64}$'),
    CONSTRAINT policy_reconciliation_deliveries_status_check
        CHECK (delivery_status IN ('PENDING', 'AWAITING_CONSUMER', 'COMPLETED', 'FAILED')),
    CONSTRAINT policy_reconciliation_deliveries_attempts_check
        CHECK (attempt_count >= 0 AND max_attempts >= 1 AND attempt_count <= max_attempts),
    CONSTRAINT policy_reconciliation_deliveries_payload_obj_check
        CHECK (pg_catalog.jsonb_typeof(payload) = 'object')
);

-- ============================================================
-- SECTION 05 — INDEXES
-- ============================================================

CREATE INDEX IF NOT EXISTS policy_activation_events_occurred_idx
    ON app.policy_activation_events (occurred_at DESC, id DESC);

CREATE INDEX IF NOT EXISTS grievance_effective_policies_dept_deadline_idx
    ON app.grievance_effective_policies (effective_department_id, effective_deadline ASC);

CREATE INDEX IF NOT EXISTS grievance_effective_policies_follow_up_idx
    ON app.grievance_effective_policies (requires_follow_up, effective_deadline ASC)
    WHERE requires_follow_up IS TRUE;

CREATE INDEX IF NOT EXISTS grievance_policy_history_grievance_occurred_idx
    ON app.grievance_policy_history (grievance_id, occurred_at DESC);

CREATE INDEX IF NOT EXISTS policy_reconciliation_deliveries_pending_idx
    ON app.policy_reconciliation_deliveries (delivery_status, created_at ASC)
    WHERE delivery_status IN ('PENDING', 'AWAITING_CONSUMER');

-- ============================================================
-- SECTION 06 — TRIGGERS (UPDATED_AT & APPEND-ONLY AUDIT GUARDS)
-- ============================================================

DROP TRIGGER IF EXISTS trg_policy_versions_updated_at ON app.policy_versions;
CREATE TRIGGER trg_policy_versions_updated_at
    BEFORE UPDATE ON app.policy_versions
    FOR EACH ROW EXECUTE FUNCTION app.set_live_policy_updated_at();

DROP TRIGGER IF EXISTS trg_grievance_effective_policies_updated_at ON app.grievance_effective_policies;
CREATE TRIGGER trg_grievance_effective_policies_updated_at
    BEFORE UPDATE ON app.grievance_effective_policies
    FOR EACH ROW EXECUTE FUNCTION app.set_live_policy_updated_at();

DROP TRIGGER IF EXISTS trg_grievance_field_answers_updated_at ON app.grievance_field_answers;
CREATE TRIGGER trg_grievance_field_answers_updated_at
    BEFORE UPDATE ON app.grievance_field_answers
    FOR EACH ROW EXECUTE FUNCTION app.set_live_policy_updated_at();

DROP TRIGGER IF EXISTS trg_policy_reconciliation_deliveries_updated_at ON app.policy_reconciliation_deliveries;
CREATE TRIGGER trg_policy_reconciliation_deliveries_updated_at
    BEFORE UPDATE ON app.policy_reconciliation_deliveries
    FOR EACH ROW EXECUTE FUNCTION app.set_live_policy_updated_at();

DROP TRIGGER IF EXISTS trg_policy_activation_events_prevent_update ON app.policy_activation_events;
CREATE TRIGGER trg_policy_activation_events_prevent_update
    BEFORE UPDATE ON app.policy_activation_events
    FOR EACH ROW EXECUTE FUNCTION app.prevent_live_policy_history_mutation();

DROP TRIGGER IF EXISTS trg_policy_activation_events_prevent_delete ON app.policy_activation_events;
CREATE TRIGGER trg_policy_activation_events_prevent_delete
    BEFORE DELETE ON app.policy_activation_events
    FOR EACH ROW EXECUTE FUNCTION app.prevent_live_policy_history_mutation();

DROP TRIGGER IF EXISTS trg_policy_activation_events_prevent_truncate ON app.policy_activation_events;
CREATE TRIGGER trg_policy_activation_events_prevent_truncate
    BEFORE TRUNCATE ON app.policy_activation_events
    FOR EACH STATEMENT EXECUTE FUNCTION app.prevent_live_policy_history_mutation();

DROP TRIGGER IF EXISTS trg_grievance_policy_history_prevent_update ON app.grievance_policy_history;
CREATE TRIGGER trg_grievance_policy_history_prevent_update
    BEFORE UPDATE ON app.grievance_policy_history
    FOR EACH ROW EXECUTE FUNCTION app.prevent_live_policy_history_mutation();

DROP TRIGGER IF EXISTS trg_grievance_policy_history_prevent_delete ON app.grievance_policy_history;
CREATE TRIGGER trg_grievance_policy_history_prevent_delete
    BEFORE DELETE ON app.grievance_policy_history
    FOR EACH ROW EXECUTE FUNCTION app.prevent_live_policy_history_mutation();

DROP TRIGGER IF EXISTS trg_grievance_policy_history_prevent_truncate ON app.grievance_policy_history;
CREATE TRIGGER trg_grievance_policy_history_prevent_truncate
    BEFORE TRUNCATE ON app.grievance_policy_history
    FOR EACH STATEMENT EXECUTE FUNCTION app.prevent_live_policy_history_mutation();

-- ============================================================
-- SECTION 07 — RLS & LEAST-PRIVILEGE LOCKDOWN
-- ============================================================

DO $lockdown$
DECLARE
    tbl text;
BEGIN
    FOREACH tbl IN ARRAY ARRAY[
        'policy_versions',
        'policy_departments',
        'policy_fields',
        'policy_categories',
        'policy_local_rules',
        'policy_activation_events',
        'grievance_effective_policies',
        'grievance_field_answers',
        'grievance_policy_history',
        'policy_reconciliation_deliveries'
    ]
    LOOP
        EXECUTE pg_catalog.format('ALTER TABLE app.%I ENABLE ROW LEVEL SECURITY', tbl);
        EXECUTE pg_catalog.format('REVOKE ALL ON TABLE app.%I FROM PUBLIC, anon, authenticated', tbl);
    END LOOP;
END;
$lockdown$;

-- ============================================================
-- SECTION 08 — POST-MIGRATION DRIFT & SECURITY SELF-VALIDATION
-- ============================================================

DO $validate$
DECLARE
    missing_tables integer := 0;
    rls_disabled integer := 0;
    leaked_policies integer := 0;
    leaked_privs integer := 0;
    bad_functions integer := 0;
    missing_triggers integer := 0;
BEGIN
    SELECT COUNT(*) INTO missing_tables
    FROM (
        VALUES
            ('policy_versions'),
            ('policy_departments'),
            ('policy_fields'),
            ('policy_categories'),
            ('policy_local_rules'),
            ('policy_activation_events'),
            ('grievance_effective_policies'),
            ('grievance_field_answers'),
            ('grievance_policy_history'),
            ('policy_reconciliation_deliveries')
    ) AS e(tbl)
    WHERE pg_catalog.to_regclass('app.' || e.tbl) IS NULL;

    IF missing_tables > 0 THEN
        RAISE EXCEPTION 'Migration 013 drift: % expected live policy tables missing.', missing_tables;
    END IF;

    SELECT COUNT(*) INTO rls_disabled
    FROM pg_catalog.pg_class AS c
    JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
    WHERE n.nspname = 'app'
      AND c.relname IN (
          'policy_versions', 'policy_departments', 'policy_fields',
          'policy_categories', 'policy_local_rules', 'policy_activation_events',
          'grievance_effective_policies', 'grievance_field_answers', 'grievance_policy_history',
          'policy_reconciliation_deliveries'
      )
      AND NOT c.relrowsecurity;

    IF rls_disabled > 0 THEN
        RAISE EXCEPTION 'Migration 013 drift: RLS disabled on % live policy tables.', rls_disabled;
    END IF;

    SELECT COUNT(*) INTO leaked_policies
    FROM pg_catalog.pg_policy AS pol
    JOIN pg_catalog.pg_class AS c ON c.oid = pol.polrelid
    JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
    WHERE n.nspname = 'app'
      AND c.relname IN (
          'policy_versions', 'policy_departments', 'policy_fields',
          'policy_categories', 'policy_local_rules', 'policy_activation_events',
          'grievance_effective_policies', 'grievance_field_answers', 'grievance_policy_history',
          'policy_reconciliation_deliveries'
      );

    IF leaked_policies > 0 THEN
        RAISE EXCEPTION 'Migration 013 drift: unexpected RLS policies on live policy tables.';
    END IF;

    SELECT COUNT(*) INTO leaked_privs
    FROM (
        VALUES
            ('policy_versions'), ('policy_departments'), ('policy_fields'),
            ('policy_categories'), ('policy_local_rules'), ('policy_activation_events'),
            ('grievance_effective_policies'), ('grievance_field_answers'), ('grievance_policy_history'),
            ('policy_reconciliation_deliveries')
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
        RAISE EXCEPTION 'Migration 013 drift: client roles have unauthorized privileges on live policy tables.';
    END IF;

    SELECT COUNT(*) INTO bad_functions
    FROM pg_catalog.pg_proc AS p
    JOIN pg_catalog.pg_namespace AS n ON n.oid = p.pronamespace
    WHERE n.nspname = 'app'
      AND p.proname IN ('set_live_policy_updated_at', 'prevent_live_policy_history_mutation')
      AND (
          p.prosecdef
          OR NOT ('search_path=pg_catalog' = ANY(COALESCE(p.proconfig, ARRAY[]::text[])))
      );

    IF bad_functions > 0 THEN
        RAISE EXCEPTION 'Migration 013 drift: trigger functions must be SECURITY INVOKER with search_path=pg_catalog.';
    END IF;

    WITH expected_trg(tbl, tgname) AS (
        VALUES
            ('policy_activation_events', 'trg_policy_activation_events_prevent_update'),
            ('policy_activation_events', 'trg_policy_activation_events_prevent_delete'),
            ('policy_activation_events', 'trg_policy_activation_events_prevent_truncate'),
            ('grievance_policy_history', 'trg_grievance_policy_history_prevent_update'),
            ('grievance_policy_history', 'trg_grievance_policy_history_prevent_delete'),
            ('grievance_policy_history', 'trg_grievance_policy_history_prevent_truncate')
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
        RAISE EXCEPTION 'Migration 013 drift: % append-only triggers missing.', missing_triggers;
    END IF;
END;
$validate$;

COMMIT;
