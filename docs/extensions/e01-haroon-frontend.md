# E01 Frontend Integration Contract — Haroon (`dev/haroon`)

> **Status**: Proposed integration contract for parallel React UI work. Every schema below is backed by Pydantic v2 models in `backend/app/schemas/live_policy.py` and validated examples in `artifacts/contracts/live-policy-v1.json`.

All endpoints sit under `/api/v1`, require `Authorization: Bearer <supabase_access_token>` (unless otherwise noted), and return standard `ApiErrorResponse` envelopes (`200`, `201`, `401`, `403`, `404`, `409`, `422`, `503`).

---

## 1. Active Policy Metadata
- **`GET /api/v1/policies/active`** (any active authenticated user)
- Returns: `{ policy_version, policy_revision, activated_at, category_count, department_count, field_count }`.
- Cache `policy_revision` in client state to detect live policy transitions cleanly.

## 2. Dynamic Intake Schema (Render Form Dynamically)
- **`GET /api/v1/policies/intake-schema?category_id=C001&taluka_name=Nanded`** (authenticated user)
- Returns:
  - `policy_version`, `policy_revision`, `category_id`, `taluka_name`, `department_id`, `department_name`, `sla_days`, `human_review_required`, `requires_citizen_confirmation`
  - `fields`: ordered array of `{ field_id, prompt, type, required, minimum, maximum, options }`
- **UI Rule**: Render strictly by `field.type` — never hardcode `field_id`s:
  - `"text"` -> text input (trimmed non-empty)
  - `"integer"` -> whole-number input (`min=field.minimum`, `max=field.maximum`; send JSON number, never string)
  - `"boolean"` -> Yes/No radio or explicit toggle (send JSON `true`/`false`; `false` is valid!)
  - `"enum"` -> dropdown/radio from `field.options`

## 3. Live Preview & Validation (No Side Effects)
- **`POST /api/v1/policies/evaluate`** (authenticated user)
- Body: `{ "category_id": "C001", "taluka_name": "Nanded", "answers": { ... } }`
- Returns: `department_id`, `department_name`, `sla_days`, `requires_follow_up`, `missing_fields`, `invalid_fields` (`[{ field_id, code, message }]`), `human_review_required`, `requires_citizen_confirmation`.

## 4. Citizen Submission & Offline Replay (`POST /api/v1/grievances`)
- Preserves existing fields and mandatory `Idempotency-Key: <uuid>` header (safe offline replay -> HTTP `200` with `Idempotency-Replayed: true`).
- Optional new request fields:
  - `policy_revision`: opaque revision from `intake-schema`
  - `answers`: JSON object of dynamic answers (optional for V1 backward compatibility)
- Missing or invalid non-urgent dynamic answers either:
  - return structured follow-up metadata on the created/recorded grievance (for urgent/protected cases so urgent review is **never** delayed), or
  - return `422` with structured `missing_fields` / `invalid_fields` details when follow-up draft preservation applies.

## 5. Effective Policy & Follow-Up Answers for an Existing Grievance
- **`GET /api/v1/grievances/{grievance_id}/policy`** (owning citizen OR authorized staff/admin)
  - Citizen response contains: `original_submitted_at`, `original_deadline`, `effective_deadline`, `effective_sla_days`, `department_id`, `department_name`, `policy_version`, `policy_revision`, `required_fields`, `submitted_answers`, `missing_fields`, `invalid_fields`, `requires_follow_up`, `grievance_version`.
  - Never exposes `mock_webhook_id` or internal review reasons to citizens.
- **`PATCH /api/v1/grievances/{grievance_id}/answers`** (owning citizen)
  - Body: `{ "policy_revision": "<opaque>", "expected_version": 3, "answers": { "days_seen": 5 } }`
  - Partial merge: preserves previously valid answers, revalidates against active policy, increments `grievance_version` (`409` on stale `expected_version`).

## 6. Administrator Policy Console (`ADMIN` role only)
All three upload endpoints accept **`multipart/form-data`** (max archive size **5 MiB**, max uncompressed **20 MiB**):

| Form Field | Required | Description |
|---|---|---|
| `archive` | Yes | `.zip` containing either a single version directory (`V2/`, `V3/`, `V4/`) or the four CSVs directly (`department_directory.csv`, `grievance_category_master.csv`, `local_rules.csv`, `fields.csv`). `policy_cases.csv` is ignored if present. |
| `version` | Yes | Target version label (e.g. `V2`, `V3`, `V4`). Selects that folder when uploading the multi-version HackFusion zip. |
| `expected_policy_revision` | Activate only | Must match current active `policy_revision` (`409` if stale). |
| `expected_snapshot_fingerprint` | Activate only | Must match SHA-256 `snapshot_fingerprint` returned by `validate`/`preview` (`409` if altered). |

Endpoints:
1. **`POST /api/v1/admin/policies/validate`** -> `{ valid, requested_version, active_version, snapshot_fingerprint, errors: [{ file, line, identifier, code, message }] }`. Never activates.
2. **`POST /api/v1/admin/policies/preview`** -> `{ current_version, requested_version, valid, snapshot_fingerprint, affected_open_cases, routing_changes, deadline_changes, follow_ups_required, review_changes, errors }`. Never activates.
3. **`POST /api/v1/admin/policies/activate`** -> Atomic activation + open-case reassessment. Returns `200` (`idempotent_replay=true` if identical snapshot already active; `409` on stale revision, fingerprint mismatch, or version conflict; `422` on invalid snapshot).
4. **`GET /api/v1/admin/policies/history`** -> Chronological activation audit trail.
