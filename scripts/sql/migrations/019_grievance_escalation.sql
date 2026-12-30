-- ============================================================
-- NYAY SAATHI
-- E07 — GRIEVANCE ESCALATION STATE AND APPEND-ONLY HISTORY
-- MIGRATION 019
--
-- Stores stage, assignment, and policy-window state with immutable transitions.
-- The original SLA deadline remains authoritative on app.grievances;
-- effective deadlines remain authoritative in the active E01 policy.
-- Neither deadline is copied or mutated here.
--
-- Stored profile/membership IDs are authorized assignment targets, not proof
-- of notification delivery. The current notification contract cannot target
-- staff membership IDs.
-- Runtime-role access is intentionally ungranted; coordinate with Yash/DB
-- owner after identifying the deployed backend role.
-- ============================================================

BEGIN;

SET LOCAL lock_timeout = '10s';
SET LOCAL statement_timeout = '120s';
SET LOCAL search_path = pg_catalog;

-- ------------------------------------------------------------
-- 01. Prerequisite and placement checks
-- ------------------------------------------------------------
DO $prereq$
BEGIN
    IF pg_catalog.to_regclass('app.grievances') IS NULL THEN
        RAISE EXCEPTION 'Migration 019 requires app.grievances (migration 006).';
    END IF;
    IF pg_catalog.to_regclass('app.grievance_events') IS NULL THEN
        RAISE EXCEPTION 'Migration 019 requires app.grievance_events (migration 006).';
    END IF;
    IF pg_catalog.to_regclass('app.notification_outbox') IS NULL THEN
        RAISE EXCEPTION 'Migration 019 requires app.notification_outbox (migration 010).';
    END IF;
    IF pg_catalog.to_regclass('app.profiles') IS NULL
       OR pg_catalog.to_regclass('app.department_memberships') IS NULL
       OR pg_catalog.to_regclass('app.department_directory') IS NULL THEN
        RAISE EXCEPTION
            'Migration 019 requires app.profiles, app.department_memberships, and app.department_directory.';
    END IF;
    IF pg_catalog.to_regclass('public.grievance_escalation_state') IS NOT NULL
       OR pg_catalog.to_regclass('public.grievance_escalation_history') IS NOT NULL THEN
        RAISE EXCEPTION 'Escalation tables must reside only in schema app.';
    END IF;
END;
$prereq$;

-- ------------------------------------------------------------
-- 02. Fail closed on pre-existing security drift
-- ------------------------------------------------------------
DO $preflight_security$
DECLARE
    table_spec record;
    existing_table record;
    function_oid oid;
    existing_function record;
BEGIN
    FOR table_spec IN
        SELECT *
        FROM (
            VALUES
                ('grievance_escalation_state'),
                ('grievance_escalation_history')
        ) AS expected(rel_name)
    LOOP
        SELECT c.oid, c.relowner, c.relkind, c.relrowsecurity, c.relacl
          INTO existing_table
          FROM pg_catalog.pg_class AS c
          JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
         WHERE n.nspname = 'app'
           AND c.relname = table_spec.rel_name;

        IF FOUND THEN
            IF existing_table.relkind IS DISTINCT FROM 'r'
               OR existing_table.relrowsecurity IS NOT TRUE THEN
                RAISE EXCEPTION 'Security/schema drift on existing app.% table.',
                    table_spec.rel_name;
            END IF;
            IF EXISTS (
                SELECT 1
                FROM pg_catalog.pg_policies AS pol
                WHERE pol.schemaname = 'app'
                  AND pol.tablename = table_spec.rel_name
            ) THEN
                RAISE EXCEPTION 'Unexpected RLS policy on existing app.% table.',
                    table_spec.rel_name;
            END IF;
            IF EXISTS (
                SELECT 1
                FROM pg_catalog.aclexplode(
                    COALESCE(
                        existing_table.relacl,
                        pg_catalog.acldefault('r', existing_table.relowner)
                    )
                ) AS acl
                WHERE acl.grantee = 0
            ) THEN
                RAISE EXCEPTION 'Existing app.% table grants privileges to PUBLIC.',
                    table_spec.rel_name;
            END IF;
            IF EXISTS (
                SELECT 1
                FROM pg_catalog.pg_roles AS r
                WHERE r.rolname IN ('anon', 'authenticated')
                  AND (
                      pg_catalog.has_table_privilege(r.rolname, existing_table.oid, 'SELECT')
                      OR pg_catalog.has_table_privilege(r.rolname, existing_table.oid, 'INSERT')
                      OR pg_catalog.has_table_privilege(r.rolname, existing_table.oid, 'UPDATE')
                      OR pg_catalog.has_table_privilege(r.rolname, existing_table.oid, 'DELETE')
                      OR pg_catalog.has_table_privilege(r.rolname, existing_table.oid, 'TRUNCATE')
                      OR pg_catalog.has_any_column_privilege(r.rolname, existing_table.oid, 'SELECT')
                      OR pg_catalog.has_any_column_privilege(r.rolname, existing_table.oid, 'INSERT')
                      OR pg_catalog.has_any_column_privilege(r.rolname, existing_table.oid, 'UPDATE')
                  )
            ) THEN
                RAISE EXCEPTION 'Existing app.% table grants privileges to anon/authenticated.',
                    table_spec.rel_name;
            END IF;
            IF EXISTS (
                SELECT 1
                FROM information_schema.role_column_grants AS grants
                WHERE grants.table_schema = 'app'
                  AND grants.table_name = table_spec.rel_name
                  AND grants.grantee = 'PUBLIC'
            ) THEN
                RAISE EXCEPTION 'Existing app.% table grants column privileges to PUBLIC.',
                    table_spec.rel_name;
            END IF;
        END IF;
    END LOOP;

    IF EXISTS (
        SELECT 1
        FROM pg_catalog.pg_trigger AS t
        JOIN pg_catalog.pg_class AS c ON c.oid = t.tgrelid
        JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
        WHERE NOT t.tgisinternal
          AND t.tgname IN (
              'trg_grievance_escalation_history_prevent_update',
              'trg_grievance_escalation_history_prevent_delete',
              'trg_grievance_escalation_history_prevent_truncate'
          )
          AND (n.nspname <> 'app' OR c.relname <> 'grievance_escalation_history')
    ) THEN
        RAISE EXCEPTION 'An E07 append-only trigger name is already used by another object.';
    END IF;

    function_oid := pg_catalog.to_regprocedure(
        'app.prevent_grievance_escalation_history_mutation()'
    )::oid;
    IF function_oid IS NOT NULL THEN
        SELECT p.prosecdef, p.proconfig, p.proacl, l.lanname, rt.typname
          INTO existing_function
          FROM pg_catalog.pg_proc AS p
          JOIN pg_catalog.pg_language AS l ON l.oid = p.prolang
          JOIN pg_catalog.pg_type AS rt ON rt.oid = p.prorettype
         WHERE p.oid = function_oid;

        IF existing_function.prosecdef IS DISTINCT FROM false
           OR existing_function.lanname IS DISTINCT FROM 'plpgsql'
           OR existing_function.typname IS DISTINCT FROM 'trigger'
           OR ARRAY(
               SELECT pg_catalog.replace(cfg, ' ', '')
               FROM pg_catalog.unnest(
                   COALESCE(existing_function.proconfig, ARRAY[]::text[])
               ) AS cfg
           ) IS DISTINCT FROM ARRAY['search_path=pg_catalog']::text[]
           OR existing_function.proacl IS NULL
           OR EXISTS (
               SELECT 1
               FROM pg_catalog.aclexplode(existing_function.proacl) AS acl
               WHERE acl.grantee = 0
                 AND acl.privilege_type = 'EXECUTE'
           )
           OR EXISTS (
               SELECT 1
               FROM pg_catalog.pg_roles AS r
               WHERE r.rolname IN ('anon', 'authenticated')
                 AND pg_catalog.has_function_privilege(r.rolname, function_oid, 'EXECUTE')
           ) THEN
            RAISE EXCEPTION 'Security/schema drift on existing E07 history trigger function.';
        END IF;
    END IF;
END;
$preflight_security$;

-- ------------------------------------------------------------
-- 03. Mutable current state; deadlines remain in their authoritative sources
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS app.grievance_escalation_state (
    grievance_id uuid NOT NULL,
    current_stage text NOT NULL,
    stage_entered_at timestamptz NOT NULL,
    state_version bigint NOT NULL,
    policy_version text,
    policy_revision text,
    target_user_id uuid,
    target_membership_id uuid,
    target_department_id text,
    escalation_level smallint NOT NULL,
    escalation_status text NOT NULL,
    escalation_rule text,
    window_start_at timestamptz,
    window_hours integer,
    window_due_at timestamptz,
    manual_assignment_required boolean NOT NULL,
    resolved_at timestamptz,
    CONSTRAINT grievance_escalation_state_pkey
        PRIMARY KEY (grievance_id),
    CONSTRAINT grievance_escalation_state_grievance_id_fkey
        FOREIGN KEY (grievance_id)
        REFERENCES app.grievances(id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT grievance_escalation_state_target_user_id_fkey
        FOREIGN KEY (target_user_id)
        REFERENCES app.profiles(id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT grievance_escalation_state_target_membership_id_fkey
        FOREIGN KEY (target_membership_id)
        REFERENCES app.department_memberships(id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT grievance_escalation_state_target_department_id_fkey
        FOREIGN KEY (target_department_id)
        REFERENCES app.department_directory(department_id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT grievance_escalation_state_current_stage_check
        CHECK (
            current_stage IN (
                'DUTY_OFFICER',
                'SUPERVISOR',
                'SENIOR_OFFICER',
                'HUMAN_INTERVENTION'
            )
        ),
    CONSTRAINT grievance_escalation_state_state_version_check
        CHECK (state_version >= 1),
    CONSTRAINT grievance_escalation_state_policy_pair_check
        CHECK (
            (policy_version IS NULL AND policy_revision IS NULL)
            OR (policy_version IS NOT NULL AND policy_revision IS NOT NULL)
        ),
    CONSTRAINT grievance_escalation_state_policy_version_check
        CHECK (
            policy_version IS NULL
            OR (
                pg_catalog.char_length(pg_catalog.btrim(policy_version)) > 0
                AND policy_version = pg_catalog.btrim(policy_version)
            )
        ),
    CONSTRAINT grievance_escalation_state_policy_revision_check
        CHECK (
            policy_revision IS NULL
            OR (
                pg_catalog.char_length(pg_catalog.btrim(policy_revision)) > 0
                AND policy_revision = pg_catalog.btrim(policy_revision)
            )
        ),
    CONSTRAINT grievance_escalation_state_target_pair_check
        CHECK (
            (target_user_id IS NULL AND target_membership_id IS NULL)
            OR (target_user_id IS NOT NULL AND target_membership_id IS NOT NULL)
        ),
    CONSTRAINT grievance_escalation_state_target_assignment_check
        CHECK (
            (target_user_id IS NULL OR
             (manual_assignment_required IS FALSE AND target_department_id IS NULL))
            AND (target_department_id IS NULL OR manual_assignment_required IS TRUE)
        ),
    CONSTRAINT grievance_escalation_state_escalation_level_check
        CHECK (escalation_level BETWEEN 1 AND 4),
    CONSTRAINT grievance_escalation_state_stage_level_check
        CHECK (
            (current_stage = 'DUTY_OFFICER' AND escalation_level = 1)
            OR (current_stage = 'SUPERVISOR' AND escalation_level = 2)
            OR (current_stage = 'SENIOR_OFFICER' AND escalation_level = 3)
            OR (current_stage = 'HUMAN_INTERVENTION' AND escalation_level = 4)
        ),
    CONSTRAINT grievance_escalation_state_escalation_status_check
        CHECK (escalation_status IN ('ACTIVE', 'RESOLVED')),
    CONSTRAINT grievance_escalation_state_resolved_at_check
        CHECK (
            (escalation_status = 'ACTIVE' AND resolved_at IS NULL)
            OR (escalation_status = 'RESOLVED' AND resolved_at IS NOT NULL)
        ),
    CONSTRAINT grievance_escalation_state_rule_window_check
        CHECK (
            (escalation_rule IS NULL AND window_start_at IS NULL
             AND window_hours IS NULL AND window_due_at IS NULL)
            OR (
                escalation_rule IN (
                    'CITIZEN_DISPUTE',
                    'SUPERVISOR_WINDOW',
                    'SENIOR_OFFICER_WINDOW',
                    'HUMAN_INTERVENTION_WINDOW'
                )
                AND window_start_at IS NOT NULL
                AND window_hours >= 0
                AND window_due_at IS NOT NULL
                AND (
                    (escalation_rule = 'CITIZEN_DISPUTE' AND window_hours = 0)
                    OR (escalation_rule <> 'CITIZEN_DISPUTE' AND window_hours > 0)
                )
            )
        ),
    CONSTRAINT grievance_escalation_state_target_department_check
        CHECK (
            target_department_id IS NULL
            OR (manual_assignment_required IS TRUE AND target_user_id IS NULL)
        ),
    CONSTRAINT grievance_escalation_state_stage_assignment_check
        CHECK (
            (current_stage = 'DUTY_OFFICER' AND target_user_id IS NULL
             AND target_membership_id IS NULL AND target_department_id IS NULL
             AND manual_assignment_required IS FALSE)
            OR (current_stage IN ('SUPERVISOR', 'SENIOR_OFFICER')
                AND target_user_id IS NOT NULL
                AND target_membership_id IS NOT NULL
                AND target_department_id IS NULL
                AND manual_assignment_required IS FALSE)
            OR (current_stage = 'HUMAN_INTERVENTION'
                AND target_user_id IS NULL
                AND target_membership_id IS NULL
                AND manual_assignment_required IS TRUE)
        )
);

CREATE INDEX IF NOT EXISTS grievance_escalation_state_status_stage_idx
    ON app.grievance_escalation_state (escalation_status, current_stage, grievance_id);

-- ------------------------------------------------------------
-- 04. Append-only transition history and exact E01 window snapshot
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS app.grievance_escalation_history (
    id uuid NOT NULL DEFAULT pg_catalog.gen_random_uuid(),
    grievance_id uuid NOT NULL,
    trigger_type text NOT NULL,
    reason_code text NOT NULL,
    source_event_id uuid,
    from_stage text NOT NULL,
    to_stage text NOT NULL,
    owner_role text NOT NULL,
    policy_version text NOT NULL,
    policy_revision text NOT NULL,
    transition_key text NOT NULL,
    transitioned_at timestamptz NOT NULL,
    created_at timestamptz NOT NULL DEFAULT pg_catalog.clock_timestamp(),
    outbox_id uuid,
    target_user_id uuid,
    target_membership_id uuid,
    target_department_id text,
    escalation_level smallint NOT NULL,
    escalation_status text NOT NULL,
    escalation_rule text NOT NULL,
    window_start_at timestamptz NOT NULL,
    window_hours integer NOT NULL,
    window_due_at timestamptz NOT NULL,
    manual_assignment_required boolean NOT NULL,
    CONSTRAINT grievance_escalation_history_pkey
        PRIMARY KEY (id),
    CONSTRAINT grievance_escalation_history_grievance_id_fkey
        FOREIGN KEY (grievance_id)
        REFERENCES app.grievances(id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT grievance_escalation_history_source_event_id_fkey
        FOREIGN KEY (source_event_id)
        REFERENCES app.grievance_events(id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT grievance_escalation_history_outbox_id_fkey
        FOREIGN KEY (outbox_id)
        REFERENCES app.notification_outbox(id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT grievance_escalation_history_target_user_id_fkey
        FOREIGN KEY (target_user_id)
        REFERENCES app.profiles(id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT grievance_escalation_history_target_membership_id_fkey
        FOREIGN KEY (target_membership_id)
        REFERENCES app.department_memberships(id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT grievance_escalation_history_target_department_id_fkey
        FOREIGN KEY (target_department_id)
        REFERENCES app.department_directory(department_id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    CONSTRAINT grievance_escalation_history_grievance_transition_key_key
        UNIQUE (grievance_id, transition_key),
    CONSTRAINT grievance_escalation_history_trigger_type_check
        CHECK (trigger_type IN ('CITIZEN_DISPUTE', 'MISSED_DEADLINE')),
    CONSTRAINT grievance_escalation_history_reason_code_check
        CHECK (
            reason_code IN (
                'CITIZEN_DISPUTE',
                'SLA_DEADLINE_MISSED',
                'SUPERVISOR_WINDOW_ELAPSED',
                'SENIOR_OFFICER_WINDOW_ELAPSED'
            )
        ),
    CONSTRAINT grievance_escalation_history_adjacent_stage_check
        CHECK (
            (from_stage = 'DUTY_OFFICER' AND to_stage = 'SUPERVISOR')
            OR (from_stage = 'SUPERVISOR' AND to_stage = 'SENIOR_OFFICER')
            OR (from_stage = 'SENIOR_OFFICER' AND to_stage = 'HUMAN_INTERVENTION')
            OR (to_stage = 'HUMAN_INTERVENTION'
                AND manual_assignment_required IS TRUE)
        ),
    CONSTRAINT grievance_escalation_history_owner_role_check
        CHECK (owner_role = to_stage),
    CONSTRAINT grievance_escalation_history_policy_version_check
        CHECK (
            pg_catalog.char_length(pg_catalog.btrim(policy_version)) > 0
            AND policy_version = pg_catalog.btrim(policy_version)
        ),
    CONSTRAINT grievance_escalation_history_policy_revision_check
        CHECK (
            pg_catalog.char_length(pg_catalog.btrim(policy_revision)) > 0
            AND policy_revision = pg_catalog.btrim(policy_revision)
        ),
    CONSTRAINT grievance_escalation_history_transition_key_check
        CHECK (
            pg_catalog.char_length(pg_catalog.btrim(transition_key)) BETWEEN 1 AND 255
            AND transition_key = pg_catalog.btrim(transition_key)
        ),
    CONSTRAINT grievance_escalation_history_trigger_source_check
        CHECK (
            (
                trigger_type = 'CITIZEN_DISPUTE'
                AND reason_code = 'CITIZEN_DISPUTE'
                AND source_event_id IS NOT NULL
            )
            OR (
                trigger_type = 'MISSED_DEADLINE'
                AND reason_code IN (
                    'SLA_DEADLINE_MISSED',
                    'SUPERVISOR_WINDOW_ELAPSED',
                    'SENIOR_OFFICER_WINDOW_ELAPSED'
                )
                AND source_event_id IS NULL
            )
        ),
    CONSTRAINT grievance_escalation_history_target_pair_check
        CHECK (
            (target_user_id IS NULL AND target_membership_id IS NULL)
            OR (target_user_id IS NOT NULL AND target_membership_id IS NOT NULL)
        ),
    CONSTRAINT grievance_escalation_history_target_assignment_check
        CHECK (
            (target_user_id IS NULL OR
             (manual_assignment_required IS FALSE AND target_department_id IS NULL))
            AND (target_department_id IS NULL OR manual_assignment_required IS TRUE)
        ),
    CONSTRAINT grievance_escalation_history_escalation_level_check
        CHECK (escalation_level BETWEEN 1 AND 4),
    CONSTRAINT grievance_escalation_history_stage_level_check
        CHECK (
            (to_stage = 'DUTY_OFFICER' AND escalation_level = 1)
            OR (to_stage = 'SUPERVISOR' AND escalation_level = 2)
            OR (to_stage = 'SENIOR_OFFICER' AND escalation_level = 3)
            OR (to_stage = 'HUMAN_INTERVENTION' AND escalation_level = 4)
        ),
    CONSTRAINT grievance_escalation_history_escalation_status_check
        CHECK (escalation_status = 'ACTIVE'),
    CONSTRAINT grievance_escalation_history_escalation_rule_check
        CHECK (
            escalation_rule IN (
                'CITIZEN_DISPUTE',
                'SUPERVISOR_WINDOW',
                'SENIOR_OFFICER_WINDOW',
                'HUMAN_INTERVENTION_WINDOW'
            )
        ),
    CONSTRAINT grievance_escalation_history_window_hours_check
        CHECK (
            window_hours >= 0
            AND (
                (escalation_rule = 'CITIZEN_DISPUTE' AND window_hours = 0)
                OR (escalation_rule <> 'CITIZEN_DISPUTE' AND window_hours > 0)
            )
        ),
    CONSTRAINT grievance_escalation_history_target_department_check
        CHECK (
            target_department_id IS NULL
            OR (manual_assignment_required IS TRUE AND target_user_id IS NULL)
        ),
    CONSTRAINT grievance_escalation_history_stage_assignment_check
        CHECK (
            (to_stage IN ('SUPERVISOR', 'SENIOR_OFFICER')
             AND target_user_id IS NOT NULL
             AND target_membership_id IS NOT NULL
             AND target_department_id IS NULL
             AND manual_assignment_required IS FALSE)
            OR (to_stage = 'HUMAN_INTERVENTION'
                AND target_user_id IS NULL
                AND target_membership_id IS NULL
                AND manual_assignment_required IS TRUE)
        )
);

CREATE INDEX IF NOT EXISTS grievance_escalation_history_grievance_time_idx
    ON app.grievance_escalation_history (grievance_id, transitioned_at DESC, id DESC);

CREATE INDEX IF NOT EXISTS grievance_escalation_history_source_event_idx
    ON app.grievance_escalation_history (source_event_id)
    WHERE source_event_id IS NOT NULL;

-- ------------------------------------------------------------
-- 05. Enforce append-only history
-- ------------------------------------------------------------
CREATE OR REPLACE FUNCTION app.prevent_grievance_escalation_history_mutation()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog
AS $fn$
BEGIN
    RAISE EXCEPTION 'E07 escalation history is append-only; % is prohibited.',
        TG_OP
        USING ERRCODE = 'P0001';
END;
$fn$;

REVOKE ALL ON FUNCTION app.prevent_grievance_escalation_history_mutation() FROM PUBLIC;

DO $function_privileges$
DECLARE
    role_name text;
BEGIN
    FOREACH role_name IN ARRAY ARRAY['anon', 'authenticated']
    LOOP
        IF EXISTS (
            SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = role_name
        ) THEN
            EXECUTE pg_catalog.format(
                'REVOKE ALL ON FUNCTION app.prevent_grievance_escalation_history_mutation() FROM %I',
                role_name
            );
        END IF;
    END LOOP;
END;
$function_privileges$;

DO $triggers$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_catalog.pg_trigger AS t
        JOIN pg_catalog.pg_class AS c ON c.oid = t.tgrelid
        JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
        WHERE n.nspname = 'app'
          AND c.relname = 'grievance_escalation_history'
          AND t.tgname = 'trg_grievance_escalation_history_prevent_update'
          AND NOT t.tgisinternal
    ) THEN
        EXECUTE 'CREATE TRIGGER trg_grievance_escalation_history_prevent_update
            BEFORE UPDATE ON app.grievance_escalation_history
            FOR EACH ROW
            EXECUTE FUNCTION app.prevent_grievance_escalation_history_mutation()';
    END IF;
    IF NOT EXISTS (
        SELECT 1
        FROM pg_catalog.pg_trigger AS t
        JOIN pg_catalog.pg_class AS c ON c.oid = t.tgrelid
        JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
        WHERE n.nspname = 'app'
          AND c.relname = 'grievance_escalation_history'
          AND t.tgname = 'trg_grievance_escalation_history_prevent_delete'
          AND NOT t.tgisinternal
    ) THEN
        EXECUTE 'CREATE TRIGGER trg_grievance_escalation_history_prevent_delete
            BEFORE DELETE ON app.grievance_escalation_history
            FOR EACH ROW
            EXECUTE FUNCTION app.prevent_grievance_escalation_history_mutation()';
    END IF;
    IF NOT EXISTS (
        SELECT 1
        FROM pg_catalog.pg_trigger AS t
        JOIN pg_catalog.pg_class AS c ON c.oid = t.tgrelid
        JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
        WHERE n.nspname = 'app'
          AND c.relname = 'grievance_escalation_history'
          AND t.tgname = 'trg_grievance_escalation_history_prevent_truncate'
          AND NOT t.tgisinternal
    ) THEN
        EXECUTE 'CREATE TRIGGER trg_grievance_escalation_history_prevent_truncate
            BEFORE TRUNCATE ON app.grievance_escalation_history
            FOR EACH STATEMENT
            EXECUTE FUNCTION app.prevent_grievance_escalation_history_mutation()';
    END IF;
END;
$triggers$;

-- ------------------------------------------------------------
-- 06. RLS and client-role lockdown; no runtime grants
-- ------------------------------------------------------------
ALTER TABLE app.grievance_escalation_state ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.grievance_escalation_history ENABLE ROW LEVEL SECURITY;

DO $table_privileges$
DECLARE
    table_name text;
    column_list text;
    role_name text;
BEGIN
    FOREACH table_name IN ARRAY ARRAY[
        'grievance_escalation_state',
        'grievance_escalation_history'
    ]
    LOOP
        SELECT pg_catalog.string_agg(
                   pg_catalog.quote_ident(a.attname),
                   ', ' ORDER BY a.attnum
               )
          INTO column_list
          FROM pg_catalog.pg_attribute AS a
          JOIN pg_catalog.pg_class AS c ON c.oid = a.attrelid
          JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
         WHERE n.nspname = 'app'
           AND c.relname = table_name
           AND a.attnum > 0
           AND NOT a.attisdropped;

        EXECUTE pg_catalog.format(
            'REVOKE ALL ON TABLE app.%1$I FROM PUBLIC',
            table_name
        );
        EXECUTE pg_catalog.format(
            'REVOKE SELECT (%1$s), INSERT (%1$s), UPDATE (%1$s), REFERENCES (%1$s) '
            'ON TABLE app.%2$I FROM PUBLIC',
            column_list,
            table_name
        );
    END LOOP;

    FOREACH role_name IN ARRAY ARRAY['anon', 'authenticated']
    LOOP
        IF EXISTS (
            SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = role_name
        ) THEN
            FOREACH table_name IN ARRAY ARRAY[
                'grievance_escalation_state',
                'grievance_escalation_history'
            ]
            LOOP
                SELECT pg_catalog.string_agg(
                           pg_catalog.quote_ident(a.attname),
                           ', ' ORDER BY a.attnum
                       )
                  INTO column_list
                  FROM pg_catalog.pg_attribute AS a
                  JOIN pg_catalog.pg_class AS c ON c.oid = a.attrelid
                  JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
                 WHERE n.nspname = 'app'
                   AND c.relname = table_name
                   AND a.attnum > 0
                   AND NOT a.attisdropped;

                EXECUTE pg_catalog.format(
                    'REVOKE ALL ON TABLE app.%1$I FROM %2$I',
                    table_name,
                    role_name
                );
                EXECUTE pg_catalog.format(
                    'REVOKE SELECT (%1$s), INSERT (%1$s), UPDATE (%1$s), REFERENCES (%1$s) '
                    'ON TABLE app.%2$I FROM %3$I',
                    column_list,
                    table_name,
                    role_name
                );
            END LOOP;
        END IF;
    END LOOP;
END;
$table_privileges$;

-- ------------------------------------------------------------
-- 07. Post-creation contract and security self-checks
-- ------------------------------------------------------------
DO $verify$
DECLARE
    invalid_columns integer;
    actual_columns integer;
    valid_constraints integer;
    valid_indexes integer;
    enabled_triggers integer;
    target_table_name text;
    table_oid oid;
    history_function oid;
BEGIN
    IF pg_catalog.to_regclass('app.grievance_escalation_state') IS NULL
       OR pg_catalog.to_regclass('app.grievance_escalation_history') IS NULL
       OR pg_catalog.to_regclass('public.grievance_escalation_state') IS NOT NULL
       OR pg_catalog.to_regclass('public.grievance_escalation_history') IS NOT NULL THEN
        RAISE EXCEPTION 'E07 escalation tables are missing or in an unexpected schema.';
    END IF;

    WITH expected_columns(table_name, column_name, expected_type, expected_notnull) AS (
        VALUES
            ('grievance_escalation_state', 'grievance_id', 'uuid', true),
            ('grievance_escalation_state', 'current_stage', 'text', true),
            ('grievance_escalation_state', 'stage_entered_at', 'timestamp with time zone', true),
            ('grievance_escalation_state', 'state_version', 'bigint', true),
            ('grievance_escalation_state', 'policy_version', 'text', false),
            ('grievance_escalation_state', 'policy_revision', 'text', false),
            ('grievance_escalation_state', 'target_user_id', 'uuid', false),
            ('grievance_escalation_state', 'target_membership_id', 'uuid', false),
            ('grievance_escalation_state', 'target_department_id', 'text', false),
            ('grievance_escalation_state', 'escalation_level', 'smallint', true),
            ('grievance_escalation_state', 'escalation_status', 'text', true),
            ('grievance_escalation_state', 'escalation_rule', 'text', false),
            ('grievance_escalation_state', 'window_start_at', 'timestamp with time zone', false),
            ('grievance_escalation_state', 'window_hours', 'integer', false),
            ('grievance_escalation_state', 'window_due_at', 'timestamp with time zone', false),
            ('grievance_escalation_state', 'manual_assignment_required', 'boolean', true),
            ('grievance_escalation_state', 'resolved_at', 'timestamp with time zone', false),
            ('grievance_escalation_history', 'id', 'uuid', true),
            ('grievance_escalation_history', 'grievance_id', 'uuid', true),
            ('grievance_escalation_history', 'trigger_type', 'text', true),
            ('grievance_escalation_history', 'reason_code', 'text', true),
            ('grievance_escalation_history', 'source_event_id', 'uuid', false),
            ('grievance_escalation_history', 'from_stage', 'text', true),
            ('grievance_escalation_history', 'to_stage', 'text', true),
            ('grievance_escalation_history', 'owner_role', 'text', true),
            ('grievance_escalation_history', 'policy_version', 'text', true),
            ('grievance_escalation_history', 'policy_revision', 'text', true),
            ('grievance_escalation_history', 'transition_key', 'text', true),
            ('grievance_escalation_history', 'transitioned_at', 'timestamp with time zone', true),
            ('grievance_escalation_history', 'created_at', 'timestamp with time zone', true),
            ('grievance_escalation_history', 'outbox_id', 'uuid', false),
            ('grievance_escalation_history', 'target_user_id', 'uuid', false),
            ('grievance_escalation_history', 'target_membership_id', 'uuid', false),
            ('grievance_escalation_history', 'target_department_id', 'text', false),
            ('grievance_escalation_history', 'escalation_level', 'smallint', true),
            ('grievance_escalation_history', 'escalation_status', 'text', true),
            ('grievance_escalation_history', 'escalation_rule', 'text', true),
            ('grievance_escalation_history', 'window_start_at', 'timestamp with time zone', true),
            ('grievance_escalation_history', 'window_hours', 'integer', true),
            ('grievance_escalation_history', 'window_due_at', 'timestamp with time zone', true),
            ('grievance_escalation_history', 'manual_assignment_required', 'boolean', true)
    ),
    actual AS (
        SELECT
            c.relname AS table_name,
            a.attname AS column_name,
            pg_catalog.format_type(a.atttypid, a.atttypmod) AS actual_type,
            a.attnotnull AS actual_notnull
        FROM pg_catalog.pg_attribute AS a
        JOIN pg_catalog.pg_class AS c ON c.oid = a.attrelid
        JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
        WHERE n.nspname = 'app'
          AND c.relname IN (
              'grievance_escalation_state',
              'grievance_escalation_history'
          )
          AND a.attnum > 0
          AND NOT a.attisdropped
    )
    SELECT COUNT(*)
      INTO invalid_columns
      FROM expected_columns AS e
      LEFT JOIN actual AS a
        ON a.table_name = e.table_name
       AND a.column_name = e.column_name
     WHERE a.column_name IS NULL
        OR a.actual_type IS DISTINCT FROM e.expected_type
        OR a.actual_notnull IS DISTINCT FROM e.expected_notnull;

    SELECT COUNT(*)
      INTO actual_columns
      FROM pg_catalog.pg_attribute AS a
      JOIN pg_catalog.pg_class AS c ON c.oid = a.attrelid
      JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
     WHERE n.nspname = 'app'
       AND c.relname IN (
           'grievance_escalation_state',
           'grievance_escalation_history'
       )
       AND a.attnum > 0
       AND NOT a.attisdropped;

    IF invalid_columns <> 0 OR actual_columns <> 41 THEN
        RAISE EXCEPTION 'E07 escalation column contract mismatch (invalid=%, actual=%).',
            invalid_columns, actual_columns;
    END IF;

    SELECT COUNT(*)
      INTO valid_constraints
      FROM (
          VALUES
              ('grievance_escalation_state', 'grievance_escalation_state_pkey', 'p'),
              ('grievance_escalation_state', 'grievance_escalation_state_grievance_id_fkey', 'f'),
              ('grievance_escalation_state', 'grievance_escalation_state_target_user_id_fkey', 'f'),
              ('grievance_escalation_state', 'grievance_escalation_state_target_membership_id_fkey', 'f'),
              ('grievance_escalation_state', 'grievance_escalation_state_target_department_id_fkey', 'f'),
              ('grievance_escalation_state', 'grievance_escalation_state_current_stage_check', 'c'),
              ('grievance_escalation_state', 'grievance_escalation_state_state_version_check', 'c'),
              ('grievance_escalation_state', 'grievance_escalation_state_policy_pair_check', 'c'),
              ('grievance_escalation_state', 'grievance_escalation_state_policy_version_check', 'c'),
              ('grievance_escalation_state', 'grievance_escalation_state_policy_revision_check', 'c'),
              ('grievance_escalation_state', 'grievance_escalation_state_target_pair_check', 'c'),
              ('grievance_escalation_state', 'grievance_escalation_state_target_assignment_check', 'c'),
              ('grievance_escalation_state', 'grievance_escalation_state_escalation_level_check', 'c'),
              ('grievance_escalation_state', 'grievance_escalation_state_stage_level_check', 'c'),
              ('grievance_escalation_state', 'grievance_escalation_state_escalation_status_check', 'c'),
              ('grievance_escalation_state', 'grievance_escalation_state_resolved_at_check', 'c'),
              ('grievance_escalation_state', 'grievance_escalation_state_rule_window_check', 'c'),
              ('grievance_escalation_state', 'grievance_escalation_state_target_department_check', 'c'),
              ('grievance_escalation_state', 'grievance_escalation_state_stage_assignment_check', 'c'),
              ('grievance_escalation_history', 'grievance_escalation_history_pkey', 'p'),
              ('grievance_escalation_history', 'grievance_escalation_history_grievance_id_fkey', 'f'),
              ('grievance_escalation_history', 'grievance_escalation_history_source_event_id_fkey', 'f'),
              ('grievance_escalation_history', 'grievance_escalation_history_outbox_id_fkey', 'f'),
              ('grievance_escalation_history', 'grievance_escalation_history_target_user_id_fkey', 'f'),
              ('grievance_escalation_history', 'grievance_escalation_history_target_membership_id_fkey', 'f'),
              ('grievance_escalation_history', 'grievance_escalation_history_target_department_id_fkey', 'f'),
              ('grievance_escalation_history', 'grievance_escalation_history_grievance_transition_key_key', 'u'),
              ('grievance_escalation_history', 'grievance_escalation_history_trigger_type_check', 'c'),
              ('grievance_escalation_history', 'grievance_escalation_history_reason_code_check', 'c'),
              ('grievance_escalation_history', 'grievance_escalation_history_adjacent_stage_check', 'c'),
              ('grievance_escalation_history', 'grievance_escalation_history_owner_role_check', 'c'),
              ('grievance_escalation_history', 'grievance_escalation_history_policy_version_check', 'c'),
              ('grievance_escalation_history', 'grievance_escalation_history_policy_revision_check', 'c'),
              ('grievance_escalation_history', 'grievance_escalation_history_transition_key_check', 'c'),
              ('grievance_escalation_history', 'grievance_escalation_history_trigger_source_check', 'c'),
              ('grievance_escalation_history', 'grievance_escalation_history_target_pair_check', 'c'),
              ('grievance_escalation_history', 'grievance_escalation_history_target_assignment_check', 'c'),
              ('grievance_escalation_history', 'grievance_escalation_history_escalation_level_check', 'c'),
              ('grievance_escalation_history', 'grievance_escalation_history_stage_level_check', 'c'),
              ('grievance_escalation_history', 'grievance_escalation_history_escalation_status_check', 'c'),
              ('grievance_escalation_history', 'grievance_escalation_history_escalation_rule_check', 'c'),
              ('grievance_escalation_history', 'grievance_escalation_history_window_hours_check', 'c'),
              ('grievance_escalation_history', 'grievance_escalation_history_target_department_check', 'c'),
              ('grievance_escalation_history', 'grievance_escalation_history_stage_assignment_check', 'c')
      ) AS expected(table_name, constraint_name, constraint_type)
      JOIN pg_catalog.pg_constraint AS con
        ON con.conname = expected.constraint_name
       AND con.contype = expected.constraint_type
       AND con.convalidated
      JOIN pg_catalog.pg_class AS c ON c.oid = con.conrelid
      JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
       AND n.nspname = 'app'
       AND c.relname = expected.table_name;

    IF valid_constraints <> 44 THEN
        RAISE EXCEPTION 'Expected 44 validated E07 escalation constraints, found %.',
            valid_constraints;
    END IF;

    IF NOT EXISTS (
        SELECT 1
        FROM pg_catalog.pg_constraint AS con
        WHERE con.conname = 'grievance_escalation_state_grievance_id_fkey'
          AND con.conrelid = 'app.grievance_escalation_state'::regclass
          AND con.confrelid = 'app.grievances'::regclass
          AND con.confdeltype = 'r'
    ) OR NOT EXISTS (
        SELECT 1
        FROM pg_catalog.pg_constraint AS con
        WHERE con.conname = 'grievance_escalation_state_target_user_id_fkey'
          AND con.conrelid = 'app.grievance_escalation_state'::regclass
          AND con.confrelid = 'app.profiles'::regclass
          AND con.confdeltype = 'r'
    ) OR NOT EXISTS (
        SELECT 1
        FROM pg_catalog.pg_constraint AS con
        WHERE con.conname = 'grievance_escalation_state_target_membership_id_fkey'
          AND con.conrelid = 'app.grievance_escalation_state'::regclass
          AND con.confrelid = 'app.department_memberships'::regclass
          AND con.confdeltype = 'r'
    ) OR NOT EXISTS (
        SELECT 1
        FROM pg_catalog.pg_constraint AS con
        WHERE con.conname = 'grievance_escalation_state_target_department_id_fkey'
          AND con.conrelid = 'app.grievance_escalation_state'::regclass
          AND con.confrelid = 'app.department_directory'::regclass
          AND con.confdeltype = 'r'
    ) OR NOT EXISTS (
        SELECT 1
        FROM pg_catalog.pg_constraint AS con
        WHERE con.conname = 'grievance_escalation_history_grievance_id_fkey'
          AND con.conrelid = 'app.grievance_escalation_history'::regclass
          AND con.confrelid = 'app.grievances'::regclass
          AND con.confdeltype = 'r'
    ) OR NOT EXISTS (
        SELECT 1
        FROM pg_catalog.pg_constraint AS con
        WHERE con.conname = 'grievance_escalation_history_source_event_id_fkey'
          AND con.conrelid = 'app.grievance_escalation_history'::regclass
          AND con.confrelid = 'app.grievance_events'::regclass
          AND con.confdeltype = 'r'
    ) OR NOT EXISTS (
        SELECT 1
        FROM pg_catalog.pg_constraint AS con
        WHERE con.conname = 'grievance_escalation_history_outbox_id_fkey'
          AND con.conrelid = 'app.grievance_escalation_history'::regclass
          AND con.confrelid = 'app.notification_outbox'::regclass
          AND con.confdeltype = 'r'
    ) OR NOT EXISTS (
        SELECT 1
        FROM pg_catalog.pg_constraint AS con
        WHERE con.conname = 'grievance_escalation_history_target_user_id_fkey'
          AND con.conrelid = 'app.grievance_escalation_history'::regclass
          AND con.confrelid = 'app.profiles'::regclass
          AND con.confdeltype = 'r'
    ) OR NOT EXISTS (
        SELECT 1
        FROM pg_catalog.pg_constraint AS con
        WHERE con.conname = 'grievance_escalation_history_target_membership_id_fkey'
          AND con.conrelid = 'app.grievance_escalation_history'::regclass
          AND con.confrelid = 'app.department_memberships'::regclass
          AND con.confdeltype = 'r'
    ) OR NOT EXISTS (
        SELECT 1
        FROM pg_catalog.pg_constraint AS con
        WHERE con.conname = 'grievance_escalation_history_target_department_id_fkey'
          AND con.conrelid = 'app.grievance_escalation_history'::regclass
          AND con.confrelid = 'app.department_directory'::regclass
          AND con.confdeltype = 'r'
    ) THEN
        RAISE EXCEPTION 'E07 escalation foreign-key contract mismatch.';
    END IF;

    SELECT COUNT(*)
      INTO valid_indexes
      FROM (
          VALUES
              ('grievance_escalation_state_status_stage_idx', 'grievance_escalation_state', false),
              ('grievance_escalation_history_grievance_time_idx', 'grievance_escalation_history', false),
              ('grievance_escalation_history_source_event_idx', 'grievance_escalation_history', true)
      ) AS expected(index_name, table_name, is_partial)
      JOIN pg_catalog.pg_class AS idx ON idx.relname = expected.index_name
      JOIN pg_catalog.pg_index AS i ON i.indexrelid = idx.oid
      JOIN pg_catalog.pg_class AS tbl ON tbl.oid = i.indrelid
      JOIN pg_catalog.pg_namespace AS n ON n.oid = idx.relnamespace
     WHERE n.nspname = 'app'
       AND tbl.relname = expected.table_name
       AND i.indisvalid
       AND i.indisready
       AND ((expected.is_partial AND i.indpred IS NOT NULL)
            OR (NOT expected.is_partial AND i.indpred IS NULL));

    IF valid_indexes <> 3 THEN
        RAISE EXCEPTION 'Expected 3 valid E07 escalation indexes, found %.',
            valid_indexes;
    END IF;

    history_function := pg_catalog.to_regprocedure(
        'app.prevent_grievance_escalation_history_mutation()'
    )::oid;
    SELECT COUNT(*)
      INTO enabled_triggers
      FROM (
          VALUES
              ('trg_grievance_escalation_history_prevent_update', 19),
              ('trg_grievance_escalation_history_prevent_delete', 11),
              ('trg_grievance_escalation_history_prevent_truncate', 34)
      ) AS expected(trigger_name, trigger_type)
      JOIN pg_catalog.pg_trigger AS t ON t.tgname = expected.trigger_name
      JOIN pg_catalog.pg_class AS c ON c.oid = t.tgrelid
      JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
     WHERE n.nspname = 'app'
       AND c.relname = 'grievance_escalation_history'
       AND NOT t.tgisinternal
       AND t.tgenabled = 'O'
       AND t.tgfoid = history_function
       AND t.tgtype = expected.trigger_type;

    IF enabled_triggers <> 3 THEN
        RAISE EXCEPTION 'Expected 3 enabled append-only E07 history triggers, found %.',
            enabled_triggers;
    END IF;

    FOREACH target_table_name IN ARRAY ARRAY[
        'grievance_escalation_state',
        'grievance_escalation_history'
    ]
    LOOP
        table_oid := pg_catalog.to_regclass('app.' || target_table_name)::oid;
        IF NOT EXISTS (
            SELECT 1
            FROM pg_catalog.pg_class AS c
            WHERE c.oid = table_oid
              AND c.relrowsecurity IS TRUE
        ) OR EXISTS (
            SELECT 1
            FROM pg_catalog.pg_policies AS pol
            WHERE pol.schemaname = 'app'
              AND pol.tablename = target_table_name
        ) OR EXISTS (
            SELECT 1
            FROM pg_catalog.aclexplode(
                COALESCE(
                    (SELECT c.relacl FROM pg_catalog.pg_class AS c WHERE c.oid = table_oid),
                    pg_catalog.acldefault(
                        'r',
                        (SELECT c.relowner FROM pg_catalog.pg_class AS c WHERE c.oid = table_oid)
                    )
                )
            ) AS acl
            WHERE acl.grantee = 0
        ) OR EXISTS (
            SELECT 1
            FROM pg_catalog.pg_roles AS r
            WHERE r.rolname IN ('anon', 'authenticated')
              AND (
                  pg_catalog.has_table_privilege(r.rolname, table_oid, 'SELECT')
                  OR pg_catalog.has_table_privilege(r.rolname, table_oid, 'INSERT')
                  OR pg_catalog.has_table_privilege(r.rolname, table_oid, 'UPDATE')
                  OR pg_catalog.has_table_privilege(r.rolname, table_oid, 'DELETE')
                  OR pg_catalog.has_table_privilege(r.rolname, table_oid, 'TRUNCATE')
                  OR pg_catalog.has_any_column_privilege(r.rolname, table_oid, 'SELECT')
                  OR pg_catalog.has_any_column_privilege(r.rolname, table_oid, 'INSERT')
                  OR pg_catalog.has_any_column_privilege(r.rolname, table_oid, 'UPDATE')
              )
        ) OR EXISTS (
            SELECT 1
            FROM information_schema.role_column_grants AS grants
            WHERE grants.table_schema = 'app'
              AND grants.table_name = target_table_name
              AND grants.grantee IN ('PUBLIC', 'anon', 'authenticated')
        ) THEN
            RAISE EXCEPTION 'E07 table app.% failed its RLS/client privilege check.',
                target_table_name;
        END IF;
    END LOOP;

    IF EXISTS (
        SELECT 1
        FROM pg_catalog.pg_proc AS p
        WHERE p.oid = history_function
          AND (
              p.prosecdef IS DISTINCT FROM false
              OR p.prorettype <> 'trigger'::regtype
              OR p.prolang <> (
                  SELECT l.oid
                  FROM pg_catalog.pg_language AS l
                  WHERE l.lanname = 'plpgsql'
              )
              OR ARRAY(
                  SELECT pg_catalog.replace(cfg, ' ', '')
                  FROM pg_catalog.unnest(
                      COALESCE(p.proconfig, ARRAY[]::text[])
                  ) AS cfg
              ) IS DISTINCT FROM ARRAY['search_path=pg_catalog']::text[]
              OR p.proacl IS NULL
              OR EXISTS (
                  SELECT 1
                  FROM pg_catalog.aclexplode(p.proacl) AS acl
                  WHERE acl.grantee = 0
                    AND acl.privilege_type = 'EXECUTE'
              )
              OR EXISTS (
                  SELECT 1
                  FROM pg_catalog.pg_roles AS r
                  WHERE r.rolname IN ('anon', 'authenticated')
                    AND pg_catalog.has_function_privilege(r.rolname, p.oid, 'EXECUTE')
              )
          )
    ) THEN
        RAISE EXCEPTION 'E07 history trigger function has an unsafe privilege configuration.';
    END IF;
END;
$verify$;

COMMIT;
