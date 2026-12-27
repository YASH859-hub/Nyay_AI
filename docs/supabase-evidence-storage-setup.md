# Phase 6.3 — Manual Hosted Supabase Storage & Migration 011 Deployment Guide

Do **not** execute these steps against hosted Supabase until GitHub Actions (`Verify Foundation` and `Phase 6.3 Evidence Storage & PostgreSQL Integration`) pass cleanly on CI.

## 1. Create Private Supabase Storage Bucket (Manual Dashboard / SQL)

In the hosted Supabase Dashboard (**Storage -> New bucket**):
- **Bucket Name**: `grievance-evidence`
- **Public bucket**: **OFF** (Disabled — private only)
- **File size limit**: `5 MB` (`5242880` bytes)
- **Allowed MIME types**: `image/jpeg, image/png, image/webp`
- **Storage RLS policies**: Do **not** add `anon` or `authenticated` SELECT/INSERT/UPDATE policies on `storage.objects` for `grievance-evidence`. All access uses short-lived backend-authorized signed URLs.

## 2. Pre-Migration Baseline & Migration 011 Execution

Run in the Supabase SQL Editor (in exact order):
1. Record baseline table counts from `app.grievances`, `app.grievance_resolutions`, and `app.grievance_feedback`.
2. Execute `scripts/sql/migrations/011_grievance_evidence.sql`.
3. Verify read-only contract by running `scripts/sql/verification/phase_6_3_evidence.sql`.

## 3. Least-Privileged Backend Runtime Grants (If Using Non-Owner Runtime Role)

If the backend connects through a restricted database role rather than schema owner:
```sql
GRANT SELECT, INSERT, UPDATE ON TABLE app.grievance_attachments TO <backend_runtime_role>;
GRANT SELECT, INSERT ON TABLE app.grievance_attachment_audit TO <backend_runtime_role>;
-- Add explicit role-scoped RLS policies strictly for <backend_runtime_role> (never PUBLIC/anon/authenticated).
```

## 4. Read-Only Hosted Verification

Run locally with opt-in read-only verification (`SET TRANSACTION READ ONLY`):
```powershell
$env:RUN_HOSTED_EVIDENCE_VERIFICATION='true'
$env:RUN_HOSTED_STORAGE_READ_ONLY='true'
uv run python -m scripts.verify_evidence --hosted-read-only
```
Expected initial hosted state: `total_attachments = 0`, `inconsistent_written_flags_count = 0`, `cross_grievance_assignment_count = 0`, `cross_grievance_resolution_count = 0`, `cross_scope_feedback_count = 0`, `cross_scope_reopening_count = 0`, `active_duplicate_count = 0`, `orphan_audit_count = 0`, exact bucket identity `grievance-evidence` (`hosted_storage_bucket_identity=PASS`), `public = false` (`hosted_storage_bucket_private=PASS`), exact `file_size_limit = 5242880`, and exact `allowed_mime_types = {"image/jpeg", "image/png", "image/webp"}` (`hosted_storage_bucket_policy=PASS` — missing limits, unrestricted MIMEs, or extra unapproved MIME types fail). Note: DB catalog checks, Storage bucket metadata checks, and direct client `storage.objects` access denial (verified via isolated Storage integration CI) are tracked independently.

## 5. Controlled Synthetic Smoke Test & Rollback Limitations

- **Controlled Smoke Test**: Enable `EVIDENCE_ENABLED=true` on staging/backend, submit one non-sensitive test grievance with a synthetic citizen account, upload one synthetic test photo via `POST /api/v1/grievances/{id}/attachments`, verify thumbnail/full signed URL returns `200`, verify `anon` public URL returns denied, and soft-delete via `DELETE /api/v1/attachments/{id}` before releasing.
- **Cleanup Worker**: Run `uv run python -m scripts.cleanup_grievance_evidence` (dry-run default, reports `skipped_active` leases and `quarantined_skipped` integrity mismatches) or pass `--confirm-delete` (optional `--batch-size` `1..500`, `--ready-retention-seconds` `60..2592000`; invalid overrides fail closed with exit code `2`) during scheduled maintenance windows. Cleanup reconciles both canonical object keys via bounded SHA-256 verification and never deletes quarantined `STORAGE_OBJECT_INTEGRITY_MISMATCH` objects.
- **Rollback Caveat**: `scripts/sql/rollback/011_grievance_evidence.sql` requires `SET LOCAL app.allow_evidence_rollback = 'true'` and **refuses** if evidence tables are non-empty. PostgreSQL rollback drops metadata only; clean external Storage objects via `scripts/cleanup_grievance_evidence.py` or Supabase Storage UI before rolling back.
- **Cost / Retention & Troubleshooting**: Normalized WebP (~100–350 KB) + thumbnails (~15–40 KB) keep per-case Storage footprint minimal; rotate `SUPABASE_SECRET_KEY` via backend secret manager without altering signed object keys. If uploads fail `503 EVIDENCE_STORAGE_UNAVAILABLE`, inspect backend outbound HTTPS connectivity, bucket name `grievance-evidence`, and whether `SUPABASE_SECRET_KEY` uses `sb_secret_` vs JWT `service_role`.
