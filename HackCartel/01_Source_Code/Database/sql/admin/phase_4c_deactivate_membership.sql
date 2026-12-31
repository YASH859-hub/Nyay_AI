-- Purpose: Controlled deactivation of a single department membership without deleting history or profile.
-- Required operator permissions: Privileged DB operator in Supabase SQL Editor.
-- Required inputs (set via SET LOCAL in Step 2; zero operational defaults):
--   app.allow_staff_provisioning : MUST be explicitly set to 'true' inside transaction.
--   app.target_user_id           : Existing user UUID (non-placeholder).
--   app.target_department_id     : Department identifier (e.g. 'D001').
-- Safety instructions:
--   Ships fail-closed with all configuration reset transaction-locally before Step 2.
--   Preserves auth.users, app.profiles (remains STAFF), and all other department memberships.
-- Transaction behavior: Single atomic BEGIN; ... COMMIT; transaction.

BEGIN;

-- Step 1: Transaction-local reset (blocks stale session-level settings automatically).
SET LOCAL app.allow_staff_provisioning = 'false';
SET LOCAL app.target_user_id = '';
SET LOCAL app.target_department_id = '';

-- Step 2: Explicit operator configuration (uncomment and replace placeholders before running).
-- SET LOCAL app.allow_staff_provisioning = 'true';
-- SET LOCAL app.target_user_id = '11111111-1111-4111-8111-111111111111';
-- SET LOCAL app.target_department_id = 'D001';

DO $$
DECLARE
    v_auth_flag text := pg_catalog.current_setting('app.allow_staff_provisioning', true);
    v_raw_user_id text := NULLIF(btrim(pg_catalog.current_setting('app.target_user_id', true)), '');
    v_department_id text := NULLIF(btrim(pg_catalog.current_setting('app.target_department_id', true)), '');

    v_user_id uuid;
    v_membership_id uuid;
    v_is_active boolean;
BEGIN
    IF v_auth_flag IS DISTINCT FROM 'true' THEN
        RAISE EXCEPTION 'Explicit authorization required before deactivating membership';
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

    SELECT m.id, m.is_active
      INTO v_membership_id, v_is_active
      FROM app.department_memberships AS m
     WHERE m.user_id = v_user_id
       AND m.department_id = v_department_id
     FOR UPDATE;

    IF v_membership_id IS NULL THEN
        RAISE EXCEPTION 'Target department membership does not exist';
    END IF;

    IF v_is_active IS FALSE THEN
        RAISE NOTICE 'Membership already inactive; no changes applied';
    ELSE
        UPDATE app.department_memberships
           SET is_active = false
         WHERE id = v_membership_id
           AND is_active IS TRUE;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'Concurrent update prevented deactivation';
        END IF;
    END IF;
END;
$$;

COMMIT;
