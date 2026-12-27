# Phase 6.3 — Evidence Configuration Reference

All existing environment files (`backend/.env`, `backend/.env.example`, `frontend/.env*`) are preserved untouched. Set these variables in `backend/.env` only when activating private Storage in a staging or production deployment.

## Backend Evidence Settings

```ini
# Feature gate (default false preserves all text-only offline tests and startup)
EVIDENCE_ENABLED=false

# Storage provider & private bucket
EVIDENCE_STORAGE_PROVIDER=supabase
EVIDENCE_STORAGE_BUCKET=grievance-evidence

# Reuses existing Supabase settings (never expose SUPABASE_SECRET_KEY to frontend!)
# Supports either legacy JWT service_role keys or modern opaque sb_secret_... keys
# SUPABASE_URL=https://<project-ref>.supabase.co
# SUPABASE_SECRET_KEY=<server-only-secret>

# Image & dimension limits
EVIDENCE_MAX_FILE_BYTES=5242880
EVIDENCE_MAX_PIXELS=20000000
EVIDENCE_MAX_DIMENSION=8192

# Per-stage attachment quotas
EVIDENCE_MAX_CITIZEN_IMAGES=5
EVIDENCE_MAX_ADDITIONAL_IMAGES=5
EVIDENCE_MAX_RESOLUTION_IMAGES=5
EVIDENCE_MAX_DISPUTE_IMAGES=3
EVIDENCE_MAX_REOPEN_IMAGES=3

# Derivative normalization & TTLs
EVIDENCE_NORMALIZED_MAX_EDGE=2560
EVIDENCE_THUMBNAIL_MAX_EDGE=480
EVIDENCE_SIGNED_URL_TTL_SECONDS=120
EVIDENCE_PENDING_TTL_SECONDS=1800
EVIDENCE_PROCESSING_LEASE_SECONDS=120
EVIDENCE_READY_RETENTION_SECONDS=86400

# Storage HTTP timeouts & cleanup worker batching
EVIDENCE_STORAGE_CONNECT_TIMEOUT_SECONDS=5
EVIDENCE_STORAGE_READ_TIMEOUT_SECONDS=20
EVIDENCE_CLEANUP_BATCH_SIZE=50
```

## Reverse-Proxy / Ingress Body Size Limit

FastAPI enforces `Content-Length` pre-checks and bounded streaming reads (`evidence_max_file_bytes + 65536` header ceiling), and deployments should also configure an equivalent reverse-proxy/ingress body limit (e.g., `6 MiB`) to shed oversized multipart bodies before reaching the application worker.

## Credential Handling & Secret Notes

- `SUPABASE_SECRET_KEY`: Server-side only (`SecretStr`). Never add `VITE_*` prefixes or return in OpenAPI/API responses.
- Both opaque `sb_secret_...` keys (sent strictly via `apikey` header) and compact 3-part JWS/JWT `service_role` keys (sent via `apikey` + `Authorization: Bearer`) are supported by `build_supabase_service_headers`.
- If `EVIDENCE_ENABLED=true` while `SUPABASE_URL` or `SUPABASE_SECRET_KEY` is missing, FastAPI fails closed with HTTP `503 EVIDENCE_STORAGE_UNAVAILABLE` rather than falling back to public buckets or unauthenticated access.
