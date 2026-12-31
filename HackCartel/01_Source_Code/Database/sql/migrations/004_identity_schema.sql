-- Phase 4A: Supabase Auth identity database foundation.
-- Review and execute manually in the hosted Supabase SQL Editor.
-- This migration is deliberately not applied automatically.

BEGIN;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_namespace
        WHERE nspname = 'app'
    ) THEN
        RAISE EXCEPTION 'required schema app is missing';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_namespace
        WHERE nspname = 'auth'
    ) THEN
        RAISE EXCEPTION 'required schema auth is missing';
    END IF;
    IF to_regclass('auth.users') IS NULL THEN
        RAISE EXCEPTION 'required table auth.users is missing';
    END IF;
END;
$$;

DO $$
BEGIN
    IF to_regclass('app.department_directory') IS NULL THEN
        RAISE EXCEPTION 'required table app.department_directory is missing';
    END IF;
    IF to_regclass('app.talukas') IS NULL THEN
        RAISE EXCEPTION 'required table app.talukas is missing';
    END IF;
END;
$$;

DO $$
DECLARE
    department_type text;
    department_nullable text;
    taluka_type text;
    taluka_nullable text;
    auth_id_type text;
    taluka_pk_count integer;
BEGIN
    SELECT data_type, is_nullable
      INTO department_type, department_nullable
      FROM information_schema.columns
     WHERE table_schema = 'app'
       AND table_name = 'department_directory'
       AND column_name = 'department_id';
    IF department_type IS NULL
       OR department_type NOT IN ('text', 'character varying')
       OR department_nullable <> 'NO' THEN
        RAISE EXCEPTION 'app.department_directory.department_id must be a NOT NULL text-compatible key';
    END IF;

    SELECT data_type, is_nullable
      INTO taluka_type, taluka_nullable
      FROM information_schema.columns
     WHERE table_schema = 'app'
       AND table_name = 'talukas'
       AND column_name = 'name';
    IF taluka_type IS NULL
       OR taluka_type NOT IN ('text', 'character varying')
       OR taluka_nullable <> 'NO' THEN
        RAISE EXCEPTION 'app.talukas.name must be an existing NOT NULL text-compatible key';
    END IF;

    SELECT COUNT(*)
      INTO taluka_pk_count
      FROM information_schema.table_constraints tc
      JOIN information_schema.key_column_usage kc
        ON kc.constraint_name = tc.constraint_name
       AND kc.constraint_schema = tc.constraint_schema
     WHERE tc.table_schema = 'app'
       AND tc.table_name = 'talukas'
       AND tc.constraint_type = 'PRIMARY KEY'
       AND kc.column_name = 'name';
    IF taluka_pk_count <> 1 THEN
        RAISE EXCEPTION 'app.talukas.name must be the existing primary key';
    END IF;

    SELECT data_type
      INTO auth_id_type
      FROM information_schema.columns
     WHERE table_schema = 'auth'
       AND table_name = 'users'
       AND column_name = 'id';
    IF auth_id_type <> 'uuid' THEN
        RAISE EXCEPTION 'auth.users.id must be UUID';
    END IF;
END;
$$;

DO $$
BEGIN
    IF to_regclass('app.profiles') IS NULL THEN
        CREATE TABLE app.profiles (
            id uuid PRIMARY KEY
                REFERENCES auth.users(id) ON DELETE RESTRICT,
            display_name varchar(120),
            platform_role text NOT NULL DEFAULT 'CITIZEN',
            preferred_language text NOT NULL DEFAULT 'mr',
            taluka_name text,
            is_active boolean NOT NULL DEFAULT true,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT profiles_display_name_check
                CHECK (
                    display_name IS NULL
                    OR (
                        btrim(display_name) <> ''
                        AND char_length(display_name) <= 120
                    )
                ),
            CONSTRAINT profiles_platform_role_check
                CHECK (platform_role IN ('CITIZEN', 'STAFF', 'ADMIN')),
            CONSTRAINT profiles_preferred_language_check
                CHECK (preferred_language IN ('mr', 'hi', 'en')),
            CONSTRAINT profiles_taluka_name_fkey
                FOREIGN KEY (taluka_name)
                REFERENCES app.talukas(name)
                ON DELETE RESTRICT
        );
    ELSE
        IF NOT EXISTS (
            SELECT 1 FROM information_schema.columns
            WHERE table_schema='app' AND table_name='profiles'
              AND column_name='id' AND data_type='uuid'
        ) THEN RAISE EXCEPTION 'existing app.profiles.id is incompatible'; END IF;
        IF NOT EXISTS (
            SELECT 1 FROM pg_constraint
            WHERE conrelid='app.profiles'::regclass
              AND contype='p'
        ) THEN RAISE EXCEPTION 'existing app.profiles primary key is missing'; END IF;
    END IF;
END;
$$;

DO $$
BEGIN
    IF to_regclass('app.department_memberships') IS NULL THEN
        CREATE TABLE app.department_memberships (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            user_id uuid NOT NULL
                REFERENCES app.profiles(id) ON DELETE RESTRICT,
            department_id text NOT NULL
                REFERENCES app.department_directory(department_id) ON DELETE RESTRICT,
            department_role text NOT NULL,
            is_active boolean NOT NULL DEFAULT true,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT department_memberships_department_role_check
                CHECK (department_role IN ('OFFICER', 'SUPERVISOR')),
            CONSTRAINT department_memberships_user_department_key
                UNIQUE (user_id, department_id)
        );
    ELSE
        IF NOT EXISTS (
            SELECT 1 FROM information_schema.columns
            WHERE table_schema='app' AND table_name='department_memberships'
              AND column_name='id' AND data_type='uuid'
        ) THEN RAISE EXCEPTION 'existing app.department_memberships.id is incompatible'; END IF;
        IF NOT EXISTS (
            SELECT 1 FROM pg_constraint
            WHERE conrelid='app.department_memberships'::regclass
              AND contype='p'
        ) THEN RAISE EXCEPTION 'existing app.department_memberships primary key is missing'; END IF;
    END IF;
END;
$$;

CREATE INDEX IF NOT EXISTS profiles_platform_role_active_idx
    ON app.profiles (platform_role)
    WHERE is_active;

CREATE INDEX IF NOT EXISTS profiles_taluka_name_idx
    ON app.profiles (taluka_name)
    WHERE taluka_name IS NOT NULL;

CREATE INDEX IF NOT EXISTS department_memberships_active_department_role_idx
    ON app.department_memberships (department_id, department_role, user_id)
    WHERE is_active;

CREATE INDEX IF NOT EXISTS department_memberships_active_user_idx
    ON app.department_memberships (user_id, department_id)
    WHERE is_active;

CREATE OR REPLACE FUNCTION app.set_identity_updated_at()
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

REVOKE EXECUTE ON FUNCTION app.set_identity_updated_at() FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION app.set_identity_updated_at() FROM anon;
REVOKE EXECUTE ON FUNCTION app.set_identity_updated_at() FROM authenticated;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_trigger t
        WHERE t.tgrelid='app.profiles'::regclass
          AND NOT t.tgisinternal
          AND t.tgname='profiles_set_updated_at'
    ) THEN
        CREATE TRIGGER profiles_set_updated_at
        BEFORE UPDATE ON app.profiles
        FOR EACH ROW EXECUTE FUNCTION app.set_identity_updated_at();
    END IF;

    IF NOT EXISTS (
        SELECT 1
        FROM pg_trigger t
        WHERE t.tgrelid='app.department_memberships'::regclass
          AND NOT t.tgisinternal
          AND t.tgname='department_memberships_set_updated_at'
    ) THEN
        CREATE TRIGGER department_memberships_set_updated_at
        BEFORE UPDATE ON app.department_memberships
        FOR EACH ROW EXECUTE FUNCTION app.set_identity_updated_at();
    END IF;
END;
$$;

CREATE OR REPLACE FUNCTION app.ensure_department_membership_eligible()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $$
DECLARE
    role_value text;
    active_value boolean;
BEGIN
    SELECT p.platform_role, p.is_active
      INTO role_value, active_value
      FROM app.profiles AS p
     WHERE p.id = NEW.user_id
     FOR SHARE;

    IF role_value IS NULL THEN
        RAISE EXCEPTION 'department membership requires an existing app profile';
    END IF;
    IF role_value = 'CITIZEN' THEN
        RAISE EXCEPTION 'citizen profiles cannot hold department memberships';
    END IF;
    IF active_value IS NOT TRUE THEN
        RAISE EXCEPTION 'inactive profiles cannot hold department memberships';
    END IF;
    RETURN NEW;
END;
$$;

REVOKE EXECUTE ON FUNCTION app.ensure_department_membership_eligible() FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION app.ensure_department_membership_eligible() FROM anon;
REVOKE EXECUTE ON FUNCTION app.ensure_department_membership_eligible() FROM authenticated;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_trigger t
        WHERE t.tgrelid='app.department_memberships'::regclass
          AND NOT t.tgisinternal
          AND t.tgname='department_memberships_eligibility_check'
    ) THEN
        CREATE TRIGGER department_memberships_eligibility_check
        BEFORE INSERT OR UPDATE OF user_id, is_active
        ON app.department_memberships
        FOR EACH ROW
        EXECUTE FUNCTION app.ensure_department_membership_eligible();
    END IF;
END;
$$;

CREATE OR REPLACE FUNCTION app.prevent_incompatible_profile_changes()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $$
BEGIN
    IF NEW.platform_role = 'CITIZEN'
       OR NEW.is_active IS FALSE THEN
        IF EXISTS (
            SELECT 1
            FROM app.department_memberships AS m
            WHERE m.user_id = NEW.id
              AND m.is_active
        ) THEN
            RAISE EXCEPTION 'profile cannot become inactive or citizen while active department memberships exist';
        END IF;
    END IF;
    RETURN NEW;
END;
$$;

REVOKE EXECUTE ON FUNCTION app.prevent_incompatible_profile_changes() FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION app.prevent_incompatible_profile_changes() FROM anon;
REVOKE EXECUTE ON FUNCTION app.prevent_incompatible_profile_changes() FROM authenticated;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_trigger t
        WHERE t.tgrelid='app.profiles'::regclass
          AND NOT t.tgisinternal
          AND t.tgname='profiles_incompatible_change_check'
    ) THEN
        CREATE TRIGGER profiles_incompatible_change_check
        BEFORE UPDATE OF platform_role, is_active
        ON app.profiles
        FOR EACH ROW
        EXECUTE FUNCTION app.prevent_incompatible_profile_changes();
    END IF;
END;
$$;

CREATE OR REPLACE FUNCTION app.provision_auth_profile()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $$
BEGIN
    INSERT INTO app.profiles (id)
    VALUES (NEW.id)
    ON CONFLICT (id) DO NOTHING;
    RETURN NEW;
EXCEPTION
    WHEN others THEN
        RAISE;
END;
$$;

REVOKE EXECUTE ON FUNCTION app.provision_auth_profile() FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION app.provision_auth_profile() FROM anon;
REVOKE EXECUTE ON FUNCTION app.provision_auth_profile() FROM authenticated;

DO $$
DECLARE
    existing_count integer;
BEGIN
    SELECT COUNT(*)
      INTO existing_count
      FROM pg_trigger t
      JOIN pg_class c ON c.oid = t.tgrelid
      JOIN pg_namespace n ON n.oid = c.relnamespace
     WHERE n.nspname = 'auth'
       AND c.relname = 'users'
       AND NOT t.tgisinternal
       AND pg_get_triggerdef(t.oid) ILIKE '%app.provision_auth_profile%';

    IF existing_count = 0 THEN
        CREATE TRIGGER provision_app_profile_after_auth_user
        AFTER INSERT ON auth.users
        FOR EACH ROW
        EXECUTE FUNCTION app.provision_auth_profile();
    END IF;
END;
$$;

ALTER TABLE app.profiles ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.department_memberships ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON TABLE app.profiles FROM PUBLIC;
REVOKE ALL ON TABLE app.department_memberships FROM PUBLIC;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname='anon') THEN
        REVOKE ALL ON TABLE app.profiles FROM anon;
        REVOKE ALL ON TABLE app.department_memberships FROM anon;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname='authenticated') THEN
        REVOKE ALL ON TABLE app.profiles FROM authenticated;
        REVOKE ALL ON TABLE app.department_memberships FROM authenticated;
    END IF;
END;
$$;

COMMIT;
