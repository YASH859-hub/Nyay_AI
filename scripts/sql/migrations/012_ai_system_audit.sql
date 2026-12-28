-- ============================================================
-- NYAY SAATHI
-- PHASE 6.5 — AI_SYSTEM APPEND-ONLY AUDIT LOGGING FOUNDATION
-- Migration: 012_ai_system_audit.sql
--
-- Dedicated append-only audit tables in schema `app` for AI_SYSTEM
-- orchestration runs and events (never reuses grievance_workflow_audit
-- and never stores raw complaint text, prompts, model outputs, tokens,
-- or PII).
--
-- Safe for PostgreSQL 17 and Supabase SQL Editor.
-- Atomic and idempotent on reapplication with strict schema drift checks.
-- ============================================================

BEGIN;

SET LOCAL lock_timeout = '10s';
SET LOCAL statement_timeout = '60s';
SET LOCAL search_path = pg_catalog;

-- ------------------------------------------------------------
-- 01. Prerequisite schema, table, and placement guard
-- ------------------------------------------------------------
DO $preflight$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_namespace WHERE nspname = 'app'
    ) THEN
        RAISE EXCEPTION 'Migration 012 requires schema app to exist first.';
    END IF;

    IF pg_catalog.to_regclass('app.grievances') IS NULL THEN
        RAISE EXCEPTION 'Migration 012 requires app.grievances (Migration 006) to exist first.';
    END IF;

    IF pg_catalog.to_regclass('public.ai_execution_runs') IS NOT NULL
       OR pg_catalog.to_regclass('public.ai_execution_events') IS NOT NULL THEN
        RAISE EXCEPTION 'Unexpected AI audit table in schema public; audit tables must reside strictly in schema app.';
    END IF;
END;
$preflight$;

-- ------------------------------------------------------------
-- 02. Append-only AI execution runs table
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS app.ai_execution_runs (
    id uuid PRIMARY KEY DEFAULT pg_catalog.gen_random_uuid(),
    trace_id text NOT NULL,
    logical_run_key text NULL,
    actor_type text NOT NULL DEFAULT 'AI_SYSTEM',
    initiating_role text NOT NULL,
    workflow_track text NOT NULL,
    grievance_id uuid NULL,
    orchestration_version text NOT NULL,
    policy_version text NOT NULL,
    started_at timestamptz NOT NULL DEFAULT pg_catalog.clock_timestamp(),
    CONSTRAINT ai_execution_runs_trace_id_key
        UNIQUE (trace_id),
    CONSTRAINT ai_execution_runs_grievance_id_fkey
        FOREIGN KEY (grievance_id)
        REFERENCES app.grievances(id)
        ON DELETE RESTRICT,
    CONSTRAINT ai_execution_runs_trace_id_check
        CHECK (trace_id ~ '^[A-Za-z0-9][A-Za-z0-9._:-]{7,95}$'),
    CONSTRAINT ai_execution_runs_logical_key_check
        CHECK (
            logical_run_key IS NULL
            OR logical_run_key ~ '^[A-Za-z0-9][A-Za-z0-9._:-]{7,127}$'
        ),
    CONSTRAINT ai_execution_runs_actor_type_check
        CHECK (actor_type = 'AI_SYSTEM'),
    CONSTRAINT ai_execution_runs_initiating_role_check
        CHECK (initiating_role IN ('CITIZEN', 'OFFICER', 'SUPERVISOR', 'ADMIN', 'AI_SYSTEM')),
    CONSTRAINT ai_execution_runs_workflow_track_check
        CHECK (
            workflow_track IN (
                'INTAKE_DRAFT',
                'OFFICER_COPILOT',
                'RESOLUTION_REVIEW',
                'FULL_LIFECYCLE',
                'INTAKE_CONFIRMATION',
                'AUTHORIZATION_DENIAL'
            )
        ),
    CONSTRAINT ai_execution_runs_orch_ver_check
        CHECK (pg_catalog.char_length(pg_catalog.btrim(orchestration_version)) BETWEEN 1 AND 64),
    CONSTRAINT ai_execution_runs_policy_ver_check
        CHECK (pg_catalog.char_length(pg_catalog.btrim(policy_version)) BETWEEN 1 AND 64)
);

-- ------------------------------------------------------------
-- 03. Append-only AI execution events table (no unrestricted JSON)
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS app.ai_execution_events (
    id uuid PRIMARY KEY DEFAULT pg_catalog.gen_random_uuid(),
    run_id uuid NOT NULL,
    event_key text NOT NULL,
    sequence_number integer NOT NULL,
    actor_type text NOT NULL DEFAULT 'AI_SYSTEM',
    agent_id text NULL,
    event_type text NOT NULL,
    action text NOT NULL,
    outcome text NOT NULL,
    reason_code text NULL,
    policy_rule_codes text[] NOT NULL DEFAULT ARRAY[]::text[],
    evidence_count integer NOT NULL DEFAULT 0,
    evidence_summary_codes text[] NOT NULL DEFAULT ARRAY[]::text[],
    confidence double precision NULL,
    fallback_used boolean NOT NULL DEFAULT false,
    human_review_required boolean NOT NULL DEFAULT true,
    abstained boolean NOT NULL DEFAULT false,
    duration_ms integer NULL,
    model_name text NULL,
    model_version text NULL,
    input_token_count integer NULL,
    output_token_count integer NULL,
    created_at timestamptz NOT NULL DEFAULT pg_catalog.clock_timestamp(),
    CONSTRAINT ai_execution_events_run_id_fkey
        FOREIGN KEY (run_id)
        REFERENCES app.ai_execution_runs(id)
        ON DELETE RESTRICT,
    CONSTRAINT ai_execution_events_run_event_key_key
        UNIQUE (run_id, event_key),
    CONSTRAINT ai_execution_events_run_sequence_key
        UNIQUE (run_id, sequence_number),
    CONSTRAINT ai_execution_events_event_key_check
        CHECK (event_key ~ '^[A-Za-z0-9][A-Za-z0-9._:/-]{2,127}$'),
    CONSTRAINT ai_execution_events_sequence_check
        CHECK (sequence_number >= 1),
    CONSTRAINT ai_execution_events_actor_type_check
        CHECK (actor_type = 'AI_SYSTEM'),
    CONSTRAINT ai_execution_events_agent_id_check
        CHECK (agent_id IS NULL OR agent_id IN ('A01', 'A02', 'A03', 'A04', 'A05', 'A06')),
    CONSTRAINT ai_execution_events_event_type_check
        CHECK (
            event_type IN (
                'RUN_STARTED',
                'AGENT_COMPLETED',
                'AGENT_FAILED',
                'POLICY_EVALUATED',
                'AUTHORIZATION_DENIED',
                'CLARIFICATION_REQUIRED',
                'CONFIRMATION_REQUIRED',
                'CITIZEN_CONFIRMED',
                'CITIZEN_DECLINED',
                'HUMAN_REVIEW_REQUIRED',
                'MODEL_FALLBACK',
                'RUN_PAUSED',
                'RUN_RESUMED',
                'RUN_COMPLETED',
                'RUN_FAILED'
            )
        ),
    CONSTRAINT ai_execution_events_action_check
        CHECK (action ~ '^[a-z0-9][a-z0-9_.-]{1,63}$'),
    CONSTRAINT ai_execution_events_outcome_check
        CHECK (
            outcome IN (
                'OK',
                'STARTED',
                'PAUSED',
                'RESUMED',
                'COMPLETED',
                'FAILED',
                'FALLBACK',
                'ABSTAINED',
                'VETOED',
                'DENIED',
                'CLARIFICATION_REQUIRED',
                'CONFIRMATION_REQUIRED',
                'CONFIRMED',
                'DECLINED',
                'HUMAN_REVIEW'
            )
        ),
    CONSTRAINT ai_execution_events_reason_code_check
        CHECK (
            reason_code IS NULL
            OR reason_code ~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{1,95}$'
        ),
    CONSTRAINT ai_execution_events_policy_rules_len_check
        CHECK (pg_catalog.cardinality(policy_rule_codes) <= 32),
    CONSTRAINT ai_execution_events_evidence_count_check
        CHECK (evidence_count >= 0 AND evidence_count <= 1000),
    CONSTRAINT ai_execution_events_evidence_codes_len_check
        CHECK (pg_catalog.cardinality(evidence_summary_codes) <= 32),
    CONSTRAINT ai_execution_events_confidence_check
        CHECK (confidence IS NULL OR (confidence >= 0.0 AND confidence <= 1.0)),
    CONSTRAINT ai_execution_events_duration_ms_check
        CHECK (duration_ms IS NULL OR duration_ms >= 0),
    CONSTRAINT ai_execution_events_model_name_check
        CHECK (
            model_name IS NULL
            OR model_name ~ '^[A-Za-z0-9][A-Za-z0-9._:/-]{0,95}$'
        ),
    CONSTRAINT ai_execution_events_model_version_check
        CHECK (
            model_version IS NULL
            OR model_version ~ '^[A-Za-z0-9][A-Za-z0-9._:/-]{0,95}$'
        ),
    CONSTRAINT ai_execution_events_input_tokens_check
        CHECK (input_token_count IS NULL OR input_token_count >= 0),
    CONSTRAINT ai_execution_events_output_tokens_check
        CHECK (output_token_count IS NULL OR output_token_count >= 0)
);

-- ------------------------------------------------------------
-- 04. Indexes for run lookup, chronology, grievance, & agent queries
-- ------------------------------------------------------------
CREATE UNIQUE INDEX IF NOT EXISTS idx_ai_execution_runs_logical_run_key
    ON app.ai_execution_runs (logical_run_key)
    WHERE logical_run_key IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_ai_execution_runs_grievance_started
    ON app.ai_execution_runs (grievance_id, started_at DESC)
    WHERE grievance_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_ai_execution_runs_started_at
    ON app.ai_execution_runs (started_at DESC);

CREATE INDEX IF NOT EXISTS idx_ai_execution_events_run_created
    ON app.ai_execution_events (run_id, created_at ASC, sequence_number ASC);

CREATE INDEX IF NOT EXISTS idx_ai_execution_events_agent_created
    ON app.ai_execution_events (agent_id, created_at DESC)
    WHERE agent_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_ai_execution_events_event_type_created
    ON app.ai_execution_events (event_type, created_at DESC);

-- ------------------------------------------------------------
-- 05. Immutability & concurrency-safe event sequencing functions
--     (SECURITY INVOKER + fixed search_path = pg_catalog)
-- ------------------------------------------------------------
CREATE OR REPLACE FUNCTION app.prevent_ai_audit_mutation()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog
AS $fn$
BEGIN
    RAISE EXCEPTION 'AI_SYSTEM audit table %.% is append-only; % is prohibited.',
        TG_TABLE_SCHEMA, TG_TABLE_NAME, TG_OP;
END;
$fn$;

CREATE OR REPLACE FUNCTION app.prepare_ai_execution_event_insert()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog
AS $fn$
DECLARE
    elem text;
    next_seq integer;
BEGIN
    -- Validate bounded redacted code arrays (reject NULL elements or free-form strings)
    IF NEW.policy_rule_codes IS NULL THEN
        NEW.policy_rule_codes := ARRAY[]::text[];
    END IF;
    FOREACH elem IN ARRAY NEW.policy_rule_codes
    LOOP
        IF elem IS NULL OR elem !~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$' THEN
            RAISE EXCEPTION 'Invalid policy_rule_codes entry; only bounded safe rule codes are permitted.';
        END IF;
    END LOOP;

    IF NEW.evidence_summary_codes IS NULL THEN
        NEW.evidence_summary_codes := ARRAY[]::text[];
    END IF;
    FOREACH elem IN ARRAY NEW.evidence_summary_codes
    LOOP
        IF elem IS NULL OR elem !~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$' THEN
            RAISE EXCEPTION 'Invalid evidence_summary_codes entry; only bounded redacted summary codes are permitted.';
        END IF;
    END LOOP;

    -- Serialize concurrent inserts for the same run without needing UPDATE privilege
    -- on app.ai_execution_runs (transaction-scoped advisory lock auto-releases on commit/rollback).
    PERFORM pg_catalog.pg_advisory_xact_lock(
        pg_catalog.hashtextextended(NEW.run_id::text, 65012)
    );

    IF NEW.sequence_number IS NULL THEN
        SELECT pg_catalog.coalesce(pg_catalog.max(e.sequence_number), 0) + 1
          INTO next_seq
          FROM app.ai_execution_events AS e
         WHERE e.run_id = NEW.run_id;
        NEW.sequence_number := next_seq;
    END IF;

    RETURN NEW;
END;
$fn$;

-- ------------------------------------------------------------
-- 06. Attach append-only and sequencing triggers idempotently
-- ------------------------------------------------------------
DROP TRIGGER IF EXISTS trg_ai_execution_runs_prevent_update ON app.ai_execution_runs;
CREATE TRIGGER trg_ai_execution_runs_prevent_update
    BEFORE UPDATE ON app.ai_execution_runs
    FOR EACH ROW
    EXECUTE FUNCTION app.prevent_ai_audit_mutation();

DROP TRIGGER IF EXISTS trg_ai_execution_runs_prevent_delete ON app.ai_execution_runs;
CREATE TRIGGER trg_ai_execution_runs_prevent_delete
    BEFORE DELETE ON app.ai_execution_runs
    FOR EACH ROW
    EXECUTE FUNCTION app.prevent_ai_audit_mutation();

DROP TRIGGER IF EXISTS trg_ai_execution_runs_prevent_truncate ON app.ai_execution_runs;
CREATE TRIGGER trg_ai_execution_runs_prevent_truncate
    BEFORE TRUNCATE ON app.ai_execution_runs
    FOR EACH STATEMENT
    EXECUTE FUNCTION app.prevent_ai_audit_mutation();

DROP TRIGGER IF EXISTS trg_ai_execution_events_prepare_insert ON app.ai_execution_events;
CREATE TRIGGER trg_ai_execution_events_prepare_insert
    BEFORE INSERT ON app.ai_execution_events
    FOR EACH ROW
    EXECUTE FUNCTION app.prepare_ai_execution_event_insert();

DROP TRIGGER IF EXISTS trg_ai_execution_events_prevent_update ON app.ai_execution_events;
CREATE TRIGGER trg_ai_execution_events_prevent_update
    BEFORE UPDATE ON app.ai_execution_events
    FOR EACH ROW
    EXECUTE FUNCTION app.prevent_ai_audit_mutation();

DROP TRIGGER IF EXISTS trg_ai_execution_events_prevent_delete ON app.ai_execution_events;
CREATE TRIGGER trg_ai_execution_events_prevent_delete
    BEFORE DELETE ON app.ai_execution_events
    FOR EACH ROW
    EXECUTE FUNCTION app.prevent_ai_audit_mutation();

DROP TRIGGER IF EXISTS trg_ai_execution_events_prevent_truncate ON app.ai_execution_events;
CREATE TRIGGER trg_ai_execution_events_prevent_truncate
    BEFORE TRUNCATE ON app.ai_execution_events
    FOR EACH STATEMENT
    EXECUTE FUNCTION app.prevent_ai_audit_mutation();

-- ------------------------------------------------------------
-- 07. Enable RLS and revoke all PUBLIC/anon/authenticated access
-- ------------------------------------------------------------
ALTER TABLE app.ai_execution_runs ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.ai_execution_events ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON TABLE app.ai_execution_runs FROM PUBLIC;
REVOKE ALL ON TABLE app.ai_execution_events FROM PUBLIC;
REVOKE ALL ON FUNCTION app.prevent_ai_audit_mutation() FROM PUBLIC;
REVOKE ALL ON FUNCTION app.prepare_ai_execution_event_insert() FROM PUBLIC;

DO $privs$
DECLARE
    role_name text;
BEGIN
    FOREACH role_name IN ARRAY ARRAY['anon', 'authenticated']
    LOOP
        IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = role_name) THEN
            EXECUTE pg_catalog.format('REVOKE ALL ON TABLE app.ai_execution_runs FROM %I', role_name);
            EXECUTE pg_catalog.format('REVOKE ALL ON TABLE app.ai_execution_events FROM %I', role_name);
            EXECUTE pg_catalog.format('REVOKE ALL ON FUNCTION app.prevent_ai_audit_mutation() FROM %I', role_name);
            EXECUTE pg_catalog.format('REVOKE ALL ON FUNCTION app.prepare_ai_execution_event_insert() FROM %I', role_name);
        END IF;
    END LOOP;
END;
$privs$;

-- ------------------------------------------------------------
-- 08. Strict idempotent schema, constraint, index, trigger & security drift audit
-- ------------------------------------------------------------
DO $validate$
DECLARE
    missing_cols integer;
    missing_constraints integer;
    missing_indexes integer;
    missing_triggers integer;
    bad_functions integer;
    rls_disabled integer;
    leaked_policies integer;
    leaked_privs integer;
BEGIN
    -- Verify exact column types and nullability
    WITH expected_cols(tbl, col, typ, nn) AS (
        VALUES
            ('ai_execution_runs', 'id', 'uuid', true),
            ('ai_execution_runs', 'trace_id', 'text', true),
            ('ai_execution_runs', 'logical_run_key', 'text', false),
            ('ai_execution_runs', 'actor_type', 'text', true),
            ('ai_execution_runs', 'initiating_role', 'text', true),
            ('ai_execution_runs', 'workflow_track', 'text', true),
            ('ai_execution_runs', 'grievance_id', 'uuid', false),
            ('ai_execution_runs', 'orchestration_version', 'text', true),
            ('ai_execution_runs', 'policy_version', 'text', true),
            ('ai_execution_runs', 'started_at', 'timestamp with time zone', true),
            ('ai_execution_events', 'id', 'uuid', true),
            ('ai_execution_events', 'run_id', 'uuid', true),
            ('ai_execution_events', 'event_key', 'text', true),
            ('ai_execution_events', 'sequence_number', 'integer', true),
            ('ai_execution_events', 'actor_type', 'text', true),
            ('ai_execution_events', 'agent_id', 'text', false),
            ('ai_execution_events', 'event_type', 'text', true),
            ('ai_execution_events', 'action', 'text', true),
            ('ai_execution_events', 'outcome', 'text', true),
            ('ai_execution_events', 'reason_code', 'text', false),
            ('ai_execution_events', 'policy_rule_codes', 'text[]', true),
            ('ai_execution_events', 'evidence_count', 'integer', true),
            ('ai_execution_events', 'evidence_summary_codes', 'text[]', true),
            ('ai_execution_events', 'confidence', 'double precision', false),
            ('ai_execution_events', 'fallback_used', 'boolean', true),
            ('ai_execution_events', 'human_review_required', 'boolean', true),
            ('ai_execution_events', 'abstained', 'boolean', true),
            ('ai_execution_events', 'duration_ms', 'integer', false),
            ('ai_execution_events', 'model_name', 'text', false),
            ('ai_execution_events', 'model_version', 'text', false),
            ('ai_execution_events', 'input_token_count', 'integer', false),
            ('ai_execution_events', 'output_token_count', 'integer', false),
            ('ai_execution_events', 'created_at', 'timestamp with time zone', true)
    ),
    actual_cols AS (
        SELECT
            c.relname AS tbl,
            a.attname AS col,
            pg_catalog.format_type(a.atttypid, a.atttypmod) AS typ,
            a.attnotnull AS nn
        FROM pg_catalog.pg_attribute AS a
        JOIN pg_catalog.pg_class AS c ON c.oid = a.attrelid
        JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
        WHERE n.nspname = 'app'
          AND c.relname IN ('ai_execution_runs', 'ai_execution_events')
          AND a.attnum > 0
          AND NOT a.attisdropped
    )
    SELECT COUNT(*) INTO missing_cols
    FROM expected_cols AS e
    LEFT JOIN actual_cols AS a
      ON a.tbl = e.tbl AND a.col = e.col AND a.typ = e.typ AND a.nn = e.nn
    WHERE a.col IS NULL;

    IF missing_cols > 0 THEN
        RAISE EXCEPTION 'Migration 012 drift detected: % expected audit columns missing or mismatched.', missing_cols;
    END IF;

    -- Verify zero json/jsonb columns exist on audit tables
    IF EXISTS (
        SELECT 1
        FROM pg_catalog.pg_attribute AS a
        JOIN pg_catalog.pg_class AS c ON c.oid = a.attrelid
        JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
        WHERE n.nspname = 'app'
          AND c.relname IN ('ai_execution_runs', 'ai_execution_events')
          AND a.attnum > 0
          AND NOT a.attisdropped
          AND pg_catalog.format_type(a.atttypid, a.atttypmod) IN ('json', 'jsonb')
    ) THEN
        RAISE EXCEPTION 'Migration 012 drift detected: unrestricted JSON/JSONB columns are forbidden on AI audit tables.';
    END IF;

    -- Verify key constraints are present and validated
    WITH expected_cons(tbl, conname, contype) AS (
        VALUES
            ('ai_execution_runs', 'ai_execution_runs_pkey', 'p'),
            ('ai_execution_runs', 'ai_execution_runs_trace_id_key', 'u'),
            ('ai_execution_runs', 'ai_execution_runs_grievance_id_fkey', 'f'),
            ('ai_execution_runs', 'ai_execution_runs_actor_type_check', 'c'),
            ('ai_execution_runs', 'ai_execution_runs_initiating_role_check', 'c'),
            ('ai_execution_runs', 'ai_execution_runs_workflow_track_check', 'c'),
            ('ai_execution_events', 'ai_execution_events_pkey', 'p'),
            ('ai_execution_events', 'ai_execution_events_run_id_fkey', 'f'),
            ('ai_execution_events', 'ai_execution_events_run_event_key_key', 'u'),
            ('ai_execution_events', 'ai_execution_events_run_sequence_key', 'u'),
            ('ai_execution_events', 'ai_execution_events_actor_type_check', 'c'),
            ('ai_execution_events', 'ai_execution_events_agent_id_check', 'c'),
            ('ai_execution_events', 'ai_execution_events_event_type_check', 'c'),
            ('ai_execution_events', 'ai_execution_events_outcome_check', 'c'),
            ('ai_execution_events', 'ai_execution_events_confidence_check', 'c'),
            ('ai_execution_events', 'ai_execution_events_duration_ms_check', 'c'),
            ('ai_execution_events', 'ai_execution_events_input_tokens_check', 'c'),
            ('ai_execution_events', 'ai_execution_events_output_tokens_check', 'c')
    )
    SELECT COUNT(*) INTO missing_constraints
    FROM expected_cons AS e
    WHERE NOT EXISTS (
        SELECT 1
        FROM pg_catalog.pg_constraint AS con
        JOIN pg_catalog.pg_class AS c ON c.oid = con.conrelid
        JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
        WHERE n.nspname = 'app'
          AND c.relname = e.tbl
          AND con.conname = e.conname
          AND con.contype = e.contype
          AND con.convalidated
    );

    IF missing_constraints > 0 THEN
        RAISE EXCEPTION 'Migration 012 drift detected: % required constraints missing or unvalidated.', missing_constraints;
    END IF;

    -- Verify required indexes are valid and ready
    WITH expected_idx(idxname) AS (
        VALUES
            ('idx_ai_execution_runs_logical_run_key'),
            ('idx_ai_execution_runs_grievance_started'),
            ('idx_ai_execution_runs_started_at'),
            ('idx_ai_execution_events_run_created'),
            ('idx_ai_execution_events_agent_created'),
            ('idx_ai_execution_events_event_type_created')
    )
    SELECT COUNT(*) INTO missing_indexes
    FROM expected_idx AS e
    WHERE NOT EXISTS (
        SELECT 1
        FROM pg_catalog.pg_class AS idx
        JOIN pg_catalog.pg_index AS i ON i.indexrelid = idx.oid
        JOIN pg_catalog.pg_namespace AS n ON n.oid = idx.relnamespace
        WHERE n.nspname = 'app'
          AND idx.relname = e.idxname
          AND i.indisvalid
          AND i.indisready
    );

    IF missing_indexes > 0 THEN
        RAISE EXCEPTION 'Migration 012 drift detected: % required indexes missing or not ready.', missing_indexes;
    END IF;

    -- Verify all 7 triggers exist and are enabled
    WITH expected_trg(tbl, tgname) AS (
        VALUES
            ('ai_execution_runs', 'trg_ai_execution_runs_prevent_update'),
            ('ai_execution_runs', 'trg_ai_execution_runs_prevent_delete'),
            ('ai_execution_runs', 'trg_ai_execution_runs_prevent_truncate'),
            ('ai_execution_events', 'trg_ai_execution_events_prepare_insert'),
            ('ai_execution_events', 'trg_ai_execution_events_prevent_update'),
            ('ai_execution_events', 'trg_ai_execution_events_prevent_delete'),
            ('ai_execution_events', 'trg_ai_execution_events_prevent_truncate')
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
        RAISE EXCEPTION 'Migration 012 drift detected: % required triggers missing or disabled.', missing_triggers;
    END IF;

    -- Verify functions are SECURITY INVOKER with search_path=pg_catalog
    SELECT COUNT(*) INTO bad_functions
    FROM pg_catalog.pg_proc AS p
    JOIN pg_catalog.pg_namespace AS n ON n.oid = p.pronamespace
    WHERE n.nspname = 'app'
      AND p.proname IN ('prevent_ai_audit_mutation', 'prepare_ai_execution_event_insert')
      AND (
          p.prosecdef
          OR NOT ('search_path=pg_catalog' = ANY(pg_catalog.coalesce(p.proconfig, ARRAY[]::text[])))
      );

    IF bad_functions > 0 THEN
        RAISE EXCEPTION 'Migration 012 drift detected: AI audit trigger functions must be SECURITY INVOKER with search_path=pg_catalog.';
    END IF;

    -- Verify RLS enabled and zero client policies or privileges
    SELECT COUNT(*) INTO rls_disabled
    FROM pg_catalog.pg_class AS c
    JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
    WHERE n.nspname = 'app'
      AND c.relname IN ('ai_execution_runs', 'ai_execution_events')
      AND NOT c.relrowsecurity;

    IF rls_disabled > 0 THEN
        RAISE EXCEPTION 'Migration 012 drift detected: RLS must be enabled on all AI audit tables.';
    END IF;

    SELECT COUNT(*) INTO leaked_policies
    FROM pg_catalog.pg_policy AS pol
    JOIN pg_catalog.pg_class AS c ON c.oid = pol.polrelid
    JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
    WHERE n.nspname = 'app'
      AND c.relname IN ('ai_execution_runs', 'ai_execution_events');

    IF leaked_policies > 0 THEN
        RAISE EXCEPTION 'Migration 012 drift detected: unexpected RLS policies found on AI audit tables.';
    END IF;

    SELECT COUNT(*) INTO leaked_privs
    FROM (
        VALUES ('ai_execution_runs'), ('ai_execution_events')
    ) AS t(tbl)
    CROSS JOIN pg_catalog.pg_roles AS r
    WHERE r.rolname IN ('anon', 'authenticated')
      AND (
          pg_catalog.has_table_privilege(r.rolname, 'app.' || t.tbl, 'SELECT')
          OR pg_catalog.has_table_privilege(r.rolname, 'app.' || t.tbl, 'INSERT')
          OR pg_catalog.has_table_privilege(r.rolname, 'app.' || t.tbl, 'UPDATE')
          OR pg_catalog.has_table_privilege(r.rolname, 'app.' || t.tbl, 'DELETE')
          OR pg_catalog.has_any_column_privilege(r.rolname, 'app.' || t.tbl, 'SELECT')
          OR pg_catalog.has_any_column_privilege(r.rolname, 'app.' || t.tbl, 'INSERT')
          OR pg_catalog.has_any_column_privilege(r.rolname, 'app.' || t.tbl, 'UPDATE')
      );

    IF leaked_privs > 0 THEN
        RAISE EXCEPTION 'Migration 012 drift detected: client roles must have zero privileges on AI audit tables.';
    END IF;
END;
$validate$;

COMMIT;
