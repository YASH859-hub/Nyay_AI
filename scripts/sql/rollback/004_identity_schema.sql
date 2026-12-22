-- Phase 4A rollback. MANUAL, REVIEWED, AND DESTRUCTIVE ONLY IF EMPTY.
-- Before running:
--   SET app.allow_identity_rollback = 'true';
-- This guard is session-local and must be set explicitly.

BEGIN;

DO $$
BEGIN
    IF pg_catalog.current_setting(
        'app.allow_identity_rollback',
        true
    ) IS DISTINCT FROM 'true' THEN
        RAISE EXCEPTION
            'Rollback blocked: explicit authorization required';
    END IF;
END;
$$;

DROP TRIGGER IF EXISTS provision_app_profile_after_auth_user ON auth.users;

DO $$
BEGIN
    IF to_regclass('app.department_memberships') IS NOT NULL
       AND EXISTS (SELECT 1 FROM app.department_memberships LIMIT 1) THEN
        RAISE EXCEPTION 'rollback blocked: app.department_memberships contains rows';
    END IF;
    IF to_regclass('app.profiles') IS NOT NULL
       AND EXISTS (SELECT 1 FROM app.profiles LIMIT 1) THEN
        RAISE EXCEPTION 'rollback blocked: app.profiles contains rows';
    END IF;
END;
$$;

DROP TRIGGER IF EXISTS department_memberships_set_updated_at ON app.department_memberships;
DROP TRIGGER IF EXISTS department_memberships_eligibility_check ON app.department_memberships;
DROP TRIGGER IF EXISTS profiles_set_updated_at ON app.profiles;
DROP TRIGGER IF EXISTS profiles_incompatible_change_check ON app.profiles;

DROP TABLE IF EXISTS app.department_memberships;
DROP TABLE IF EXISTS app.profiles;

DROP FUNCTION IF EXISTS app.ensure_department_membership_eligible();
DROP FUNCTION IF EXISTS app.prevent_incompatible_profile_changes();
DROP FUNCTION IF EXISTS app.set_identity_updated_at();
DROP FUNCTION IF EXISTS app.provision_auth_profile();

COMMIT;
