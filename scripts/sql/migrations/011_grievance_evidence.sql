-- ============================================================
-- NYAY SAATHI
-- PHASE 6.3 — SECURE GRIEVANCE IMAGE EVIDENCE FOUNDATION (MIGRATION 011)
--
-- Database: PostgreSQL 17 / Supabase PostgreSQL
-- Schema: app
--
-- Additive transactional migration introducing metadata and append-only
-- audit history for private grievance image evidence stored in Supabase
-- Storage. Never stores raw image bytes, base64 payloads, EXIF/GPS data,
-- or signed URLs in PostgreSQL.
-- ============================================================

BEGIN;

SET LOCAL lock_timeout = '10s';
SET LOCAL statement_timeout = '60s';
SET LOCAL search_path = pg_catalog;

-- ============================================================
-- SECTION 01 — PREREQUISITE VALIDATION
-- ============================================================

DO $prereq$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_namespace WHERE nspname = 'app') THEN
        RAISE EXCEPTION 'Required schema app is missing.';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_namespace WHERE nspname = 'auth') THEN
        RAISE EXCEPTION 'Required schema auth is missing.';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'anon') THEN
        RAISE EXCEPTION 'Required database role anon is missing.';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'authenticated') THEN
        RAISE EXCEPTION 'Required database role authenticated is missing.';
    END IF;

    IF pg_catalog.to_regclass('app.profiles') IS NULL THEN
        RAISE EXCEPTION 'Required table app.profiles is missing (apply migration 004 first).';
    END IF;
    IF pg_catalog.to_regclass('app.grievances') IS NULL THEN
        RAISE EXCEPTION 'Required table app.grievances is missing (apply migration 006 first).';
    END IF;
    IF pg_catalog.to_regclass('app.grievance_assignments') IS NULL THEN
        RAISE EXCEPTION 'Required table app.grievance_assignments is missing (apply migration 007 first).';
    END IF;
    IF pg_catalog.to_regclass('app.grievance_resolutions') IS NULL THEN
        RAISE EXCEPTION 'Required table app.grievance_resolutions is missing (apply migration 007 first).';
    END IF;
    IF pg_catalog.to_regclass('app.grievance_feedback') IS NULL THEN
        RAISE EXCEPTION 'Required table app.grievance_feedback is missing (apply migration 008 first).';
    END IF;
    IF pg_catalog.to_regclass('app.grievance_reopenings') IS NULL THEN
        RAISE EXCEPTION 'Required table app.grievance_reopenings is missing (apply migration 008 first).';
    END IF;
END;
$prereq$;

-- ============================================================
-- SECTION 02 — EVIDENCE ATTACHMENT METADATA TABLE
-- ============================================================

CREATE TABLE IF NOT EXISTS app.grievance_attachments (
    id uuid PRIMARY KEY DEFAULT pg_catalog.gen_random_uuid(),
    grievance_id uuid NOT NULL,
    uploaded_by uuid NOT NULL,
    evidence_type text NOT NULL,
    assignment_id uuid NULL,
    resolution_id uuid NULL,
    feedback_id uuid NULL,
    reopening_id uuid NULL,
    storage_bucket text NOT NULL,
    storage_object_key text NOT NULL,
    thumbnail_object_key text NOT NULL,
    source_mime_type text NOT NULL,
    source_size_bytes integer NOT NULL,
    source_sha256 text NOT NULL,
    mime_type text NOT NULL,
    file_size_bytes integer NOT NULL,
    thumbnail_size_bytes integer NOT NULL,
    width integer NOT NULL,
    height integer NOT NULL,
    thumbnail_width integer NOT NULL,
    thumbnail_height integer NOT NULL,
    content_sha256 text NOT NULL,
    thumbnail_sha256 text NOT NULL,
    caption text NULL,
    upload_status text NOT NULL DEFAULT 'PENDING',
    idempotency_key uuid NULL,
    request_fingerprint text NOT NULL,
    failure_code text NULL,
    storage_object_written boolean NOT NULL DEFAULT false,
    thumbnail_object_written boolean NOT NULL DEFAULT false,
    upload_attempt_id uuid NULL,
    processing_lease_expires_at timestamptz NULL,
    pending_expires_at timestamptz NOT NULL,
    created_at timestamptz NOT NULL DEFAULT pg_catalog.now(),
    updated_at timestamptz NOT NULL DEFAULT pg_catalog.now(),
    finalized_at timestamptz NULL,
    deleted_at timestamptz NULL,
    deleted_by uuid NULL,
    version integer NOT NULL DEFAULT 1,
    CONSTRAINT grievance_attachments_id_grievance_key
        UNIQUE (id, grievance_id),
    CONSTRAINT grievance_attachments_storage_object_key_key
        UNIQUE (storage_object_key),
    CONSTRAINT grievance_attachments_thumbnail_object_key_key
        UNIQUE (thumbnail_object_key),
    CONSTRAINT grievance_attachments_grievance_id_fkey
        FOREIGN KEY (grievance_id) REFERENCES app.grievances(id)
        ON DELETE RESTRICT ON UPDATE NO ACTION,
    CONSTRAINT grievance_attachments_uploaded_by_fkey
        FOREIGN KEY (uploaded_by) REFERENCES app.profiles(id)
        ON DELETE RESTRICT ON UPDATE NO ACTION,
    CONSTRAINT grievance_attachments_assignment_id_fkey
        FOREIGN KEY (assignment_id) REFERENCES app.grievance_assignments(id)
        ON DELETE RESTRICT ON UPDATE NO ACTION,
    CONSTRAINT grievance_attachments_resolution_id_fkey
        FOREIGN KEY (resolution_id) REFERENCES app.grievance_resolutions(id)
        ON DELETE RESTRICT ON UPDATE NO ACTION,
    CONSTRAINT grievance_attachments_feedback_id_fkey
        FOREIGN KEY (feedback_id) REFERENCES app.grievance_feedback(id)
        ON DELETE RESTRICT ON UPDATE NO ACTION,
    CONSTRAINT grievance_attachments_reopening_id_fkey
        FOREIGN KEY (reopening_id) REFERENCES app.grievance_reopenings(id)
        ON DELETE RESTRICT ON UPDATE NO ACTION,
    CONSTRAINT grievance_attachments_deleted_by_fkey
        FOREIGN KEY (deleted_by) REFERENCES app.profiles(id)
        ON DELETE RESTRICT ON UPDATE NO ACTION,
    CONSTRAINT grievance_attachments_evidence_type_check
        CHECK (
            evidence_type IN (
                'CITIZEN_INITIAL',
                'CITIZEN_ADDITIONAL',
                'OFFICER_RESOLUTION',
                'CITIZEN_DISPUTE',
                'CITIZEN_REOPEN'
            )
        ),
    CONSTRAINT grievance_attachments_bucket_check
        CHECK (storage_bucket ~ '^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$'),
    CONSTRAINT grievance_attachments_object_key_check
        CHECK (
            storage_object_key ~ '^v1/[0-9a-f]{4}/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/image\.webp$'
        ),
    CONSTRAINT grievance_attachments_thumb_key_check
        CHECK (
            thumbnail_object_key ~ '^v1/[0-9a-f]{4}/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/thumbnail\.webp$'
        ),
    CONSTRAINT grievance_attachments_distinct_keys_check
        CHECK (storage_object_key <> thumbnail_object_key),
    CONSTRAINT grievance_attachments_source_mime_check
        CHECK (source_mime_type IN ('image/jpeg', 'image/png', 'image/webp')),
    CONSTRAINT grievance_attachments_source_size_check
        CHECK (source_size_bytes > 0 AND source_size_bytes <= 20971520),
    CONSTRAINT grievance_attachments_source_sha256_check
        CHECK (source_sha256 ~ '^[0-9a-f]{64}$'),
    CONSTRAINT grievance_attachments_mime_check
        CHECK (mime_type IN ('image/webp', 'image/jpeg', 'image/png')),
    CONSTRAINT grievance_attachments_file_size_check
        CHECK (file_size_bytes > 0 AND file_size_bytes <= 5242880),
    CONSTRAINT grievance_attachments_thumb_size_check
        CHECK (thumbnail_size_bytes > 0 AND thumbnail_size_bytes <= 5242880),
    CONSTRAINT grievance_attachments_dimensions_check
        CHECK (
            width > 0 AND width <= 8192
            AND height > 0 AND height <= 8192
            AND thumbnail_width > 0 AND thumbnail_width <= 1024
            AND thumbnail_height > 0 AND thumbnail_height <= 1024
        ),
    CONSTRAINT grievance_attachments_content_sha256_check
        CHECK (content_sha256 ~ '^[0-9a-f]{64}$'),
    CONSTRAINT grievance_attachments_thumb_sha256_check
        CHECK (thumbnail_sha256 ~ '^[0-9a-f]{64}$'),
    CONSTRAINT grievance_attachments_caption_check
        CHECK (
            caption IS NULL
            OR (
                pg_catalog.length(pg_catalog.btrim(caption)) BETWEEN 1 AND 300
                AND caption = pg_catalog.btrim(caption)
                AND pg_catalog.strpos(caption, '<') = 0
                AND pg_catalog.strpos(caption, '>') = 0
            )
        ),
    CONSTRAINT grievance_attachments_status_check
        CHECK (
            upload_status IN (
                'PENDING',
                'READY',
                'LINKED',
                'FAILED',
                'DELETE_PENDING',
                'DELETED',
                'EXPIRED'
            )
        ),
    CONSTRAINT grievance_attachments_fingerprint_check
        CHECK (request_fingerprint ~ '^[0-9a-f]{64}$'),
    CONSTRAINT grievance_attachments_failure_code_check
        CHECK (
            failure_code IS NULL
            OR (
                pg_catalog.length(pg_catalog.btrim(failure_code)) BETWEEN 1 AND 64
                AND failure_code = pg_catalog.btrim(failure_code)
            )
        ),
    CONSTRAINT grievance_attachments_timestamps_check
        CHECK (
            updated_at >= created_at
            AND pending_expires_at >= created_at
            AND (processing_lease_expires_at IS NULL OR processing_lease_expires_at >= created_at)
            AND (finalized_at IS NULL OR finalized_at >= created_at)
            AND (deleted_at IS NULL OR deleted_at >= created_at)
        ),
    CONSTRAINT grievance_attachments_state_fields_check
        CHECK (
            (upload_status = 'PENDING' AND deleted_at IS NULL AND deleted_by IS NULL)
            OR (
                upload_status = 'READY'
                AND storage_object_written IS TRUE
                AND thumbnail_object_written IS TRUE
                AND finalized_at IS NOT NULL
                AND deleted_at IS NULL
                AND deleted_by IS NULL
            )
            OR (
                upload_status = 'LINKED'
                AND storage_object_written IS TRUE
                AND thumbnail_object_written IS TRUE
                AND finalized_at IS NOT NULL
                AND deleted_at IS NULL
                AND deleted_by IS NULL
            )
            OR (upload_status = 'FAILED' AND deleted_at IS NULL AND deleted_by IS NULL)
            OR (upload_status = 'EXPIRED' AND deleted_at IS NULL AND deleted_by IS NULL)
            OR (upload_status = 'DELETE_PENDING')
            OR (
                upload_status = 'DELETED'
                AND deleted_at IS NOT NULL
                AND storage_object_written IS FALSE
                AND thumbnail_object_written IS FALSE
            )
        ),
    CONSTRAINT grievance_attachments_workflow_scope_check
        CHECK (
            (
                evidence_type IN ('CITIZEN_INITIAL', 'CITIZEN_ADDITIONAL')
                AND assignment_id IS NULL
                AND resolution_id IS NULL
                AND feedback_id IS NULL
                AND reopening_id IS NULL
            )
            OR (
                evidence_type = 'OFFICER_RESOLUTION'
                AND assignment_id IS NOT NULL
                AND feedback_id IS NULL
                AND reopening_id IS NULL
                AND (upload_status <> 'LINKED' OR resolution_id IS NOT NULL)
            )
            OR (
                evidence_type = 'CITIZEN_DISPUTE'
                AND assignment_id IS NULL
                AND resolution_id IS NOT NULL
                AND (upload_status <> 'LINKED' OR (feedback_id IS NOT NULL AND reopening_id IS NOT NULL))
            )
            OR (
                evidence_type = 'CITIZEN_REOPEN'
                AND assignment_id IS NULL
                AND resolution_id IS NOT NULL
                AND feedback_id IS NULL
                AND (upload_status <> 'LINKED' OR reopening_id IS NOT NULL)
            )
        ),
    CONSTRAINT grievance_attachments_version_check
        CHECK (version >= 1)
);

-- ============================================================
-- SECTION 03 — APPEND-ONLY EVIDENCE AUDIT TABLE
-- ============================================================

CREATE TABLE IF NOT EXISTS app.grievance_attachment_audit (
    id uuid PRIMARY KEY DEFAULT pg_catalog.gen_random_uuid(),
    attachment_id uuid NOT NULL,
    grievance_id uuid NOT NULL,
    event_type text NOT NULL,
    actor_user_id uuid NULL,
    actor_role text NOT NULL,
    variant text NULL,
    detail_code text NULL,
    occurred_at timestamptz NOT NULL DEFAULT pg_catalog.now(),
    CONSTRAINT grievance_attachment_audit_attachment_id_fkey
        FOREIGN KEY (attachment_id) REFERENCES app.grievance_attachments(id)
        ON DELETE RESTRICT ON UPDATE NO ACTION,
    CONSTRAINT grievance_attachment_audit_grievance_id_fkey
        FOREIGN KEY (grievance_id) REFERENCES app.grievances(id)
        ON DELETE RESTRICT ON UPDATE NO ACTION,
    CONSTRAINT grievance_attachment_audit_attachment_grievance_fkey
        FOREIGN KEY (attachment_id, grievance_id)
        REFERENCES app.grievance_attachments(id, grievance_id)
        ON DELETE RESTRICT ON UPDATE NO ACTION,
    CONSTRAINT grievance_attachment_audit_actor_user_id_fkey
        FOREIGN KEY (actor_user_id) REFERENCES app.profiles(id)
        ON DELETE RESTRICT ON UPDATE NO ACTION,
    CONSTRAINT grievance_attachment_audit_event_type_check
        CHECK (
            event_type IN (
                'UPLOAD_RESERVED',
                'UPLOAD_COMPLETED',
                'UPLOAD_FAILED',
                'EVIDENCE_LINKED',
                'EVIDENCE_DELETED',
                'ACCESS_AUTHORIZED',
                'ACCESS_DENIED',
                'SIGNED_ACCESS_ISSUED',
                'CLEANUP_COMPLETED'
            )
        ),
    CONSTRAINT grievance_attachment_audit_actor_role_check
        CHECK (
            actor_role IN ('CITIZEN', 'OFFICER', 'SUPERVISOR', 'ADMIN', 'SYSTEM', 'ANONYMOUS')
        ),
    CONSTRAINT grievance_attachment_audit_variant_check
        CHECK (variant IS NULL OR variant IN ('thumbnail', 'full')),
    CONSTRAINT grievance_attachment_audit_detail_code_check
        CHECK (
            detail_code IS NULL
            OR (
                pg_catalog.length(pg_catalog.btrim(detail_code)) BETWEEN 1 AND 64
                AND detail_code = pg_catalog.btrim(detail_code)
            )
        )
);

-- ============================================================
-- SECTION 04 — INDEXES
-- ============================================================

CREATE INDEX IF NOT EXISTS grievance_attachments_grievance_list_idx
    ON app.grievance_attachments (grievance_id, evidence_type, created_at DESC, id);

CREATE INDEX IF NOT EXISTS grievance_attachments_status_idx
    ON app.grievance_attachments (upload_status, created_at DESC, id);

CREATE INDEX IF NOT EXISTS grievance_attachments_assignment_idx
    ON app.grievance_attachments (assignment_id, upload_status, id)
    WHERE assignment_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS grievance_attachments_resolution_idx
    ON app.grievance_attachments (resolution_id, evidence_type, id)
    WHERE resolution_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS grievance_attachments_feedback_idx
    ON app.grievance_attachments (feedback_id, id)
    WHERE feedback_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS grievance_attachments_reopening_idx
    ON app.grievance_attachments (reopening_id, id)
    WHERE reopening_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS grievance_attachments_uploader_idx
    ON app.grievance_attachments (uploaded_by, created_at DESC, id);

CREATE INDEX IF NOT EXISTS grievance_attachments_pending_cleanup_idx
    ON app.grievance_attachments (pending_expires_at, id)
    WHERE upload_status IN ('PENDING', 'FAILED', 'EXPIRED', 'DELETE_PENDING');

CREATE INDEX IF NOT EXISTS grievance_attachments_ready_cleanup_idx
    ON app.grievance_attachments (finalized_at, id)
    WHERE upload_status = 'READY';

CREATE UNIQUE INDEX IF NOT EXISTS grievance_attachments_idempotency_uidx
    ON app.grievance_attachments (uploaded_by, idempotency_key)
    WHERE idempotency_key IS NOT NULL;

CREATE UNIQUE INDEX IF NOT EXISTS grievance_attachments_active_dedup_uidx
    ON app.grievance_attachments (
        grievance_id,
        evidence_type,
        COALESCE(assignment_id, '00000000-0000-0000-0000-000000000000'::uuid),
        COALESCE(resolution_id, '00000000-0000-0000-0000-000000000000'::uuid),
        content_sha256
    )
    WHERE upload_status IN ('PENDING', 'READY', 'LINKED');

CREATE INDEX IF NOT EXISTS grievance_attachment_audit_att_chronology_idx
    ON app.grievance_attachment_audit (attachment_id, occurred_at DESC, id);

CREATE INDEX IF NOT EXISTS grievance_attachment_audit_grv_chronology_idx
    ON app.grievance_attachment_audit (grievance_id, occurred_at DESC, id);

-- ============================================================
-- SECTION 05 — INTEGRITY & IMMUTABILITY TRIGGERS
-- ============================================================

CREATE OR REPLACE FUNCTION app.enforce_grievance_attachment_integrity()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog
AS $att_trig$
DECLARE
    grv_row record;
    prof_row record;
    asgn_row record;
    mem_row record;
    res_row record;
    fb_row record;
    ro_row record;
    valid_transition boolean := false;
BEGIN
    SELECT g.id, g.citizen_id, g.department_id
      INTO grv_row
      FROM app.grievances AS g
     WHERE g.id = NEW.grievance_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Attachment grievance_id % does not exist', NEW.grievance_id
            USING ERRCODE = 'P0001';
    END IF;

    SELECT p.id, p.platform_role, p.is_active
      INTO prof_row
      FROM app.profiles AS p
     WHERE p.id = NEW.uploaded_by;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Attachment uploaded_by profile % does not exist', NEW.uploaded_by
            USING ERRCODE = 'P0001';
    END IF;

    IF NEW.evidence_type IN ('CITIZEN_INITIAL', 'CITIZEN_ADDITIONAL', 'CITIZEN_DISPUTE', 'CITIZEN_REOPEN') THEN
        IF grv_row.citizen_id IS DISTINCT FROM NEW.uploaded_by THEN
            RAISE EXCEPTION 'Citizen evidence uploaded_by must match grievance citizen_id'
                USING ERRCODE = 'P0001';
        END IF;
        IF TG_OP = 'INSERT' AND (prof_row.platform_role IS DISTINCT FROM 'CITIZEN' OR prof_row.is_active IS NOT TRUE) THEN
            RAISE EXCEPTION 'Citizen evidence requires active CITIZEN uploader'
                USING ERRCODE = 'P0001';
        END IF;
    ELSIF NEW.evidence_type = 'OFFICER_RESOLUTION' THEN
        SELECT a.id, a.grievance_id, a.officer_membership_id, a.is_active
          INTO asgn_row
          FROM app.grievance_assignments AS a
         WHERE a.id = NEW.assignment_id;
        IF NOT FOUND OR asgn_row.grievance_id IS DISTINCT FROM NEW.grievance_id THEN
            RAISE EXCEPTION 'Officer resolution evidence assignment_id must belong to grievance_id'
                USING ERRCODE = 'P0001';
        END IF;

        SELECT m.id, m.user_id, m.department_role, m.is_active
          INTO mem_row
          FROM app.department_memberships AS m
         WHERE m.id = asgn_row.officer_membership_id;
        IF NOT FOUND OR mem_row.user_id IS DISTINCT FROM NEW.uploaded_by THEN
            RAISE EXCEPTION 'Officer resolution evidence uploaded_by must match assigned OFFICER membership'
                USING ERRCODE = 'P0001';
        END IF;

        IF (TG_OP = 'INSERT' OR NEW.upload_status IN ('READY', 'LINKED'))
           AND (
               TG_OP = 'INSERT'
               OR OLD.upload_status IS DISTINCT FROM NEW.upload_status
           )
           AND mem_row.department_role IS DISTINCT FROM 'OFFICER' THEN
            RAISE EXCEPTION 'Officer resolution evidence uploaded_by must match assigned OFFICER membership'
                USING ERRCODE = 'P0001';
        END IF;

        IF TG_OP = 'INSERT' AND (asgn_row.is_active IS NOT TRUE OR mem_row.is_active IS NOT TRUE OR prof_row.is_active IS NOT TRUE) THEN
            RAISE EXCEPTION 'Officer resolution evidence reservation requires active assignment and officer'
                USING ERRCODE = 'P0001';
        END IF;
    END IF;

    IF NEW.resolution_id IS NOT NULL THEN
        SELECT r.id, r.grievance_id, r.assignment_id
          INTO res_row
          FROM app.grievance_resolutions AS r
         WHERE r.id = NEW.resolution_id;
        IF NOT FOUND OR res_row.grievance_id IS DISTINCT FROM NEW.grievance_id THEN
            RAISE EXCEPTION 'Attachment resolution_id must belong to the same grievance_id'
                USING ERRCODE = 'P0001';
        END IF;
        IF NEW.evidence_type = 'OFFICER_RESOLUTION' AND res_row.assignment_id IS DISTINCT FROM NEW.assignment_id THEN
            RAISE EXCEPTION 'Officer resolution evidence resolution_id must match assignment_id'
                USING ERRCODE = 'P0001';
        END IF;
    END IF;

    IF NEW.feedback_id IS NOT NULL THEN
        SELECT f.id, f.grievance_id, f.resolution_id, f.decision
          INTO fb_row
          FROM app.grievance_feedback AS f
         WHERE f.id = NEW.feedback_id;
        IF NOT FOUND
           OR fb_row.grievance_id IS DISTINCT FROM NEW.grievance_id
           OR fb_row.resolution_id IS DISTINCT FROM NEW.resolution_id
           OR fb_row.decision IS DISTINCT FROM 'DISPUTE' THEN
            RAISE EXCEPTION 'Attachment feedback_id must match grievance, resolution, and DISPUTE decision'
                USING ERRCODE = 'P0001';
        END IF;
    END IF;

    IF NEW.reopening_id IS NOT NULL THEN
        SELECT ro.id, ro.grievance_id, ro.resolution_id, ro.reopening_source, ro.related_feedback_id
          INTO ro_row
          FROM app.grievance_reopenings AS ro
         WHERE ro.id = NEW.reopening_id;
        IF NOT FOUND
           OR ro_row.grievance_id IS DISTINCT FROM NEW.grievance_id
           OR ro_row.resolution_id IS DISTINCT FROM NEW.resolution_id THEN
            RAISE EXCEPTION 'Attachment reopening_id must match grievance and resolution'
                USING ERRCODE = 'P0001';
        END IF;
        IF NEW.evidence_type = 'CITIZEN_DISPUTE' AND ro_row.related_feedback_id IS DISTINCT FROM NEW.feedback_id THEN
            RAISE EXCEPTION 'Dispute attachment reopening_id must align with feedback_id'
                USING ERRCODE = 'P0001';
        END IF;
        IF NEW.evidence_type = 'CITIZEN_REOPEN' AND ro_row.reopening_source IS DISTINCT FROM 'CLOSED_GRIEVANCE_REOPEN' THEN
            RAISE EXCEPTION 'Reopen attachment reopening_id must match CLOSED_GRIEVANCE_REOPEN'
                USING ERRCODE = 'P0001';
        END IF;
    END IF;

    IF TG_OP = 'UPDATE' THEN
        IF NEW.id IS DISTINCT FROM OLD.id
           OR NEW.grievance_id IS DISTINCT FROM OLD.grievance_id
           OR NEW.uploaded_by IS DISTINCT FROM OLD.uploaded_by
           OR NEW.evidence_type IS DISTINCT FROM OLD.evidence_type
           OR NEW.storage_bucket IS DISTINCT FROM OLD.storage_bucket
           OR NEW.storage_object_key IS DISTINCT FROM OLD.storage_object_key
           OR NEW.thumbnail_object_key IS DISTINCT FROM OLD.thumbnail_object_key
           OR NEW.source_mime_type IS DISTINCT FROM OLD.source_mime_type
           OR NEW.source_size_bytes IS DISTINCT FROM OLD.source_size_bytes
           OR NEW.source_sha256 IS DISTINCT FROM OLD.source_sha256
           OR NEW.mime_type IS DISTINCT FROM OLD.mime_type
           OR NEW.file_size_bytes IS DISTINCT FROM OLD.file_size_bytes
           OR NEW.thumbnail_size_bytes IS DISTINCT FROM OLD.thumbnail_size_bytes
           OR NEW.width IS DISTINCT FROM OLD.width
           OR NEW.height IS DISTINCT FROM OLD.height
           OR NEW.thumbnail_width IS DISTINCT FROM OLD.thumbnail_width
           OR NEW.thumbnail_height IS DISTINCT FROM OLD.thumbnail_height
           OR NEW.content_sha256 IS DISTINCT FROM OLD.content_sha256
           OR NEW.thumbnail_sha256 IS DISTINCT FROM OLD.thumbnail_sha256
           OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
            RAISE EXCEPTION 'Immutable attachment attributes cannot be modified after reservation'
                USING ERRCODE = 'P0001';
        END IF;

        IF OLD.assignment_id IS NOT NULL AND NEW.assignment_id IS DISTINCT FROM OLD.assignment_id THEN
            RAISE EXCEPTION 'Attachment assignment_id cannot be reassigned'
                USING ERRCODE = 'P0001';
        END IF;
        IF OLD.resolution_id IS NOT NULL AND NEW.resolution_id IS DISTINCT FROM OLD.resolution_id THEN
            RAISE EXCEPTION 'Attachment resolution_id cannot be relinked'
                USING ERRCODE = 'P0001';
        END IF;
        IF OLD.feedback_id IS NOT NULL AND NEW.feedback_id IS DISTINCT FROM OLD.feedback_id THEN
            RAISE EXCEPTION 'Attachment feedback_id cannot be relinked'
                USING ERRCODE = 'P0001';
        END IF;
        IF OLD.reopening_id IS NOT NULL AND NEW.reopening_id IS DISTINCT FROM OLD.reopening_id THEN
            RAISE EXCEPTION 'Attachment reopening_id cannot be relinked'
                USING ERRCODE = 'P0001';
        END IF;

        IF NEW.upload_status = OLD.upload_status THEN
            valid_transition := true;
        ELSIF OLD.upload_status = 'PENDING' AND NEW.upload_status IN ('READY', 'LINKED', 'FAILED', 'EXPIRED', 'DELETE_PENDING') THEN
            valid_transition := true;
        ELSIF OLD.upload_status IN ('FAILED', 'EXPIRED') AND NEW.upload_status IN ('PENDING', 'EXPIRED', 'DELETE_PENDING') THEN
            valid_transition := true;
        ELSIF OLD.upload_status = 'READY' AND NEW.upload_status IN ('LINKED', 'DELETE_PENDING') THEN
            valid_transition := true;
        ELSIF OLD.upload_status = 'LINKED' AND NEW.upload_status = 'DELETE_PENDING' THEN
            IF OLD.evidence_type NOT IN ('CITIZEN_INITIAL', 'CITIZEN_ADDITIONAL') THEN
                RAISE EXCEPTION 'Linked resolution, dispute, or reopening evidence is immutable and cannot be deleted'
                    USING ERRCODE = 'P0001';
            END IF;
            valid_transition := true;
        ELSIF OLD.upload_status = 'DELETE_PENDING' AND NEW.upload_status = 'DELETED' THEN
            valid_transition := true;
        END IF;

        IF NOT valid_transition THEN
            RAISE EXCEPTION 'Invalid attachment lifecycle transition from % to %', OLD.upload_status, NEW.upload_status
                USING ERRCODE = 'P0001';
        END IF;

        IF NEW.upload_status IS DISTINCT FROM OLD.upload_status AND NEW.version <= OLD.version THEN
            RAISE EXCEPTION 'Attachment version must increment on lifecycle transition'
                USING ERRCODE = 'P0001';
        END IF;
    END IF;

    RETURN NEW;
END;
$att_trig$;

CREATE OR REPLACE FUNCTION app.prevent_grievance_evidence_delete()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog
AS $del_trig$
BEGIN
    RAISE EXCEPTION 'Physical DELETE on app.% is prohibited; use lifecycle or append-only rules.', TG_TABLE_NAME
        USING ERRCODE = 'P0001';
END;
$del_trig$;

CREATE OR REPLACE FUNCTION app.enforce_grievance_attachment_audit_append_only()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog
AS $aud_trig$
BEGIN
    RAISE EXCEPTION 'app.grievance_attachment_audit is append-only and immutable.'
        USING ERRCODE = 'P0001';
END;
$aud_trig$;

REVOKE EXECUTE ON FUNCTION app.enforce_grievance_attachment_integrity() FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION app.enforce_grievance_attachment_integrity() FROM anon;
REVOKE EXECUTE ON FUNCTION app.enforce_grievance_attachment_integrity() FROM authenticated;

REVOKE EXECUTE ON FUNCTION app.prevent_grievance_evidence_delete() FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION app.prevent_grievance_evidence_delete() FROM anon;
REVOKE EXECUTE ON FUNCTION app.prevent_grievance_evidence_delete() FROM authenticated;

REVOKE EXECUTE ON FUNCTION app.enforce_grievance_attachment_audit_append_only() FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION app.enforce_grievance_attachment_audit_append_only() FROM anon;
REVOKE EXECUTE ON FUNCTION app.enforce_grievance_attachment_audit_append_only() FROM authenticated;

DO $trigs$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_trigger
        WHERE tgname = 'trg_grievance_attachments_integrity'
          AND tgrelid = 'app.grievance_attachments'::regclass
          AND NOT tgisinternal
    ) THEN
        CREATE TRIGGER trg_grievance_attachments_integrity
            BEFORE INSERT OR UPDATE ON app.grievance_attachments
            FOR EACH ROW
            EXECUTE FUNCTION app.enforce_grievance_attachment_integrity();
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_trigger
        WHERE tgname = 'trg_grievance_attachments_prevent_delete'
          AND tgrelid = 'app.grievance_attachments'::regclass
          AND NOT tgisinternal
    ) THEN
        CREATE TRIGGER trg_grievance_attachments_prevent_delete
            BEFORE DELETE ON app.grievance_attachments
            FOR EACH ROW
            EXECUTE FUNCTION app.prevent_grievance_evidence_delete();
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_trigger
        WHERE tgname = 'trg_grievance_attachment_audit_prevent_update'
          AND tgrelid = 'app.grievance_attachment_audit'::regclass
          AND NOT tgisinternal
    ) THEN
        CREATE TRIGGER trg_grievance_attachment_audit_prevent_update
            BEFORE UPDATE ON app.grievance_attachment_audit
            FOR EACH ROW
            EXECUTE FUNCTION app.enforce_grievance_attachment_audit_append_only();
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_trigger
        WHERE tgname = 'trg_grievance_attachment_audit_prevent_delete'
          AND tgrelid = 'app.grievance_attachment_audit'::regclass
          AND NOT tgisinternal
    ) THEN
        CREATE TRIGGER trg_grievance_attachment_audit_prevent_delete
            BEFORE DELETE ON app.grievance_attachment_audit
            FOR EACH ROW
            EXECUTE FUNCTION app.prevent_grievance_evidence_delete();
    END IF;
END;
$trigs$;

-- ============================================================
-- SECTION 06 — ROW-LEVEL SECURITY & LEAST-PRIVILEGE REVOCATIONS
-- ============================================================

ALTER TABLE app.grievance_attachments ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.grievance_attachment_audit ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON TABLE app.grievance_attachments FROM PUBLIC;
REVOKE ALL ON TABLE app.grievance_attachment_audit FROM PUBLIC;

DO $grants$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'anon') THEN
        REVOKE ALL ON TABLE app.grievance_attachments FROM anon;
        REVOKE ALL ON TABLE app.grievance_attachment_audit FROM anon;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'authenticated') THEN
        REVOKE ALL ON TABLE app.grievance_attachments FROM authenticated;
        REVOKE ALL ON TABLE app.grievance_attachment_audit FROM authenticated;
    END IF;
END;
$grants$;

-- ============================================================
-- SECTION 07 — SCHEMA DRIFT & CONTRACT VALIDATION
-- ============================================================

DO $drift$
DECLARE
    tbl_name text;
    missing_item text;
    expected_col record;
    expected_idx record;
    expected_trg record;
BEGIN
    FOREACH tbl_name IN ARRAY ARRAY[
        'grievance_attachments',
        'grievance_attachment_audit'
    ]
    LOOP
        IF NOT EXISTS (
            SELECT 1
            FROM pg_catalog.pg_class c
            JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'app'
              AND c.relname = tbl_name
              AND c.relkind IN ('r', 'p')
        ) THEN
            RAISE EXCEPTION 'Evidence schema drift: missing table app.%', tbl_name;
        END IF;

        IF NOT EXISTS (
            SELECT 1
            FROM pg_catalog.pg_class c
            JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'app'
              AND c.relname = tbl_name
              AND c.relrowsecurity IS TRUE
        ) THEN
            RAISE EXCEPTION 'Evidence schema drift: RLS disabled on app.%', tbl_name;
        END IF;

        IF NOT EXISTS (
            SELECT 1
            FROM pg_catalog.pg_constraint con
            JOIN pg_catalog.pg_class c ON c.oid = con.conrelid
            JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'app'
              AND c.relname = tbl_name
              AND con.contype = 'p'
              AND con.convalidated
        ) THEN
            RAISE EXCEPTION 'Evidence schema drift: missing validated PK on app.%', tbl_name;
        END IF;

        IF EXISTS (
            SELECT 1
            FROM pg_catalog.pg_policies pol
            WHERE pol.schemaname = 'app'
              AND pol.tablename = tbl_name
              AND pol.roles && ARRAY['public', 'anon', 'authenticated']::name[]
        ) THEN
            RAISE EXCEPTION 'Evidence schema drift: unexpected client RLS policy on app.%', tbl_name;
        END IF;
    END LOOP;

    FOR expected_col IN
        SELECT *
        FROM (
            VALUES
                ('grievance_attachments', 'id', 'uuid', true),
                ('grievance_attachments', 'grievance_id', 'uuid', true),
                ('grievance_attachments', 'uploaded_by', 'uuid', true),
                ('grievance_attachments', 'evidence_type', 'text', true),
                ('grievance_attachments', 'assignment_id', 'uuid', false),
                ('grievance_attachments', 'resolution_id', 'uuid', false),
                ('grievance_attachments', 'feedback_id', 'uuid', false),
                ('grievance_attachments', 'reopening_id', 'uuid', false),
                ('grievance_attachments', 'storage_bucket', 'text', true),
                ('grievance_attachments', 'storage_object_key', 'text', true),
                ('grievance_attachments', 'thumbnail_object_key', 'text', true),
                ('grievance_attachments', 'source_mime_type', 'text', true),
                ('grievance_attachments', 'source_size_bytes', 'integer', true),
                ('grievance_attachments', 'source_sha256', 'text', true),
                ('grievance_attachments', 'mime_type', 'text', true),
                ('grievance_attachments', 'file_size_bytes', 'integer', true),
                ('grievance_attachments', 'thumbnail_size_bytes', 'integer', true),
                ('grievance_attachments', 'width', 'integer', true),
                ('grievance_attachments', 'height', 'integer', true),
                ('grievance_attachments', 'thumbnail_width', 'integer', true),
                ('grievance_attachments', 'thumbnail_height', 'integer', true),
                ('grievance_attachments', 'content_sha256', 'text', true),
                ('grievance_attachments', 'thumbnail_sha256', 'text', true),
                ('grievance_attachments', 'caption', 'text', false),
                ('grievance_attachments', 'upload_status', 'text', true),
                ('grievance_attachments', 'idempotency_key', 'uuid', false),
                ('grievance_attachments', 'request_fingerprint', 'text', true),
                ('grievance_attachments', 'failure_code', 'text', false),
                ('grievance_attachments', 'storage_object_written', 'boolean', true),
                ('grievance_attachments', 'thumbnail_object_written', 'boolean', true),
                ('grievance_attachments', 'upload_attempt_id', 'uuid', false),
                ('grievance_attachments', 'processing_lease_expires_at', 'timestamp with time zone', false),
                ('grievance_attachments', 'pending_expires_at', 'timestamp with time zone', true),
                ('grievance_attachments', 'created_at', 'timestamp with time zone', true),
                ('grievance_attachments', 'updated_at', 'timestamp with time zone', true),
                ('grievance_attachments', 'finalized_at', 'timestamp with time zone', false),
                ('grievance_attachments', 'deleted_at', 'timestamp with time zone', false),
                ('grievance_attachments', 'deleted_by', 'uuid', false),
                ('grievance_attachments', 'version', 'integer', true),
                ('grievance_attachment_audit', 'id', 'uuid', true),
                ('grievance_attachment_audit', 'attachment_id', 'uuid', true),
                ('grievance_attachment_audit', 'grievance_id', 'uuid', true),
                ('grievance_attachment_audit', 'event_type', 'text', true),
                ('grievance_attachment_audit', 'actor_user_id', 'uuid', false),
                ('grievance_attachment_audit', 'actor_role', 'text', true),
                ('grievance_attachment_audit', 'variant', 'text', false),
                ('grievance_attachment_audit', 'detail_code', 'text', false),
                ('grievance_attachment_audit', 'occurred_at', 'timestamp with time zone', true)
        ) AS cols(table_name, column_name, data_type, is_notnull)
    LOOP
        IF NOT EXISTS (
            SELECT 1
            FROM pg_catalog.pg_attribute a
            JOIN pg_catalog.pg_class c ON c.oid = a.attrelid
            JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'app'
              AND c.relname = expected_col.table_name
              AND a.attname = expected_col.column_name
              AND NOT a.attisdropped
              AND pg_catalog.format_type(a.atttypid, a.atttypmod) = expected_col.data_type
              AND a.attnotnull = expected_col.is_notnull
        ) THEN
            RAISE EXCEPTION 'Evidence schema drift: column contract mismatch on app.%.%',
                expected_col.table_name, expected_col.column_name;
        END IF;
    END LOOP;

    -- Exact PK and UNIQUE column-order validation
    SELECT req.conname INTO missing_item
    FROM (
        VALUES
            ('grievance_attachments', 'grievance_attachments_pkey', 'p', ARRAY['id']::text[]),
            ('grievance_attachment_audit', 'grievance_attachment_audit_pkey', 'p', ARRAY['id']::text[]),
            ('grievance_attachments', 'grievance_attachments_id_grievance_key', 'u', ARRAY['id', 'grievance_id']::text[]),
            ('grievance_attachments', 'grievance_attachments_storage_object_key_key', 'u', ARRAY['storage_object_key']::text[]),
            ('grievance_attachments', 'grievance_attachments_thumbnail_object_key_key', 'u', ARRAY['thumbnail_object_key']::text[])
    ) AS req(tbl, conname, contype, expected_cols)
    WHERE NOT EXISTS (
        SELECT 1
        FROM pg_catalog.pg_constraint con
        JOIN pg_catalog.pg_class c ON c.oid = con.conrelid
        JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'app'
          AND c.relname = req.tbl
          AND con.conname = req.conname
          AND con.contype = req.contype
          AND con.convalidated
          AND (
              SELECT pg_catalog.array_agg(a.attname::text ORDER BY u.ord)
              FROM unnest(con.conkey) WITH ORDINALITY AS u(attnum, ord)
              JOIN pg_catalog.pg_attribute a ON a.attrelid = con.conrelid AND a.attnum = u.attnum
          ) = req.expected_cols
    )
    LIMIT 1;
    IF missing_item IS NOT NULL THEN
        RAISE EXCEPTION 'Evidence schema drift: PK/UNIQUE contract mismatch %', missing_item;
    END IF;

    -- Exact FK validation: source schema/table/ordered cols, target schema/table/ordered cols, ON DELETE RESTRICT, ON UPDATE NO ACTION
    SELECT req.conname INTO missing_item
    FROM (
        VALUES
            ('grievance_attachments', 'grievance_attachments_grievance_id_fkey', ARRAY['grievance_id']::text[], 'grievances', ARRAY['id']::text[]),
            ('grievance_attachments', 'grievance_attachments_uploaded_by_fkey', ARRAY['uploaded_by']::text[], 'profiles', ARRAY['id']::text[]),
            ('grievance_attachments', 'grievance_attachments_assignment_id_fkey', ARRAY['assignment_id']::text[], 'grievance_assignments', ARRAY['id']::text[]),
            ('grievance_attachments', 'grievance_attachments_resolution_id_fkey', ARRAY['resolution_id']::text[], 'grievance_resolutions', ARRAY['id']::text[]),
            ('grievance_attachments', 'grievance_attachments_feedback_id_fkey', ARRAY['feedback_id']::text[], 'grievance_feedback', ARRAY['id']::text[]),
            ('grievance_attachments', 'grievance_attachments_reopening_id_fkey', ARRAY['reopening_id']::text[], 'grievance_reopenings', ARRAY['id']::text[]),
            ('grievance_attachments', 'grievance_attachments_deleted_by_fkey', ARRAY['deleted_by']::text[], 'profiles', ARRAY['id']::text[]),
            ('grievance_attachment_audit', 'grievance_attachment_audit_attachment_id_fkey', ARRAY['attachment_id']::text[], 'grievance_attachments', ARRAY['id']::text[]),
            ('grievance_attachment_audit', 'grievance_attachment_audit_grievance_id_fkey', ARRAY['grievance_id']::text[], 'grievances', ARRAY['id']::text[]),
            ('grievance_attachment_audit', 'grievance_attachment_audit_attachment_grievance_fkey', ARRAY['attachment_id', 'grievance_id']::text[], 'grievance_attachments', ARRAY['id', 'grievance_id']::text[]),
            ('grievance_attachment_audit', 'grievance_attachment_audit_actor_user_id_fkey', ARRAY['actor_user_id']::text[], 'profiles', ARRAY['id']::text[])
    ) AS req(tbl, conname, src_cols, ref_tbl, ref_cols)
    WHERE NOT EXISTS (
        SELECT 1
        FROM pg_catalog.pg_constraint con
        JOIN pg_catalog.pg_class c ON c.oid = con.conrelid
        JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
        JOIN pg_catalog.pg_class rc ON rc.oid = con.confrelid
        JOIN pg_catalog.pg_namespace rn ON rn.oid = rc.relnamespace
        WHERE n.nspname = 'app'
          AND c.relname = req.tbl
          AND con.conname = req.conname
          AND con.contype = 'f'
          AND con.convalidated
          AND con.confdeltype = 'r'
          AND con.confupdtype = 'a'
          AND rn.nspname = 'app'
          AND rc.relname = req.ref_tbl
          AND (
              SELECT pg_catalog.array_agg(a.attname::text ORDER BY u.ord)
              FROM unnest(con.conkey) WITH ORDINALITY AS u(attnum, ord)
              JOIN pg_catalog.pg_attribute a ON a.attrelid = con.conrelid AND a.attnum = u.attnum
          ) = req.src_cols
          AND (
              SELECT pg_catalog.array_agg(a.attname::text ORDER BY u.ord)
              FROM unnest(con.confkey) WITH ORDINALITY AS u(attnum, ord)
              JOIN pg_catalog.pg_attribute a ON a.attrelid = con.confrelid AND a.attnum = u.attnum
          ) = req.ref_cols
    )
    LIMIT 1;
    IF missing_item IS NOT NULL THEN
        RAISE EXCEPTION 'Evidence schema drift: FK target or action mismatch %', missing_item;
    END IF;

    -- Exact case-sensitive & precedence-preserving CHECK semantics validation
    -- Preserves exact quoted string literal case, regex character classes, numeric bounds,
    -- and meaningful Boolean grouping (OR inside AND parens).
    SELECT req.conname INTO missing_item
    FROM (
        VALUES
            (
                'grievance_attachments',
                'grievance_attachments_evidence_type_check',
                'CHECK (evidence_type = ANY (ARRAY[''CITIZEN_INITIAL'', ''CITIZEN_ADDITIONAL'', ''OFFICER_RESOLUTION'', ''CITIZEN_DISPUTE'', ''CITIZEN_REOPEN'']))',
                'CHECK (evidence_type = ANY (ARRAY[''CITIZEN_INITIAL'', ''CITIZEN_ADDITIONAL'', ''OFFICER_RESOLUTION'', ''CITIZEN_DISPUTE'', ''CITIZEN_REOPEN'']))'
            ),
            (
                'grievance_attachments',
                'grievance_attachments_bucket_check',
                'CHECK (storage_bucket ~ ''^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$'')',
                'CHECK (storage_bucket ~ ''^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$'')'
            ),
            (
                'grievance_attachments',
                'grievance_attachments_object_key_check',
                'CHECK (storage_object_key ~ ''^v1/[0-9a-f]{4}/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/image\.webp$'')',
                'CHECK (storage_object_key ~ ''^v1/[0-9a-f]{4}/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/image\.webp$'')'
            ),
            (
                'grievance_attachments',
                'grievance_attachments_thumb_key_check',
                'CHECK (thumbnail_object_key ~ ''^v1/[0-9a-f]{4}/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/thumbnail\.webp$'')',
                'CHECK (thumbnail_object_key ~ ''^v1/[0-9a-f]{4}/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/thumbnail\.webp$'')'
            ),
            (
                'grievance_attachments',
                'grievance_attachments_distinct_keys_check',
                'CHECK (storage_object_key <> thumbnail_object_key)',
                'CHECK (storage_object_key <> thumbnail_object_key)'
            ),
            (
                'grievance_attachments',
                'grievance_attachments_source_mime_check',
                'CHECK (source_mime_type = ANY (ARRAY[''image/jpeg'', ''image/png'', ''image/webp'']))',
                'CHECK (source_mime_type = ANY (ARRAY[''image/jpeg'', ''image/png'', ''image/webp'']))'
            ),
            (
                'grievance_attachments',
                'grievance_attachments_source_size_check',
                'CHECK (source_size_bytes > 0 AND source_size_bytes <= 20971520)',
                'CHECK (source_size_bytes > 0 AND source_size_bytes <= 20971520)'
            ),
            (
                'grievance_attachments',
                'grievance_attachments_source_sha256_check',
                'CHECK (source_sha256 ~ ''^[0-9a-f]{64}$'')',
                'CHECK (source_sha256 ~ ''^[0-9a-f]{64}$'')'
            ),
            (
                'grievance_attachments',
                'grievance_attachments_mime_check',
                'CHECK (mime_type = ANY (ARRAY[''image/webp'', ''image/jpeg'', ''image/png'']))',
                'CHECK (mime_type = ANY (ARRAY[''image/webp'', ''image/jpeg'', ''image/png'']))'
            ),
            (
                'grievance_attachments',
                'grievance_attachments_file_size_check',
                'CHECK (file_size_bytes > 0 AND file_size_bytes <= 5242880)',
                'CHECK (file_size_bytes > 0 AND file_size_bytes <= 5242880)'
            ),
            (
                'grievance_attachments',
                'grievance_attachments_thumb_size_check',
                'CHECK (thumbnail_size_bytes > 0 AND thumbnail_size_bytes <= 5242880)',
                'CHECK (thumbnail_size_bytes > 0 AND thumbnail_size_bytes <= 5242880)'
            ),
            (
                'grievance_attachments',
                'grievance_attachments_dimensions_check',
                'CHECK (width > 0 AND width <= 8192 AND height > 0 AND height <= 8192 AND thumbnail_width > 0 AND thumbnail_width <= 1024 AND thumbnail_height > 0 AND thumbnail_height <= 1024)',
                'CHECK (width > 0 AND width <= 8192 AND height > 0 AND height <= 8192 AND thumbnail_width > 0 AND thumbnail_width <= 1024 AND thumbnail_height > 0 AND thumbnail_height <= 1024)'
            ),
            (
                'grievance_attachments',
                'grievance_attachments_content_sha256_check',
                'CHECK (content_sha256 ~ ''^[0-9a-f]{64}$'')',
                'CHECK (content_sha256 ~ ''^[0-9a-f]{64}$'')'
            ),
            (
                'grievance_attachments',
                'grievance_attachments_thumb_sha256_check',
                'CHECK (thumbnail_sha256 ~ ''^[0-9a-f]{64}$'')',
                'CHECK (thumbnail_sha256 ~ ''^[0-9a-f]{64}$'')'
            ),
            (
                'grievance_attachments',
                'grievance_attachments_caption_check',
                'CHECK (caption IS NULL OR (length(btrim(caption)) >= 1 AND length(btrim(caption)) <= 300 AND caption = btrim(caption) AND strpos(caption, ''<'') = 0 AND strpos(caption, ''>'') = 0))',
                'CHECK (caption IS NULL OR length(btrim(caption)) >= 1 AND length(btrim(caption)) <= 300 AND caption = btrim(caption) AND strpos(caption, ''<'') = 0 AND strpos(caption, ''>'') = 0)'
            ),
            (
                'grievance_attachments',
                'grievance_attachments_status_check',
                'CHECK (upload_status = ANY (ARRAY[''PENDING'', ''READY'', ''LINKED'', ''FAILED'', ''DELETE_PENDING'', ''DELETED'', ''EXPIRED'']))',
                'CHECK (upload_status = ANY (ARRAY[''PENDING'', ''READY'', ''LINKED'', ''FAILED'', ''DELETE_PENDING'', ''DELETED'', ''EXPIRED'']))'
            ),
            (
                'grievance_attachments',
                'grievance_attachments_fingerprint_check',
                'CHECK (request_fingerprint ~ ''^[0-9a-f]{64}$'')',
                'CHECK (request_fingerprint ~ ''^[0-9a-f]{64}$'')'
            ),
            (
                'grievance_attachments',
                'grievance_attachments_failure_code_check',
                'CHECK (failure_code IS NULL OR (length(btrim(failure_code)) >= 1 AND length(btrim(failure_code)) <= 64 AND failure_code = btrim(failure_code)))',
                'CHECK (failure_code IS NULL OR length(btrim(failure_code)) >= 1 AND length(btrim(failure_code)) <= 64 AND failure_code = btrim(failure_code))'
            ),
            (
                'grievance_attachments',
                'grievance_attachments_timestamps_check',
                'CHECK (updated_at >= created_at AND pending_expires_at >= created_at AND (processing_lease_expires_at IS NULL OR processing_lease_expires_at >= created_at) AND (finalized_at IS NULL OR finalized_at >= created_at) AND (deleted_at IS NULL OR deleted_at >= created_at))',
                'CHECK (updated_at >= created_at AND pending_expires_at >= created_at AND (processing_lease_expires_at IS NULL OR processing_lease_expires_at >= created_at) AND (finalized_at IS NULL OR finalized_at >= created_at) AND (deleted_at IS NULL OR deleted_at >= created_at))'
            ),
            (
                'grievance_attachments',
                'grievance_attachments_state_fields_check',
                'CHECK ((upload_status = ''PENDING'' AND deleted_at IS NULL AND deleted_by IS NULL) OR (upload_status = ''READY'' AND storage_object_written IS TRUE AND thumbnail_object_written IS TRUE AND finalized_at IS NOT NULL AND deleted_at IS NULL AND deleted_by IS NULL) OR (upload_status = ''LINKED'' AND storage_object_written IS TRUE AND thumbnail_object_written IS TRUE AND finalized_at IS NOT NULL AND deleted_at IS NULL AND deleted_by IS NULL) OR (upload_status = ''FAILED'' AND deleted_at IS NULL AND deleted_by IS NULL) OR (upload_status = ''EXPIRED'' AND deleted_at IS NULL AND deleted_by IS NULL) OR upload_status = ''DELETE_PENDING'' OR (upload_status = ''DELETED'' AND deleted_at IS NOT NULL AND storage_object_written IS FALSE AND thumbnail_object_written IS FALSE))',
                'CHECK (upload_status = ''PENDING'' AND deleted_at IS NULL AND deleted_by IS NULL OR upload_status = ''READY'' AND storage_object_written IS TRUE AND thumbnail_object_written IS TRUE AND finalized_at IS NOT NULL AND deleted_at IS NULL AND deleted_by IS NULL OR upload_status = ''LINKED'' AND storage_object_written IS TRUE AND thumbnail_object_written IS TRUE AND finalized_at IS NOT NULL AND deleted_at IS NULL AND deleted_by IS NULL OR upload_status = ''FAILED'' AND deleted_at IS NULL AND deleted_by IS NULL OR upload_status = ''EXPIRED'' AND deleted_at IS NULL AND deleted_by IS NULL OR upload_status = ''DELETE_PENDING'' OR upload_status = ''DELETED'' AND deleted_at IS NOT NULL AND storage_object_written IS FALSE AND thumbnail_object_written IS FALSE)'
            ),
            (
                'grievance_attachments',
                'grievance_attachments_workflow_scope_check',
                'CHECK ((evidence_type = ANY (ARRAY[''CITIZEN_INITIAL'', ''CITIZEN_ADDITIONAL'']) AND assignment_id IS NULL AND resolution_id IS NULL AND feedback_id IS NULL AND reopening_id IS NULL) OR (evidence_type = ''OFFICER_RESOLUTION'' AND assignment_id IS NOT NULL AND feedback_id IS NULL AND reopening_id IS NULL AND (upload_status <> ''LINKED'' OR resolution_id IS NOT NULL)) OR (evidence_type = ''CITIZEN_DISPUTE'' AND assignment_id IS NULL AND resolution_id IS NOT NULL AND (upload_status <> ''LINKED'' OR (feedback_id IS NOT NULL AND reopening_id IS NOT NULL))) OR (evidence_type = ''CITIZEN_REOPEN'' AND assignment_id IS NULL AND resolution_id IS NOT NULL AND feedback_id IS NULL AND (upload_status <> ''LINKED'' OR reopening_id IS NOT NULL)))',
                'CHECK ((evidence_type = ANY (ARRAY[''CITIZEN_INITIAL'', ''CITIZEN_ADDITIONAL''])) AND assignment_id IS NULL AND resolution_id IS NULL AND feedback_id IS NULL AND reopening_id IS NULL OR evidence_type = ''OFFICER_RESOLUTION'' AND assignment_id IS NOT NULL AND feedback_id IS NULL AND reopening_id IS NULL AND (upload_status <> ''LINKED'' OR resolution_id IS NOT NULL) OR evidence_type = ''CITIZEN_DISPUTE'' AND assignment_id IS NULL AND resolution_id IS NOT NULL AND (upload_status <> ''LINKED'' OR feedback_id IS NOT NULL AND reopening_id IS NOT NULL) OR evidence_type = ''CITIZEN_REOPEN'' AND assignment_id IS NULL AND resolution_id IS NOT NULL AND feedback_id IS NULL AND (upload_status <> ''LINKED'' OR reopening_id IS NOT NULL))'
            ),
            (
                'grievance_attachments',
                'grievance_attachments_version_check',
                'CHECK (version >= 1)',
                'CHECK (version >= 1)'
            ),
            (
                'grievance_attachment_audit',
                'grievance_attachment_audit_event_type_check',
                'CHECK (event_type = ANY (ARRAY[''UPLOAD_RESERVED'', ''UPLOAD_COMPLETED'', ''UPLOAD_FAILED'', ''EVIDENCE_LINKED'', ''EVIDENCE_DELETED'', ''ACCESS_AUTHORIZED'', ''ACCESS_DENIED'', ''SIGNED_ACCESS_ISSUED'', ''CLEANUP_COMPLETED'']))',
                'CHECK (event_type = ANY (ARRAY[''UPLOAD_RESERVED'', ''UPLOAD_COMPLETED'', ''UPLOAD_FAILED'', ''EVIDENCE_LINKED'', ''EVIDENCE_DELETED'', ''ACCESS_AUTHORIZED'', ''ACCESS_DENIED'', ''SIGNED_ACCESS_ISSUED'', ''CLEANUP_COMPLETED'']))'
            ),
            (
                'grievance_attachment_audit',
                'grievance_attachment_audit_actor_role_check',
                'CHECK (actor_role = ANY (ARRAY[''CITIZEN'', ''OFFICER'', ''SUPERVISOR'', ''ADMIN'', ''SYSTEM'', ''ANONYMOUS'']))',
                'CHECK (actor_role = ANY (ARRAY[''CITIZEN'', ''OFFICER'', ''SUPERVISOR'', ''ADMIN'', ''SYSTEM'', ''ANONYMOUS'']))'
            ),
            (
                'grievance_attachment_audit',
                'grievance_attachment_audit_variant_check',
                'CHECK (variant IS NULL OR (variant = ANY (ARRAY[''thumbnail'', ''full''])))',
                'CHECK (variant IS NULL OR variant = ANY (ARRAY[''thumbnail'', ''full'']))'
            ),
            (
                'grievance_attachment_audit',
                'grievance_attachment_audit_detail_code_check',
                'CHECK (detail_code IS NULL OR (length(btrim(detail_code)) >= 1 AND length(btrim(detail_code)) <= 64 AND detail_code = btrim(detail_code)))',
                'CHECK (detail_code IS NULL OR length(btrim(detail_code)) >= 1 AND length(btrim(detail_code)) <= 64 AND detail_code = btrim(detail_code))'
            )
    ) AS req(tbl, conname, expected_norm_1, expected_norm_2)
    WHERE NOT EXISTS (
        SELECT 1
        FROM pg_catalog.pg_constraint con
        JOIN pg_catalog.pg_class c ON c.oid = con.conrelid
        JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'app'
          AND c.relname = req.tbl
          AND con.conname = req.conname
          AND con.contype = 'c'
          AND con.convalidated
          AND pg_catalog.btrim(
              pg_catalog.regexp_replace(
                  pg_catalog.replace(
                      pg_catalog.replace(
                          pg_catalog.replace(
                              pg_catalog.pg_get_constraintdef(con.oid, true),
                              'pg_catalog.', ''
                          ),
                          '::text[]', ''
                      ),
                      '::text', ''
                  ),
                  '\s+', ' ', 'g'
              )
          ) IN (req.expected_norm_1, req.expected_norm_2)
    )
    LIMIT 1;
    IF missing_item IS NOT NULL THEN
        RAISE EXCEPTION 'Evidence schema drift: CHECK semantic mismatch on %', missing_item;
    END IF;

    -- Exact index structure validation: parent table, btree, uniqueness, ordered key expressions & directions, exact case-sensitive & precedence-preserving partial predicate
    FOR expected_idx IN
        SELECT *
        FROM (
            VALUES
                ('grievance_attachments', 'grievance_attachments_grievance_list_idx', false, ARRAY['grievance_id ASC', 'evidence_type ASC', 'created_at DESC', 'id ASC']::text[], ''),
                ('grievance_attachments', 'grievance_attachments_status_idx', false, ARRAY['upload_status ASC', 'created_at DESC', 'id ASC']::text[], ''),
                ('grievance_attachments', 'grievance_attachments_assignment_idx', false, ARRAY['assignment_id ASC', 'upload_status ASC', 'id ASC']::text[], 'assignment_id IS NOT NULL'),
                ('grievance_attachments', 'grievance_attachments_resolution_idx', false, ARRAY['resolution_id ASC', 'evidence_type ASC', 'id ASC']::text[], 'resolution_id IS NOT NULL'),
                ('grievance_attachments', 'grievance_attachments_feedback_idx', false, ARRAY['feedback_id ASC', 'id ASC']::text[], 'feedback_id IS NOT NULL'),
                ('grievance_attachments', 'grievance_attachments_reopening_idx', false, ARRAY['reopening_id ASC', 'id ASC']::text[], 'reopening_id IS NOT NULL'),
                ('grievance_attachments', 'grievance_attachments_uploader_idx', false, ARRAY['uploaded_by ASC', 'created_at DESC', 'id ASC']::text[], ''),
                ('grievance_attachments', 'grievance_attachments_pending_cleanup_idx', false, ARRAY['pending_expires_at ASC', 'id ASC']::text[], 'upload_status = ANY (ARRAY[''PENDING'', ''FAILED'', ''EXPIRED'', ''DELETE_PENDING''])'),
                ('grievance_attachments', 'grievance_attachments_ready_cleanup_idx', false, ARRAY['finalized_at ASC', 'id ASC']::text[], 'upload_status = ''READY'''),
                ('grievance_attachments', 'grievance_attachments_idempotency_uidx', true, ARRAY['uploaded_by ASC', 'idempotency_key ASC']::text[], 'idempotency_key IS NOT NULL'),
                ('grievance_attachments', 'grievance_attachments_active_dedup_uidx', true, ARRAY['grievance_id ASC', 'evidence_type ASC', 'COALESCE(assignment_id, ''00000000-0000-0000-0000-000000000000'') ASC', 'COALESCE(resolution_id, ''00000000-0000-0000-0000-000000000000'') ASC', 'content_sha256 ASC']::text[], 'upload_status = ANY (ARRAY[''PENDING'', ''READY'', ''LINKED''])'),
                ('grievance_attachment_audit', 'grievance_attachment_audit_att_chronology_idx', false, ARRAY['attachment_id ASC', 'occurred_at DESC', 'id ASC']::text[], ''),
                ('grievance_attachment_audit', 'grievance_attachment_audit_grv_chronology_idx', false, ARRAY['grievance_id ASC', 'occurred_at DESC', 'id ASC']::text[], '')
        ) AS idxs(tbl, idx_name, is_unique, expected_keys, expected_pred)
    LOOP
        IF NOT EXISTS (
            SELECT 1
            FROM pg_catalog.pg_class idx
            JOIN pg_catalog.pg_index i ON i.indexrelid = idx.oid
            JOIN pg_catalog.pg_class tbl ON tbl.oid = i.indrelid
            JOIN pg_catalog.pg_namespace n ON n.oid = idx.relnamespace
            JOIN pg_catalog.pg_am am ON am.oid = idx.relam
            WHERE n.nspname = 'app'
              AND tbl.relname = expected_idx.tbl
              AND idx.relname = expected_idx.idx_name
              AND am.amname = 'btree'
              AND i.indisunique = expected_idx.is_unique
              AND i.indisvalid
              AND i.indisready
              AND (
                  SELECT pg_catalog.array_agg(
                      pg_catalog.btrim(
                          pg_catalog.regexp_replace(
                              pg_catalog.replace(
                                  pg_catalog.replace(
                                      pg_catalog.replace(
                                          pg_catalog.pg_get_indexdef(i.indexrelid, u.ord::integer, true),
                                          'pg_catalog.', ''
                                      ),
                                      '::uuid', ''
                                  ),
                                  '::text', ''
                              ),
                              '\s+', ' ', 'g'
                          )
                      ) || CASE WHEN (u.opt & 1) = 1 THEN ' DESC' ELSE ' ASC' END
                      ORDER BY u.ord
                  )
                  FROM unnest(i.indoption::int2[]) WITH ORDINALITY AS u(opt, ord)
                  WHERE u.ord <= i.indnkeyatts
              ) = expected_idx.expected_keys
              AND pg_catalog.btrim(
                  pg_catalog.regexp_replace(
                      pg_catalog.replace(
                          pg_catalog.replace(
                              pg_catalog.replace(
                                  COALESCE(pg_catalog.pg_get_expr(i.indpred, i.indrelid, true), ''),
                                  'pg_catalog.', ''
                              ),
                              '::text[]', ''
                          ),
                          '::text', ''
                      ),
                      '\s+', ' ', 'g'
                  )
              ) = expected_idx.expected_pred
        ) THEN
            RAISE EXCEPTION 'Evidence schema drift: index structure or predicate mismatch on app.% (%)',
                expected_idx.idx_name, expected_idx.tbl;
        END IF;
    END LOOP;

    FOR expected_trg IN
        SELECT *
        FROM (
            VALUES
                ('grievance_attachments', 'trg_grievance_attachments_integrity', 'enforce_grievance_attachment_integrity', 23),
                ('grievance_attachments', 'trg_grievance_attachments_prevent_delete', 'prevent_grievance_evidence_delete', 11),
                ('grievance_attachment_audit', 'trg_grievance_attachment_audit_prevent_update', 'enforce_grievance_attachment_audit_append_only', 19),
                ('grievance_attachment_audit', 'trg_grievance_attachment_audit_prevent_delete', 'prevent_grievance_evidence_delete', 11)
        ) AS trgs(tbl, trg_name, fn_name, expected_tgtype)
    LOOP
        IF NOT EXISTS (
            SELECT 1
            FROM pg_catalog.pg_trigger tg
            JOIN pg_catalog.pg_class c ON c.oid = tg.tgrelid
            JOIN pg_catalog.pg_namespace nc ON nc.oid = c.relnamespace
            JOIN pg_catalog.pg_proc p ON p.oid = tg.tgfoid
            JOIN pg_catalog.pg_namespace pn ON pn.oid = p.pronamespace
            WHERE nc.nspname = 'app'
              AND c.relname = expected_trg.tbl
              AND tg.tgname = expected_trg.trg_name
              AND NOT tg.tgisinternal
              AND tg.tgenabled = 'O'
              AND tg.tgtype = expected_trg.expected_tgtype
              AND pn.nspname = 'app'
              AND p.proname = expected_trg.fn_name
              AND NOT p.prosecdef
              AND 'search_path=pg_catalog' = ANY (COALESCE(p.proconfig, ARRAY[]::text[]))
        ) THEN
            RAISE EXCEPTION 'Evidence schema drift: trigger contract mismatch % on app.%',
                expected_trg.trg_name, expected_trg.tbl;
        END IF;
    END LOOP;

    IF EXISTS (
        SELECT 1
        FROM (
            VALUES ('grievance_attachments'), ('grievance_attachment_audit')
        ) AS t(tbl)
        JOIN pg_catalog.pg_roles r ON r.rolname IN ('anon', 'authenticated')
        WHERE pg_catalog.has_table_privilege(r.rolname, 'app.' || t.tbl, 'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')
           OR pg_catalog.has_any_column_privilege(r.rolname, 'app.' || t.tbl, 'SELECT,INSERT,UPDATE,REFERENCES')
    ) OR EXISTS (
        SELECT 1
        FROM (
            VALUES ('grievance_attachments'), ('grievance_attachment_audit')
        ) AS t(tbl)
        JOIN pg_catalog.pg_class c ON c.relname = t.tbl
        JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace AND n.nspname = 'app'
        CROSS JOIN LATERAL pg_catalog.aclexplode(c.relacl) AS acl
        WHERE acl.grantee = 0
    ) OR EXISTS (
        SELECT 1
        FROM pg_catalog.pg_roles r
        WHERE r.rolname IN ('anon', 'authenticated')
          AND (
              pg_catalog.has_function_privilege(r.rolname, 'app.enforce_grievance_attachment_integrity()', 'EXECUTE')
              OR pg_catalog.has_function_privilege(r.rolname, 'app.prevent_grievance_evidence_delete()', 'EXECUTE')
              OR pg_catalog.has_function_privilege(r.rolname, 'app.enforce_grievance_attachment_audit_append_only()', 'EXECUTE')
          )
    ) OR EXISTS (
        SELECT 1
        FROM pg_catalog.pg_proc p
        JOIN pg_catalog.pg_namespace pn ON pn.oid = p.pronamespace
        CROSS JOIN LATERAL pg_catalog.aclexplode(COALESCE(p.proacl, pg_catalog.acldefault('f', p.proowner))) AS acl
        WHERE pn.nspname = 'app'
          AND p.proname IN (
              'enforce_grievance_attachment_integrity',
              'prevent_grievance_evidence_delete',
              'enforce_grievance_attachment_audit_append_only'
          )
          AND acl.grantee = 0
    ) OR EXISTS (
        SELECT 1
        FROM information_schema.table_privileges tp
        WHERE tp.table_schema = 'app'
          AND tp.table_name IN ('grievance_attachments', 'grievance_attachment_audit')
          AND tp.grantee IN ('PUBLIC', 'anon', 'authenticated')
    ) THEN
        RAISE EXCEPTION 'Evidence schema drift: client role privileges detected on evidence objects';
    END IF;
END;
$drift$;

COMMIT;
