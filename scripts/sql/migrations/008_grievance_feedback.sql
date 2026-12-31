-- ============================================================
-- NYAY SAATHI
-- PHASE 5C — CITIZEN CONFIRMATION, DISPUTES & REOPENING
-- MIGRATION 008 (ADDITIVE FEEDBACK & ACCOUNTABILITY TABLES)
--
-- Database: PostgreSQL 17 / Supabase PostgreSQL
-- Schema: app
--
-- Preserves all Phase 5A and Phase 5B tables, constraints, triggers,
-- indexes, and operational records intact. Transactional, safely
-- re-applicable when existing objects match the exact Phase 5C contract,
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
    tbl_name text;
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_namespace WHERE nspname = 'app') THEN
        RAISE EXCEPTION 'Required schema app is missing';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_namespace WHERE nspname = 'auth') THEN
        RAISE EXCEPTION 'Required schema auth is missing';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'anon') THEN
        RAISE EXCEPTION 'Required role anon is missing';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'authenticated') THEN
        RAISE EXCEPTION 'Required role authenticated is missing';
    END IF;

    FOREACH tbl_name IN ARRAY ARRAY[
        'app.department_directory',
        'app.grievance_category_master',
        'app.talukas',
        'app.profiles',
        'app.department_memberships',
        'app.grievances',
        'app.grievance_events',
        'app.grievance_assignments',
        'app.grievance_resolutions',
        'app.grievance_workflow_audit',
        'app.grievance_workflow_requests'
    ]
    LOOP
        IF pg_catalog.to_regclass(tbl_name) IS NULL THEN
            RAISE EXCEPTION 'Required prerequisite table % is missing', tbl_name;
        END IF;
    END LOOP;
END;
$prereq$;

-- ============================================================
-- SECTION 02 — REAPPLICATION SECURITY PREFLIGHT
-- ============================================================

DO $preflight_security$
DECLARE
    tname text;
    tbl_oid oid;
    rel_rls boolean;
    rel_kind char;
BEGIN
    FOREACH tname IN ARRAY ARRAY[
        'grievance_feedback',
        'grievance_reopenings',
        'grievance_feedback_requests'
    ]
    LOOP
        tbl_oid := pg_catalog.to_regclass('app.' || tname);
        IF tbl_oid IS NOT NULL THEN
            SELECT c.relrowsecurity, c.relkind
              INTO rel_rls, rel_kind
              FROM pg_catalog.pg_class c
             WHERE c.oid = tbl_oid;
            IF rel_kind IS DISTINCT FROM 'r' OR rel_rls IS NOT TRUE THEN
                RAISE EXCEPTION 'Security drift: existing app.% must be a table with RLS enabled', tname;
            END IF;

            IF EXISTS (
                SELECT 1 FROM pg_catalog.pg_policies
                WHERE schemaname = 'app' AND tablename = tname
            ) THEN
                RAISE EXCEPTION 'Security drift: unexpected RLS policies exist on app.%', tname;
            END IF;

            IF EXISTS (
                SELECT 1 FROM pg_catalog.pg_roles pr
                CROSS JOIN (
                    VALUES ('SELECT'), ('INSERT'), ('UPDATE'), ('DELETE'),
                           ('TRUNCATE'), ('REFERENCES'), ('TRIGGER'), ('MAINTAIN')
                ) AS priv(p)
                WHERE pr.rolname IN ('anon', 'authenticated')
                  AND (priv.p <> 'MAINTAIN' OR pg_catalog.current_setting('server_version_num')::integer >= 170000)
                  AND pg_catalog.has_table_privilege(pr.rolname, tbl_oid, priv.p)
            ) OR EXISTS (
                SELECT 1 FROM information_schema.role_table_grants
                WHERE table_schema = 'app' AND table_name = tname AND grantee = 'PUBLIC'
            ) THEN
                RAISE EXCEPTION 'Security drift: prohibited grants exist on app.%', tname;
            END IF;
        END IF;
    END LOOP;
END;
$preflight_security$;

-- ============================================================
-- SECTION 03 — CITIZEN FEEDBACK TABLE (app.grievance_feedback)
-- ============================================================

CREATE TABLE IF NOT EXISTS app.grievance_feedback (
    id uuid PRIMARY KEY DEFAULT pg_catalog.gen_random_uuid(),
    grievance_id uuid NOT NULL,
    resolution_id uuid NOT NULL,
    resolution_cycle integer NOT NULL,
    citizen_id uuid NOT NULL,
    decision text NOT NULL,
    confirmation_comment text,
    dispute_reason text,
    satisfaction_rating smallint,
    previous_status text NOT NULL,
    resulting_status text NOT NULL,
    resulting_version integer NOT NULL,
    created_at timestamptz NOT NULL DEFAULT pg_catalog.now(),
    CONSTRAINT grievance_feedback_grievance_id_fkey
        FOREIGN KEY (grievance_id)
        REFERENCES app.grievances(id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT grievance_feedback_resolution_id_fkey
        FOREIGN KEY (resolution_id)
        REFERENCES app.grievance_resolutions(id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT grievance_feedback_citizen_id_fkey
        FOREIGN KEY (citizen_id)
        REFERENCES app.profiles(id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT grievance_feedback_resolution_id_key
        UNIQUE (resolution_id),
    CONSTRAINT grievance_feedback_grievance_cycle_key
        UNIQUE (grievance_id, resolution_cycle),
    CONSTRAINT grievance_feedback_identity_key
        UNIQUE (id, grievance_id, resolution_id, citizen_id),
    CONSTRAINT grievance_feedback_cycle_check
        CHECK (resolution_cycle >= 1),
    CONSTRAINT grievance_feedback_decision_check
        CHECK (decision IN ('CONFIRM', 'DISPUTE')),
    CONSTRAINT grievance_feedback_confirmation_comment_check
        CHECK (
            confirmation_comment IS NULL
            OR (
                char_length(btrim(confirmation_comment)) BETWEEN 1 AND 1000
                AND confirmation_comment = btrim(confirmation_comment)
            )
        ),
    CONSTRAINT grievance_feedback_dispute_reason_check
        CHECK (
            dispute_reason IS NULL
            OR (
                char_length(btrim(dispute_reason)) BETWEEN 10 AND 2000
                AND dispute_reason = btrim(dispute_reason)
            )
        ),
    CONSTRAINT grievance_feedback_rating_check
        CHECK (
            satisfaction_rating IS NULL
            OR (satisfaction_rating >= 1 AND satisfaction_rating <= 5)
        ),
    CONSTRAINT grievance_feedback_previous_status_check
        CHECK (previous_status IN ('RESOLVED')),
    CONSTRAINT grievance_feedback_resulting_status_check
        CHECK (resulting_status IN ('CLOSED', 'REOPENED')),
    CONSTRAINT grievance_feedback_resulting_version_check
        CHECK (resulting_version >= 2),
    CONSTRAINT grievance_feedback_decision_consistency_check
        CHECK (
            (
                decision = 'CONFIRM'
                AND resulting_status = 'CLOSED'
                AND dispute_reason IS NULL
            )
            OR (
                decision = 'DISPUTE'
                AND resulting_status = 'REOPENED'
                AND dispute_reason IS NOT NULL
                AND confirmation_comment IS NULL
                AND satisfaction_rating IS NULL
            )
        ),
    CONSTRAINT grievance_feedback_created_at_finite_check
        CHECK (pg_catalog.isfinite(created_at))
);

-- ============================================================
-- SECTION 04 — APPEND-ONLY REOPENINGS TABLE (app.grievance_reopenings)
-- ============================================================

CREATE TABLE IF NOT EXISTS app.grievance_reopenings (
    id uuid PRIMARY KEY DEFAULT pg_catalog.gen_random_uuid(),
    grievance_id uuid NOT NULL,
    resolution_id uuid NOT NULL,
    resolution_cycle integer NOT NULL,
    citizen_id uuid NOT NULL,
    related_feedback_id uuid NOT NULL,
    reopening_source text NOT NULL,
    reopen_reason text,
    previous_status text NOT NULL,
    resulting_status text NOT NULL DEFAULT 'REOPENED',
    resulting_version integer NOT NULL,
    reopened_at timestamptz NOT NULL DEFAULT pg_catalog.now(),
    CONSTRAINT grievance_reopenings_grievance_id_fkey
        FOREIGN KEY (grievance_id)
        REFERENCES app.grievances(id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT grievance_reopenings_resolution_id_fkey
        FOREIGN KEY (resolution_id)
        REFERENCES app.grievance_resolutions(id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT grievance_reopenings_citizen_id_fkey
        FOREIGN KEY (citizen_id)
        REFERENCES app.profiles(id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT grievance_reopenings_feedback_id_fkey
        FOREIGN KEY (related_feedback_id)
        REFERENCES app.grievance_feedback(id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT grievance_reopenings_feedback_scope_fkey
        FOREIGN KEY (related_feedback_id, grievance_id, resolution_id, citizen_id)
        REFERENCES app.grievance_feedback(id, grievance_id, resolution_id, citizen_id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT grievance_reopenings_resolution_id_key
        UNIQUE (resolution_id),
    CONSTRAINT grievance_reopenings_grievance_cycle_key
        UNIQUE (grievance_id, resolution_cycle),
    CONSTRAINT grievance_reopenings_feedback_id_key
        UNIQUE (related_feedback_id),
    CONSTRAINT grievance_reopenings_cycle_check
        CHECK (resolution_cycle >= 1),
    CONSTRAINT grievance_reopenings_source_check
        CHECK (reopening_source IN ('RESOLUTION_DISPUTE', 'CLOSED_GRIEVANCE_REOPEN')),
    CONSTRAINT grievance_reopenings_reason_check
        CHECK (
            reopen_reason IS NULL
            OR (
                char_length(btrim(reopen_reason)) BETWEEN 10 AND 2000
                AND reopen_reason = btrim(reopen_reason)
            )
        ),
    CONSTRAINT grievance_reopenings_previous_status_check
        CHECK (previous_status IN ('RESOLVED', 'CLOSED')),
    CONSTRAINT grievance_reopenings_resulting_status_check
        CHECK (resulting_status IN ('REOPENED')),
    CONSTRAINT grievance_reopenings_resulting_version_check
        CHECK (resulting_version >= 2),
    CONSTRAINT grievance_reopenings_source_consistency_check
        CHECK (
            (
                reopening_source = 'RESOLUTION_DISPUTE'
                AND previous_status = 'RESOLVED'
                AND reopen_reason IS NULL
            )
            OR (
                reopening_source = 'CLOSED_GRIEVANCE_REOPEN'
                AND previous_status = 'CLOSED'
                AND reopen_reason IS NOT NULL
            )
        ),
    CONSTRAINT grievance_reopenings_reopened_at_finite_check
        CHECK (pg_catalog.isfinite(reopened_at))
);

-- ============================================================
-- SECTION 05 — CITIZEN FEEDBACK IDEMPOTENCY TABLE (app.grievance_feedback_requests)
-- ============================================================

CREATE TABLE IF NOT EXISTS app.grievance_feedback_requests (
    id uuid PRIMARY KEY DEFAULT pg_catalog.gen_random_uuid(),
    actor_user_id uuid NOT NULL,
    grievance_id uuid NOT NULL,
    resolution_id uuid NOT NULL,
    action_type text NOT NULL,
    idempotency_key uuid NOT NULL,
    request_fingerprint text NOT NULL,
    previous_status text NOT NULL,
    resulting_status text NOT NULL,
    resulting_version integer NOT NULL,
    result_reference uuid NOT NULL,
    created_at timestamptz NOT NULL DEFAULT pg_catalog.now(),
    CONSTRAINT grievance_feedback_requests_actor_user_id_fkey
        FOREIGN KEY (actor_user_id)
        REFERENCES app.profiles(id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT grievance_feedback_requests_grievance_id_fkey
        FOREIGN KEY (grievance_id)
        REFERENCES app.grievances(id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT grievance_feedback_requests_resolution_id_fkey
        FOREIGN KEY (resolution_id)
        REFERENCES app.grievance_resolutions(id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT grievance_feedback_requests_actor_grievance_action_key
        UNIQUE (actor_user_id, grievance_id, action_type, idempotency_key),
    CONSTRAINT grievance_feedback_requests_action_type_check
        CHECK (
            action_type IN (
                'CONFIRM_RESOLUTION',
                'DISPUTE_RESOLUTION',
                'REOPEN_CLOSED_GRIEVANCE'
            )
        ),
    CONSTRAINT grievance_feedback_requests_fingerprint_check
        CHECK (request_fingerprint ~ '^[0-9a-f]{64}$'),
    CONSTRAINT grievance_feedback_requests_previous_status_check
        CHECK (previous_status IN ('RESOLVED', 'CLOSED')),
    CONSTRAINT grievance_feedback_requests_resulting_status_check
        CHECK (resulting_status IN ('CLOSED', 'REOPENED')),
    CONSTRAINT grievance_feedback_requests_version_check
        CHECK (resulting_version >= 2),
    CONSTRAINT grievance_feedback_requests_transition_consistency_check
        CHECK (
            (
                action_type = 'CONFIRM_RESOLUTION'
                AND previous_status = 'RESOLVED'
                AND resulting_status = 'CLOSED'
            )
            OR (
                action_type = 'DISPUTE_RESOLUTION'
                AND previous_status = 'RESOLVED'
                AND resulting_status = 'REOPENED'
            )
            OR (
                action_type = 'REOPEN_CLOSED_GRIEVANCE'
                AND previous_status = 'CLOSED'
                AND resulting_status = 'REOPENED'
            )
        ),
    CONSTRAINT grievance_feedback_requests_created_at_finite_check
        CHECK (pg_catalog.isfinite(created_at))
);

-- ============================================================
-- SECTION 06 — QUERY INDEXES
-- ============================================================

CREATE INDEX IF NOT EXISTS grievance_feedback_grievance_created_idx
    ON app.grievance_feedback (grievance_id, created_at ASC, id ASC);

CREATE INDEX IF NOT EXISTS grievance_feedback_citizen_created_idx
    ON app.grievance_feedback (citizen_id, created_at DESC, id DESC);

CREATE INDEX IF NOT EXISTS grievance_reopenings_grievance_reopened_idx
    ON app.grievance_reopenings (grievance_id, reopened_at ASC, id ASC);

CREATE INDEX IF NOT EXISTS grievance_reopenings_citizen_reopened_idx
    ON app.grievance_reopenings (citizen_id, reopened_at DESC, id DESC);

CREATE INDEX IF NOT EXISTS grievance_feedback_requests_grievance_created_idx
    ON app.grievance_feedback_requests (grievance_id, created_at ASC, id ASC);

-- ============================================================
-- SECTION 07 — INTEGRITY & APPEND-ONLY TRIGGER FUNCTIONS (SECURITY INVOKER)
-- ============================================================

CREATE OR REPLACE FUNCTION app.enforce_grievance_feedback_integrity()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = ''
AS $$
DECLARE
    griev_row record;
    prof_row record;
    res_row record;
    latest_cycle integer;
BEGIN
    SELECT g.id, g.citizen_id, g.status
      INTO griev_row
      FROM app.grievances AS g
     WHERE g.id = NEW.grievance_id;
    IF NOT FOUND
       OR griev_row.citizen_id IS DISTINCT FROM NEW.citizen_id
       OR griev_row.status IS DISTINCT FROM NEW.previous_status
       OR griev_row.status IS DISTINCT FROM 'RESOLVED' THEN
        RAISE EXCEPTION 'Feedback decision requires a RESOLVED grievance owned by the citizen';
    END IF;

    IF EXISTS (
        SELECT 1
          FROM app.grievance_assignments AS a
         WHERE a.grievance_id = NEW.grievance_id
           AND a.is_active IS TRUE
    ) THEN
        RAISE EXCEPTION 'Cannot record feedback decision while an active officer assignment exists';
    END IF;

    SELECT p.id, p.platform_role, p.is_active
      INTO prof_row
      FROM app.profiles AS p
     WHERE p.id = NEW.citizen_id;
    IF NOT FOUND
       OR prof_row.platform_role IS DISTINCT FROM 'CITIZEN'
       OR prof_row.is_active IS NOT TRUE THEN
        RAISE EXCEPTION 'Feedback decision requires an active CITIZEN profile';
    END IF;

    SELECT r.id, r.grievance_id, r.resolution_cycle
      INTO res_row
      FROM app.grievance_resolutions AS r
     WHERE r.id = NEW.resolution_id;
    IF NOT FOUND
       OR res_row.grievance_id IS DISTINCT FROM NEW.grievance_id
       OR res_row.resolution_cycle IS DISTINCT FROM NEW.resolution_cycle THEN
        RAISE EXCEPTION 'Feedback resolution_id and resolution_cycle must match grievance';
    END IF;

    SELECT MAX(r2.resolution_cycle)
      INTO latest_cycle
      FROM app.grievance_resolutions AS r2
     WHERE r2.grievance_id = NEW.grievance_id;
    IF latest_cycle IS DISTINCT FROM NEW.resolution_cycle THEN
        RAISE EXCEPTION 'Feedback decision may only target the latest resolution cycle';
    END IF;

    RETURN NEW;
END;
$$;

REVOKE EXECUTE ON FUNCTION app.enforce_grievance_feedback_integrity() FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION app.enforce_grievance_feedback_integrity() FROM anon;
REVOKE EXECUTE ON FUNCTION app.enforce_grievance_feedback_integrity() FROM authenticated;

CREATE OR REPLACE FUNCTION app.enforce_grievance_reopening_integrity()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = ''
AS $$
DECLARE
    griev_row record;
    prof_row record;
    res_row record;
    fb_row record;
    latest_cycle integer;
BEGIN
    SELECT g.id, g.citizen_id, g.status
      INTO griev_row
      FROM app.grievances AS g
     WHERE g.id = NEW.grievance_id;
    IF NOT FOUND
       OR griev_row.citizen_id IS DISTINCT FROM NEW.citizen_id
       OR griev_row.status IS DISTINCT FROM NEW.previous_status THEN
        RAISE EXCEPTION 'Reopening requires matching citizen owner and current grievance status';
    END IF;

    IF EXISTS (
        SELECT 1
          FROM app.grievance_assignments AS a
         WHERE a.grievance_id = NEW.grievance_id
           AND a.is_active IS TRUE
    ) THEN
        RAISE EXCEPTION 'Cannot reopen grievance while an active officer assignment exists';
    END IF;

    SELECT p.id, p.platform_role, p.is_active
      INTO prof_row
      FROM app.profiles AS p
     WHERE p.id = NEW.citizen_id;
    IF NOT FOUND
       OR prof_row.platform_role IS DISTINCT FROM 'CITIZEN'
       OR prof_row.is_active IS NOT TRUE THEN
        RAISE EXCEPTION 'Reopening requires an active CITIZEN profile';
    END IF;

    SELECT r.id, r.grievance_id, r.resolution_cycle
      INTO res_row
      FROM app.grievance_resolutions AS r
     WHERE r.id = NEW.resolution_id;
    IF NOT FOUND
       OR res_row.grievance_id IS DISTINCT FROM NEW.grievance_id
       OR res_row.resolution_cycle IS DISTINCT FROM NEW.resolution_cycle THEN
        RAISE EXCEPTION 'Reopening resolution_id and resolution_cycle must match grievance';
    END IF;

    SELECT MAX(r2.resolution_cycle)
      INTO latest_cycle
      FROM app.grievance_resolutions AS r2
     WHERE r2.grievance_id = NEW.grievance_id;
    IF latest_cycle IS DISTINCT FROM NEW.resolution_cycle THEN
        RAISE EXCEPTION 'Reopening may only target the latest resolution cycle';
    END IF;

    SELECT fb.id, fb.grievance_id, fb.resolution_id, fb.resolution_cycle, fb.citizen_id, fb.decision
      INTO fb_row
      FROM app.grievance_feedback AS fb
     WHERE fb.id = NEW.related_feedback_id;
    IF NOT FOUND
       OR fb_row.grievance_id IS DISTINCT FROM NEW.grievance_id
       OR fb_row.resolution_id IS DISTINCT FROM NEW.resolution_id
       OR fb_row.resolution_cycle IS DISTINCT FROM NEW.resolution_cycle
       OR fb_row.citizen_id IS DISTINCT FROM NEW.citizen_id THEN
        RAISE EXCEPTION 'Reopening related_feedback_id must match grievance, resolution cycle, and citizen';
    END IF;

    IF NEW.reopening_source = 'RESOLUTION_DISPUTE' AND fb_row.decision IS DISTINCT FROM 'DISPUTE' THEN
        RAISE EXCEPTION 'RESOLUTION_DISPUTE reopening requires DISPUTE feedback decision';
    END IF;
    IF NEW.reopening_source = 'CLOSED_GRIEVANCE_REOPEN' AND fb_row.decision IS DISTINCT FROM 'CONFIRM' THEN
        RAISE EXCEPTION 'CLOSED_GRIEVANCE_REOPEN requires prior CONFIRM feedback decision';
    END IF;

    RETURN NEW;
END;
$$;

REVOKE EXECUTE ON FUNCTION app.enforce_grievance_reopening_integrity() FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION app.enforce_grievance_reopening_integrity() FROM anon;
REVOKE EXECUTE ON FUNCTION app.enforce_grievance_reopening_integrity() FROM authenticated;

CREATE OR REPLACE FUNCTION app.enforce_grievance_feedback_request_integrity()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = ''
AS $$
DECLARE
    griev_row record;
    prof_row record;
    res_row record;
    fb_row record;
    ro_row record;
BEGIN
    SELECT g.id, g.citizen_id
      INTO griev_row
      FROM app.grievances AS g
     WHERE g.id = NEW.grievance_id;
    IF NOT FOUND OR griev_row.citizen_id IS DISTINCT FROM NEW.actor_user_id THEN
        RAISE EXCEPTION 'Feedback request actor_user_id must own the grievance';
    END IF;

    SELECT p.id, p.platform_role, p.is_active
      INTO prof_row
      FROM app.profiles AS p
     WHERE p.id = NEW.actor_user_id;
    IF NOT FOUND
       OR prof_row.platform_role IS DISTINCT FROM 'CITIZEN'
       OR prof_row.is_active IS NOT TRUE THEN
        RAISE EXCEPTION 'Feedback request actor must be an active CITIZEN';
    END IF;

    SELECT r.id, r.grievance_id, r.resolution_cycle
      INTO res_row
      FROM app.grievance_resolutions AS r
     WHERE r.id = NEW.resolution_id;
    IF NOT FOUND OR res_row.grievance_id IS DISTINCT FROM NEW.grievance_id THEN
        RAISE EXCEPTION 'Feedback request resolution_id must belong to grievance_id';
    END IF;

    IF NEW.action_type = 'CONFIRM_RESOLUTION' THEN
        IF NEW.previous_status IS DISTINCT FROM 'RESOLVED'
           OR NEW.resulting_status IS DISTINCT FROM 'CLOSED' THEN
            RAISE EXCEPTION 'CONFIRM_RESOLUTION request transition does not match contract';
        END IF;

        SELECT fb.id, fb.grievance_id, fb.resolution_id, fb.resolution_cycle,
               fb.citizen_id, fb.decision, fb.previous_status,
               fb.resulting_status, fb.resulting_version
          INTO fb_row
          FROM app.grievance_feedback AS fb
         WHERE fb.id = NEW.result_reference;
        IF NOT FOUND
           OR fb_row.citizen_id IS DISTINCT FROM NEW.actor_user_id
           OR fb_row.grievance_id IS DISTINCT FROM NEW.grievance_id
           OR fb_row.resolution_id IS DISTINCT FROM NEW.resolution_id
           OR fb_row.resolution_cycle IS DISTINCT FROM res_row.resolution_cycle
           OR fb_row.decision IS DISTINCT FROM 'CONFIRM'
           OR fb_row.previous_status IS DISTINCT FROM NEW.previous_status
           OR fb_row.resulting_status IS DISTINCT FROM NEW.resulting_status
           OR fb_row.resulting_version IS DISTINCT FROM NEW.resulting_version THEN
            RAISE EXCEPTION 'CONFIRM_RESOLUTION request result_reference failed feedback integrity check';
        END IF;
    ELSIF NEW.action_type = 'DISPUTE_RESOLUTION' THEN
        IF NEW.previous_status IS DISTINCT FROM 'RESOLVED'
           OR NEW.resulting_status IS DISTINCT FROM 'REOPENED' THEN
            RAISE EXCEPTION 'DISPUTE_RESOLUTION request transition does not match contract';
        END IF;

        SELECT fb.id, fb.grievance_id, fb.resolution_id, fb.resolution_cycle,
               fb.citizen_id, fb.decision, fb.previous_status,
               fb.resulting_status, fb.resulting_version
          INTO fb_row
          FROM app.grievance_feedback AS fb
         WHERE fb.id = NEW.result_reference;
        IF NOT FOUND
           OR fb_row.citizen_id IS DISTINCT FROM NEW.actor_user_id
           OR fb_row.grievance_id IS DISTINCT FROM NEW.grievance_id
           OR fb_row.resolution_id IS DISTINCT FROM NEW.resolution_id
           OR fb_row.resolution_cycle IS DISTINCT FROM res_row.resolution_cycle
           OR fb_row.decision IS DISTINCT FROM 'DISPUTE'
           OR fb_row.previous_status IS DISTINCT FROM NEW.previous_status
           OR fb_row.resulting_status IS DISTINCT FROM NEW.resulting_status
           OR fb_row.resulting_version IS DISTINCT FROM NEW.resulting_version THEN
            RAISE EXCEPTION 'DISPUTE_RESOLUTION request result_reference failed feedback integrity check';
        END IF;

        SELECT ro.id, ro.grievance_id, ro.resolution_id, ro.resolution_cycle,
               ro.citizen_id, ro.related_feedback_id, ro.reopening_source,
               ro.previous_status, ro.resulting_status, ro.resulting_version
          INTO ro_row
          FROM app.grievance_reopenings AS ro
         WHERE ro.related_feedback_id = fb_row.id;
        IF NOT FOUND
           OR ro_row.citizen_id IS DISTINCT FROM NEW.actor_user_id
           OR ro_row.grievance_id IS DISTINCT FROM NEW.grievance_id
           OR ro_row.resolution_id IS DISTINCT FROM NEW.resolution_id
           OR ro_row.resolution_cycle IS DISTINCT FROM res_row.resolution_cycle
           OR ro_row.reopening_source IS DISTINCT FROM 'RESOLUTION_DISPUTE'
           OR ro_row.previous_status IS DISTINCT FROM 'RESOLVED'
           OR ro_row.resulting_status IS DISTINCT FROM 'REOPENED'
           OR ro_row.resulting_version IS DISTINCT FROM NEW.resulting_version THEN
            RAISE EXCEPTION 'DISPUTE_RESOLUTION request requires valid linked RESOLUTION_DISPUTE reopening';
        END IF;
    ELSIF NEW.action_type = 'REOPEN_CLOSED_GRIEVANCE' THEN
        IF NEW.previous_status IS DISTINCT FROM 'CLOSED'
           OR NEW.resulting_status IS DISTINCT FROM 'REOPENED' THEN
            RAISE EXCEPTION 'REOPEN_CLOSED_GRIEVANCE request transition does not match contract';
        END IF;

        SELECT ro.id, ro.grievance_id, ro.resolution_id, ro.resolution_cycle,
               ro.citizen_id, ro.related_feedback_id, ro.reopening_source,
               ro.previous_status, ro.resulting_status, ro.resulting_version
          INTO ro_row
          FROM app.grievance_reopenings AS ro
         WHERE ro.id = NEW.result_reference;
        IF NOT FOUND
           OR ro_row.citizen_id IS DISTINCT FROM NEW.actor_user_id
           OR ro_row.grievance_id IS DISTINCT FROM NEW.grievance_id
           OR ro_row.resolution_id IS DISTINCT FROM NEW.resolution_id
           OR ro_row.resolution_cycle IS DISTINCT FROM res_row.resolution_cycle
           OR ro_row.reopening_source IS DISTINCT FROM 'CLOSED_GRIEVANCE_REOPEN'
           OR ro_row.previous_status IS DISTINCT FROM NEW.previous_status
           OR ro_row.resulting_status IS DISTINCT FROM NEW.resulting_status
           OR ro_row.resulting_version IS DISTINCT FROM NEW.resulting_version THEN
            RAISE EXCEPTION 'REOPEN_CLOSED_GRIEVANCE request result_reference failed reopening integrity check';
        END IF;

        SELECT fb.id, fb.grievance_id, fb.resolution_id, fb.resolution_cycle,
               fb.citizen_id, fb.decision, fb.previous_status,
               fb.resulting_status, fb.resulting_version
          INTO fb_row
          FROM app.grievance_feedback AS fb
         WHERE fb.id = ro_row.related_feedback_id;
        IF NOT FOUND
           OR fb_row.citizen_id IS DISTINCT FROM NEW.actor_user_id
           OR fb_row.grievance_id IS DISTINCT FROM NEW.grievance_id
           OR fb_row.resolution_id IS DISTINCT FROM NEW.resolution_id
           OR fb_row.resolution_cycle IS DISTINCT FROM res_row.resolution_cycle
           OR fb_row.decision IS DISTINCT FROM 'CONFIRM'
           OR fb_row.previous_status IS DISTINCT FROM 'RESOLVED'
           OR fb_row.resulting_status IS DISTINCT FROM 'CLOSED'
           OR fb_row.resulting_version IS NULL
           OR ro_row.resulting_version IS NULL
           OR fb_row.resulting_version >= ro_row.resulting_version THEN
            RAISE EXCEPTION 'REOPEN_CLOSED_GRIEVANCE request requires valid earlier CONFIRM feedback';
        END IF;
    ELSE
        RAISE EXCEPTION 'Feedback request action_type is unsupported';
    END IF;

    RETURN NEW;
END;
$$;

REVOKE EXECUTE ON FUNCTION app.enforce_grievance_feedback_request_integrity() FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION app.enforce_grievance_feedback_request_integrity() FROM anon;
REVOKE EXECUTE ON FUNCTION app.enforce_grievance_feedback_request_integrity() FROM authenticated;

CREATE OR REPLACE FUNCTION app.prevent_grievance_feedback_history_mutation()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = ''
AS $$
BEGIN
    IF pg_catalog.current_setting('app.allow_feedback_maintenance', true) IS DISTINCT FROM 'true' THEN
        RAISE EXCEPTION 'Feedback history table %.% is immutable for %', TG_TABLE_SCHEMA, TG_TABLE_NAME, TG_OP;
    END IF;
    IF TG_OP = 'DELETE' THEN
        RETURN OLD;
    END IF;
    RETURN NEW;
END;
$$;

REVOKE EXECUTE ON FUNCTION app.prevent_grievance_feedback_history_mutation() FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION app.prevent_grievance_feedback_history_mutation() FROM anon;
REVOKE EXECUTE ON FUNCTION app.prevent_grievance_feedback_history_mutation() FROM authenticated;

DO $triggers$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_trigger t
        WHERE t.tgrelid = 'app.grievance_feedback'::regclass AND NOT t.tgisinternal
          AND t.tgname = 'grievance_feedback_enforce_integrity'
    ) THEN
        CREATE TRIGGER grievance_feedback_enforce_integrity
        BEFORE INSERT ON app.grievance_feedback
        FOR EACH ROW EXECUTE FUNCTION app.enforce_grievance_feedback_integrity();
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_trigger t
        WHERE t.tgrelid = 'app.grievance_feedback'::regclass AND NOT t.tgisinternal
          AND t.tgname = 'grievance_feedback_append_only_row'
    ) THEN
        CREATE TRIGGER grievance_feedback_append_only_row
        BEFORE UPDATE OR DELETE ON app.grievance_feedback
        FOR EACH ROW EXECUTE FUNCTION app.prevent_grievance_feedback_history_mutation();
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_trigger t
        WHERE t.tgrelid = 'app.grievance_feedback'::regclass AND NOT t.tgisinternal
          AND t.tgname = 'grievance_feedback_append_only_truncate'
    ) THEN
        CREATE TRIGGER grievance_feedback_append_only_truncate
        BEFORE TRUNCATE ON app.grievance_feedback
        FOR EACH STATEMENT EXECUTE FUNCTION app.prevent_grievance_feedback_history_mutation();
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_trigger t
        WHERE t.tgrelid = 'app.grievance_reopenings'::regclass AND NOT t.tgisinternal
          AND t.tgname = 'grievance_reopenings_enforce_integrity'
    ) THEN
        CREATE TRIGGER grievance_reopenings_enforce_integrity
        BEFORE INSERT ON app.grievance_reopenings
        FOR EACH ROW EXECUTE FUNCTION app.enforce_grievance_reopening_integrity();
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_trigger t
        WHERE t.tgrelid = 'app.grievance_reopenings'::regclass AND NOT t.tgisinternal
          AND t.tgname = 'grievance_reopenings_append_only_row'
    ) THEN
        CREATE TRIGGER grievance_reopenings_append_only_row
        BEFORE UPDATE OR DELETE ON app.grievance_reopenings
        FOR EACH ROW EXECUTE FUNCTION app.prevent_grievance_feedback_history_mutation();
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_trigger t
        WHERE t.tgrelid = 'app.grievance_reopenings'::regclass AND NOT t.tgisinternal
          AND t.tgname = 'grievance_reopenings_append_only_truncate'
    ) THEN
        CREATE TRIGGER grievance_reopenings_append_only_truncate
        BEFORE TRUNCATE ON app.grievance_reopenings
        FOR EACH STATEMENT EXECUTE FUNCTION app.prevent_grievance_feedback_history_mutation();
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_trigger t
        WHERE t.tgrelid = 'app.grievance_feedback_requests'::regclass AND NOT t.tgisinternal
          AND t.tgname = 'grievance_feedback_requests_enforce_integrity'
    ) THEN
        CREATE TRIGGER grievance_feedback_requests_enforce_integrity
        BEFORE INSERT ON app.grievance_feedback_requests
        FOR EACH ROW EXECUTE FUNCTION app.enforce_grievance_feedback_request_integrity();
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_trigger t
        WHERE t.tgrelid = 'app.grievance_feedback_requests'::regclass AND NOT t.tgisinternal
          AND t.tgname = 'grievance_feedback_requests_append_only_row'
    ) THEN
        CREATE TRIGGER grievance_feedback_requests_append_only_row
        BEFORE UPDATE OR DELETE ON app.grievance_feedback_requests
        FOR EACH ROW EXECUTE FUNCTION app.prevent_grievance_feedback_history_mutation();
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_trigger t
        WHERE t.tgrelid = 'app.grievance_feedback_requests'::regclass AND NOT t.tgisinternal
          AND t.tgname = 'grievance_feedback_requests_append_only_truncate'
    ) THEN
        CREATE TRIGGER grievance_feedback_requests_append_only_truncate
        BEFORE TRUNCATE ON app.grievance_feedback_requests
        FOR EACH STATEMENT EXECUTE FUNCTION app.prevent_grievance_feedback_history_mutation();
    END IF;
END;
$triggers$;

-- ============================================================
-- SECTION 08 — ROW LEVEL SECURITY & ZERO CLIENT PRIVILEGES
-- ============================================================

ALTER TABLE app.grievance_feedback ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.grievance_reopenings ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.grievance_feedback_requests ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON TABLE
    app.grievance_feedback,
    app.grievance_reopenings,
    app.grievance_feedback_requests
FROM PUBLIC, anon, authenticated;

-- ============================================================
-- SECTION 09 — POST-MIGRATION CATALOG & SECURITY ASSERTIONS
-- ============================================================

DO $verify$
DECLARE
    app_nsp oid;
    fb_oid oid;
    reopen_oid oid;
    req_oid oid;
    bad_count integer;
    fn_row record;
BEGIN
    SELECT oid INTO app_nsp FROM pg_catalog.pg_namespace WHERE nspname = 'app';
    fb_oid := pg_catalog.to_regclass('app.grievance_feedback');
    reopen_oid := pg_catalog.to_regclass('app.grievance_reopenings');
    req_oid := pg_catalog.to_regclass('app.grievance_feedback_requests');
    IF fb_oid IS NULL OR reopen_oid IS NULL OR req_oid IS NULL THEN
        RAISE EXCEPTION 'Missing Phase 5C feedback tables after migration';
    END IF;

    -- 9.1 Exact column contract (40 columns)
    SELECT COUNT(*)
      INTO bad_count
      FROM (
        VALUES
            ('grievance_feedback', 'id', 'uuid', true, 'gen_random_uuid'),
            ('grievance_feedback', 'grievance_id', 'uuid', true, NULL),
            ('grievance_feedback', 'resolution_id', 'uuid', true, NULL),
            ('grievance_feedback', 'resolution_cycle', 'integer', true, NULL),
            ('grievance_feedback', 'citizen_id', 'uuid', true, NULL),
            ('grievance_feedback', 'decision', 'text', true, NULL),
            ('grievance_feedback', 'confirmation_comment', 'text', false, NULL),
            ('grievance_feedback', 'dispute_reason', 'text', false, NULL),
            ('grievance_feedback', 'satisfaction_rating', 'smallint', false, NULL),
            ('grievance_feedback', 'previous_status', 'text', true, NULL),
            ('grievance_feedback', 'resulting_status', 'text', true, NULL),
            ('grievance_feedback', 'resulting_version', 'integer', true, NULL),
            ('grievance_feedback', 'created_at', 'timestamp with time zone', true, 'now_default'),
            ('grievance_reopenings', 'id', 'uuid', true, 'gen_random_uuid'),
            ('grievance_reopenings', 'grievance_id', 'uuid', true, NULL),
            ('grievance_reopenings', 'resolution_id', 'uuid', true, NULL),
            ('grievance_reopenings', 'resolution_cycle', 'integer', true, NULL),
            ('grievance_reopenings', 'citizen_id', 'uuid', true, NULL),
            ('grievance_reopenings', 'related_feedback_id', 'uuid', true, NULL),
            ('grievance_reopenings', 'reopening_source', 'text', true, NULL),
            ('grievance_reopenings', 'reopen_reason', 'text', false, NULL),
            ('grievance_reopenings', 'previous_status', 'text', true, NULL),
            ('grievance_reopenings', 'resulting_status', 'text', true, 'reopened_default'),
            ('grievance_reopenings', 'resulting_version', 'integer', true, NULL),
            ('grievance_reopenings', 'reopened_at', 'timestamp with time zone', true, 'now_default'),
            ('grievance_feedback_requests', 'id', 'uuid', true, 'gen_random_uuid'),
            ('grievance_feedback_requests', 'actor_user_id', 'uuid', true, NULL),
            ('grievance_feedback_requests', 'grievance_id', 'uuid', true, NULL),
            ('grievance_feedback_requests', 'resolution_id', 'uuid', true, NULL),
            ('grievance_feedback_requests', 'action_type', 'text', true, NULL),
            ('grievance_feedback_requests', 'idempotency_key', 'uuid', true, NULL),
            ('grievance_feedback_requests', 'request_fingerprint', 'text', true, NULL),
            ('grievance_feedback_requests', 'previous_status', 'text', true, NULL),
            ('grievance_feedback_requests', 'resulting_status', 'text', true, NULL),
            ('grievance_feedback_requests', 'resulting_version', 'integer', true, NULL),
            ('grievance_feedback_requests', 'result_reference', 'uuid', true, NULL),
            ('grievance_feedback_requests', 'created_at', 'timestamp with time zone', true, 'now_default')
      ) AS ec(tbl, col, exp_type, exp_notnull, exp_def)
      LEFT JOIN pg_catalog.pg_class c ON c.relname = ec.tbl AND c.relnamespace = app_nsp
      LEFT JOIN pg_catalog.pg_attribute a ON a.attrelid = c.oid AND a.attname = ec.col AND a.attnum > 0 AND NOT a.attisdropped
      LEFT JOIN pg_catalog.pg_attrdef ad ON ad.adrelid = a.attrelid AND ad.adnum = a.attnum
     WHERE a.attname IS NULL
        OR pg_catalog.format_type(a.atttypid, a.atttypmod) IS DISTINCT FROM ec.exp_type
        OR a.attnotnull IS DISTINCT FROM ec.exp_notnull
        OR coalesce(a.attgenerated::text, '') <> ''
        OR (
            CASE
                WHEN ec.exp_def IS NULL THEN ad.adbin IS NULL
                WHEN ec.exp_def = 'gen_random_uuid' THEN
                    ad.adbin IS NOT NULL
                    AND coalesce(pg_catalog.pg_get_expr(ad.adbin, ad.adrelid), '') IN ('gen_random_uuid()', 'pg_catalog.gen_random_uuid()')
                WHEN ec.exp_def = 'now_default' THEN
                    ad.adbin IS NOT NULL
                    AND coalesce(pg_catalog.pg_get_expr(ad.adbin, ad.adrelid), '') IN ('now()', 'pg_catalog.now()')
                WHEN ec.exp_def = 'reopened_default' THEN
                    ad.adbin IS NOT NULL
                    AND replace(coalesce(pg_catalog.pg_get_expr(ad.adbin, ad.adrelid), ''), '::text', '') = '''REOPENED'''
                ELSE false
            END
        ) IS NOT TRUE;
    IF bad_count > 0 THEN
        RAISE EXCEPTION 'Schema drift: % Phase 5C feedback columns failed contract check', bad_count;
    END IF;

    -- 9.2 Foreign keys (11 RESTRICT FKs)
    SELECT COUNT(*)
      INTO bad_count
      FROM (
        VALUES
            ('grievance_feedback', 'grievance_feedback_grievance_id_fkey', ARRAY['grievance_id'], 'grievances', ARRAY['id']),
            ('grievance_feedback', 'grievance_feedback_resolution_id_fkey', ARRAY['resolution_id'], 'grievance_resolutions', ARRAY['id']),
            ('grievance_feedback', 'grievance_feedback_citizen_id_fkey', ARRAY['citizen_id'], 'profiles', ARRAY['id']),
            ('grievance_reopenings', 'grievance_reopenings_grievance_id_fkey', ARRAY['grievance_id'], 'grievances', ARRAY['id']),
            ('grievance_reopenings', 'grievance_reopenings_resolution_id_fkey', ARRAY['resolution_id'], 'grievance_resolutions', ARRAY['id']),
            ('grievance_reopenings', 'grievance_reopenings_citizen_id_fkey', ARRAY['citizen_id'], 'profiles', ARRAY['id']),
            ('grievance_reopenings', 'grievance_reopenings_feedback_id_fkey', ARRAY['related_feedback_id'], 'grievance_feedback', ARRAY['id']),
            ('grievance_reopenings', 'grievance_reopenings_feedback_scope_fkey', ARRAY['related_feedback_id', 'grievance_id', 'resolution_id', 'citizen_id'], 'grievance_feedback', ARRAY['id', 'grievance_id', 'resolution_id', 'citizen_id']),
            ('grievance_feedback_requests', 'grievance_feedback_requests_actor_user_id_fkey', ARRAY['actor_user_id'], 'profiles', ARRAY['id']),
            ('grievance_feedback_requests', 'grievance_feedback_requests_grievance_id_fkey', ARRAY['grievance_id'], 'grievances', ARRAY['id']),
            ('grievance_feedback_requests', 'grievance_feedback_requests_resolution_id_fkey', ARRAY['resolution_id'], 'grievance_resolutions', ARRAY['id'])
      ) AS efk(tbl, cname, local_cols, ref_tbl, ref_cols)
      LEFT JOIN pg_catalog.pg_class lc ON lc.relname = efk.tbl AND lc.relnamespace = app_nsp
      LEFT JOIN pg_catalog.pg_constraint con ON con.conrelid = lc.oid AND con.conname = efk.cname AND con.contype = 'f'
      LEFT JOIN pg_catalog.pg_class rc ON rc.oid = con.confrelid AND rc.relnamespace = app_nsp
     WHERE con.oid IS NULL
        OR NOT con.convalidated
        OR con.confdeltype <> 'r'
        OR con.confupdtype <> 'a'
        OR con.confrelid IS DISTINCT FROM pg_catalog.to_regclass('app.' || efk.ref_tbl)
        OR rc.relname IS DISTINCT FROM efk.ref_tbl
        OR ARRAY(SELECT a.attname::text FROM unnest(con.conkey) WITH ORDINALITY k(attnum, ord) JOIN pg_catalog.pg_attribute a ON a.attrelid = con.conrelid AND a.attnum = k.attnum ORDER BY k.ord) IS DISTINCT FROM efk.local_cols
        OR ARRAY(SELECT a.attname::text FROM unnest(con.confkey) WITH ORDINALITY k(attnum, ord) JOIN pg_catalog.pg_attribute a ON a.attrelid = con.confrelid AND a.attnum = k.attnum ORDER BY k.ord) IS DISTINCT FROM efk.ref_cols;
    IF bad_count > 0 THEN
        RAISE EXCEPTION 'Schema drift: % Phase 5C foreign keys failed contract validation', bad_count;
    END IF;

    -- 9.3 Exact index contracts (15 indexes)
    SELECT COUNT(*)
      INTO bad_count
      FROM (
        VALUES
            ('grievance_feedback', 'grievance_feedback_pkey', true, ARRAY['id'], ARRAY['ASC']),
            ('grievance_feedback', 'grievance_feedback_resolution_id_key', true, ARRAY['resolution_id'], ARRAY['ASC']),
            ('grievance_feedback', 'grievance_feedback_grievance_cycle_key', true, ARRAY['grievance_id', 'resolution_cycle'], ARRAY['ASC', 'ASC']),
            ('grievance_feedback', 'grievance_feedback_identity_key', true, ARRAY['id', 'grievance_id', 'resolution_id', 'citizen_id'], ARRAY['ASC', 'ASC', 'ASC', 'ASC']),
            ('grievance_feedback', 'grievance_feedback_grievance_created_idx', false, ARRAY['grievance_id', 'created_at', 'id'], ARRAY['ASC', 'ASC', 'ASC']),
            ('grievance_feedback', 'grievance_feedback_citizen_created_idx', false, ARRAY['citizen_id', 'created_at', 'id'], ARRAY['ASC', 'DESC', 'DESC']),
            ('grievance_reopenings', 'grievance_reopenings_pkey', true, ARRAY['id'], ARRAY['ASC']),
            ('grievance_reopenings', 'grievance_reopenings_resolution_id_key', true, ARRAY['resolution_id'], ARRAY['ASC']),
            ('grievance_reopenings', 'grievance_reopenings_grievance_cycle_key', true, ARRAY['grievance_id', 'resolution_cycle'], ARRAY['ASC', 'ASC']),
            ('grievance_reopenings', 'grievance_reopenings_feedback_id_key', true, ARRAY['related_feedback_id'], ARRAY['ASC']),
            ('grievance_reopenings', 'grievance_reopenings_grievance_reopened_idx', false, ARRAY['grievance_id', 'reopened_at', 'id'], ARRAY['ASC', 'ASC', 'ASC']),
            ('grievance_reopenings', 'grievance_reopenings_citizen_reopened_idx', false, ARRAY['citizen_id', 'reopened_at', 'id'], ARRAY['ASC', 'DESC', 'DESC']),
            ('grievance_feedback_requests', 'grievance_feedback_requests_pkey', true, ARRAY['id'], ARRAY['ASC']),
            ('grievance_feedback_requests', 'grievance_feedback_requests_actor_grievance_action_key', true, ARRAY['actor_user_id', 'grievance_id', 'action_type', 'idempotency_key'], ARRAY['ASC', 'ASC', 'ASC', 'ASC']),
            ('grievance_feedback_requests', 'grievance_feedback_requests_grievance_created_idx', false, ARRAY['grievance_id', 'created_at', 'id'], ARRAY['ASC', 'ASC', 'ASC'])
      ) AS ei(tbl, iname, exp_unique, exp_cols, exp_dirs)
      LEFT JOIN pg_catalog.pg_class c ON c.relname = ei.tbl AND c.relnamespace = app_nsp
      LEFT JOIN pg_catalog.pg_class ic ON ic.relname = ei.iname AND ic.relnamespace = app_nsp AND ic.relkind = 'i'
      LEFT JOIN pg_catalog.pg_index idx ON idx.indexrelid = ic.oid AND idx.indrelid = c.oid
     WHERE idx.indexrelid IS NULL
        OR NOT (idx.indisvalid AND idx.indisready)
        OR idx.indisunique IS DISTINCT FROM ei.exp_unique
        OR idx.indpred IS NOT NULL
        OR ARRAY(SELECT a.attname::text FROM unnest(idx.indkey::int2[]) WITH ORDINALITY k(attnum, ord) JOIN pg_catalog.pg_attribute a ON a.attrelid = idx.indrelid AND a.attnum = k.attnum ORDER BY k.ord) IS DISTINCT FROM ei.exp_cols
        OR ARRAY(SELECT CASE WHEN (opt & 1) <> 0 THEN 'DESC' ELSE 'ASC' END FROM unnest(idx.indoption::smallint[]) WITH ORDINALITY o(opt, ord) ORDER BY o.ord) IS DISTINCT FROM ei.exp_dirs;
    IF bad_count > 0 THEN
        RAISE EXCEPTION 'Schema drift: % Phase 5C indexes failed contract validation', bad_count;
    END IF;

    -- 9.4 Semantic CHECK constraints (25 validated non-tautological constraints)
    SELECT COUNT(*)
      INTO bad_count
      FROM (
        VALUES
            ('grievance_feedback', 'grievance_feedback_cycle_check', '^\(?resolution_cycle >= 1\)?$'),
            ('grievance_feedback', 'grievance_feedback_decision_check', '^\(?decision = ANY \(ARRAY\[''CONFIRM''::text, ''DISPUTE''::text\]\)\)?$'),
            ('grievance_feedback', 'grievance_feedback_confirmation_comment_check', '^\(?\(?confirmation_comment IS NULL\)? OR \(?\(?\(?char_length\(btrim\(\(?confirmation_comment(?:\)::text|\))?\)\) >= 1\)? AND \(?char_length\(btrim\(\(?confirmation_comment(?:\)::text|\))?\)\) <= 1000\)?\)? AND \(?\(?confirmation_comment(?:\)::text|\))? = btrim\(\(?confirmation_comment(?:\)::text|\))?\)\)?\)?\)?$'),
            ('grievance_feedback', 'grievance_feedback_dispute_reason_check', '^\(?\(?dispute_reason IS NULL\)? OR \(?\(?\(?char_length\(btrim\(\(?dispute_reason(?:\)::text|\))?\)\) >= 10\)? AND \(?char_length\(btrim\(\(?dispute_reason(?:\)::text|\))?\)\) <= 2000\)?\)? AND \(?\(?dispute_reason(?:\)::text|\))? = btrim\(\(?dispute_reason(?:\)::text|\))?\)\)?\)?\)?$'),
            ('grievance_feedback', 'grievance_feedback_rating_check', '^\(?\(?satisfaction_rating IS NULL\)? OR \(?\(?satisfaction_rating >= 1\)? AND \(?satisfaction_rating <= 5\)?\)?\)?$'),
            ('grievance_feedback', 'grievance_feedback_previous_status_check', '^\(?(?:previous_status = ''RESOLVED''::text|previous_status = ANY \(ARRAY\[''RESOLVED''::text\]\))\)?$'),
            ('grievance_feedback', 'grievance_feedback_resulting_status_check', '^\(?resulting_status = ANY \(ARRAY\[''CLOSED''::text, ''REOPENED''::text\]\)\)?$'),
            ('grievance_feedback', 'grievance_feedback_resulting_version_check', '^\(?resulting_version >= 2\)?$'),
            ('grievance_feedback', 'grievance_feedback_decision_consistency_check', '^\(?\(?\(?decision = ''CONFIRM''::text\)? AND \(?resulting_status = ''CLOSED''::text\)? AND \(?dispute_reason IS NULL\)?\)? OR \(?\(?decision = ''DISPUTE''::text\)? AND \(?resulting_status = ''REOPENED''::text\)? AND \(?dispute_reason IS NOT NULL\)? AND \(?confirmation_comment IS NULL\)? AND \(?satisfaction_rating IS NULL\)?\)?\)?$'),
            ('grievance_feedback', 'grievance_feedback_created_at_finite_check', '^\(?(?:pg_catalog\.)?isfinite\(created_at\)\)?$'),
            ('grievance_reopenings', 'grievance_reopenings_cycle_check', '^\(?resolution_cycle >= 1\)?$'),
            ('grievance_reopenings', 'grievance_reopenings_source_check', '^\(?reopening_source = ANY \(ARRAY\[''RESOLUTION_DISPUTE''::text, ''CLOSED_GRIEVANCE_REOPEN''::text\]\)\)?$'),
            ('grievance_reopenings', 'grievance_reopenings_reason_check', '^\(?\(?reopen_reason IS NULL\)? OR \(?\(?\(?char_length\(btrim\(\(?reopen_reason(?:\)::text|\))?\)\) >= 10\)? AND \(?char_length\(btrim\(\(?reopen_reason(?:\)::text|\))?\)\) <= 2000\)?\)? AND \(?\(?reopen_reason(?:\)::text|\))? = btrim\(\(?reopen_reason(?:\)::text|\))?\)\)?\)?\)?$'),
            ('grievance_reopenings', 'grievance_reopenings_previous_status_check', '^\(?previous_status = ANY \(ARRAY\[''RESOLVED''::text, ''CLOSED''::text\]\)\)?$'),
            ('grievance_reopenings', 'grievance_reopenings_resulting_status_check', '^\(?(?:resulting_status = ''REOPENED''::text|resulting_status = ANY \(ARRAY\[''REOPENED''::text\]\))\)?$'),
            ('grievance_reopenings', 'grievance_reopenings_resulting_version_check', '^\(?resulting_version >= 2\)?$'),
            ('grievance_reopenings', 'grievance_reopenings_source_consistency_check', '^\(?\(?\(?reopening_source = ''RESOLUTION_DISPUTE''::text\)? AND \(?previous_status = ''RESOLVED''::text\)? AND \(?reopen_reason IS NULL\)?\)? OR \(?\(?reopening_source = ''CLOSED_GRIEVANCE_REOPEN''::text\)? AND \(?previous_status = ''CLOSED''::text\)? AND \(?reopen_reason IS NOT NULL\)?\)?\)?$'),
            ('grievance_reopenings', 'grievance_reopenings_reopened_at_finite_check', '^\(?(?:pg_catalog\.)?isfinite\(reopened_at\)\)?$'),
            ('grievance_feedback_requests', 'grievance_feedback_requests_action_type_check', '^\(?action_type = ANY \(ARRAY\[''CONFIRM_RESOLUTION''::text, ''DISPUTE_RESOLUTION''::text, ''REOPEN_CLOSED_GRIEVANCE''::text\]\)\)?$'),
            ('grievance_feedback_requests', 'grievance_feedback_requests_fingerprint_check', '^\(?request_fingerprint ~ ''\^\[0-9a-f\]\{64\}\$''::text\)?$'),
            ('grievance_feedback_requests', 'grievance_feedback_requests_previous_status_check', '^\(?previous_status = ANY \(ARRAY\[''RESOLVED''::text, ''CLOSED''::text\]\)\)?$'),
            ('grievance_feedback_requests', 'grievance_feedback_requests_resulting_status_check', '^\(?resulting_status = ANY \(ARRAY\[''CLOSED''::text, ''REOPENED''::text\]\)\)?$'),
            ('grievance_feedback_requests', 'grievance_feedback_requests_version_check', '^\(?resulting_version >= 2\)?$'),
            ('grievance_feedback_requests', 'grievance_feedback_requests_transition_consistency_check', '^\(?\(?\(?action_type = ''CONFIRM_RESOLUTION''::text\)? AND \(?previous_status = ''RESOLVED''::text\)? AND \(?resulting_status = ''CLOSED''::text\)?\)? OR \(?\(?action_type = ''DISPUTE_RESOLUTION''::text\)? AND \(?previous_status = ''RESOLVED''::text\)? AND \(?resulting_status = ''REOPENED''::text\)?\)? OR \(?\(?action_type = ''REOPEN_CLOSED_GRIEVANCE''::text\)? AND \(?previous_status = ''CLOSED''::text\)? AND \(?resulting_status = ''REOPENED''::text\)?\)?\)?$'),
            ('grievance_feedback_requests', 'grievance_feedback_requests_created_at_finite_check', '^\(?(?:pg_catalog\.)?isfinite\(created_at\)\)?$')
      ) AS ec(tbl, cname, pattern)
      LEFT JOIN pg_catalog.pg_class c ON c.relname = ec.tbl AND c.relnamespace = app_nsp
      LEFT JOIN pg_catalog.pg_constraint con ON con.conrelid = c.oid AND con.conname = ec.cname AND con.contype = 'c'
     WHERE con.oid IS NULL
        OR NOT con.convalidated
        OR regexp_replace(pg_catalog.pg_get_expr(con.conbin, con.conrelid), '\s+', ' ', 'g') ~* '(^|\W)or\s+true\M'
        OR regexp_replace(pg_catalog.pg_get_expr(con.conbin, con.conrelid), '\s+', ' ', 'g') IN ('true', '(true)')
        OR regexp_replace(pg_catalog.pg_get_expr(con.conbin, con.conrelid), '\s+', ' ', 'g') !~ ec.pattern;
    IF bad_count > 0 THEN
        RAISE EXCEPTION 'Schema drift: % Phase 5C check constraints failed semantic validation', bad_count;
    END IF;

    -- 9.5 Trigger and function security contracts (9 triggers, 4 functions)
    SELECT COUNT(*)
      INTO bad_count
      FROM (
        VALUES
            ('grievance_feedback', 'grievance_feedback_enforce_integrity', 7, 'enforce_grievance_feedback_integrity'),
            ('grievance_feedback', 'grievance_feedback_append_only_row', 27, 'prevent_grievance_feedback_history_mutation'),
            ('grievance_feedback', 'grievance_feedback_append_only_truncate', 34, 'prevent_grievance_feedback_history_mutation'),
            ('grievance_reopenings', 'grievance_reopenings_enforce_integrity', 7, 'enforce_grievance_reopening_integrity'),
            ('grievance_reopenings', 'grievance_reopenings_append_only_row', 27, 'prevent_grievance_feedback_history_mutation'),
            ('grievance_reopenings', 'grievance_reopenings_append_only_truncate', 34, 'prevent_grievance_feedback_history_mutation'),
            ('grievance_feedback_requests', 'grievance_feedback_requests_enforce_integrity', 7, 'enforce_grievance_feedback_request_integrity'),
            ('grievance_feedback_requests', 'grievance_feedback_requests_append_only_row', 27, 'prevent_grievance_feedback_history_mutation'),
            ('grievance_feedback_requests', 'grievance_feedback_requests_append_only_truncate', 34, 'prevent_grievance_feedback_history_mutation')
      ) AS trig_contract(tbl, tname, exp_tgtype, exp_fn)
      LEFT JOIN pg_catalog.pg_class AS c
        ON c.relname = trig_contract.tbl AND c.relnamespace = app_nsp
      LEFT JOIN pg_catalog.pg_trigger AS t
        ON t.tgrelid = c.oid
       AND t.tgname = trig_contract.tname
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
        RAISE EXCEPTION 'Schema drift: required Phase 5C feedback triggers failed contract validation';
    END IF;

    SELECT COUNT(*)
      INTO bad_count
      FROM pg_catalog.pg_proc p
     WHERE p.pronamespace = app_nsp
       AND p.proname IN (
           'enforce_grievance_feedback_integrity',
           'enforce_grievance_reopening_integrity',
           'enforce_grievance_feedback_request_integrity',
           'prevent_grievance_feedback_history_mutation'
       );
    IF bad_count <> 4 THEN
        RAISE EXCEPTION 'Schema drift: expected 4 Phase 5C feedback functions, found %', bad_count;
    END IF;

    FOR fn_row IN
        SELECT p.oid, p.proname, p.prosecdef, p.pronargs, p.proconfig, p.proacl,
               rt.typname AS ret_type, l.lanname
          FROM pg_catalog.pg_proc p
          JOIN pg_catalog.pg_type rt ON rt.oid = p.prorettype
          JOIN pg_catalog.pg_language l ON l.oid = p.prolang
         WHERE p.pronamespace = app_nsp
           AND p.proname IN (
               'enforce_grievance_feedback_integrity',
               'enforce_grievance_reopening_integrity',
               'enforce_grievance_feedback_request_integrity',
               'prevent_grievance_feedback_history_mutation'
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
            RAISE EXCEPTION 'Security drift on Phase 5C feedback function app.%', fn_row.proname;
        END IF;
    END LOOP;

    -- 9.6 RLS and zero client/PUBLIC grants
    IF (
        SELECT COUNT(*)
        FROM pg_catalog.pg_class c
        WHERE c.oid IN (fb_oid, reopen_oid, req_oid)
          AND c.relrowsecurity IS TRUE
    ) <> 3 THEN
        RAISE EXCEPTION 'RLS must be enabled on all Phase 5C feedback tables';
    END IF;

    IF EXISTS (
        SELECT 1 FROM pg_catalog.pg_policies
        WHERE schemaname = 'app'
          AND tablename IN ('grievance_feedback', 'grievance_reopenings', 'grievance_feedback_requests')
    ) THEN
        RAISE EXCEPTION 'Unexpected RLS policies detected on Phase 5C feedback tables';
    END IF;

    IF EXISTS (
        SELECT 1 FROM pg_catalog.pg_roles AS pr
        CROSS JOIN (
            VALUES ('app.grievance_feedback'), ('app.grievance_reopenings'), ('app.grievance_feedback_requests')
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
            VALUES ('app.grievance_feedback'), ('app.grievance_reopenings'), ('app.grievance_feedback_requests')
        ) AS tt(table_name)
        CROSS JOIN (VALUES ('SELECT'), ('INSERT'), ('UPDATE'), ('REFERENCES')) AS p(priv_name)
        WHERE pr.rolname IN ('anon', 'authenticated')
          AND pg_catalog.has_any_column_privilege(pr.rolname, tt.table_name, p.priv_name)
    ) OR EXISTS (
        SELECT 1 FROM information_schema.role_table_grants
        WHERE table_schema = 'app'
          AND table_name IN ('grievance_feedback', 'grievance_reopenings', 'grievance_feedback_requests')
          AND grantee = 'PUBLIC'
    ) OR EXISTS (
        SELECT 1 FROM information_schema.role_column_grants
        WHERE table_schema = 'app'
          AND table_name IN ('grievance_feedback', 'grievance_reopenings', 'grievance_feedback_requests')
          AND grantee = 'PUBLIC'
    ) THEN
        RAISE EXCEPTION 'Prohibited client or PUBLIC privileges detected on Phase 5C feedback tables';
    END IF;
END;
$verify$;

COMMIT;
