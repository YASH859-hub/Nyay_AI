-- ============================================================
-- NYAY SAATHI
-- PHASE 6 — LANGGRAPH POSTGRESQL CHECKPOINTER SCHEMA (MIGRATION 009)
--
-- Review and execute manually in the hosted Supabase SQL Editor.
-- Compatible with langgraph-checkpoint-postgres==3.3.0 (v=0..9)
-- running inside the isolated `app` schema with RLS enabled and
-- zero `PUBLIC`, `anon`, or `authenticated` table privileges.
-- ============================================================

BEGIN;

SET LOCAL lock_timeout = '10s';
SET LOCAL statement_timeout = '60s';
SET LOCAL search_path = pg_catalog;

DO $prereq$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_namespace WHERE nspname = 'app'
    ) THEN
        RAISE EXCEPTION 'Required schema app is missing.';
    END IF;
    IF pg_catalog.to_regclass('app.profiles') IS NULL THEN
        RAISE EXCEPTION 'Required identity table app.profiles is missing (apply migration 004 first).';
    END IF;
END;
$prereq$;

CREATE TABLE IF NOT EXISTS app.checkpoint_migrations (
    v integer PRIMARY KEY
);

CREATE TABLE IF NOT EXISTS app.checkpoints (
    thread_id text NOT NULL,
    checkpoint_ns text NOT NULL DEFAULT '',
    checkpoint_id text NOT NULL,
    parent_checkpoint_id text,
    type text,
    checkpoint jsonb NOT NULL,
    metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id)
);

CREATE TABLE IF NOT EXISTS app.checkpoint_blobs (
    thread_id text NOT NULL,
    checkpoint_ns text NOT NULL DEFAULT '',
    channel text NOT NULL,
    version text NOT NULL,
    type text NOT NULL,
    blob bytea,
    PRIMARY KEY (thread_id, checkpoint_ns, channel, version)
);

CREATE TABLE IF NOT EXISTS app.checkpoint_writes (
    thread_id text NOT NULL,
    checkpoint_ns text NOT NULL DEFAULT '',
    checkpoint_id text NOT NULL,
    task_id text NOT NULL,
    idx integer NOT NULL,
    channel text NOT NULL,
    type text,
    blob bytea NOT NULL,
    task_path text NOT NULL DEFAULT '',
    PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id, task_id, idx)
);

CREATE INDEX IF NOT EXISTS checkpoints_thread_id_idx
    ON app.checkpoints (thread_id);

CREATE INDEX IF NOT EXISTS checkpoint_blobs_thread_id_idx
    ON app.checkpoint_blobs (thread_id);

CREATE INDEX IF NOT EXISTS checkpoint_writes_thread_id_idx
    ON app.checkpoint_writes (thread_id);

INSERT INTO app.checkpoint_migrations (v)
VALUES (0), (1), (2), (3), (4), (5), (6), (7), (8), (9)
ON CONFLICT (v) DO NOTHING;

ALTER TABLE app.checkpoint_migrations ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.checkpoints ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.checkpoint_blobs ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.checkpoint_writes ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON TABLE app.checkpoint_migrations FROM PUBLIC;
REVOKE ALL ON TABLE app.checkpoints FROM PUBLIC;
REVOKE ALL ON TABLE app.checkpoint_blobs FROM PUBLIC;
REVOKE ALL ON TABLE app.checkpoint_writes FROM PUBLIC;

DO $grants$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'anon') THEN
        REVOKE ALL ON TABLE app.checkpoint_migrations FROM anon;
        REVOKE ALL ON TABLE app.checkpoints FROM anon;
        REVOKE ALL ON TABLE app.checkpoint_blobs FROM anon;
        REVOKE ALL ON TABLE app.checkpoint_writes FROM anon;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'authenticated') THEN
        REVOKE ALL ON TABLE app.checkpoint_migrations FROM authenticated;
        REVOKE ALL ON TABLE app.checkpoints FROM authenticated;
        REVOKE ALL ON TABLE app.checkpoint_blobs FROM authenticated;
        REVOKE ALL ON TABLE app.checkpoint_writes FROM authenticated;
    END IF;
END;
$grants$;

COMMIT;
