# n8n & Backend Integration Guide (Local Compose, TLS & Restart Reliability)

This guide covers independent local verification of all three n8n notification workflows (`nyay-citizen`, `nyay-supervisor`, `nyay-department`) against the shared FastAPI backend and disposable PostgreSQL 17 using [docker-compose.notifications.yml](../docker-compose.notifications.yml), without hosted Supabase credentials.

## 1. Architecture, Services & Networking

1. **Exact Backend Callback URL:** `POST http://backend:8000/api/v1/callbacks/n8n`
2. **Exact n8n Webhook Paths:**
   - `citizen-demo` → `/webhook/nyay-citizen` (forwards to simulator `/internal/n8n/citizen`)
   - `supervisor-demo` → `/webhook/nyay-supervisor` (forwards to simulator `/internal/n8n/supervisor`)
   - `department-demo` → `/webhook/nyay-department` (forwards to simulator `/internal/n8n/department`)
3. **Compose Services:**
   - `postgres-tls-init` (`alpine/openssl:3.3.3`, one-shot): generates a disposable self-signed TLS certificate (`CN=postgres`, `SAN=DNS:postgres,DNS:localhost,IP:127.0.0.1`) in the isolated Docker volume `nyay_notifications_pg_tls` with `999:999` ownership and `0600` private-key permissions.
   - `postgres` (`pgvector/pgvector:pg17`): starts with `ssl=on`, official PostgreSQL entrypoint preserved, loopback-only host port `127.0.0.1:54333:5432`, and a TCP-only `pg_isready -h 127.0.0.1 -p 5432` health check so readiness is never reported during temporary Unix-socket initialization.
   - `db-init` (`pgvector/pgvector:pg17`, one-shot): connects over TLS (`PGSSLMODE=require`) in a single `psql` session (`-X -w -v ON_ERROR_STOP=1`) to run [init_notifications_local.psql](../scripts/sql/test/init_notifications_local.psql) under a session-level advisory lock.
   - `backend`, `notification-dispatcher`, `sla-monitor`, `notification-simulator`, `n8n` (`n8nio/n8n:1.90.2`).
4. **Environment Isolation:** Host `backend/.env` is **never** mounted into local containers (only targeted `:ro` code/data paths are mounted) and `NYAY_IGNORE_ENV_FILE=true` disables `.env` autoloading inside containers. Local containers cannot accidentally load hosted Supabase credentials.
5. **Docker vs Two-Laptop Networking:** Inside `docker-compose.notifications.yml`, `http://backend:8000`, `http://notification-simulator:8000`, and `http://n8n:5678` resolve on the Compose bridge network. Across separate laptops, use HTTPS tunnel URLs (or private LAN IPs in non-prod testing only) and never expose PostgreSQL publicly.

## 2. Required Disposable Environment Variables

Supply these disposable values in your shell or a dedicated Compose env file **outside Git** (never point `--env-file` at `backend/.env`):

| Variable | Requirement | Purpose |
| :--- | :--- | :--- |
| `N8N_EVENT_SECRET` | Required, distinct | HMAC signing secret shared by `notification-dispatcher` and `notification-simulator` |
| `N8N_CALLBACK_SECRET` | Required, distinct from `N8N_EVENT_SECRET` | HMAC signing secret shared by `notification-simulator` and `backend` (`POST /api/v1/callbacks/n8n`) |
| `N8N_WEBHOOK_HEADER_VALUE` | Required | Header Auth credential matching n8n webhook nodes |
| `N8N_ENCRYPTION_KEY` | Required, **keep constant across restarts** | Decrypts persisted credentials/workflows inside `nyay_n8n_data` |
| `N8N_WEBHOOK_HEADER_NAME` | Optional (default `X-Nyay-Webhook-Key`) | Webhook auth header name |
| `POSTGRES_DB` / `POSTGRES_USER` | Optional (default `nyay_grievance_test`) | Must match `^nyay_grievance_test(_[a-z0-9_]{1,32})?$` |
| `POSTGRES_PASSWORD` | Optional (default `nyay_local_disposable_password`) | Disposable local PostgreSQL password |
| `POSTGRES_HOST_PORT` / `BACKEND_HOST_PORT` / `N8N_HOST_PORT` | Optional (defaults `54333` / `8000` / `5678`) | Loopback-only (`127.0.0.1`) host bindings |

## 3. PostgreSQL TLS Behavior

- `backend/app/database/connection.py` (`normalize_database_url`) strictly requires `sslmode=require` (or stronger) for all non-loopback PostgreSQL hosts, including Docker service hostname `postgres` and hosted Supabase. That security guarantee is never relaxed.
- Inside the Compose stack, `postgres-tls-init` provisions a disposable local TLS certificate in volume `nyay_notifications_pg_tls` (mounted read-only at `/etc/postgresql/certs:ro` in `postgres`), and `db-init`, `backend`, `notification-dispatcher`, and `sla-monitor` all connect with `sslmode=require` / `PGSSLMODE=require`.
- Verify live connection encryption from the host:

```powershell
docker compose -f docker-compose.notifications.yml exec -T postgres `
  psql -U nyay_grievance_test -d nyay_grievance_test -c `
  "SELECT pid, usename, client_addr, ssl, version, cipher FROM pg_stat_ssl JOIN pg_stat_activity USING (pid);"
```

## 4. Fresh Installation & Normal Startup

```powershell
# Set disposable secrets in your current PowerShell session (never commit)
$env:N8N_EVENT_SECRET = "local-disposable-event-secret"
$env:N8N_CALLBACK_SECRET = "local-disposable-callback-secret"
$env:N8N_WEBHOOK_HEADER_VALUE = "local-disposable-webhook-key"
$env:N8N_ENCRYPTION_KEY = "keep-this-constant-for-local-n8n"

# Validate rendered Compose configuration first
docker compose -f docker-compose.notifications.yml config -q

# Start full stack (runs postgres-tls-init -> postgres -> db-init -> app services)
docker compose -f docker-compose.notifications.yml up -d

# Verify backend database health over TLS
Invoke-RestMethod http://127.0.0.1:8000/api/v1/health/database
```

On a **fresh** database (`app` and `auth` schemas absent), `db-init` executes in order:
`init_grievance_test.sql` → `init_phase_6_test.sql` → Migrations `004` through `010`, then runs full read-only contract verification.

## 5. Restarting With Persistent Volumes & Re-Running `db-init`

On an **existing** initialized database (including previously initialized local volumes created before Phase 6.4), `db-init`:
- Acquires session advisory lock `640064001`.
- Skips bootstrap fixtures and Migrations `004`–`010` completely (never reinserts `mock_grievance_history`, never replays Migration `005`, never truncates/overwrites rows).
- Runs strict **read-only** contract verification (`BEGIN TRANSACTION READ ONLY`) checking marker `nyay_grievance_test_v1`, `pgvector`, all 27 tables, synthetic reference counts (`20` departments, `30` categories, `800` historical grievances, `16` talukas), all 54 notification columns, 23 notification constraints, indexes, triggers, RLS, and zero client privileges.
- Preserves 100% of existing profiles, memberships, grievances, checkpoints, embeddings, notification outbox/deliveries/attempts/receipts, SLA claims, and modified historical records.

```powershell
# Normal restart preserving all volumes
docker compose -f docker-compose.notifications.yml restart postgres
docker compose -f docker-compose.notifications.yml run --rm db-init

# Full container recreation preserving volumes (NO -v flag!)
docker compose -f docker-compose.notifications.yml down
docker compose -f docker-compose.notifications.yml up -d
```

## 6. Independent Email/SMS/WhatsApp, Retry & Callback Verification

`notification-dispatcher` sets `NYAY_NOTIFICATION_COMPOSE_LOCAL=true`, `TEST_DISPOSABLE_MUTATION=true`, and `TEST_DATABASE_MARKER=nyay_grievance_test_v1`. Before writing synthetic events, `--enqueue-synthetic` strictly validates that `DATABASE_URL` targets `postgres:5432`, uses an approved `nyay_grievance_test*` database and role, requires TLS (`sslmode=require` + `pg_stat_ssl.ssl = true`), has no hosted Supabase settings, and verifies `app.test_environment_marker = 'nyay_grievance_test_v1'` on the exact write transaction.

`notification-simulator` mounts `./automation/n8n/templates:/workspace/automation/n8n/templates:ro` so `en.json`, `hi.json`, and `mr.json` render cleanly without exposing `backend/.env`.

```powershell
# Enqueue a safe synthetic outbox set (email + sms + whatsapp) inside the Compose container
docker compose -f docker-compose.notifications.yml exec -T notification-dispatcher `
  python -m scripts.run_notification_dispatcher --enqueue-synthetic `
  --alias citizen-demo --locale mr --template grievance_registered

# Dispatch once and run SLA monitor once
docker compose -f docker-compose.notifications.yml exec -T notification-dispatcher `
  python -m scripts.run_notification_dispatcher --once
docker compose -f docker-compose.notifications.yml exec -T sla-monitor `
  python -m scripts.run_sla_monitor --once
```

- **SMS failure rehearsal:** Start `notification-simulator` with `SIMULATE_SMS_FAILURE=1`, enqueue an event, and run `--once`. `email` and `whatsapp` reach `DELIVERED` while `sms` moves to `RETRY_PENDING`. Clear `SIMULATE_SMS_FAILURE=0`, recreate `notification-simulator`, and after `next_attempt_at` elapses run `--once` — only `sms` retries with its original `delivery_id` and `canonical_payload`.
- **Duplicate & invalid-signature checks:** Replaying an identical callback returns `200` idempotently without duplicating receipts; invalid HMAC signatures or expired timestamps (`> 300s`) return `401` with zero state changes.

## 7. Database Preservation Verification

Run the read-only notification SQL audit against the running local stack:

```powershell
docker compose -f docker-compose.notifications.yml run --rm --entrypoint psql db-init `
  -h postgres -p 5432 -X -w -v ON_ERROR_STOP=1 -f /sql/verification/phase_6_2_notifications.sql
```

## 8. Troubleshooting Failed Initialization & Partial-Bootstrap Recovery

`db-init` intentionally **fails closed** (non-zero exit code) and **never** automatically drops, truncates, or repairs an existing database. Common diagnostics:

- `refusing unsafe target database` / `refusing unsafe database role`: `POSTGRES_DB` and `POSTGRES_USER` must match `nyay_grievance_test` (or `nyay_grievance_test_<suffix>`).
- `invalid or missing disposable environment marker`: `app.test_environment_marker` is missing or does not contain solely `nyay_grievance_test_v1`.
- `incomplete schema; missing required table ...` or `notification column/constraint contract mismatch`: a previous bootstrap stopped partway (e.g., before Migration `010`) or an incompatible schema is present.
- `refusing unencrypted non-loopback PostgreSQL connection`: confirm `postgres-tls-init` exited `0`, `postgres` started with `ssl=on`, and `PGSSLMODE=require` is set.

**Recovering from a broken disposable database (without touching n8n workflows!):**
1. Inspect `db-init` logs first (`docker compose -f docker-compose.notifications.yml logs db-init`) to confirm it is truly a disposable database you intend to recreate.
2. Stop the stack **without** `-v` so `nyay_n8n_data` and `nyay_simulator_sqlite` remain intact:
   ```powershell
   docker compose -f docker-compose.notifications.yml down
   ```
3. Remove **only** the broken disposable PostgreSQL data volume (keeping `nyay_n8n_data` and `nyay_simulator_sqlite` untouched!):
   ```powershell
   docker volume rm nyay-saathi-notifications-local_nyay_notifications_pg_data
   ```
4. Bring the stack back up with the **same** `N8N_ENCRYPTION_KEY`:
   ```powershell
   docker compose -f docker-compose.notifications.yml up -d
   ```

## 9. Safe Shutdown vs Destructive Volume Deletion

- **Safe normal shutdown (RECOMMENDED — preserves PostgreSQL data, TLS cert, simulator SQLite, and n8n workflows/credentials):**
  ```powershell
  docker compose -f docker-compose.notifications.yml down
  ```
- **n8n Encryption-Key Preservation:** Always export the **exact same** `N8N_ENCRYPTION_KEY` every time you restart or recreate `n8n`. Changing `N8N_ENCRYPTION_KEY` while keeping `nyay_n8n_data` makes stored n8n credentials unreadable.
- **Destructive full wipe (ONLY when intentionally discarding ALL disposable local data, including n8n workflows and credentials):**
  ```powershell
  # WARNING: Permanently deletes nyay_notifications_pg_data, nyay_notifications_pg_tls,
  # nyay_simulator_sqlite, AND nyay_n8n_data! Never run against a volume you want to keep.
  docker compose -f docker-compose.notifications.yml down --volumes --remove-orphans
  ```
