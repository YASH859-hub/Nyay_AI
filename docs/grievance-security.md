# Grievance Security & Privacy Architecture (Phase 5A)

## Threat Mitigations & Controls

1. **Row Level Security & Restricted Privileges**:
   - `app.grievances` and `app.grievance_events` enable PostgreSQL RLS with zero policies (`pg_policies` must be empty).
   - All table and column privileges are revoked from `PUBLIC`, `anon`, and `authenticated`.
   - Migration 006 (`DO $verify$`), `scripts/sql/verification/phase_5a_grievances.sql`, and `scripts/verify_grievances.py` verify effective access via `pg_catalog.has_table_privilege()` (including PostgreSQL 17 `MAINTAIN`), `pg_catalog.has_any_column_privilege()`, `pg_catalog.has_function_privilege()`, and explicit `PUBLIC` checks so direct, `PUBLIC`, and inherited role grants all fail closed.
   - FastAPI connects through Psycopg 3 using the backend role (`DATABASE_URL`). Because that role bypasses RLS, all repositories filter explicitly by `citizen_id` or `authorized_department_ids`.

2. **Immutable Privacy Snapshots & Original Submission Preservation**:
   - `app.protect_grievance_immutability()` (`BEFORE UPDATE`) enforces unconditional immutability for `id`, `tracking_number`, `citizen_id`, `title`, `description`, `original_language`, `location_description`, `category_id`, `sla_days`, `sla_due_at`, `is_sensitive`, `identity_hiding`, `auto_resolution_allowed`, `submission_channel`, `idempotency_key`, `request_fingerprint`, `submitted_at`, and `created_at` with no application session bypass.
   - Downgrading `is_sensitive` (`true -> false`), `identity_hiding` (`true -> false`), or enabling `auto_resolution_allowed` on sensitive cases fails at both trigger and `CHECK` levels.
   - When serving existing grievances, stricter later `app.grievance_category_master` settings immediately tighten effective staff redaction without relaxing original stored restrictions.

3. **Sensitive Staff Projections**:
   - `StaffGrievanceQueueItem` and `StaffGrievanceDetail` exclude `citizen_id`, citizen names, emails, phones, and auth identifiers.
   - Whenever stored or current effective policy marks `is_sensitive` or `identity_hiding`, `title`, `description`, and `location_description` return `null` with `content_redacted = true` and `auto_resolution_allowed = false`.

4. **Append-Only Audit Events & Strict Metadata Contract**:
   - `app.grievance_events.citizen_visible` defaults to `false` (fail-closed so future internal event types cannot appear accidentally in citizen timelines).
   - `app.grievance_events` triggers block all `UPDATE`, `DELETE`, and `TRUNCATE` operations unless a maintenance session explicitly sets `app.allow_event_maintenance = 'true'`.
   - Database constraint `grievance_events_metadata_contract_check` (`app.is_valid_grievance_event_metadata(event_type, metadata)`, `IMMUTABLE SECURITY INVOKER`, `search_path = ''`, execute revoked from `PUBLIC`/`anon`/`authenticated`) and Pydantic `sanitize_event_metadata()` reject nested JSON objects, arrays, JSON nulls, arbitrary free text, and disallowed keys.

5. **PostgreSQL 17 Canonical Verification Parity**:
   - `006_grievance_foundation.sql` (`DO $verify$`), `scripts/sql/verification/phase_5a_grievances.sql`, and `scripts/verify_grievances.py` verify PostgreSQL 17 deparsed check constraints (including `::text` literal casts and fixed 24-hour `sla_days` interval arithmetic), index key ordering and partial predicates, trigger bitmasks (`cardinality(tgattr) = 0`), and optional Migration 005 (`app.grievance_history_embeddings`) presence without bypassing strict AST/privilege enforcement.
