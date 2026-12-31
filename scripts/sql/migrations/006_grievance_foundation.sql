-- ============================================================
-- NYAY SAATHI
-- PHASE 5A — GRIEVANCE MANAGEMENT FOUNDATION
-- MIGRATION 006 (HARDENED CONTRACT)
--
-- Database: PostgreSQL 17 / Supabase PostgreSQL
-- Schema: app
--
-- Transactional and safely re-applicable only when existing objects
-- match the exact Phase 5A specification. Fails closed on missing
-- prerequisites, schema drift, weak constraints, wrong indexes,
-- residual table/column/inherited privileges, or unsafe functions.
-- Execute manually after pre-migration verification.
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
    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_namespace WHERE nspname = 'app'
    ) THEN
        RAISE EXCEPTION 'Required schema app is missing';
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_namespace WHERE nspname = 'auth'
    ) THEN
        RAISE EXCEPTION 'Required schema auth is missing';
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'anon') THEN
        RAISE EXCEPTION 'Required database role anon is missing';
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'authenticated') THEN
        RAISE EXCEPTION 'Required database role authenticated is missing';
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

    SELECT c.data_type, c.is_nullable
      INTO col_type, col_nullable
      FROM information_schema.columns AS c
     WHERE c.table_schema = 'app'
       AND c.table_name = 'profiles'
       AND c.column_name = 'id';
    IF col_type IS DISTINCT FROM 'uuid' OR col_nullable <> 'NO' THEN
        RAISE EXCEPTION 'app.profiles.id must be NOT NULL uuid';
    END IF;

    SELECT COUNT(*)
      INTO pk_count
      FROM information_schema.table_constraints tc
      JOIN information_schema.key_column_usage kc
        ON kc.constraint_name = tc.constraint_name
       AND kc.constraint_schema = tc.constraint_schema
     WHERE tc.table_schema = 'app'
       AND tc.table_name = 'profiles'
       AND tc.constraint_type = 'PRIMARY KEY'
       AND kc.column_name = 'id';
    IF pk_count <> 1 THEN
        RAISE EXCEPTION 'app.profiles.id must be the PRIMARY KEY';
    END IF;

    SELECT c.data_type, c.is_nullable
      INTO col_type, col_nullable
      FROM information_schema.columns AS c
     WHERE c.table_schema = 'app'
       AND c.table_name = 'grievance_category_master'
       AND c.column_name = 'category_id';
    IF col_type IS NULL OR col_type NOT IN ('text', 'character varying') OR col_nullable <> 'NO' THEN
        RAISE EXCEPTION 'app.grievance_category_master.category_id must be NOT NULL text-compatible';
    END IF;

    SELECT c.data_type, c.is_nullable
      INTO col_type, col_nullable
      FROM information_schema.columns AS c
     WHERE c.table_schema = 'app'
       AND c.table_name = 'department_directory'
       AND c.column_name = 'department_id';
    IF col_type IS NULL OR col_type NOT IN ('text', 'character varying') OR col_nullable <> 'NO' THEN
        RAISE EXCEPTION 'app.department_directory.department_id must be NOT NULL text-compatible';
    END IF;

    SELECT c.data_type, c.is_nullable
      INTO col_type, col_nullable
      FROM information_schema.columns AS c
     WHERE c.table_schema = 'app'
       AND c.table_name = 'talukas'
       AND c.column_name = 'name';
    IF col_type IS NULL OR col_type NOT IN ('text', 'character varying') OR col_nullable <> 'NO' THEN
        RAISE EXCEPTION 'app.talukas.name must be NOT NULL text-compatible';
    END IF;
END;
$prereq$;

-- ============================================================
-- SECTION 01B — EXISTING-OBJECT SECURITY PREFLIGHT
-- Rejects security drift BEFORE CREATE OR REPLACE FUNCTION,
-- ENABLE ROW LEVEL SECURITY, or REVOKE statements can overwrite it.
-- Genuine absent objects (fresh install) pass cleanly to Sections 02-07.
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

    -- 1B.1 Existing grievance functions must not have unsafe search_path, SECURITY DEFINER, or exposed EXECUTE
    FOR fn_spec IN
        SELECT * FROM (
            VALUES
                ('set_grievance_updated_at', '', 0, 'trigger', NULL, false),
                ('protect_grievance_immutability', '', 0, 'trigger', NULL, false),
                ('prevent_grievance_event_mutation', '', 0, 'trigger', NULL, false),
                ('is_valid_grievance_event_metadata', 'text, jsonb', 2, 'bool', 'i', false)
        ) AS expected_fn(fn_name, arg_types, exp_nargs, exp_ret, exp_volatile, exp_secdef)
    LOOP
        SELECT p.oid,
               p.prosecdef,
               p.pronargs,
               p.provolatile,
               p.proconfig,
               p.proacl,
               rt.typname AS ret_type,
               l.lanname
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
               OR (fn_spec.exp_volatile IS NOT NULL AND existing_fn.provolatile IS DISTINCT FROM fn_spec.exp_volatile)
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

    -- 1B.2 Existing grievance tables must retain RLS, zero policies, and zero direct/inherited/PUBLIC grants
    FOR tbl_spec IN
        SELECT * FROM (
            VALUES
                ('grievances', 'app.grievances'),
                ('grievance_events', 'app.grievance_events')
        ) AS expected_tbl(rel_name, qual_name)
    LOOP
        SELECT c.oid,
               c.relkind,
               c.relrowsecurity,
               c.relacl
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
                SELECT 1
                FROM pg_catalog.pg_policies AS pol
                WHERE pol.schemaname = 'app'
                  AND pol.tablename = tbl_spec.rel_name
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
                SELECT 1
                FROM information_schema.role_table_grants AS rtg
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
              CROSS JOIN (
                  VALUES ('SELECT'), ('INSERT'), ('UPDATE'), ('REFERENCES')
              ) AS priv(priv_name)
             WHERE pr.rolname IN ('anon', 'authenticated')
               AND pg_catalog.has_any_column_privilege(pr.rolname, existing_tbl.oid, priv.priv_name);
            IF exposed_detail IS NOT NULL THEN
                RAISE EXCEPTION 'Security drift: existing table % exposes column privileges (%) to client roles',
                    tbl_spec.qual_name, exposed_detail;
            END IF;

            IF EXISTS (
                SELECT 1
                FROM pg_catalog.pg_attribute AS a
                WHERE a.attrelid = existing_tbl.oid
                  AND a.attnum > 0
                  AND NOT a.attisdropped
                  AND a.attacl IS NOT NULL
                  AND EXISTS (
                      SELECT 1 FROM pg_catalog.aclexplode(a.attacl) AS ax
                      WHERE ax.grantee = 0
                  )
            ) OR EXISTS (
                SELECT 1
                FROM information_schema.role_column_grants AS rcg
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
-- SECTION 02 — AUDIT EVENT METADATA VALIDATOR FUNCTION
-- ============================================================

CREATE OR REPLACE FUNCTION app.is_valid_grievance_event_metadata(
    p_event_type text,
    p_metadata jsonb
)
RETURNS boolean
LANGUAGE plpgsql
IMMUTABLE
SECURITY INVOKER
SET search_path = ''
AS $$
DECLARE
    entry record;
    val_text text;
BEGIN
    IF p_event_type IS NULL OR p_metadata IS NULL THEN
        RETURN false;
    END IF;

    IF pg_catalog.jsonb_typeof(p_metadata) <> 'object' THEN
        RETURN false;
    END IF;

    -- Empty object is always permitted for supported lifecycle event types
    IF p_metadata = '{}'::jsonb THEN
        RETURN p_event_type IN (
            'SUBMITTED', 'ROUTED', 'ASSIGNED', 'IN_PROGRESS', 'RESOLVED', 'CLOSED', 'REOPENED'
        );
    END IF;

    IF p_event_type NOT IN ('SUBMITTED', 'ROUTED', 'ASSIGNED', 'IN_PROGRESS', 'RESOLVED', 'CLOSED', 'REOPENED') THEN
        RETURN false;
    END IF;

    FOR entry IN
        SELECT key, value
        FROM pg_catalog.jsonb_each(p_metadata)
    LOOP
        -- Reject nested objects, arrays, and JSON null unconditionally
        IF pg_catalog.jsonb_typeof(entry.value) NOT IN ('string', 'number', 'boolean') THEN
            RETURN false;
        END IF;

        IF p_event_type IN ('ASSIGNED', 'IN_PROGRESS', 'RESOLVED', 'CLOSED', 'REOPENED') THEN
            IF entry.key <> 'department_id' OR pg_catalog.jsonb_typeof(entry.value) <> 'string' THEN
                RETURN false;
            END IF;
            val_text := entry.value #>> '{}';
            IF val_text !~ '^[A-Za-z0-9_-]{1,32}$' THEN
                RETURN false;
            END IF;
        ELSIF p_event_type = 'ROUTED' THEN
            IF entry.key IN ('category_id', 'department_id') THEN
                IF pg_catalog.jsonb_typeof(entry.value) <> 'string' THEN
                    RETURN false;
                END IF;
                val_text := entry.value #>> '{}';
                IF val_text !~ '^[A-Za-z0-9_-]{1,32}$' THEN
                    RETURN false;
                END IF;
            ELSIF entry.key = 'priority' THEN
                IF pg_catalog.jsonb_typeof(entry.value) <> 'string'
                   OR (entry.value #>> '{}') NOT IN ('LOW', 'MEDIUM', 'HIGH', 'CRITICAL') THEN
                    RETURN false;
                END IF;
            ELSIF entry.key = 'sla_days' THEN
                IF pg_catalog.jsonb_typeof(entry.value) <> 'number'
                   OR (entry.value #>> '{}') !~ '^[1-9][0-9]{0,3}$' THEN
                    RETURN false;
                END IF;
            ELSE
                RETURN false;
            END IF;
        ELSIF p_event_type = 'SUBMITTED' THEN
            IF entry.key IN ('category_id', 'department_id') THEN
                IF pg_catalog.jsonb_typeof(entry.value) <> 'string' THEN
                    RETURN false;
                END IF;
                val_text := entry.value #>> '{}';
                IF val_text !~ '^[A-Za-z0-9_-]{1,32}$' THEN
                    RETURN false;
                END IF;
            ELSIF entry.key = 'priority' THEN
                IF pg_catalog.jsonb_typeof(entry.value) <> 'string'
                   OR (entry.value #>> '{}') NOT IN ('LOW', 'MEDIUM', 'HIGH', 'CRITICAL') THEN
                    RETURN false;
                END IF;
            ELSIF entry.key = 'sla_days' THEN
                IF pg_catalog.jsonb_typeof(entry.value) <> 'number'
                   OR (entry.value #>> '{}') !~ '^[1-9][0-9]{0,3}$' THEN
                    RETURN false;
                END IF;
            ELSIF entry.key = 'submission_channel' THEN
                IF pg_catalog.jsonb_typeof(entry.value) <> 'string'
                   OR (entry.value #>> '{}') NOT IN ('WEB') THEN
                    RETURN false;
                END IF;
            ELSIF entry.key IN ('is_sensitive', 'identity_hiding') THEN
                IF pg_catalog.jsonb_typeof(entry.value) <> 'boolean' THEN
                    RETURN false;
                END IF;
            ELSE
                RETURN false;
            END IF;
        END IF;
    END LOOP;

    RETURN true;
END;
$$;

REVOKE EXECUTE ON FUNCTION app.is_valid_grievance_event_metadata(text, jsonb) FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION app.is_valid_grievance_event_metadata(text, jsonb) FROM anon;
REVOKE EXECUTE ON FUNCTION app.is_valid_grievance_event_metadata(text, jsonb) FROM authenticated;

-- ============================================================
-- SECTION 03 — OPERATIONAL GRIEVANCES TABLE
-- ============================================================

CREATE TABLE IF NOT EXISTS app.grievances (
    id uuid PRIMARY KEY DEFAULT pg_catalog.gen_random_uuid(),
    tracking_number text NOT NULL,
    citizen_id uuid NOT NULL,
    title varchar(200) NOT NULL,
    description text NOT NULL,
    original_language text NOT NULL,
    category_id text NOT NULL,
    department_id text NOT NULL,
    taluka_name text NOT NULL,
    location_description varchar(500),
    status text NOT NULL DEFAULT 'SUBMITTED',
    priority text NOT NULL,
    sla_days integer NOT NULL,
    sla_due_at timestamptz NOT NULL,
    is_sensitive boolean NOT NULL,
    identity_hiding boolean NOT NULL,
    auto_resolution_allowed boolean NOT NULL,
    submission_channel text NOT NULL DEFAULT 'WEB',
    idempotency_key uuid,
    request_fingerprint text,
    submitted_at timestamptz NOT NULL DEFAULT pg_catalog.now(),
    created_at timestamptz NOT NULL DEFAULT pg_catalog.now(),
    updated_at timestamptz NOT NULL DEFAULT pg_catalog.now(),
    version integer NOT NULL DEFAULT 1,
    CONSTRAINT grievances_citizen_id_fkey
        FOREIGN KEY (citizen_id)
        REFERENCES app.profiles(id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT grievances_category_id_fkey
        FOREIGN KEY (category_id)
        REFERENCES app.grievance_category_master(category_id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT grievances_department_id_fkey
        FOREIGN KEY (department_id)
        REFERENCES app.department_directory(department_id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT grievances_taluka_name_fkey
        FOREIGN KEY (taluka_name)
        REFERENCES app.talukas(name)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT grievances_tracking_number_key
        UNIQUE (tracking_number),
    CONSTRAINT grievances_citizen_idempotency_key
        UNIQUE (citizen_id, idempotency_key),
    CONSTRAINT grievances_tracking_number_format_check
        CHECK (tracking_number ~ '^NYAY-[0-9]{4}-[A-Z0-9]{12}$'),
    CONSTRAINT grievances_title_check
        CHECK (
            char_length(btrim(title)) BETWEEN 5 AND 200
            AND title = btrim(title)
        ),
    CONSTRAINT grievances_description_check
        CHECK (
            char_length(btrim(description)) BETWEEN 10 AND 5000
            AND description = btrim(description)
        ),
    CONSTRAINT grievances_original_language_check
        CHECK (original_language IN ('mr', 'hi', 'en')),
    CONSTRAINT grievances_location_description_check
        CHECK (
            location_description IS NULL
            OR (
                char_length(btrim(location_description)) BETWEEN 1 AND 500
                AND location_description = btrim(location_description)
            )
        ),
    CONSTRAINT grievances_status_check
        CHECK (
            status IN ('SUBMITTED', 'ASSIGNED', 'IN_PROGRESS', 'RESOLVED', 'CLOSED', 'REOPENED')
        ),
    CONSTRAINT grievances_priority_check
        CHECK (priority IN ('LOW', 'MEDIUM', 'HIGH', 'CRITICAL')),
    CONSTRAINT grievances_sla_days_check
        CHECK (sla_days > 0),
    CONSTRAINT grievances_sla_due_exact_check
        CHECK (
            pg_catalog.isfinite(submitted_at)
            AND pg_catalog.isfinite(sla_due_at)
            AND sla_days > 0
            AND sla_due_at = submitted_at + (sla_days * interval '24 hours')
        ),
    CONSTRAINT grievances_sensitive_auto_resolution_check
        CHECK (NOT ((is_sensitive OR identity_hiding) AND auto_resolution_allowed)),
    CONSTRAINT grievances_submission_channel_check
        CHECK (submission_channel IN ('WEB')),
    CONSTRAINT grievances_idempotency_pair_check
        CHECK (
            (idempotency_key IS NULL) = (request_fingerprint IS NULL)
            AND (
                request_fingerprint IS NULL
                OR request_fingerprint ~ '^[0-9a-f]{64}$'
            )
        ),
    CONSTRAINT grievances_version_check
        CHECK (version >= 1)
);

-- ============================================================
-- SECTION 04 — APPEND-ONLY GRIEVANCE EVENTS TABLE
-- ============================================================

CREATE TABLE IF NOT EXISTS app.grievance_events (
    id uuid PRIMARY KEY DEFAULT pg_catalog.gen_random_uuid(),
    grievance_id uuid NOT NULL,
    event_type text NOT NULL,
    previous_status text,
    new_status text NOT NULL,
    actor_type text NOT NULL,
    actor_user_id uuid,
    occurred_at timestamptz NOT NULL DEFAULT pg_catalog.now(),
    event_sequence integer NOT NULL,
    citizen_visible boolean NOT NULL DEFAULT false,
    metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    CONSTRAINT grievance_events_grievance_id_fkey
        FOREIGN KEY (grievance_id)
        REFERENCES app.grievances(id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT grievance_events_actor_user_id_fkey
        FOREIGN KEY (actor_user_id)
        REFERENCES app.profiles(id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT grievance_events_grievance_sequence_key
        UNIQUE (grievance_id, event_sequence),
    CONSTRAINT grievance_events_event_type_check
        CHECK (
            event_type IN (
                'SUBMITTED',
                'ROUTED',
                'ASSIGNED',
                'IN_PROGRESS',
                'RESOLVED',
                'CLOSED',
                'REOPENED'
            )
        ),
    CONSTRAINT grievance_events_previous_status_check
        CHECK (
            previous_status IS NULL
            OR previous_status IN (
                'SUBMITTED',
                'ASSIGNED',
                'IN_PROGRESS',
                'RESOLVED',
                'CLOSED',
                'REOPENED'
            )
        ),
    CONSTRAINT grievance_events_new_status_check
        CHECK (
            new_status IN (
                'SUBMITTED',
                'ASSIGNED',
                'IN_PROGRESS',
                'RESOLVED',
                'CLOSED',
                'REOPENED'
            )
        ),
    CONSTRAINT grievance_events_actor_type_check
        CHECK (actor_type IN ('CITIZEN', 'STAFF', 'ADMIN', 'SYSTEM')),
    CONSTRAINT grievance_events_sequence_check
        CHECK (event_sequence >= 1),
    CONSTRAINT grievance_events_metadata_object_check
        CHECK (pg_catalog.jsonb_typeof(metadata) = 'object'),
    CONSTRAINT grievance_events_metadata_contract_check
        CHECK (app.is_valid_grievance_event_metadata(event_type, metadata))
);

-- ============================================================
-- SECTION 05 — QUERY INDEXES
-- ============================================================

CREATE INDEX IF NOT EXISTS grievances_citizen_submitted_idx
    ON app.grievances (citizen_id, submitted_at DESC, id DESC);

CREATE INDEX IF NOT EXISTS grievances_department_status_submitted_idx
    ON app.grievances (department_id, status, submitted_at DESC, id DESC);

CREATE INDEX IF NOT EXISTS grievances_department_sla_due_idx
    ON app.grievances (department_id, sla_due_at ASC, id ASC)
    WHERE status NOT IN ('RESOLVED', 'CLOSED');

CREATE INDEX IF NOT EXISTS grievance_events_citizen_timeline_idx
    ON app.grievance_events (grievance_id, event_sequence ASC)
    WHERE citizen_visible IS TRUE;

-- ============================================================
-- SECTION 06 — TRIGGERS AND IMMUTABILITY GUARDS
-- ============================================================

CREATE OR REPLACE FUNCTION app.set_grievance_updated_at()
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

REVOKE EXECUTE ON FUNCTION app.set_grievance_updated_at() FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION app.set_grievance_updated_at() FROM anon;
REVOKE EXECUTE ON FUNCTION app.set_grievance_updated_at() FROM authenticated;

CREATE OR REPLACE FUNCTION app.protect_grievance_immutability()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = ''
AS $$
BEGIN
    IF NEW.id IS DISTINCT FROM OLD.id THEN
        RAISE EXCEPTION 'grievances.id is immutable';
    END IF;
    IF NEW.tracking_number IS DISTINCT FROM OLD.tracking_number THEN
        RAISE EXCEPTION 'grievances.tracking_number is immutable';
    END IF;
    IF NEW.citizen_id IS DISTINCT FROM OLD.citizen_id THEN
        RAISE EXCEPTION 'grievances.citizen_id is immutable';
    END IF;
    IF NEW.title IS DISTINCT FROM OLD.title THEN
        RAISE EXCEPTION 'grievances.title is immutable';
    END IF;
    IF NEW.description IS DISTINCT FROM OLD.description THEN
        RAISE EXCEPTION 'grievances.description is immutable';
    END IF;
    IF NEW.original_language IS DISTINCT FROM OLD.original_language THEN
        RAISE EXCEPTION 'grievances.original_language is immutable';
    END IF;
    IF NEW.location_description IS DISTINCT FROM OLD.location_description THEN
        RAISE EXCEPTION 'grievances.location_description is immutable';
    END IF;
    IF NEW.category_id IS DISTINCT FROM OLD.category_id THEN
        RAISE EXCEPTION 'grievances.category_id original snapshot is immutable';
    END IF;
    IF NEW.sla_days IS DISTINCT FROM OLD.sla_days THEN
        RAISE EXCEPTION 'grievances.sla_days original snapshot is immutable';
    END IF;
    IF NEW.sla_due_at IS DISTINCT FROM OLD.sla_due_at THEN
        RAISE EXCEPTION 'grievances.sla_due_at original deadline is immutable';
    END IF;
    IF NEW.is_sensitive IS DISTINCT FROM OLD.is_sensitive THEN
        RAISE EXCEPTION 'grievances.is_sensitive privacy snapshot is immutable';
    END IF;
    IF NEW.identity_hiding IS DISTINCT FROM OLD.identity_hiding THEN
        RAISE EXCEPTION 'grievances.identity_hiding privacy snapshot is immutable';
    END IF;
    IF NEW.auto_resolution_allowed IS DISTINCT FROM OLD.auto_resolution_allowed THEN
        RAISE EXCEPTION 'grievances.auto_resolution_allowed privacy snapshot is immutable';
    END IF;
    IF NEW.submission_channel IS DISTINCT FROM OLD.submission_channel THEN
        RAISE EXCEPTION 'grievances.submission_channel is immutable';
    END IF;
    IF NEW.submitted_at IS DISTINCT FROM OLD.submitted_at THEN
        RAISE EXCEPTION 'grievances.submitted_at is immutable';
    END IF;
    IF NEW.created_at IS DISTINCT FROM OLD.created_at THEN
        RAISE EXCEPTION 'grievances.created_at is immutable';
    END IF;
    IF NEW.idempotency_key IS DISTINCT FROM OLD.idempotency_key THEN
        RAISE EXCEPTION 'grievances.idempotency_key is immutable';
    END IF;
    IF NEW.request_fingerprint IS DISTINCT FROM OLD.request_fingerprint THEN
        RAISE EXCEPTION 'grievances.request_fingerprint is immutable';
    END IF;
    RETURN NEW;
END;
$$;

REVOKE EXECUTE ON FUNCTION app.protect_grievance_immutability() FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION app.protect_grievance_immutability() FROM anon;
REVOKE EXECUTE ON FUNCTION app.protect_grievance_immutability() FROM authenticated;

CREATE OR REPLACE FUNCTION app.prevent_grievance_event_mutation()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = ''
AS $$
BEGIN
    IF pg_catalog.current_setting('app.allow_event_maintenance', true) IS DISTINCT FROM 'true' THEN
        RAISE EXCEPTION 'app.grievance_events is append-only; UPDATE, DELETE, and TRUNCATE are blocked';
    END IF;
    IF TG_OP = 'DELETE' THEN
        RETURN OLD;
    END IF;
    RETURN NEW;
END;
$$;

REVOKE EXECUTE ON FUNCTION app.prevent_grievance_event_mutation() FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION app.prevent_grievance_event_mutation() FROM anon;
REVOKE EXECUTE ON FUNCTION app.prevent_grievance_event_mutation() FROM authenticated;

DO $triggers$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_trigger t
        WHERE t.tgrelid = 'app.grievances'::regclass
          AND NOT t.tgisinternal
          AND t.tgname = 'grievances_set_updated_at'
    ) THEN
        CREATE TRIGGER grievances_set_updated_at
        BEFORE UPDATE ON app.grievances
        FOR EACH ROW
        EXECUTE FUNCTION app.set_grievance_updated_at();
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_trigger t
        WHERE t.tgrelid = 'app.grievances'::regclass
          AND NOT t.tgisinternal
          AND t.tgname = 'grievances_protect_immutable_fields'
    ) THEN
        CREATE TRIGGER grievances_protect_immutable_fields
        BEFORE UPDATE ON app.grievances
        FOR EACH ROW
        EXECUTE FUNCTION app.protect_grievance_immutability();
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_trigger t
        WHERE t.tgrelid = 'app.grievance_events'::regclass
          AND NOT t.tgisinternal
          AND t.tgname = 'grievance_events_append_only_row_guard'
    ) THEN
        CREATE TRIGGER grievance_events_append_only_row_guard
        BEFORE UPDATE OR DELETE ON app.grievance_events
        FOR EACH ROW
        EXECUTE FUNCTION app.prevent_grievance_event_mutation();
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_trigger t
        WHERE t.tgrelid = 'app.grievance_events'::regclass
          AND NOT t.tgisinternal
          AND t.tgname = 'grievance_events_append_only_truncate_guard'
    ) THEN
        CREATE TRIGGER grievance_events_append_only_truncate_guard
        BEFORE TRUNCATE ON app.grievance_events
        FOR EACH STATEMENT
        EXECUTE FUNCTION app.prevent_grievance_event_mutation();
    END IF;
END;
$triggers$;

-- ============================================================
-- SECTION 07 — ROW LEVEL SECURITY AND PRIVILEGES
-- ============================================================

ALTER TABLE app.grievances ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.grievance_events ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON TABLE app.grievances FROM PUBLIC;
REVOKE ALL ON TABLE app.grievance_events FROM PUBLIC;
REVOKE ALL ON TABLE app.grievances FROM anon;
REVOKE ALL ON TABLE app.grievance_events FROM anon;
REVOKE ALL ON TABLE app.grievances FROM authenticated;
REVOKE ALL ON TABLE app.grievance_events FROM authenticated;

-- ============================================================
-- SECTION 08 — STRICT POST-MIGRATION CATALOG & PRIVILEGE ASSERTIONS
-- ============================================================

DO $verify$
DECLARE
    app_nsp oid;
    grievances_oid oid;
    events_oid oid;
    bad_count integer;
    req record;
    actual_expr text;
    actual_cols text[];
    actual_dirs text[];
    actual_pred text;
    actual_col_type text;
    actual_not_null boolean;
    actual_generated text;
    fn_row record;
BEGIN
    SELECT oid INTO app_nsp FROM pg_catalog.pg_namespace WHERE nspname = 'app';

    SELECT c.oid INTO grievances_oid
      FROM pg_catalog.pg_class AS c
     WHERE c.relnamespace = app_nsp AND c.relname = 'grievances' AND c.relkind = 'r';
    IF grievances_oid IS NULL THEN
        RAISE EXCEPTION 'Schema drift: app.grievances missing or not an ordinary table';
    END IF;

    SELECT c.oid INTO events_oid
      FROM pg_catalog.pg_class AS c
     WHERE c.relnamespace = app_nsp AND c.relname = 'grievance_events' AND c.relkind = 'r';
    IF events_oid IS NULL THEN
        RAISE EXCEPTION 'Schema drift: app.grievance_events missing or not an ordinary table';
    END IF;

    -- 8.1 Exact column contract validation (type, length, nullability, generated, default)
    FOR req IN
        SELECT * FROM (
            VALUES
                (grievances_oid, 'app.grievances', 'id', 'uuid', true, 'gen_random_uuid'),
                (grievances_oid, 'app.grievances', 'tracking_number', 'text', true, NULL),
                (grievances_oid, 'app.grievances', 'citizen_id', 'uuid', true, NULL),
                (grievances_oid, 'app.grievances', 'title', 'character varying(200)', true, NULL),
                (grievances_oid, 'app.grievances', 'description', 'text', true, NULL),
                (grievances_oid, 'app.grievances', 'original_language', 'text', true, NULL),
                (grievances_oid, 'app.grievances', 'category_id', 'text', true, NULL),
                (grievances_oid, 'app.grievances', 'department_id', 'text', true, NULL),
                (grievances_oid, 'app.grievances', 'taluka_name', 'text', true, NULL),
                (grievances_oid, 'app.grievances', 'location_description', 'character varying(500)', false, NULL),
                (grievances_oid, 'app.grievances', 'status', 'text', true, 'submitted_default'),
                (grievances_oid, 'app.grievances', 'priority', 'text', true, NULL),
                (grievances_oid, 'app.grievances', 'sla_days', 'integer', true, NULL),
                (grievances_oid, 'app.grievances', 'sla_due_at', 'timestamp with time zone', true, NULL),
                (grievances_oid, 'app.grievances', 'is_sensitive', 'boolean', true, NULL),
                (grievances_oid, 'app.grievances', 'identity_hiding', 'boolean', true, NULL),
                (grievances_oid, 'app.grievances', 'auto_resolution_allowed', 'boolean', true, NULL),
                (grievances_oid, 'app.grievances', 'submission_channel', 'text', true, 'web_default'),
                (grievances_oid, 'app.grievances', 'idempotency_key', 'uuid', false, NULL),
                (grievances_oid, 'app.grievances', 'request_fingerprint', 'text', false, NULL),
                (grievances_oid, 'app.grievances', 'submitted_at', 'timestamp with time zone', true, 'now_default'),
                (grievances_oid, 'app.grievances', 'created_at', 'timestamp with time zone', true, 'now_default'),
                (grievances_oid, 'app.grievances', 'updated_at', 'timestamp with time zone', true, 'now_default'),
                (grievances_oid, 'app.grievances', 'version', 'integer', true, 'one_default'),
                (events_oid, 'app.grievance_events', 'id', 'uuid', true, 'gen_random_uuid'),
                (events_oid, 'app.grievance_events', 'grievance_id', 'uuid', true, NULL),
                (events_oid, 'app.grievance_events', 'event_type', 'text', true, NULL),
                (events_oid, 'app.grievance_events', 'previous_status', 'text', false, NULL),
                (events_oid, 'app.grievance_events', 'new_status', 'text', true, NULL),
                (events_oid, 'app.grievance_events', 'actor_type', 'text', true, NULL),
                (events_oid, 'app.grievance_events', 'actor_user_id', 'uuid', false, NULL),
                (events_oid, 'app.grievance_events', 'occurred_at', 'timestamp with time zone', true, 'now_default'),
                (events_oid, 'app.grievance_events', 'event_sequence', 'integer', true, NULL),
                (events_oid, 'app.grievance_events', 'citizen_visible', 'boolean', true, 'false_default'),
                (events_oid, 'app.grievance_events', 'metadata', 'jsonb', true, 'empty_jsonb_default')
        ) AS t(rel_oid, rel_label, col_name, expected_type, expected_notnull, expected_default_kind)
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
         WHERE a.attrelid = req.rel_oid
           AND a.attname = req.col_name
           AND NOT a.attisdropped;

        IF actual_col_type IS DISTINCT FROM req.expected_type
           OR actual_not_null IS DISTINCT FROM req.expected_notnull
           OR coalesce(actual_generated, '') <> '' THEN
            RAISE EXCEPTION 'Schema drift on %.%: expected type=% notnull=%, got type=% notnull=% generated=%',
                req.rel_label, req.col_name, req.expected_type, req.expected_notnull, actual_col_type, actual_not_null, coalesce(actual_generated, '');
        END IF;

        IF req.expected_default_kind IS NULL AND actual_expr IS NOT NULL THEN
            RAISE EXCEPTION 'Schema drift: unexpected default expression on %.%', req.rel_label, req.col_name;
        ELSIF req.expected_default_kind = 'gen_random_uuid'
           AND coalesce(actual_expr, '') NOT IN ('gen_random_uuid()', 'pg_catalog.gen_random_uuid()') THEN
            RAISE EXCEPTION 'Schema drift: invalid UUID default on %.%', req.rel_label, req.col_name;
        ELSIF req.expected_default_kind = 'now_default'
           AND coalesce(actual_expr, '') NOT IN ('now()', 'pg_catalog.now()') THEN
            RAISE EXCEPTION 'Schema drift: invalid timestamp default on %.%', req.rel_label, req.col_name;
        ELSIF req.expected_default_kind = 'submitted_default'
           AND replace(coalesce(actual_expr, ''), '::text', '') <> '''SUBMITTED''' THEN
            RAISE EXCEPTION 'Schema drift: invalid status default on %.%', req.rel_label, req.col_name;
        ELSIF req.expected_default_kind = 'web_default'
           AND replace(coalesce(actual_expr, ''), '::text', '') <> '''WEB''' THEN
            RAISE EXCEPTION 'Schema drift: invalid channel default on %.%', req.rel_label, req.col_name;
        ELSIF req.expected_default_kind = 'one_default'
           AND coalesce(actual_expr, '') <> '1' THEN
            RAISE EXCEPTION 'Schema drift: invalid version default on %.%', req.rel_label, req.col_name;
        ELSIF req.expected_default_kind = 'false_default'
           AND coalesce(actual_expr, '') <> 'false' THEN
            RAISE EXCEPTION 'Schema drift: invalid citizen_visible default on %.%', req.rel_label, req.col_name;
        ELSIF req.expected_default_kind = 'empty_jsonb_default'
           AND replace(coalesce(actual_expr, ''), ' ', '') NOT IN ('''{}''::jsonb', '''{}''') THEN
            RAISE EXCEPTION 'Schema drift: invalid metadata default on %.%', req.rel_label, req.col_name;
        END IF;
    END LOOP;

    -- 8.2 Primary keys verified by conkey columns
    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_constraint con
        WHERE con.conrelid = grievances_oid AND con.contype = 'p' AND con.convalidated IS TRUE
          AND ARRAY(SELECT a.attname::text FROM unnest(con.conkey) WITH ORDINALITY k(attnum, ord)
                    JOIN pg_catalog.pg_attribute a ON a.attrelid = con.conrelid AND a.attnum = k.attnum
                    ORDER BY k.ord) = ARRAY['id']
    ) OR NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_constraint con
        WHERE con.conrelid = events_oid AND con.contype = 'p' AND con.convalidated IS TRUE
          AND ARRAY(SELECT a.attname::text FROM unnest(con.conkey) WITH ORDINALITY k(attnum, ord)
                    JOIN pg_catalog.pg_attribute a ON a.attrelid = con.conrelid AND a.attnum = k.attnum
                    ORDER BY k.ord) = ARRAY['id']
    ) THEN
        RAISE EXCEPTION 'Schema drift: invalid primary key column mapping';
    END IF;

    -- 8.3 Foreign keys verified by conkey, confrelid, confkey, delete/update action, validated, non-deferrable
    FOR req IN
        SELECT * FROM (
            VALUES
                (grievances_oid, 'grievances_citizen_id_fkey', ARRAY['citizen_id'], 'app.profiles', ARRAY['id']),
                (grievances_oid, 'grievances_category_id_fkey', ARRAY['category_id'], 'app.grievance_category_master', ARRAY['category_id']),
                (grievances_oid, 'grievances_department_id_fkey', ARRAY['department_id'], 'app.department_directory', ARRAY['department_id']),
                (grievances_oid, 'grievances_taluka_name_fkey', ARRAY['taluka_name'], 'app.talukas', ARRAY['name']),
                (events_oid, 'grievance_events_grievance_id_fkey', ARRAY['grievance_id'], 'app.grievances', ARRAY['id']),
                (events_oid, 'grievance_events_actor_user_id_fkey', ARRAY['actor_user_id'], 'app.profiles', ARRAY['id'])
        ) AS t(rel_oid, fk_name, src_cols, target_rel, dst_cols)
    LOOP
        IF NOT EXISTS (
            SELECT 1
            FROM pg_catalog.pg_constraint AS con
            WHERE con.conrelid = req.rel_oid
              AND con.conname = req.fk_name
              AND con.contype = 'f'
              AND con.convalidated IS TRUE
              AND NOT con.condeferrable
              AND con.confdeltype = 'r'
              AND con.confupdtype = 'a'
              AND con.confrelid = pg_catalog.to_regclass(req.target_rel)
              AND ARRAY(
                  SELECT a.attname::text FROM unnest(con.conkey) WITH ORDINALITY k(attnum, ord)
                  JOIN pg_catalog.pg_attribute a ON a.attrelid = con.conrelid AND a.attnum = k.attnum
                  ORDER BY k.ord
              ) = req.src_cols
              AND ARRAY(
                  SELECT a.attname::text FROM unnest(con.confkey) WITH ORDINALITY k(attnum, ord)
                  JOIN pg_catalog.pg_attribute a ON a.attrelid = con.confrelid AND a.attnum = k.attnum
                  ORDER BY k.ord
              ) = req.dst_cols
        ) THEN
            RAISE EXCEPTION 'Schema drift: foreign key % failed exact column/target/restrict check', req.fk_name;
        END IF;
    END LOOP;

    -- 8.4 Unique constraints verified by conkey columns
    FOR req IN
        SELECT * FROM (
            VALUES
                (grievances_oid, 'grievances_tracking_number_key', ARRAY['tracking_number']),
                (grievances_oid, 'grievances_citizen_idempotency_key', ARRAY['citizen_id', 'idempotency_key']),
                (events_oid, 'grievance_events_grievance_sequence_key', ARRAY['grievance_id', 'event_sequence'])
        ) AS t(rel_oid, uq_name, uq_cols)
    LOOP
        IF NOT EXISTS (
            SELECT 1
            FROM pg_catalog.pg_constraint AS con
            WHERE con.conrelid = req.rel_oid
              AND con.conname = req.uq_name
              AND con.contype = 'u'
              AND con.convalidated IS TRUE
              AND ARRAY(
                  SELECT a.attname::text FROM unnest(con.conkey) WITH ORDINALITY k(attnum, ord)
                  JOIN pg_catalog.pg_attribute a ON a.attrelid = con.conrelid AND a.attnum = k.attnum
                  ORDER BY k.ord
              ) = req.uq_cols
        ) THEN
            RAISE EXCEPTION 'Schema drift: unique constraint % failed column check', req.uq_name;
        END IF;
    END LOOP;

    -- 8.5 Semantic CHECK constraint verification (no CHECK (true), OR TRUE, or extra enum values)
    FOR req IN
        SELECT * FROM (
            VALUES
                (grievances_oid, 'grievances_tracking_number_format_check', '^\(?tracking_number ~ ''\^NYAY-\[0-9\]\{4\}-\[A-Z0-9\]\{12\}\$''::text\)?$'),
                (grievances_oid, 'grievances_original_language_check', '^\(?original_language = ANY \(ARRAY\[''mr''::text, ''hi''::text, ''en''::text\]\)\)?$'),
                (grievances_oid, 'grievances_status_check', '^\(?status = ANY \(ARRAY\[''SUBMITTED''::text, ''ASSIGNED''::text, ''IN_PROGRESS''::text, ''RESOLVED''::text, ''CLOSED''::text, ''REOPENED''::text\]\)\)?$'),
                (grievances_oid, 'grievances_priority_check', '^\(?priority = ANY \(ARRAY\[''LOW''::text, ''MEDIUM''::text, ''HIGH''::text, ''CRITICAL''::text\]\)\)?$'),
                (grievances_oid, 'grievances_sla_days_check', '^\(?sla_days > 0\)?$'),
                (grievances_oid, 'grievances_sla_due_exact_check', '^\(?(?:pg_catalog\.)?isfinite\(submitted_at\) AND (?:pg_catalog\.)?isfinite\(sla_due_at\) AND \(?sla_days > 0\)? AND \(?sla_due_at = \(submitted_at \+ \(\(sla_days\)::double precision \* ''24:00:00''::interval\)\)\)?\)?$'),
                (grievances_oid, 'grievances_sensitive_auto_resolution_check', '^\(?NOT \(\(is_sensitive OR identity_hiding\) AND auto_resolution_allowed\)\)?$'),
                (grievances_oid, 'grievances_submission_channel_check', '^\(?(?:submission_channel = ''WEB''::text|submission_channel = ANY \(ARRAY\[''WEB''::text\]\))\)?$'),
                (grievances_oid, 'grievances_idempotency_pair_check', '^\(?\(?\(?idempotency_key IS NULL\)? = \(?request_fingerprint IS NULL\)?\)? AND \(?\(?request_fingerprint IS NULL\)? OR \(?request_fingerprint ~ ''\^\[0-9a-f\]\{64\}\$''::text\)?\)?\)?$'),
                (grievances_oid, 'grievances_version_check', '^\(?version >= 1\)?$'),
                (events_oid, 'grievance_events_event_type_check', '^\(?event_type = ANY \(ARRAY\[''SUBMITTED''::text, ''ROUTED''::text, ''ASSIGNED''::text, ''IN_PROGRESS''::text, ''RESOLVED''::text, ''CLOSED''::text, ''REOPENED''::text\]\)\)?$'),
                (events_oid, 'grievance_events_previous_status_check', '^\(?\(?previous_status IS NULL\)? OR \(?previous_status = ANY \(ARRAY\[''SUBMITTED''::text, ''ASSIGNED''::text, ''IN_PROGRESS''::text, ''RESOLVED''::text, ''CLOSED''::text, ''REOPENED''::text\]\)\)?\)?$'),
                (events_oid, 'grievance_events_new_status_check', '^\(?new_status = ANY \(ARRAY\[''SUBMITTED''::text, ''ASSIGNED''::text, ''IN_PROGRESS''::text, ''RESOLVED''::text, ''CLOSED''::text, ''REOPENED''::text\]\)\)?$'),
                (events_oid, 'grievance_events_actor_type_check', '^\(?actor_type = ANY \(ARRAY\[''CITIZEN''::text, ''STAFF''::text, ''ADMIN''::text, ''SYSTEM''::text\]\)\)?$'),
                (events_oid, 'grievance_events_sequence_check', '^\(?event_sequence >= 1\)?$'),
                (events_oid, 'grievance_events_metadata_object_check', '^\(?(?:pg_catalog\.)?jsonb_typeof\(metadata\) = ''object''::text\)?$'),
                (events_oid, 'grievance_events_metadata_contract_check', '^\(?app\.is_valid_grievance_event_metadata\(event_type, metadata\)\)?$')
        ) AS t(rel_oid, chk_name, pattern)
    LOOP
        actual_expr := NULL;
        SELECT pg_catalog.pg_get_expr(con.conbin, con.conrelid)
          INTO actual_expr
          FROM pg_catalog.pg_constraint AS con
         WHERE con.conrelid = req.rel_oid
           AND con.conname = req.chk_name
           AND con.contype = 'c'
           AND con.convalidated IS TRUE;

        IF actual_expr IS NULL THEN
            RAISE EXCEPTION 'Schema drift: check constraint % missing or unvalidated', req.chk_name;
        END IF;

        actual_expr := regexp_replace(actual_expr, '\s+', ' ', 'g');
        IF actual_expr ~* '(^|\W)or\s+true\M'
           OR actual_expr IN ('true', '(true)')
           OR actual_expr !~ req.pattern THEN
            RAISE EXCEPTION 'Schema drift: check constraint % failed semantic validation: %', req.chk_name, actual_expr;
        END IF;
    END LOOP;

    -- Exact canonical PostgreSQL 17 allowlist verification for BETWEEN-grouped text CHECK constraints
    FOR req IN
        SELECT * FROM (
            VALUES
                (
                    grievances_oid,
                    'grievances_title_check',
                    ARRAY[
                        '(((char_length(btrim((title)::text)) >= 5) AND (char_length(btrim((title)::text)) <= 200)) AND ((title)::text = btrim((title)::text)))',
                        '((char_length(btrim((title)::text)) >= 5) AND (char_length(btrim((title)::text)) <= 200) AND ((title)::text = btrim((title)::text)))'
                    ]
                ),
                (
                    grievances_oid,
                    'grievances_description_check',
                    ARRAY[
                        '(((char_length(btrim(description)) >= 10) AND (char_length(btrim(description)) <= 5000)) AND (description = btrim(description)))',
                        '((char_length(btrim(description)) >= 10) AND (char_length(btrim(description)) <= 5000) AND (description = btrim(description)))'
                    ]
                ),
                (
                    grievances_oid,
                    'grievances_location_description_check',
                    ARRAY[
                        '((location_description IS NULL) OR (((char_length(btrim((location_description)::text)) >= 1) AND (char_length(btrim((location_description)::text)) <= 500)) AND ((location_description)::text = btrim((location_description)::text))))',
                        '(location_description IS NULL OR (((char_length(btrim((location_description)::text)) >= 1) AND (char_length(btrim((location_description)::text)) <= 500)) AND ((location_description)::text = btrim((location_description)::text))))',
                        '((location_description IS NULL) OR ((char_length(btrim((location_description)::text)) >= 1) AND (char_length(btrim((location_description)::text)) <= 500) AND ((location_description)::text = btrim((location_description)::text))))',
                        '(location_description IS NULL OR ((char_length(btrim((location_description)::text)) >= 1) AND (char_length(btrim((location_description)::text)) <= 500) AND ((location_description)::text = btrim((location_description)::text))))'
                    ]
                )
        ) AS t(rel_oid, chk_name, allowed_exprs)
    LOOP
        actual_expr := NULL;
        SELECT pg_catalog.pg_get_expr(con.conbin, con.conrelid)
          INTO actual_expr
          FROM pg_catalog.pg_constraint AS con
         WHERE con.conrelid = req.rel_oid
           AND con.conname = req.chk_name
           AND con.contype = 'c'
           AND con.convalidated IS TRUE;

        IF actual_expr IS NULL THEN
            RAISE EXCEPTION 'Schema drift: check constraint % missing or unvalidated', req.chk_name;
        END IF;

        actual_expr := regexp_replace(actual_expr, '\s+', ' ', 'g');
        IF actual_expr ~* '(^|\W)or\s+true\M'
           OR actual_expr IN ('true', '(true)')
           OR NOT (actual_expr = ANY (req.allowed_exprs)) THEN
            RAISE EXCEPTION 'Schema drift: check constraint % failed semantic validation: %', req.chk_name, actual_expr;
        END IF;
    END LOOP;

    -- 8.6 Exact index contract validation (amname, ordered indkey, sort direction, partial predicate, valid/ready)
    FOR req IN
        SELECT * FROM (
            VALUES
                (grievances_oid, 'grievances_citizen_submitted_idx', ARRAY['citizen_id', 'submitted_at', 'id'], ARRAY['ASC', 'DESC', 'DESC'], NULL),
                (grievances_oid, 'grievances_department_status_submitted_idx', ARRAY['department_id', 'status', 'submitted_at', 'id'], ARRAY['ASC', 'ASC', 'DESC', 'DESC'], NULL),
                (grievances_oid, 'grievances_department_sla_due_idx', ARRAY['department_id', 'sla_due_at', 'id'], ARRAY['ASC', 'ASC', 'ASC'], '^\(?status <> ALL \(ARRAY\[''RESOLVED''::text, ''CLOSED''::text\]\)\)?$'),
                (events_oid, 'grievance_events_citizen_timeline_idx', ARRAY['grievance_id', 'event_sequence'], ARRAY['ASC', 'ASC'], '^\(?citizen_visible IS TRUE\)?$')
        ) AS t(rel_oid, idx_name, exp_cols, exp_dirs, exp_pred_pattern)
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
         WHERE idx.indrelid = req.rel_oid
           AND ic.relnamespace = app_nsp
           AND ic.relname = req.idx_name
           AND am.amname = 'btree'
           AND idx.indnkeyatts = pg_catalog.cardinality(req.exp_cols)
           AND idx.indisvalid IS TRUE
           AND idx.indisready IS TRUE;

        IF NOT FOUND
           OR actual_cols IS DISTINCT FROM req.exp_cols
           OR actual_dirs IS DISTINCT FROM req.exp_dirs
           OR (req.exp_pred_pattern IS NULL AND actual_pred IS NOT NULL)
           OR (
               req.exp_pred_pattern IS NOT NULL
               AND regexp_replace(coalesce(actual_pred, ''), '\s+', ' ', 'g') !~ req.exp_pred_pattern
           ) THEN
            RAISE EXCEPTION 'Schema drift: index % does not match expected columns/order/predicate', req.idx_name;
        END IF;
    END LOOP;

    -- 8.7 Exact trigger & function security contract validation
    SELECT COUNT(*)
      INTO bad_count
      FROM (
          VALUES
              (grievances_oid, 'grievances_set_updated_at', 2 + 16 + 1, 'set_grievance_updated_at'),
              (grievances_oid, 'grievances_protect_immutable_fields', 2 + 16 + 1, 'protect_grievance_immutability'),
              (events_oid, 'grievance_events_append_only_row_guard', 2 + 8 + 16 + 1, 'prevent_grievance_event_mutation'),
              (events_oid, 'grievance_events_append_only_truncate_guard', 2 + 32, 'prevent_grievance_event_mutation')
      ) AS trigger_contract(rel_oid, trig_name, exp_tgtype, exp_fn)
      LEFT JOIN pg_catalog.pg_trigger AS t
        ON t.tgrelid = trigger_contract.rel_oid
       AND t.tgname = trigger_contract.trig_name
       AND NOT t.tgisinternal
      LEFT JOIN pg_catalog.pg_proc AS p
        ON p.oid = t.tgfoid AND p.pronamespace = app_nsp
     WHERE t.oid IS NULL
        OR t.tgenabled NOT IN ('O', 'A')
        OR t.tgtype <> trigger_contract.exp_tgtype
        OR pg_catalog.cardinality(t.tgattr) <> 0
        OR t.tgqual IS NOT NULL
        OR coalesce(octet_length(t.tgargs), 0) > 0
        OR p.proname IS DISTINCT FROM trigger_contract.exp_fn;
    IF bad_count > 0 THEN
        RAISE EXCEPTION 'Schema drift: required grievance triggers failed contract validation';
    END IF;

    SELECT COUNT(*)
      INTO bad_count
      FROM pg_catalog.pg_proc p
     WHERE p.pronamespace = app_nsp
       AND p.proname IN (
           'set_grievance_updated_at',
           'protect_grievance_immutability',
           'prevent_grievance_event_mutation',
           'is_valid_grievance_event_metadata'
       );
    IF bad_count <> 4 THEN
        RAISE EXCEPTION 'Schema drift: expected 4 grievance security functions, found %', bad_count;
    END IF;

    FOR fn_row IN
        SELECT p.oid, p.proname, p.prosecdef, p.pronargs, p.provolatile, p.proconfig, p.proacl,
               rt.typname AS ret_type, l.lanname
          FROM pg_catalog.pg_proc p
          JOIN pg_catalog.pg_type rt ON rt.oid = p.prorettype
          JOIN pg_catalog.pg_language l ON l.oid = p.prolang
         WHERE p.pronamespace = app_nsp
           AND p.proname IN (
               'set_grievance_updated_at',
               'protect_grievance_immutability',
               'prevent_grievance_event_mutation',
               'is_valid_grievance_event_metadata'
           )
    LOOP
        IF (fn_row.prosecdef IS TRUE)
           OR (fn_row.proname = 'is_valid_grievance_event_metadata' AND (fn_row.pronargs <> 2 OR fn_row.ret_type <> 'bool' OR fn_row.provolatile <> 'i'))
           OR (fn_row.proname <> 'is_valid_grievance_event_metadata' AND (fn_row.pronargs <> 0 OR fn_row.ret_type <> 'trigger'))
           OR ARRAY(SELECT replace(cfg, ' ', '') FROM unnest(coalesce(fn_row.proconfig, ARRAY[]::text[])) AS cfg)
              <> ARRAY['search_path=""']::text[]
           OR fn_row.lanname <> 'plpgsql'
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
            RAISE EXCEPTION 'Security drift on grievance function app.%', fn_row.proname;
        END IF;
    END LOOP;

    -- 8.8 RLS, policies, effective table/column/inherited/PUBLIC privileges
    IF (
        SELECT COUNT(*)
        FROM pg_catalog.pg_class c
        WHERE c.oid IN (grievances_oid, events_oid)
          AND c.relrowsecurity IS TRUE
    ) <> 2 THEN
        RAISE EXCEPTION 'RLS must be enabled on app.grievances and app.grievance_events';
    END IF;

    IF EXISTS (
        SELECT 1
        FROM pg_catalog.pg_policies
        WHERE schemaname = 'app'
          AND tablename IN ('grievances', 'grievance_events')
    ) THEN
        RAISE EXCEPTION 'Unexpected RLS policies detected on grievance tables';
    END IF;

    IF EXISTS (
        SELECT 1
        FROM pg_catalog.pg_roles AS pr
        CROSS JOIN (VALUES ('app.grievances'), ('app.grievance_events')) AS tt(table_name)
        CROSS JOIN (
            VALUES ('SELECT'), ('INSERT'), ('UPDATE'), ('DELETE'),
                   ('TRUNCATE'), ('REFERENCES'), ('TRIGGER')
        ) AS p(priv_name)
        WHERE pr.rolname IN ('anon', 'authenticated')
          AND pg_catalog.has_table_privilege(pr.rolname, tt.table_name, p.priv_name)
    ) THEN
        RAISE EXCEPTION 'Prohibited effective table privileges detected for client roles';
    END IF;

    IF pg_catalog.current_setting('server_version_num')::integer >= 170000 AND EXISTS (
        SELECT 1
        FROM pg_catalog.pg_roles AS pr
        CROSS JOIN (VALUES ('app.grievances'), ('app.grievance_events')) AS tt(table_name)
        WHERE pr.rolname IN ('anon', 'authenticated')
          AND pg_catalog.has_table_privilege(pr.rolname, tt.table_name, 'MAINTAIN')
    ) THEN
        RAISE EXCEPTION 'Prohibited MAINTAIN table privilege detected for client roles';
    END IF;

    IF EXISTS (
        SELECT 1
        FROM pg_catalog.pg_roles AS pr
        CROSS JOIN (VALUES ('app.grievances'), ('app.grievance_events')) AS tt(table_name)
        CROSS JOIN (VALUES ('SELECT'), ('INSERT'), ('UPDATE'), ('REFERENCES')) AS p(priv_name)
        WHERE pr.rolname IN ('anon', 'authenticated')
          AND pg_catalog.has_any_column_privilege(pr.rolname, tt.table_name, p.priv_name)
    ) THEN
        RAISE EXCEPTION 'Prohibited effective column privileges detected for client roles';
    END IF;

    IF EXISTS (
        SELECT 1
        FROM information_schema.role_table_grants
        WHERE table_schema = 'app'
          AND table_name IN ('grievances', 'grievance_events')
          AND grantee = 'PUBLIC'
    ) OR EXISTS (
        SELECT 1
        FROM information_schema.role_column_grants
        WHERE table_schema = 'app'
          AND table_name IN ('grievances', 'grievance_events')
          AND grantee = 'PUBLIC'
    ) THEN
        RAISE EXCEPTION 'Prohibited PUBLIC table or column grants detected on grievance tables';
    END IF;
END;
$verify$;

COMMIT;
