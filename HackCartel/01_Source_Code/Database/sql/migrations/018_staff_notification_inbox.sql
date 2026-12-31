-- Migration 018: Officer / Staff In-App Notification Inbox Read Receipts
-- Non-destructive, idempotent migration (reserved 014-017 for parallel team extensions).
-- Adds per-user read-receipt persistence for app.notification_outbox without altering
-- existing notification outbox or delivery tables.
-- Security invariant: matches migrations 010-013 — RLS enabled with ALL privileges
-- revoked from PUBLIC, anon, and authenticated (backend-only authorized access).

BEGIN;

CREATE TABLE IF NOT EXISTS app.staff_notification_reads (
    notification_id UUID NOT NULL
        CONSTRAINT staff_notification_reads_notification_id_fkey
        REFERENCES app.notification_outbox (id)
        ON DELETE CASCADE
        ON UPDATE NO ACTION,
    user_id UUID NOT NULL
        CONSTRAINT staff_notification_reads_user_id_fkey
        REFERENCES app.profiles (id)
        ON DELETE CASCADE
        ON UPDATE NO ACTION,
    read_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT staff_notification_reads_pkey PRIMARY KEY (notification_id, user_id)
);

CREATE INDEX IF NOT EXISTS staff_notification_reads_user_read_idx
    ON app.staff_notification_reads (user_id, read_at DESC, notification_id);

ALTER TABLE app.staff_notification_reads ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON TABLE app.staff_notification_reads FROM PUBLIC;
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'anon') THEN
        REVOKE ALL ON TABLE app.staff_notification_reads FROM anon;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'authenticated') THEN
        REVOKE ALL ON TABLE app.staff_notification_reads FROM authenticated;
    END IF;
END
$$;

COMMIT;
