# Phase 6.3 — Grievance Evidence Architecture & Lifecycle

## Overview

Phase 6.3 adds private photographic evidence management for citizens and department officers while preserving all existing text-only grievance, assignment, resolution, dispute, reopening, notification, and AI workflows.

## Staged Upload & Storage Consistency Lifecycle

PostgreSQL and Supabase Storage do not share a two-phase atomic transaction. Every upload executes through a three-stage reservation pattern without holding database transactions or row locks during external Storage HTTP calls:

```text
Authenticate (ES256/JWKS + active DB profile)
  │
  ▼
Authorize & Validate (Pillow decode, pixel/dimension cap, EXIF/GPS strip -> WebP full + thumbnail)
  │
  ▼
Stage 1 (Short PG Tx): Lock grievance FOR UPDATE -> verify quotas & idempotency -> INSERT PENDING row + UPLOAD_RESERVED audit -> COMMIT
  │
  ▼
Stage 2 (No DB locks held): Upload opaque image.webp & thumbnail.webp to private Supabase Storage
  │   └─ on failure: compensate partial object delete + mark FAILED + UPLOAD_FAILED audit
  ▼
Stage 3 (Short PG Tx): Re-verify profile active, assignment/ownership & workflow state -> mark READY or LINKED + audit -> COMMIT
      └─ on stale reassignment/closure: mark FAILED + delete orphaned Storage objects -> raise 403
```

## Object Naming & Zero-PII Paths

- Canonical object keys use strictly opaque random paths:
  - `v1/{4-hex-partition}/{attachment-uuid}/image.webp`
  - `v1/{4-hex-partition}/{attachment-uuid}/thumbnail.webp`
- Never includes original filenames, tracking numbers, citizen IDs, emails, Aadhaar numbers, department IDs, or JWTs.
- Overwrites are disabled (`x-upsert: false`). Traversal sequences, backslashes, leading slashes, and query/fragment characters are rejected before any Storage HTTP call.

## Evidence Types & Lifecycle States

| Evidence Type | Uploader | Initial Finalized State | Linked Target | Max Quota |
| --- | --- | --- | --- | --- |
| `CITIZEN_INITIAL` | Owning Citizen (`SUBMITTED`) | `LINKED` | `grievance_id` | 5 |
| `CITIZEN_ADDITIONAL` | Owning Citizen (`ASSIGNED`/`IN_PROGRESS`/`REOPENED`) | `LINKED` | `grievance_id` | 5 per active stage |
| `OFFICER_RESOLUTION` | Assigned `OFFICER` (`IN_PROGRESS`) | `READY` (prepared) -> `LINKED` via `POST /resolve` | `assignment_id` + `resolution_id` | 5 per assignment |
| `CITIZEN_DISPUTE` | Owning Citizen (`RESOLVED`) | `READY` (prepared) -> `LINKED` via `POST /dispute` | `resolution_id` + `feedback_id` + `reopening_id` | 3 per cycle |
| `CITIZEN_REOPEN` | Owning Citizen (`CLOSED`) | `READY` (prepared) -> `LINKED` via `POST /reopen` | `resolution_id` + `reopening_id` | 3 per cycle |

Upload status progression: `PENDING -> READY -> LINKED`, plus recovery/cleanup states `FAILED`, `EXPIRED`, `DELETE_PENDING`, and terminal `DELETED`.

## Security, Privacy & Integrity Guarantees

- **EXIF / GPS Stripping**: Decoded images are orientation-transposed (`exif_transpose`) and re-encoded from raw pixel buffers (`Image.frombytes`) to clean WebP derivatives with `exif=b""`, `icc_profile=None`, `xmp=None`. Note: metadata removal does not redact faces, vehicle plates, or documents visible inside pixels.
- **Integrity Digest Scope**: `source_sha256` hashes the validated uploaded bytes; `content_sha256` and `thumbnail_sha256` hash the normalized stored WebP derivative bytes actually persisted in Storage.
- **Sensitive & Identity-Hiding Grievances**: Effective sensitivity (`grievance.is_sensitive || grievance.identity_hiding || category.sensitive || category.identity_hiding`) blocks staff signed URL generation (`HTTP 403 SENSITIVE_EVIDENCE_RESTRICTED` + `ACCESS_DENIED` audit), masks captions/thumbnails in staff listings, and excludes sensitive cases from AI vision projections.
- **Zero Request/Cleanup Side Tables**: Idempotency (`uploaded_by, idempotency_key`), active SHA-256 deduplication, and Storage object tracking (`storage_object_written`, `thumbnail_object_written`, `pending_expires_at`) live directly on `app.grievance_attachments` so quota locks and cleanup reconciliation remain atomic in a single row lock.
- **Database Triggers & RLS**: Physical `DELETE` on `app.grievance_attachments` and `UPDATE`/`DELETE` on `app.grievance_attachment_audit` are blocked by PostgreSQL triggers (`P0001`). Both tables enforce RLS with zero `PUBLIC`, `anon`, or `authenticated` grants.

## Future AI & HEIC Readiness

- `EvidenceService.list_authorized_ai_evidence(grievance_id)` returns finalized, non-sensitive metadata projections for future computer-vision inspection without auto-resolving grievances or sending images to external AI providers in Phase 6.3.
- HEIC/HEIF remains rejected (`HTTP 415`) in Phase 6.3 and can be added cleanly behind `ALLOWED_IMAGE_MIMES` with `pillow-heif` when needed.
