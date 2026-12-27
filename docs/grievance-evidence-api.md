# Phase 6.3 — Grievance Evidence API Contract

All endpoints require Bearer JWT authentication (`Authorization: Bearer <token>`), return `Cache-Control: private, no-store`, and never expose private object keys, Storage buckets, or credentials. Text-only `POST /api/v1/grievances` (JSON) remains unchanged.

## Endpoints Summary

| Method | Path | Caller Scope | Purpose | Idempotency |
| --- | --- | --- | --- | --- |
| `POST` | `/api/v1/grievances/{grievance_id}/attachments` | Owning active `CITIZEN` | Multipart image upload (`CITIZEN_INITIAL`, `CITIZEN_ADDITIONAL`, `CITIZEN_DISPUTE`, `CITIZEN_REOPEN`) | Required `Idempotency-Key: <uuid>` |
| `POST` | `/api/v1/staff/grievances/{grievance_id}/resolution-evidence` | Assigned active `OFFICER` (`IN_PROGRESS`) | Prepare `OFFICER_RESOLUTION` (`READY`), requires `expected_version` | Required `Idempotency-Key: <uuid>` |
| `GET` | `/api/v1/grievances/{grievance_id}/attachments` | Owning citizen, assigned officer, or dept supervisor | Paginated metadata list (`evidence_type`, `resolution_id` filters) | N/A |
| `GET` | `/api/v1/attachments/{attachment_id}/access` | Authorized reader (`variant=thumbnail\|full`) | Fresh authz + privacy check + short-lived signed URL (`120s` TTL) | N/A |
| `DELETE` | `/api/v1/attachments/{attachment_id}` | Uploader (`PENDING`/`FAILED`/`EXPIRED`/`READY`, or `CITIZEN_INITIAL` while `SUBMITTED` & unlocked) | Soft-delete + private Storage object removal | N/A |
| `GET` | `/api/v1/grievances/{grievance_id}/evidence-comparison` | Authorized reader | Grouped `original_evidence`, `additional_evidence`, and per-cycle `resolution_cycles` | N/A |

## Workflow Integration Fields (Optional)

- `POST /api/v1/staff/grievances/{grievance_id}/resolve`: optional `resolution_attachment_ids: UUID[]` (max 5, links `READY` `OFFICER_RESOLUTION` attachments atomically in the resolution transaction).
- `POST /api/v1/grievances/{grievance_id}/dispute`: optional `dispute_attachment_ids: UUID[]` (max 3, links `READY` `CITIZEN_DISPUTE` attachments atomically).
- `POST /api/v1/grievances/{grievance_id}/reopen`: optional `reopen_attachment_ids: UUID[]` (max 3, links `READY` `CITIZEN_REOPEN` attachments atomically).

## Error Codes

| Condition | HTTP | Error Code |
| --- | --- | --- |
| Missing/invalid token | 401 | `AUTHENTICATION_REQUIRED` |
| Forbidden role / locked evidence | 403 | `EVIDENCE_ACTION_FORBIDDEN` |
| Sensitive grievance staff restriction | 403 | `SENSITIVE_EVIDENCE_RESTRICTED` / `SENSITIVE_WORKFLOW_RESTRICTED` |
| Out-of-scope or missing resource | 404 | `GRIEVANCE_NOT_FOUND` / `ATTACHMENT_NOT_FOUND` |
| Duplicate key conflict / active lease / quota / duplicate image / version | 409 | `IDEMPOTENCY_CONFLICT` / `EVIDENCE_QUOTA_EXCEEDED` / `DUPLICATE_EVIDENCE` / `GRIEVANCE_VERSION_CONFLICT` |
| File > 5 MiB (enforced at ingress `Content-Length` + bounded stream read) | 413 | `EVIDENCE_UPLOAD_TOO_LARGE` |
| SVG/GIF/HEIC/PDF/EXE/HTML/animated | 415 | `UNSUPPORTED_IMAGE_FORMAT` |
| Corrupt, empty, oversized dimensions/pixels, bad association/caption | 422 | `INVALID_EVIDENCE_IMAGE` / `INVALID_EVIDENCE_ASSOCIATION` |
| Feature disabled or Storage outage | 503 | `EVIDENCE_FEATURE_DISABLED` / `EVIDENCE_STORAGE_UNAVAILABLE` |
