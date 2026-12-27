# n8n & Backend Integration Handoff (Raj Verification Guide)

This guide enables independent local verification of all three n8n notification workflows (`nyay-citizen`, `nyay-supervisor`, `nyay-department`) against the shared FastAPI backend and disposable PostgreSQL 17 without hosted Supabase credentials.

## 1–4. Exact Routes, Callback URL, Services & Networking

1. **Exact Backend Callback URL:** `POST http://backend:8000/api/v1/callbacks/n8n`
2. **Exact n8n Webhook Paths:**
   - `citizen-demo` → `/webhook/nyay-citizen` (forwards to simulator `/internal/n8n/citizen`)
   - `supervisor-demo` → `/webhook/nyay-supervisor` (forwards to simulator `/internal/n8n/supervisor`)
   - `department-demo` → `/webhook/nyay-department` (forwards to simulator `/internal/n8n/department`)
3. **Required Services:** `postgres` (`pgvector/pgvector:pg17`), `db-init` (automatically runs idempotent test bootstrap + Migrations `004`–`010` before backend workers start), `backend` (`uvicorn`), `notification-dispatcher`, `sla-monitor`, `notification-simulator`, `n8n` (pinned `n8nio/n8n:1.90.2` in `docker-compose.notifications.yml`).
4. **Docker vs Two-Laptop Networking:** Inside `docker-compose.notifications.yml`, `http://backend:8000`, `http://notification-simulator:8000`, and `http://n8n:5678` resolve automatically on the Compose bridge network. Never point the Compose stack at host `backend/.env` or hosted Supabase. Across two separate laptops, replace service hostnames with HTTPS tunnel URLs (or private LAN IPs in non-prod testing only) and set `WEBHOOK_URL` accordingly—never expose PostgreSQL publicly.

## 5–7. Secrets & Header Authentication

Generate three distinct disposable secrets outside Git:
- `N8N_WEBHOOK_HEADER_NAME=X-Nyay-Webhook-Key` and `N8N_WEBHOOK_HEADER_VALUE=<header-cred>` configured identically in n8n's Header Auth credential on each webhook node.
- `N8N_EVENT_SECRET=<event-hmac-secret>` shared by `notification-dispatcher` and `notification-simulator`.
- `N8N_CALLBACK_SECRET=<different-callback-hmac-secret>` shared by `notification-simulator` and `backend` (`POST /api/v1/callbacks/n8n`).

## 8–12. Startup & Independent Email/SMS/WhatsApp Verification

```powershell
# Start simulator (or use docker compose -f docker-compose.notifications.yml up -d)
python -m uvicorn backend.app.automation.mock_api:app --host 0.0.0.0 --port 8000

# Enqueue a safe synthetic outbox set (email + sms + whatsapp) in a disposable DB only
# (refuses execution unless TEST_DISPOSABLE_MUTATION=true and the disposable marker matches)
$env:TEST_DISPOSABLE_MUTATION="true"
$env:TEST_DATABASE_MARKER="nyay_grievance_test_v1"
python -m scripts.run_notification_dispatcher --enqueue-synthetic --alias citizen-demo --locale mr --template grievance_registered

# Dispatch once and run SLA monitor once
python -m scripts.run_notification_dispatcher --once
python -m scripts.run_sla_monitor --once
```

Check simulator SQLite (`mock_inbox` table) to confirm Marathi/Hindi/English messages rendered for each channel (`email`, `sms`, `whatsapp`) with independent `delivery_id`s.

## 13–14. SMS Failure Rehearsal & Independent Retry Verification

1. Start `notification-simulator` with `SIMULATE_SMS_FAILURE=1`.
2. Enqueue an event and run `--once`. `email` and `whatsapp` receive `delivered` callbacks (`app.notification_deliveries.status = 'DELIVERED'`), while `sms` receives `failed` (`status = 'RETRY_PENDING'`).
3. Restart `notification-simulator` without `SIMULATE_SMS_FAILURE=1`.
4. After `next_attempt_at` elapses, run `python -m scripts.run_notification_dispatcher --once`. Only the `sms` channel retries—reusing its original `delivery_id` and identical `canonical_payload`—and upgrades to `DELIVERED`. Successful `email` and `whatsapp` channels are never resent.

## 15–19. Duplicate, Restart, Persistence, Invalid-Signature & Preservation Checks

- **15. Duplicate-event verification:** Re-submitting identical business actions (same `action_key`) or replaying an identical callback (`receipt_fingerprint`) returns an idempotent acknowledgement without consuming retry attempts or creating duplicate rows.
- **16–17. Container restart & DB persistence:** Keep `nyay_n8n_data` + `N8N_ENCRYPTION_KEY` + PostgreSQL volume mounted across `docker compose restart`; inspect `app.notification_outbox`, `app.notification_deliveries`, `app.notification_delivery_attempts`, and `app.notification_callback_receipts`.
- **18. Invalid-signature check:** `POST /api/v1/callbacks/n8n` with an invalid HMAC, expired timestamp (`> 300s`), or wrong key returns `HTTP 401` and creates zero receipts/updates.
- **19. Database preservation:** Run read-only audit `scripts/sql/verification/phase_6_2_notifications.sql` and compare `BASELINE B` fingerprints (`scripts/ci/verify_phase_6_2_postgres.py`).

## 20. Safe Cleanup

```powershell
# Tear down disposable Compose stack only (keep n8n volume if preserving local imports)
docker compose -f docker-compose.notifications.yml down
# To remove all disposable containers and volumes completely:
docker compose -f docker-compose.notifications.yml down --volumes --remove-orphans
```
