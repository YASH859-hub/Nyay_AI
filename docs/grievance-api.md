# Phase 5A Grievance API Reference

All Phase 5A routes live under `/api/v1` and require a valid Supabase Auth user access token (`Authorization: Bearer <access_token>`), returning `Cache-Control: no-store, private`.

## Endpoints Overview

| Method | Path | Authorized Caller | Purpose |
| --- | --- | --- | --- |
| `POST` | `/api/v1/grievances` | Active complete `CITIZEN` | Submit a multilingual grievance with `Idempotency-Key` |
| `GET` | `/api/v1/grievances/me` | Active `CITIZEN` | List authenticated citizen's own grievances |
| `GET` | `/api/v1/grievances/{grievance_id}` | Active `CITIZEN` (owner) | Retrieve full owned grievance detail (`404` otherwise) |
| `GET` | `/api/v1/grievances/{grievance_id}/timeline` | Active `CITIZEN` (owner) | Retrieve citizen-visible ordered timeline events |
| `GET` | `/api/v1/grievances/track/{tracking_number}` | Active `CITIZEN` (owner) | Track owned grievance by `NYAY-YYYY-XXXXXXXXXXXX` (`404` otherwise) |
| `GET` | `/api/v1/staff/grievances` | Active `STAFF` (`OFFICER` / `SUPERVISOR`) | Read-only department-scoped grievance queue (sensitive masked) |
| `GET` | `/api/v1/staff/grievances/{grievance_id}` | Active `STAFF` (`OFFICER` / `SUPERVISOR`) | Read-only department-scoped detail (`404` out-of-scope; sensitive masked) |

## Error Envelope & Codes

All errors use the repository envelope `{"error": {"code": "...", "message": "...", "fields": [...]}}` without echoing raw descriptions, tokens, or SQL details.

| HTTP Status | Code | Meaning |
| --- | --- | --- |
| `400` | `INVALID_IDEMPOTENCY_KEY` | Missing, blank, or non-UUID `Idempotency-Key` header |
| `401` | `AUTHENTICATION_REQUIRED` | Missing, malformed, invalid, or expired Bearer JWT |
| `403` | `AUTHORIZATION_DENIED` | Inactive profile, wrong platform role, missing membership, or unauthorized department filter |
| `404` | `GRIEVANCE_NOT_FOUND` | Grievance does not exist or belongs to another citizen / department |
| `409` | `PROFILE_INCOMPLETE` | Citizen must complete missing fields (`fields` lists missing field names only) before submitting |
| `409` | `IDEMPOTENCY_CONFLICT` | Same `Idempotency-Key` reused by the same citizen with a different normalized request |
| `422` | `INVALID_CATEGORY` / `INVALID_TALUKA` / `VALIDATION_ERROR` | Unknown category/taluka, unsupported department jurisdiction, or invalid input payload |
| `503` | `GRIEVANCE_SUBMISSION_UNAVAILABLE` / `SERVICE_UNAVAILABLE` | Database, auth, or routing dependency unavailable |
