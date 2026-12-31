# Citizen Profile Management (Phase 4C)

## Overview

Phase 4C exposes citizen self-service profile endpoints while keeping account creation, role elevation, and department assignments strictly backend/database controlled.

- `GET /api/v1/profiles/me` — Active `CITIZEN` only (read-only transaction)
- `PATCH /api/v1/profiles/me` — Active `CITIZEN` only (controlled writable transaction)

Missing profiles are never auto-created by FastAPI (preserving the Phase 4B fail-closed `403` contract; registration uses the Phase 4A `auth.users` trigger `provision_app_profile_after_auth_user`).

## Contracts

### `GET /api/v1/profiles/me`
Returns `CitizenProfileResponse` (`Cache-Control: no-store, private`, `Pragma: no-cache`, `Vary: Authorization`):

```json
{
  "user_id": "00000000-0000-4000-8000-000000000001",
  "display_name": null,
  "preferred_language": "mr",
  "taluka_name": null,
  "profile_complete": false,
  "missing_fields": ["display_name", "taluka_name"]
}
```

### `PATCH /api/v1/profiles/me`
Supports partial updates on an explicit server-side allowlist:
- `display_name`: Trimmed string (`2` to `120` chars after trimming); Unicode (Marathi/Hindi/English), spaces, apostrophes, and hyphens supported; blank, explicit `null`, and control characters rejected (`422`).
- `preferred_language`: `"mr"` (default), `"hi"`, or `"en"`; explicit `null` or other values rejected (`422`).
- `taluka_name`: Trimmed case-insensitive lookup against `app.talukas.name`, persisted as canonical database spelling; unknown, blank, ambiguous, or `null` rejected (`422`).

Empty `{}` bodies and unknown/prohibited fields (`platform_role`, `user_id`, `id`, `is_active`, `department_memberships`, etc.) are rejected cleanly (`422`) with zero database writes.

## Profile Completeness & Future Phase 5 Use

`profile_complete` and `missing_fields` (deterministic order: `display_name`, `preferred_language`, `taluka_name`) are computed dynamically without a persistent database column. Staff and `ADMIN` accounts skip citizen profile completion. In Phase 5, grievance submission workflows can check citizen profile completeness before filing complaints.

## Transaction & Permission Model

- `GET /api/v1/profiles/me` reuses `get_reference_db` (`SET TRANSACTION READ ONLY`).
- `PATCH /api/v1/profiles/me` verifies JWT + active `CITIZEN` role and validates the JSON body **before** acquiring `get_writable_db`.
- Inside `ProfileRepository.update_citizen_profile`, the profile row is locked (`SELECT ... FOR UPDATE`), re-verified (`platform_role = 'CITIZEN'` and `is_active = true`), diffed (no-op if unchanged so `updated_at` is not needlessly bumped), and updated via conditional atomic `UPDATE ... WHERE id = :user_id AND platform_role = 'CITIZEN' AND is_active = true RETURNING`.
- Backend PostgreSQL role requires `SELECT`, `UPDATE (display_name, preferred_language, taluka_name)` on `app.profiles` and `SELECT` on `app.talukas` (while `anon` and `authenticated` retain zero privileges under RLS).

## Local, Swagger, and Hosted Verification

- **Offline verifier**: `uv run python -m scripts.verify_profiles --offline`
- **Docker verifier**: `uv run python -m scripts.verify_profiles --docker`
- **Read-only hosted check**: `$env:RUN_HOSTED_PROFILE_VERIFICATION = "true"; uv run python -m scripts.verify_profiles --hosted` or run `scripts/sql/verification/phase_4c_profiles.sql` in Supabase SQL Editor.
- **Swagger (`/docs`)**: Authorize with `HTTPBearer` (`Bearer <citizen_access_token>`), call `GET /api/v1/profiles/me`, test partial `PATCH /api/v1/profiles/me`, and confirm `422` on prohibited fields.
