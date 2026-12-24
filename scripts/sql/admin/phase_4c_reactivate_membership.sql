-- Purpose: Controlled reactivation of an existing inactive department membership.
-- Required operator permissions: Privileged DB operator in Supabase SQL Editor.
-- Required inputs (set via SET LOCAL in Step 2; zero operational defaults):
--   app.allow_staff_provisioning : MUST be explicitly set to 'true' inside transaction.
--   app.target_user_id           : Existing active STAFF user UUID (non-placeholder).
--   app.target_department_id     : Valid department identifier (e.g. 'D001').
--   app.expected_department_role : 'OFFICER' or 'SUPERVISOR' matching the stored inactive row.
-- Safety instructions:
--   Ships fail-closed with all configuration reset transaction-locally before Step 2.
--   Does NOT reactivate disabled app.profiles rows automatically.
-- Transaction behavior: Single atomic BEGIN; ... COMMIT; transaction.

BEGIN;

-- Step 1: Transaction-local reset (blocks stale session-level settings automatically).
SET LOCAL app.allow_staff_provisioning = 'false';
SET LOCAL app.target_user_id = '';
SET LOCAL app.target_department_id = '';
SET LOCAL app.expected_department_role = '';

-- Step 2: Explicit operator configuration (uncomment and replace placeholders before running).
-- SET LOCAL app.allow_staff_provisioning = 'true';
-- SET LOCAL app.target_user_id = '11111111-1111-4111-8111-111111111111';
-- SET LOCAL app.target_department_id = 'D001';
-- SET LOCAL app.expected_department_role = 'OFFICER';

DO $$
DECLARE
    v_auth_flag text := pg_catalog.current_setting('app.allow_staff_provisioning', true);
    v_raw_user_id text := NULLIF(btrim(pg_catalog.current_setting('app.target_user_id', true)), '');
    v_department_id text := NULLIF(btrim(pg_catalog.current_setting('app.target_department_id', true)), '');
    v_expected_role text := NULLIF(btrim(pg_catalog.current_setting('app.expected_department_role', true)), '');

    v_user_id uuid;
    v_profile_role text;
    v_profile_active boolean;
    v_dept_exists boolean;
    v_membership_id uuid;
    v_stored_role text;
    v_is_active boolean;
BEGIN
    IF v_auth_flag IS DISTINCT FROM 'true' THEN
        RAISE EXCEPTION 'Explicit authorization required before reactivating membership';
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

    IF v_expected_role IS NULL OR v_expected_role NOT IN ('OFFICER', 'SUPERVISOR') THEN
        RAISE EXCEPTION 'Valid expected department role (OFFICER or SUPERVISOR) is required';
    END IF;

    SELECT p.platform_role, p.is_active
      INTO v_profile_role, v_profile_active
      FROM app.profiles AS p
     WHERE p.id = v_user_id
     FOR UPDATE;

    IF v_profile_role IS NULL THEN
        RAISE EXCEPTION 'Target profile does not exist';
    END IF;
    IF v_profile_active IS NOT TRUE THEN
        RAISE EXCEPTION 'Inactive application profiles are not reactivated automatically';
    END IF;
    IF v_profile_role <> 'STAFF' THEN
        RAISE EXCEPTION 'Reactivation requires STAFF platform role';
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

    SELECT m.id, m.department_role, m.is_active
      INTO v_membership_id, v_stored_role, v_is_active
      FROM app.department_memberships AS m
     WHERE m.user_id = v_user_id
       AND m.department_id = v_department_id
     FOR UPDATE;

    IF v_membership_id IS NULL THEN
        RAISE EXCEPTION 'Target department membership does not exist';
    END IF;
    IF v_stored_role <> v_expected_role THEN
        RAISE EXCEPTION 'Stored role % does not match expected role %', v_stored_role, v_expected_role;
    END IF;

    IF v_is_active IS TRUE THEN
        RAISE NOTICE 'Membership already active; no changes applied';
    ELSE
        UPDATE app.department_memberships
           SET is_active = true
         WHERE id = v_membership_id
           AND is_active IS FALSE
           AND department_role = v_expected_role;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'Concurrent update prevented reactivation';
        END IF;
    END IF;
END;
$$;

COMMIT;
