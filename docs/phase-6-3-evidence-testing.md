# Phase 6.3 — Testing & Verification Guide

## 1. Offline Verification (Windows Local Environment)

Isolate environment variables (no hosted Supabase, no Docker required):
```powershell
$env:RUN_DB_INTEGRATION_TESTS='false'
$env:RUN_HOSTED_AUTH_TESTS='false'
$env:TEST_DISPOSABLE_MUTATION='false'
$env:HF_HUB_OFFLINE='1'
$env:TRANSFORMERS_OFFLINE='1'
.\.venv\Scripts\python.exe -m pytest backend/tests -m "not integration" -k "evidence or attachment or image_processing or storage" -q -rs
.\.venv\Scripts\python.exe -m scripts.verify_evidence --offline
```

## 2. Offline Suite Coverage

- `test_evidence_image_processing.py`: JPEG/PNG/WEBP decode, EXIF/GPS stripping, orientation transpose, aspect-preserving resize (`2560` / `480`), SHA-256 verification, animated WebP/APNG, SVG/GIF/HEIC/PDF/HTML/EXE, corrupt/truncated/empty, size/pixel/dimension caps, Marathi/Hindi captions & `<script>` XSS rejection.
- `test_evidence_storage_and_config.py`: `Settings` limits, opaque keys, traversal rejection, `sb_secret_` vs JWT headers, HTTP redirect blocking, timeouts, `401/403/404/409/500` sanitization, signed URL redaction.
- `test_evidence_service_and_api.py`: Complete citizen/officer/dispute/reopen flow, full RBAC matrix (unrelated citizen `404`, wrong department `404`, reassignment revocation `404`, sensitive case `403` + audit redaction), atomic rollback on invalid association, idempotency, quotas, duplicate detection, notification outbox zero leakage, disabled `503` vs enabled `201/200`.
- `test_evidence_verifier.py` & `test_evidence_ci_hardening.py`: Verifier CLI, mocked hosted Storage bucket checks (`verify_hosted_storage_contract`), dry-run cleanup worker, OpenAPI parity, workflow YAML audit, role-specific RLS policy naming & drift refusal, JUnit critical-test & zero-skip gates, backward-compatible idempotency fingerprints.
- `test_evidence_storage_integrity_and_retries.py`: Offline regression coverage for retry quota/duplicate revalidation (all 5 evidence types), active lease blocking (retry/delete/cleanup), stale-worker failure after takeover & cleanup/retry/finalization ownership races (FIX-03), conflict SHA-256 verification (matching, corrupt, oversized, unavailable, missing, `skip_storage_upload=True`), integrity quarantine, ambiguous upload timeout reconciliation, cleanup argument bounds (`batch_size` `1..500`, `ready_retention_seconds` `60..2592000`), abandoned `READY` cleanup & partial-failure recovery (FIX-04), and post-sign sensitivity revocation (E2).

## 3. GitHub Actions CI Verification

`.github/workflows/phase-6-3-evidence.yml` executes two independent jobs:
1. **`postgres-integration`** (`pgvector/pgvector:pg17` port `54331`): Runs Migrations `004`–`011` (`48` columns, `42` exact PK/UQ/FK/CHECK contracts, `13` exact btree/key-order/predicate indexes, `4` ordinary-mode `tgenabled='O'` triggers with revoked client `EXECUTE`), double-reapply & rollback guard tests, `phase_6_3_evidence.sql`, then **independently reported steps** for `test_evidence_integration.py` (14 suites including runtime role isolation & preflight, full lifecycle through reopen, retry quotas, concurrency/lease/delete races, inflight reassignment, citizen/officer deactivation, workflow advancement, stale-worker failure after takeover, integrity quarantine, ambiguous timeout reconciliation, abandoned `READY` cleanup & role change, privacy matrix), `test_evidence_fault_injection.py` (wrong FK target, token-preserving weakened CHECK, swapped index key order, disabled & `ENABLE REPLICA` triggers, `PUBLIC`/`anon`/`authenticated` all-7-privilege leaks), offline unit suites, `verify_evidence --docker` pass 1 & pass 2, JUnit accounting (zero skips + 14 critical test presence), final SQL audit, and `BASELINE B` row-digest preservation.
2. **`storage-integration`** (`supabase/setup-cli@v3` `v2.22.0` isolated local stack): Starts isolated local Supabase Postgres + Kong + Storage API on `127.0.0.1`, verifies loopback-only origins, creates a private bucket, tests real Storage upload/download/SHA-256/anonymous-deny/authenticated-deny/signed-URL-fetch/TTL-expiry/overwrite-409/delete, plus authenticated FastAPI end-to-end evidence lifecycle against real Storage & Postgres.
