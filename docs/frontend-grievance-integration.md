# Frontend, AI & Voice Integration Handoff (Phase 5A)

## 1. Haroon — Frontend Integration Contract

### Headers & CORS
- Send Supabase access token on all grievance endpoints: `Authorization: Bearer <access_token>`.
- `POST /api/v1/grievances` requires header `Idempotency-Key: <uuid-v4>`.
  - Generate one `crypto.randomUUID()` per user submission attempt; **reuse the exact same key** on network retries/double-clicks; generate a **new key** for a new grievance.
  - `Access-Control-Allow-Headers` explicitly permits `Content-Type, Authorization, Idempotency-Key`.
- Never embed Supabase service-role keys or database URLs in frontend code; never query `app.grievances` directly via PostgREST.

### TypeScript Interfaces

```ts
export type PreferredLanguage = "mr" | "hi" | "en";
export type GrievanceStatus = "SUBMITTED" | "ASSIGNED" | "IN_PROGRESS" | "RESOLVED" | "CLOSED" | "REOPENED";
export type GrievancePriority = "LOW" | "MEDIUM" | "HIGH" | "CRITICAL";

export interface GrievanceCreatePayload {
  title: string;                 // 5..200 chars (trimmed), single-line UTF-8 (Marathi/Hindi/English)
  description: string;           // 10..5000 chars (trimmed), multiline allowed
  category_id: string;           // From GET /api/v1/categories
  taluka_name: string;           // From GET /api/v1/talukas
  original_language: PreferredLanguage;
  location_description?: string | null; // Optional, <= 500 chars
}

export interface GrievanceReceipt {
  grievance_id: string;
  tracking_number: string;       // NYAY-YYYY-XXXXXXXXXXXX
  category_id: string;
  category: string;
  subcategory: string;
  department_id: string;
  department_name: string;
  taluka_name: string;
  original_language: PreferredLanguage;
  status: GrievanceStatus;
  priority: GrievancePriority;
  submitted_at: string;
  sla_days: number;
  sla_due_at: string;
  is_overdue: boolean;
  remaining_seconds: number;
  is_sensitive: boolean;
  identity_hiding: boolean;
  auto_resolution_allowed: boolean;
  submission_channel: "WEB";
}

export interface StaffGrievanceQueueItem {
  grievance_id: string;
  tracking_number: string;
  title: string | null;          // null when content_redacted === true
  content_redacted: boolean;
  category_id: string;
  category: string;
  subcategory: string;
  department_id: string;
  department_name: string;
  taluka_name: string;
  original_language: PreferredLanguage;
  status: GrievanceStatus;
  priority: GrievancePriority;
  submitted_at: string;
  sla_days: number;
  sla_due_at: string;
  is_overdue: boolean;
  remaining_seconds: number;
  is_sensitive: boolean;
  identity_hiding: boolean;
}
```

### UI Flow Checklist
- **Profile Gate**: On `409` with `error.code === "PROFILE_INCOMPLETE"`, redirect the citizen to the Profile Completion screen using `error.fields` (`display_name`, `preferred_language`, `taluka_name`) and retry after `PATCH /api/v1/profiles/me`.
- **Submission Receipt**: HTTP `201` (created) or `200` with `Idempotency-Replayed: true` both return `GrievanceReceipt`.
- **Expired Session (`401`)**: Refresh Supabase session via `supabase.auth.refreshSession()` or redirect to login.
- **Staff Queue (`OFFICER` / `SUPERVISOR`)**: Render a redacted badge (`"Protected Sensitive Grievance"`) whenever `content_redacted === true` (`title`/`description`/`location_description` are `null`).

## 2. Deven — AI & Retrieval Boundary

- Phase 5A operates deterministically with zero external AI calls and zero writes to `app.grievance_history_embeddings`.
- Future AI triage/retrieval may supply advisory category suggestions, confidence, or historical citations, while the backend retains authoritative validation of category, department routing, SLA, sensitive flags, and submission.
- Sensitive/identity-hidden grievances (`is_sensitive || identity_hiding`) must never be sent to external embedding providers or ordinary public retrieval datasets.

## 3. Raj — Voice & Multilingual Boundary

- Phase 5A preserves UTF-8 Marathi (`mr`), Hindi (`hi`), and English (`en`) citizen inputs verbatim without silent translation.
- Future Sarvam voice-to-text transcripts must populate a citizen-editable draft that requires explicit citizen review and submission (`WEB`), never trusting an unverified client `VOICE` provenance label.
