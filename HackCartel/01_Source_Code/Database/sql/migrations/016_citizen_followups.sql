-- Migration 016: Extension 05 — Silent Citizens and Poor Connectivity
-- Durable citizen follow-up lifecycle, append-only audit events, transactional reminder claims,
-- and notification outbox event-type/template extensions.
--
-- Safety invariants:
--   - Transactional and idempotently re-runnable (CREATE IF NOT EXISTS / guarded DO blocks).
--   - Does not modify historical migrations 004-013 or 018.
--   - RLS enabled + ALL privileges revoked from PUBLIC, anon, and authenticated (PG17 + Supabase portable).
--   - Append-only trigger on app.citizen_followup_events (SECURITY INVOKER, SET search_path = pg_catalog).

BEGIN;

-- ---------------------------------------------------------------------------
-- 1. app.citizen_followups — Durable follow-up lifecycle independent of grievance status
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS app.citizen_followups (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    grievance_id UUID NOT NULL
        CONSTRAINT citizen_followups_grievance_id_fkey
        REFERENCES app.grievances (id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    followup_type TEXT NOT NULL
        CONSTRAINT citizen_followups_type_check
        CHECK (
            followup_type IN (
                'MISSING_INFORMATION',
                'INVALID_INFORMATION',
                'CITIZEN_CLARIFICATION',
                'ADDITIONAL_EVIDENCE',
                'RESOLUTION_CONFIRMATION'
            )
        ),
    request_generation INTEGER NOT NULL DEFAULT 1
        CONSTRAINT citizen_followups_generation_check
        CHECK (request_generation >= 1),
    status TEXT NOT NULL DEFAULT 'AWAITING_RESPONSE'
        CONSTRAINT citizen_followups_status_check
        CHECK (
            status IN (
                'AWAITING_RESPONSE',
                'REMINDER_SCHEDULED',
                'REMINDER_SENT',
                'RESPONSE_RECEIVED',
                'ACTION_REQUIRED',
                'HUMAN_REVIEW_REQUIRED',
                'CANCELLED',
                'SUPERSEDED',
                'COMPLETED'
            )
        ),
    requested_field_ids TEXT[] NOT NULL DEFAULT ARRAY[]::TEXT[],
    policy_version TEXT NOT NULL DEFAULT 'V1',
    policy_revision TEXT NULL,
    policy_event_id UUID NULL,
    original_requested_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    response_due_at TIMESTAMPTZ NULL,
    next_reminder_at TIMESTAMPTZ NULL,
    last_reminder_at TIMESTAMPTZ NULL,
    reminder_count INTEGER NOT NULL DEFAULT 0
        CONSTRAINT citizen_followups_reminder_count_check
        CHECK (reminder_count >= 0),
    maximum_reminders INTEGER NOT NULL DEFAULT 3
        CONSTRAINT citizen_followups_max_reminders_check
        CHECK (maximum_reminders >= 0 AND maximum_reminders <= 20),
    urgency_level TEXT NOT NULL DEFAULT 'ORDINARY'
        CONSTRAINT citizen_followups_urgency_check
        CHECK (urgency_level IN ('ORDINARY', 'ELEVATED', 'CRITICAL')),
    is_sensitive_masked BOOLEAN NOT NULL DEFAULT FALSE,
    human_review_required BOOLEAN NOT NULL DEFAULT FALSE,
    human_review_reason TEXT NULL,
    human_acknowledged_at TIMESTAMPTZ NULL,
    human_acknowledged_by UUID NULL
        CONSTRAINT citizen_followups_acknowledged_by_fkey
        REFERENCES app.profiles (id)
        ON DELETE SET NULL
        ON UPDATE NO ACTION,
    responded_at TIMESTAMPTZ NULL,
    completed_at TIMESTAMPTZ NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    version INTEGER NOT NULL DEFAULT 1
        CONSTRAINT citizen_followups_version_check
        CHECK (version >= 1),
    CONSTRAINT citizen_followups_grievance_type_gen_key
        UNIQUE (grievance_id, followup_type, request_generation)
);

-- At most ONE active follow-up per (grievance_id, followup_type)
CREATE UNIQUE INDEX IF NOT EXISTS citizen_followups_active_unique_idx
    ON app.citizen_followups (grievance_id, followup_type)
    WHERE status IN (
        'AWAITING_RESPONSE',
        'REMINDER_SCHEDULED',
        'REMINDER_SENT',
        'ACTION_REQUIRED',
        'HUMAN_REVIEW_REQUIRED'
    );

-- Efficient pending-reminder sweep index
CREATE INDEX IF NOT EXISTS citizen_followups_due_reminder_idx
    ON app.citizen_followups (next_reminder_at ASC, id ASC)
    WHERE status IN ('AWAITING_RESPONSE', 'REMINDER_SCHEDULED', 'REMINDER_SENT', 'ACTION_REQUIRED')
      AND next_reminder_at IS NOT NULL;

CREATE INDEX IF NOT EXISTS citizen_followups_grievance_created_idx
    ON app.citizen_followups (grievance_id, created_at DESC, id DESC);

CREATE INDEX IF NOT EXISTS citizen_followups_human_review_idx
    ON app.citizen_followups (human_review_required, urgency_level, original_requested_at ASC, id ASC)
    WHERE status IN ('AWAITING_RESPONSE', 'REMINDER_SCHEDULED', 'REMINDER_SENT', 'ACTION_REQUIRED', 'HUMAN_REVIEW_REQUIRED');

-- ---------------------------------------------------------------------------
-- 2. app.citizen_followup_events — Append-only follow-up audit history
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS app.citizen_followup_events (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    followup_id UUID NOT NULL
        CONSTRAINT citizen_followup_events_followup_id_fkey
        REFERENCES app.citizen_followups (id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    grievance_id UUID NOT NULL
        CONSTRAINT citizen_followup_events_grievance_id_fkey
        REFERENCES app.grievances (id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    event_type TEXT NOT NULL
        CONSTRAINT citizen_followup_events_type_check
        CHECK (
            event_type IN (
                'FOLLOWUP_CREATED',
                'REMINDER_SCHEDULED',
                'REMINDER_SENT',
                'RESPONSE_RECEIVED',
                'PARTIAL_RESPONSE_RECEIVED',
                'HUMAN_INTERVENTION_FLAGGED',
                'HUMAN_ACKNOWLEDGED',
                'FOLLOWUP_SUPERSEDED',
                'FOLLOWUP_CANCELLED',
                'FOLLOWUP_COMPLETED'
            )
        ),
    actor_role TEXT NOT NULL
        CONSTRAINT citizen_followup_events_actor_role_check
        CHECK (actor_role IN ('CITIZEN', 'OFFICER', 'SUPERVISOR', 'ADMIN', 'SYSTEM', 'AI_SYSTEM')),
    actor_user_id UUID NULL
        CONSTRAINT citizen_followup_events_actor_user_id_fkey
        REFERENCES app.profiles (id)
        ON DELETE SET NULL
        ON UPDATE NO ACTION,
    reason_code TEXT NULL,
    summary_redacted TEXT NOT NULL,
    policy_revision TEXT NULL,
    occurred_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS citizen_followup_events_followup_occurred_idx
    ON app.citizen_followup_events (followup_id, occurred_at ASC, id ASC);

CREATE INDEX IF NOT EXISTS citizen_followup_events_grievance_occurred_idx
    ON app.citizen_followup_events (grievance_id, occurred_at DESC, id DESC);

-- Append-only immutability trigger (hardened SECURITY INVOKER + pg_catalog search_path)
CREATE OR REPLACE FUNCTION app.enforce_citizen_followup_events_append_only()
RETURNS TRIGGER
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog
AS $fn$
BEGIN
    RAISE EXCEPTION 'app.citizen_followup_events is append-only; % is prohibited', TG_OP
        USING ERRCODE = 'P0001';
END;
$fn$;

DO $trig$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_catalog.pg_trigger
        WHERE tgname = 'trg_citizen_followup_events_append_only'
          AND tgrelid = 'app.citizen_followup_events'::regclass
          AND NOT tgisinternal
    ) THEN
        CREATE TRIGGER trg_citizen_followup_events_append_only
            BEFORE UPDATE OR DELETE ON app.citizen_followup_events
            FOR EACH ROW
            EXECUTE FUNCTION app.enforce_citizen_followup_events_append_only();
    END IF;

    IF NOT EXISTS (
        SELECT 1
        FROM pg_catalog.pg_trigger
        WHERE tgname = 'trg_citizen_followup_events_no_truncate'
          AND tgrelid = 'app.citizen_followup_events'::regclass
          AND NOT tgisinternal
    ) THEN
        CREATE TRIGGER trg_citizen_followup_events_no_truncate
            BEFORE TRUNCATE ON app.citizen_followup_events
            FOR EACH STATEMENT
            EXECUTE FUNCTION app.enforce_citizen_followup_events_append_only();
    END IF;
END;
$trig$;

-- ---------------------------------------------------------------------------
-- 3. app.citizen_reminder_claims — Transactional idempotency & worker claim table
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS app.citizen_reminder_claims (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    idempotency_key TEXT NOT NULL
        CONSTRAINT citizen_reminder_claims_idempotency_key_key UNIQUE,
    followup_id UUID NOT NULL
        CONSTRAINT citizen_reminder_claims_followup_id_fkey
        REFERENCES app.citizen_followups (id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    grievance_id UUID NOT NULL
        CONSTRAINT citizen_reminder_claims_grievance_id_fkey
        REFERENCES app.grievances (id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    request_generation INTEGER NOT NULL
        CONSTRAINT citizen_reminder_claims_generation_check
        CHECK (request_generation >= 1),
    reminder_sequence INTEGER NOT NULL
        CONSTRAINT citizen_reminder_claims_sequence_check
        CHECK (reminder_sequence >= 0),
    claim_kind TEXT NOT NULL DEFAULT 'REMINDER'
        CONSTRAINT citizen_reminder_claims_kind_check
        CHECK (claim_kind IN ('INITIAL_REQUEST', 'REMINDER', 'HUMAN_INTERVENTION')),
    outbox_id UUID NULL
        CONSTRAINT citizen_reminder_claims_outbox_id_fkey
        REFERENCES app.notification_outbox (id)
        ON DELETE RESTRICT
        ON UPDATE NO ACTION,
    claimed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT citizen_reminder_claims_unique_seq_key
        UNIQUE (followup_id, request_generation, claim_kind, reminder_sequence)
);

CREATE INDEX IF NOT EXISTS citizen_reminder_claims_followup_idx
    ON app.citizen_reminder_claims (followup_id, claimed_at DESC, id DESC);

-- ---------------------------------------------------------------------------
-- 4. Extend app.notification_outbox constraints safely for E05 event types & templates
--    (Preserves all Phase 6.2 values; never modifies historical migration 010)
-- ---------------------------------------------------------------------------
DO $ext_outbox$
BEGIN
    IF EXISTS (
        SELECT 1
        FROM pg_catalog.pg_constraint con
        JOIN pg_catalog.pg_class c ON c.oid = con.conrelid
        JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'app'
          AND c.relname = 'notification_outbox'
          AND con.conname = 'notification_outbox_event_type_check'
    ) THEN
        ALTER TABLE app.notification_outbox
            DROP CONSTRAINT notification_outbox_event_type_check;
    END IF;

    ALTER TABLE app.notification_outbox
        ADD CONSTRAINT notification_outbox_event_type_check
        CHECK (
            event_type IN (
                'GRIEVANCE_REGISTERED',
                'GRIEVANCE_ASSIGNED',
                'SLA_WARNING',
                'RESOLUTION_PROPOSED',
                'GRIEVANCE_REOPENED',
                'CITIZEN_INFORMATION_REQUESTED',
                'CITIZEN_REMINDER',
                'RESOLUTION_CONFIRMATION_REMINDER',
                'CITIZEN_RESPONSE_RECEIVED',
                'HUMAN_INTERVENTION_REQUIRED'
            )
        );

    IF EXISTS (
        SELECT 1
        FROM pg_catalog.pg_constraint con
        JOIN pg_catalog.pg_class c ON c.oid = con.conrelid
        JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'app'
          AND c.relname = 'notification_outbox'
          AND con.conname = 'notification_outbox_template_check'
    ) THEN
        ALTER TABLE app.notification_outbox
            DROP CONSTRAINT notification_outbox_template_check;
    END IF;

    ALTER TABLE app.notification_outbox
        ADD CONSTRAINT notification_outbox_template_check
        CHECK (
            template IN (
                'grievance_registered',
                'grievance_assigned',
                'sla_warning',
                'resolution_proposed',
                'grievance_reopened',
                'citizen_information_requested',
                'citizen_reminder',
                'resolution_confirmation_reminder',
                'citizen_response_received',
                'human_intervention_required'
            )
        );
END;
$ext_outbox$;

-- ---------------------------------------------------------------------------
-- 5. RLS & least-privilege isolation (no direct anon/authenticated access)
-- ---------------------------------------------------------------------------
ALTER TABLE app.citizen_followups ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.citizen_followup_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.citizen_reminder_claims ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON TABLE app.citizen_followups FROM PUBLIC;
REVOKE ALL ON TABLE app.citizen_followup_events FROM PUBLIC;
REVOKE ALL ON TABLE app.citizen_reminder_claims FROM PUBLIC;
REVOKE ALL ON FUNCTION app.enforce_citizen_followup_events_append_only() FROM PUBLIC;

DO $privs$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'anon') THEN
        REVOKE ALL ON TABLE app.citizen_followups FROM anon;
        REVOKE ALL ON TABLE app.citizen_followup_events FROM anon;
        REVOKE ALL ON TABLE app.citizen_reminder_claims FROM anon;
        REVOKE ALL ON FUNCTION app.enforce_citizen_followup_events_append_only() FROM anon;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'authenticated') THEN
        REVOKE ALL ON TABLE app.citizen_followups FROM authenticated;
        REVOKE ALL ON TABLE app.citizen_followup_events FROM authenticated;
        REVOKE ALL ON TABLE app.citizen_reminder_claims FROM authenticated;
        REVOKE ALL ON FUNCTION app.enforce_citizen_followup_events_append_only() FROM authenticated;
    END IF;
END;
$privs$;

COMMIT;
