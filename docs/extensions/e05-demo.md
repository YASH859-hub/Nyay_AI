# Extension 05 — Reproducible Demonstration Guide (Silent Citizens & Poor Connectivity)

> All demonstrations run against isolated local/test PostgreSQL with an injectable simulated clock (`clock=...`) and mock-only notification outbox (zero external SMS/WhatsApp/email sends, zero hosted Supabase mutations).

---

## Scenario 1: Lost Network Response After Successful Commit → Safe Retry
1. Citizen sends `POST /api/v1/grievances` with header `Idempotency-Key: <UUID>`.
2. Backend commits the grievance (`HTTP 201 Created`, `tracking_number = NYAY-2026-...`), then simulated network drop loses the HTTP response before reaching the device.
3. Citizen reconnects and retries the exact same request with the same `Idempotency-Key`.
4. Backend returns `HTTP 200 OK` with `Idempotency-Replayed: true`, the **exact same `id` and `tracking_number`**, zero duplicate grievance events, and zero duplicate registration notification intents.

## Scenario 2: Silent Citizen Missing Mandatory Landmark → Scheduled Reminders Without Resetting SLA
1. Grievance `C001` registered under `V1`; `V2` policy activation introduces required `landmark`.
2. `E05FollowupReconciliationHook` creates a `MISSING_INFORMATION` follow-up (`requested_fields=["landmark"]`) while preserving `original_submitted_at` and `sla_due_at`.
3. Simulated clock advances to `+12h`: `FollowupMonitor.run_once()` sends `0` reminders.
4. Clock advances to `+24h`, `+48h`, `+72h`: `FollowupMonitor.run_once()` sends Reminders #1, #2, and #3 (each claimed atomically in `app.citizen_reminder_claims` and enqueued to `app.notification_outbox`).
5. Repeating `run_once()` at `+73h` sends `0` duplicates; grievance `sla_due_at` remains unchanged.

## Scenario 3: Citizen Does Not Confirm Proposed Resolution → Reminder & Human Attention Without Auto-Closure
1. Officer marks grievance `RESOLVED` and creates `RESOLUTION_CONFIRMATION` follow-up.
2. Citizen does not respond at `+24h`, `+48h`, `+72h`, and `+96h`.
3. At `+96h`, `FollowupMonitor.run_once()` flags `human_review_required=True` (`HUMAN_REVIEW_REQUIRED`) and enqueues `HUMAN_INTERVENTION_REQUIRED` to the authorized supervisor inbox.
4. Grievance remains `RESOLVED` — **never automatically closed or confirmed**.

## Scenario 4: Critical Grievance With Missing Details → Immediate Human Intervention
1. A `CRITICAL` priority grievance has an unanswered `MISSING_INFORMATION` follow-up.
2. `CitizenFollowupService.ensure_followup()` immediately sets `urgency_level="CRITICAL"`, `human_review_required=True`, `status="HUMAN_REVIEW_REQUIRED"`, and enqueues `HUMAN_INTERVENTION_REQUIRED` to `supervisor-demo` without waiting 24h/96h.
3. Supervisor inspects `GET /api/v1/staff/followups?human_review_only=true` and calls `POST /api/v1/staff/followups/{followup_id}/acknowledge` (`grievance_auto_closed=false`).

## Scenario 5: Citizen Eventually Responds → Obsolete Reminders Stop Immediately
1. Citizen calls `PATCH /api/v1/grievances/{grievance_id}/answers` supplying `{"landmark": "Near Bus Stand"}`.
2. `safe_sync_followups_after_answer_update()` immediately transitions the active `MISSING_INFORMATION` follow-up to `COMPLETED`, clears `next_reminder_at=None`, and appends `FOLLOWUP_COMPLETED`.
3. Subsequent `FollowupMonitor.run_once()` sweeps emit `0` further reminders.

## Scenario 6: Live Policy V2 → V3 Changes Outstanding Questions While Preserving Valid Answers
1. Citizen answered `landmark` under `V2`.
2. Admin activates `V3` introducing `access_blocked`.
3. `E05FollowupReconciliationHook` preserves the valid `landmark` answer, supersedes any obsolete follow-up generation (`FOLLOWUP_SUPERSEDED`), and requests only `["access_blocked"]`.
