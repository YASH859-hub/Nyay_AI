# Phase 6.2 — Notification Orchestration & Persistent Outbox Architecture

## Overview

Phase 6.2 integrates Raj's n8n workflows, HMAC-signed `DeliveryEvent` contract, local simulator, multilingual templates (`en`, `hi`, `mr`), and deterministic SLA threshold claims into the shared FastAPI + PostgreSQL 17 backend without modifying Raj's existing automation exports or exposing PII/credentials.

## PostgreSQL Schema (`010_notification_outbox.sql`)

> **Hosted Deployment Status:** Migration `010_notification_outbox.sql` has **not** yet been applied to hosted Supabase. Keep hosted deployments with `NOTIFICATIONS_ENABLED=false`, `NOTIFICATION_DISPATCHER_ENABLED=false`, and `SLA_MONITOR_ENABLED=false` until manual SQL migration and read-only SQL verification (`scripts/sql/verification/phase_6_2_notifications.sql`) are completed.

All tables reside inside the `app` schema with RLS enabled and `PUBLIC`, `anon`, and `authenticated` privileges revoked:

1. **`app.notification_outbox`**: Idempotent business notification intents keyed by `action_key` and opaque `event_id` with FK to `app.grievances` (`grievance_id`) and optional `app.grievance_events` (`source_event_id`). Stores zero raw complaint text, phone numbers, email addresses, JWTs, or secrets.
2. **`app.notification_deliveries`**: Independent per-channel (`email`, `sms`, `whatsapp`) delivery state machine (`UNIQUE (outbox_id, channel)`) storing immutable `canonical_payload` and SHA-256 `payload_hash` so retries emit exact original event bytes. Trigger `trg_notification_delivery_monotonic` raises `P0001` on terminal `DELIVERED` status regression, `delivered_at` mutation, or immutable payload/identity field tampering. Reapplying `010_notification_outbox.sql` validates column, constraint, index, trigger, RLS, and zero-client-privilege contracts via an idempotent drift check, while `rollback/010_notification_outbox.sql` locks existing notification tables `IN ACCESS EXCLUSIVE MODE` before enforcing non-empty refusal.
3. **`app.notification_delivery_attempts`**: Append-only execution audit (`UNIQUE (delivery_id, attempt_number)`) capturing attempt timestamps, HTTP status codes, and sanitized error codes.
4. **`app.notification_callback_receipts`**: Replay-safe receipt log keyed by SHA-256 `receipt_fingerprint` (excludes raw signatures). Undispatched `PENDING` (`attempt_count = 0`) callbacks are rejected with `HTTP 409`, and stale `failed` callbacks from superseded attempts are recorded as `IGNORED_STALE` without regressing the current attempt.
5. **`app.sla_alert_claims`**: Atomic claim table (`UNIQUE (grievance_id, deadline_at, threshold)`) paired with `app.notification_outbox` inside the same database transaction.

## Runtime Hardening & Callback Guarantees

- **Per-Item Lease & Attempt Fences**: `NotificationDispatcher.run_once` verifies and renews the row lease before each outbound `httpx` POST, keeps zero DB sessions open during HTTP calls, and finalizes each item under a strict `(status='PROCESSING', lease_owner, attempt_count)` fence so a stalled worker never clobbers another worker's newer attempt.
- **Bounded Streaming Callback Ingress**: `POST /api/v1/callbacks/n8n` enforces `Content-Length` and incremental chunked byte streaming (`<= NOTIFICATION_CALLBACK_MAX_BYTES`) before acquiring a writable database session, returning `HTTP 413` early on oversized requests.

## Runtime Configuration (`Settings`)

Feature flags default to `false` so existing FastAPI endpoints and deployments without Migration `010` continue operating cleanly:

- `NOTIFICATIONS_ENABLED=false`
- `NOTIFICATION_DISPATCHER_ENABLED=false`
- `SLA_MONITOR_ENABLED=false`
- `ESCALATION_MONITOR_ENABLED=false`
- `N8N_BASE_URL=http://n8n:5678` (HTTPS enforced outside private Compose / loopback networking)
- `N8N_EVENT_SECRET` (SecretStr, must differ from `N8N_CALLBACK_SECRET`)
- `N8N_CALLBACK_SECRET` (SecretStr, verifies `POST /api/v1/callbacks/n8n`)
- `N8N_WEBHOOK_HEADER_NAME=X-Nyay-Webhook-Key` and `N8N_WEBHOOK_HEADER_VALUE` (plus optional per-workflow overrides `N8N_CITIZEN_WEBHOOK_HEADER_VALUE`, `N8N_SUPERVISOR_WEBHOOK_HEADER_VALUE`, `N8N_DEPARTMENT_WEBHOOK_HEADER_VALUE`)
- `NOTIFICATION_CHANNELS=["email","sms","whatsapp"]`
- `NOTIFICATION_BATCH_SIZE=20`, `NOTIFICATION_MAX_ATTEMPTS=5`, `NOTIFICATION_HTTP_TIMEOUT_SECONDS=15`
- `NOTIFICATION_RETRY_BASE_SECONDS=30`, `NOTIFICATION_RETRY_MAX_SECONDS=1800`
- `NOTIFICATION_CALLBACK_TIMEOUT_SECONDS=60`, `NOTIFICATION_LEASE_SECONDS=60`, `NOTIFICATION_CALLBACK_MAX_BYTES=16384`
- `SLA_MONITOR_BATCH_SIZE=50`, `SLA_MONITOR_WARNING_HOURS=24`
- `ESCALATION_MONITOR_BATCH_SIZE=50`, `ESCALATION_MONITOR_POLL_INTERVAL_SECONDS=60`

The separate E07 worker (`scripts.run_escalation_monitor`) requires migration
`019_grievance_escalation.sql` to be applied beforehand; it checks for both
escalation tables and never creates schema. With
`ESCALATION_MONITOR_ENABLED=true`, new submissions initialize Duty Officer
state in the submission transaction, and the worker lazily initializes eligible
legacy grievances in bounded batches. Both require an available live E01 policy
and preserve its version/revision; unavailable policy is surfaced for retry.
The worker holds a PostgreSQL advisory lock to prevent duplicate workers. E07
notification intents are inbox-only: the worker creates no external delivery
rows and does not send email, SMS, or WhatsApp messages.

Do **not** modify `.env` or `.env.example` templates blindly during verification; pass secrets through local runtime environments outside Git.

## Delivery State Transitions

```
PENDING ──► PROCESSING ──► AWAITING_CALLBACK ──► DELIVERED (terminal)
   │            │   ▲             │
   │            │   └─────────────┴──(callback failure / timeout)──► RETRY_PENDING ──► PROCESSING ... ──► DEAD_LETTER
   │            └─(HTTP timeout)──► RECONCILIATION_REQUIRED ──► RETRY_PENDING / DELIVERED
   └─(4xx config error)───────────► FAILED ──► (upgradable only by valid delivered callback)
```

Once `DELIVERED`, a delivery never regresses, even if a delayed `failed` callback arrives later.

## Least-Privilege Database Runtime Permissions

Grant non-superuser (`NOBYPASSRLS`) runtime roles only:
- `USAGE` on schema `app`
- `SELECT, INSERT, UPDATE` (no `DELETE`, `TRUNCATE`, or DDL) on `app.notification_*` and `app.sla_alert_claims`, scoped via explicit RLS policies for the runtime role
- `SELECT` (plus a dedicated read RLS policy for RLS-enabled operational tables such as `app.grievances`) so `ScheduledSlaMonitor` can evaluate active SLA deadlines under `NOBYPASSRLS` without granting `PUBLIC`, `anon`, or `authenticated` access

## Local & CI Commands

```powershell
# Offline contract verifier
uv run python -m scripts.verify_notifications --offline

# One-shot dispatcher & SLA monitor
uv run python -m scripts.run_notification_dispatcher --once
uv run python -m scripts.run_sla_monitor --once
uv run python -m scripts.run_escalation_monitor --once
```
