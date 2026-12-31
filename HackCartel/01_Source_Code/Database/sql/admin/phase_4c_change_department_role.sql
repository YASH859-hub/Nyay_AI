-- Purpose: Controlled change of an active staff department membership role (OFFICER <-> SUPERVISOR).
-- Required operator permissions: Privileged DB operator in Supabase SQL Editor.
-- Required inputs (set via SET LOCAL in Step 2; zero operational defaults):
--   app.allow_staff_provisioning : MUST be explicitly set to 'true' inside transaction.
--   app.target_user_id           : Existing STAFF user UUID (non-placeholder).
--   app.target_department_id     : Department identifier (e.g. 'D001').
--   app.expected_current_role    : 'OFFICER' or 'SUPERVISOR'.
--   app.requested_new_role       : 'SUPERVISOR' or 'OFFICER'.
-- Safety instructions:
--   Ships fail-closed with all configuration reset transaction-locally before Step 2.
--   Rejects stale expected_current_role, ADMIN, CITIZEN, or inactive accounts.
-- Transaction behavior: Single atomic BEGIN; ... COMMIT; transaction.

BEGIN;

-- Step 1: Transaction-local reset (blocks stale session-level settings automatically).
SET LOCAL app.allow_staff_provisioning = 'false';
SET LOCAL app.target_user_id = '';
SET LOCAL app.target_department_id = '';
SET LOCAL app.expected_current_role = '';
SET LOCAL app.requested_new_role = '';

-- Step 2: Explicit operator configuration (uncomment and replace placeholders before running).
-- SET LOCAL app.allow_staff_provisioning = 'true';
-- SET LOCAL app.target_user_id = '11111111-1111-4111-8111-111111111111';
-- SET LOCAL app.target_department_id = 'D001';
-- SET LOCAL app.expected_current_role = 'OFFICER';
-- SET LOCAL app.requested_new_role = 'SUPERVISOR';

DO $$
DECLARE
    v_auth_flag text := pg_catalog.current_setting('app.allow_staff_provisioning', true);
    v_raw_user_id text := NULLIF(btrim(pg_catalog.current_setting('app.target_user_id', true)), '');
    v_department_id text := NULLIF(btrim(pg_catalog.current_setting('app.target_department_id', true)), '');
    v_expected_current_role text := NULLIF(btrim(pg_catalog.current_setting('app.expected_current_role', true)), '');
    v_requested_new_role text := NULLIF(btrim(pg_catalog.current_setting('app.requested_new_role', true)), '');

    v_user_id uuid;
    v_profile_role text;
    v_profile_active boolean;
    v_membership_id uuid;
    v_current_role text;
    v_membership_active boolean;
BEGIN
    IF v_auth_flag IS DISTINCT FROM 'true' THEN
        RAISE EXCEPTION 'Explicit authorization required before changing department role';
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

    IF v_expected_current_role IS NULL
       OR v_expected_current_role NOT IN ('OFFICER', 'SUPERVISOR') THEN
        RAISE EXCEPTION 'Valid expected current department role is required';
    END IF;

    IF v_requested_new_role IS NULL
       OR v_requested_new_role NOT IN ('OFFICER', 'SUPERVISOR') THEN
        RAISE EXCEPTION 'Valid requested new department role is required';
    END IF;

    IF v_expected_current_role = v_requested_new_role THEN
        RAISE EXCEPTION 'Requested new role must differ from expected current role';
    END IF;

    SELECT p.platform_role, p.is_active
      INTO v_profile_role, v_profile_active
      FROM app.profiles AS p
     WHERE p.id = v_user_id
     FOR UPDATE;

    IF v_profile_role IS NULL THEN
        RAISE EXCEPTION 'Target profile does not exist';
    END IF;
    IF v_profile_active IS NOT TRUE OR v_profile_role <> 'STAFF' THEN
        RAISE EXCEPTION 'Role changes require an active STAFF profile';
    END IF;

    SELECT m.id, m.department_role, m.is_active
      INTO v_membership_id, v_current_role, v_membership_active
      FROM app.department_memberships AS m
     WHERE m.user_id = v_user_id
       AND m.department_id = v_department_id
     FOR UPDATE;

    IF v_membership_id IS NULL THEN
        RAISE EXCEPTION 'Target department membership does not exist';
    END IF;
    IF v_membership_active IS NOT TRUE THEN
        RAISE EXCEPTION 'Cannot change role of an inactive membership; reactivate explicitly first';
    END IF;
    IF v_current_role <> v_expected_current_role THEN
        RAISE EXCEPTION 'Expected current role % does not match stored role %', v_expected_current_role, v_current_role;
    END IF;

    UPDATE app.department_memberships
       SET department_role = v_requested_new_role
     WHERE id = v_membership_id
       AND is_active IS TRUE
       AND department_role = v_expected_current_role;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'Concurrent update prevented department role change';
    END IF;
END;
$$;

COMMIT;
