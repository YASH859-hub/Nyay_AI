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
`020_grievance_escalation.sql` to be applied beforehand; it checks for both
escalation tables and never creates schema.

> **Migration Numbering Resolution:** `origin/develop` owns
> `scripts/sql/migrations/019_admin_governance.sql` (preserved untouched).
> E07's migration was renamed from `019_grievance_escalation.sql` to
> `020_grievance_escalation.sql` (along with matching `rollback/` and
> `verification/` scripts). Keep `019_` exclusively for Admin Governance.

With `ESCALATION_MONITOR_ENABLED=true`, new submissions initialize Duty Officer
state in the submission transaction, and the worker lazily initializes eligible
legacy grievances in bounded batches. Both require an available live E01 policy
and preserve its version/revision; unavailable policy is surfaced for retry.
The worker holds a PostgreSQL advisory lock to prevent duplicate workers.

**Inbox visibility vs. external delivery:** E07 notification intents are
strictly **inbox-only** (`channels=()`): the worker creates no
`app.notification_deliveries` rows and does not send email, SMS, or WhatsApp
messages. The legacy outbox column `recipient_alias="department-demo"` is
populated only to satisfy the schema's non-null constraint and is never treated
as a real staff recipient. Staff inbox visibility is independently restricted
to active authorized targets (or department supervisors when manual assignment
is required).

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

### Install / Environment (without touching `.env`)

```bash
uv venv --python 3.12
uv pip install -r backend/requirements.txt
# Pass secrets/flags only via process env when needed; never commit or overwrite .env
```

### Offline Verification (no paid providers, no PostgreSQL required)

```bash
# Offline notification contract verifier (idempotency, HMAC callbacks, retries, privacy)
.venv/bin/python -m scripts.verify_notifications --offline

# Simulated-clock E07 escalation, worker, and repository tests
.venv/bin/python -m pytest -q \
  backend/tests/test_escalation_policy.py \
  backend/tests/test_escalation_monitor_worker.py \
  backend/tests/test_grievance_escalation_repository.py

# Multilingual speech (mr-IN, hi-IN, en-IN) mocked offline tests
.venv/bin/python -m pytest -q backend/tests/test_speech.py
```

### Simulated-Clock E07 Escalation Demo (in-memory, no DB or external delivery)

Pass an explicit `clock=lambda: current_time` to `ScheduledEscalationMonitor`
(or `EscalationOrchestrator`) and advance `current_time` across:
1. Original E01 `effective_deadline` → `DUTY_OFFICER` → `SUPERVISOR`
2. `+ supervisor_window` → `SENIOR_OFFICER` (fails closed to `manual_assignment_required=True` if no eligible active supported membership exists)
3. `+ senior_officer_window` → `HUMAN_INTERVENTION`
Re-running at the same simulated timestamp produces zero duplicate transitions,
and `original_sla_due_at` remains unchanged throughout.

### One-shot Workers (requires applied PostgreSQL migrations)

```powershell
# One-shot dispatcher, SLA monitor, and E07 escalation monitor
uv run python -m scripts.run_notification_dispatcher --once
uv run python -m scripts.run_sla_monitor --once
uv run python -m scripts.run_escalation_monitor --once
```
