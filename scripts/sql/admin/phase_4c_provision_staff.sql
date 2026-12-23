-- Purpose: Atomically provision a Supabase Auth user as STAFF + OFFICER/SUPERVISOR for a department,
--          with optional controlled initial display_name assignment.
-- Required operator permissions: Privileged DB operator in Supabase SQL Editor; SET LOCAL settings are
--   safety confirmations only—actual authorization relies on database role privileges.
-- Required inputs (set via SET LOCAL in Step 2; zero operational defaults):
--   app.allow_staff_provisioning : MUST be explicitly set to 'true' in Step 2
--   app.target_user_id           : Existing auth.users.id UUID (non-placeholder)
--   app.target_department_id     : Existing app.department_directory.department_id (e.g. 'D001')
--   app.target_department_role   : 'OFFICER' or 'SUPERVISOR'
-- Optional input:
--   app.target_display_name      : Initial staff display name (2..120 trimmed Unicode chars, no control chars;
--                                  never silently overwrites an existing differing display_name)
-- Safety instructions:
--   Ships fail-closed with authorization disabled and all target inputs reset transaction-locally before Step 2.
--   Executing this script unedited cannot perform any mutation even if stale session-level settings exist.
-- Transaction behavior: Single atomic BEGIN; ... COMMIT; transaction; rolls back completely on any error.

BEGIN;

-- Step 1: Transaction-local reset (blocks stale session-level settings automatically).
SET LOCAL app.allow_staff_provisioning = 'false';
SET LOCAL app.target_user_id = '';
SET LOCAL app.target_department_id = '';
SET LOCAL app.target_department_role = '';
SET LOCAL app.target_display_name = '';

-- Step 2: Explicit operator configuration (uncomment and replace placeholders before running).
-- SET LOCAL app.allow_staff_provisioning = 'true';
-- SET LOCAL app.target_user_id = '11111111-1111-4111-8111-111111111111';
-- SET LOCAL app.target_department_id = 'D001';
-- SET LOCAL app.target_department_role = 'OFFICER';
-- SET LOCAL app.target_display_name = 'Staff Display Name';

DO $$
DECLARE
    v_auth_flag text := pg_catalog.current_setting('app.allow_staff_provisioning', true);
    v_raw_user_id text := NULLIF(btrim(pg_catalog.current_setting('app.target_user_id', true)), '');
    v_department_id text := NULLIF(btrim(pg_catalog.current_setting('app.target_department_id', true)), '');
    v_department_role text := NULLIF(btrim(pg_catalog.current_setting('app.target_department_role', true)), '');
    v_raw_display_name text := pg_catalog.current_setting('app.target_display_name', true);
    v_trimmed_display_name text := NULL;

    v_user_id uuid;
    v_auth_exists boolean;
    v_dept_exists boolean;
    v_profile_role text;
    v_profile_active boolean;
    v_existing_display_name text;
    v_existing_role text;
    v_existing_active boolean;
    v_final_role text;
    v_final_active boolean;
BEGIN
    IF v_auth_flag IS DISTINCT FROM 'true' THEN
        RAISE EXCEPTION 'Explicit authorization required before running staff provisioning';
    END IF;

    IF v_raw_user_id IS NULL THEN
        RAISE EXCEPTION 'Target user UUID is required';
    END IF;
    IF v_raw_user_id !~ '^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$' THEN
        RAISE EXCEPTION 'Malformed target user UUID';
    END IF;
    v_user_id := v_raw_user_id::uuid;
    IF v_user_id = '00000000-0000-0000-0000-000000000000'::uuid THEN
        RAISE EXCEPTION 'Placeholder zero UUID is rejected';
    END IF;

    IF v_department_id IS NULL THEN
        RAISE EXCEPTION 'Target department_id is required';
    END IF;

    IF v_department_role IS NULL OR v_department_role NOT IN ('OFFICER', 'SUPERVISOR') THEN
        RAISE EXCEPTION 'Valid department role (OFFICER or SUPERVISOR) is required';
    END IF;

    IF v_raw_display_name IS NOT NULL AND v_raw_display_name <> '' THEN
        IF v_raw_display_name ~ '[\x00-\x1F\x7F]' THEN
            RAISE EXCEPTION 'Display name must not contain control characters';
        END IF;
        v_trimmed_display_name := NULLIF(btrim(v_raw_display_name), '');
        IF v_trimmed_display_name IS NULL
           OR char_length(v_trimmed_display_name) < 2
           OR char_length(v_trimmed_display_name) > 120 THEN
            RAISE EXCEPTION 'Display name must be between 2 and 120 non-blank characters';
        END IF;
    END IF;

    SELECT EXISTS (SELECT 1 FROM auth.users AS u WHERE u.id = v_user_id)
      INTO v_auth_exists;
    IF NOT v_auth_exists THEN
        RAISE EXCEPTION 'Target auth.users record does not exist';
    END IF;

    SELECT p.platform_role, p.is_active, p.display_name
      INTO v_profile_role, v_profile_active, v_existing_display_name
      FROM app.profiles AS p
     WHERE p.id = v_user_id
     FOR UPDATE;

    IF v_profile_role IS NULL THEN
        RAISE EXCEPTION 'Target app.profiles record does not exist';
    END IF;
    IF v_profile_active IS NOT TRUE THEN
        RAISE EXCEPTION 'Inactive profile cannot be provisioned as staff';
    END IF;
    IF v_profile_role = 'ADMIN' THEN
        RAISE EXCEPTION 'Administrator profiles cannot be converted through staff provisioning';
    END IF;

    IF v_trimmed_display_name IS NOT NULL THEN
        IF v_existing_display_name IS NOT NULL AND v_existing_display_name <> v_trimmed_display_name THEN
            RAISE EXCEPTION 'Profile already has an existing display_name; refusing silent overwrite';
        END IF;
    END IF;

    SELECT EXISTS (
        SELECT 1
          FROM app.department_directory AS d
         WHERE d.department_id = v_department_id
    )
      INTO v_dept_exists;
    IF NOT v_dept_exists THEN
        RAISE EXCEPTION 'Target department does not exist: %', v_department_id;
    END IF;

    SELECT m.department_role, m.is_active
      INTO v_existing_role, v_existing_active
      FROM app.department_memberships AS m
     WHERE m.user_id = v_user_id
       AND m.department_id = v_department_id
     FOR UPDATE;

    IF FOUND THEN
        IF v_existing_active IS NOT TRUE THEN
            RAISE EXCEPTION 'Existing membership is inactive; use phase_4c_reactivate_membership.sql explicitly';
        END IF;
        IF v_existing_role <> v_department_role THEN
            RAISE EXCEPTION 'Existing active membership has role %; use phase_4c_change_department_role.sql explicitly', v_existing_role;
        END IF;
        IF v_profile_role <> 'STAFF' THEN
            RAISE EXCEPTION 'Inconsistent profile role % alongside active membership', v_profile_role;
        END IF;

        IF v_trimmed_display_name IS NOT NULL AND v_existing_display_name IS NULL THEN
            UPDATE app.profiles
               SET display_name = v_trimmed_display_name
             WHERE id = v_user_id
               AND display_name IS NULL;
        ELSE
            RAISE NOTICE 'Idempotent no-op: membership already provisioned with role %', v_department_role;
        END IF;
    ELSE
        IF v_profile_role = 'CITIZEN' THEN
            UPDATE app.profiles
               SET platform_role = 'STAFF',
                   display_name = COALESCE(display_name, v_trimmed_display_name)
             WHERE id = v_user_id
               AND platform_role = 'CITIZEN'
               AND is_active IS TRUE;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'Concurrent profile modification prevented promotion';
            END IF;
        ELSIF v_profile_role = 'STAFF' THEN
            IF v_trimmed_display_name IS NOT NULL AND v_existing_display_name IS NULL THEN
                UPDATE app.profiles
                   SET display_name = v_trimmed_display_name
                 WHERE id = v_user_id
                   AND display_name IS NULL;
            END IF;
        ELSE
            RAISE EXCEPTION 'Unsupported existing platform role: %', v_profile_role;
        END IF;

        INSERT INTO app.department_memberships (
            user_id,
            department_id,
            department_role,
            is_active
        )
        VALUES (
            v_user_id,
            v_department_id,
            v_department_role,
            true
        );
    END IF;

    SELECT p.platform_role, m.is_active
      INTO v_final_role, v_final_active
      FROM app.profiles AS p
      JOIN app.department_memberships AS m
        ON m.user_id = p.id
     WHERE p.id = v_user_id
       AND m.department_id = v_department_id
       AND m.department_role = v_department_role;

    IF v_final_role <> 'STAFF' OR v_final_active IS NOT TRUE THEN
        RAISE EXCEPTION 'Post-provisioning verification failed';
    END IF;
END;
$$;

COMMIT;
