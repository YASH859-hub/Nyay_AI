# Extension 05 — Frontend Integration Contract (Haroon)

> **Scope:** Silent Citizens and Poor Connectivity — Offline Submission Replay, Citizen Follow-Ups, Multilingual Prompts, and Staff Human-Intervention Queue.  
> **Authentication:** All endpoints require `Authorization: Bearer <Supabase JWT>`.

---

## 1. Connectivity-Resilient Submission Replay

Reuse the existing idempotent submission endpoint:

- `POST /api/v1/grievances`
- **Required Header:** `Idempotency-Key: <UUIDv4>` (generated once per draft on device before first submit attempt and persisted in IndexedDB until the server confirms receipt).
- **Behavior:**
  - First successful commit → `HTTP 201 Created` (`id`, `tracking_number`).
  - Retry after lost network response / reconnect / multi-tab retry with the same `Idempotency-Key` and identical payload → `HTTP 200 OK` with header `Idempotency-Replayed: true` and the **exact same** `id` and `tracking_number` (even if live policy upgraded from V2 → V3 in between!).
  - Reusing the same `Idempotency-Key` with a modified payload → `HTTP 409 Conflict` (`IDEMPOTENCY_CONFLICT`).

---

## 2. Citizen Follow-Up Endpoints

### `GET /api/v1/followups/me`
Query parameters: `page` (default `1`), `page_size` (default `20`, max `100`), `active_only` (`true|false`).

### `GET /api/v1/grievances/{grievance_id}/followups`
Query parameters: `page`, `page_size`, `active_only`. Returns `404` if the grievance is not owned by the caller.

**Example Response (`200 OK`):**
```json
{
  "items": [
    {
      "followup_id": "3c7b4a20-2c7d-4e92-8b3d-9f4c12345678",
      "grievance_id": "9f1d2e3a-4b5c-6d7e-8f90-1234567890ab",
      "tracking_number": "NYAY-2026-000123456789",
      "followup_type": "MISSING_INFORMATION",
      "status": "AWAITING_RESPONSE",
      "requires_action": true,
      "requested_fields": ["landmark"],
      "reminder_count": 1,
      "next_reminder_at": "2026-12-31T12:00:00Z",
      "human_review_required": false,
      "preferred_language": "mr",
      "message": "अधिकाऱ्यांना समस्या असलेली जागा शोधता यावी यासाठी कृपया जवळची ओळखण्यासारखी खूण सांगा.",
      "action": "PROVIDE_INFORMATION",
      "original_requested_at": "2026-12-30T12:00:00Z",
      "responded_at": null,
      "completed_at": null
    }
  ],
  "page": 1,
  "page_size": 20,
  "total_items": 1,
  "total_pages": 1,
  "has_next": false,
  "has_previous": false,
  "action_required_count": 1
}
```

### Action Codes & Existing Endpoints to Complete Them
| `action` | Target Endpoint |
| :--- | :--- |
| `PROVIDE_INFORMATION` | `PATCH /api/v1/grievances/{grievance_id}/answers` |
| `UPLOAD_EVIDENCE` | `POST /api/v1/grievances/{grievance_id}/evidence` |
| `CONFIRM_RESOLUTION` / `DISPUTE_RESOLUTION` | `POST /api/v1/grievances/{grievance_id}/feedback` |
| `VIEW_STATUS` | `GET /api/v1/grievances/{grievance_id}` |

### Localized Examples (`mr`, `hi`, `en`)
- **Marathi (`mr`):** `अधिकाऱ्यांना समस्या असलेली जागा शोधता यावी यासाठी कृपया जवळची ओळखण्यासारखी खूण सांगा.` / `तुमची समस्या सोडवण्यात आली आहे का? कृपया होय किंवा नाही असे उत्तर द्या.`
- **Hindi (`hi`):** `अधिकारी समस्या वाली जगह ढूंढ सकें, इसलिए कृपया आसपास की कोई पहचान बताएं।` / `क्या आपकी समस्या हल हो गई है? कृपया हां या नहीं में उत्तर दें।`
- **English (`en`):** `Please tell us the nearest landmark so the officer can locate the problem.` / `Has your problem been resolved? Please reply Yes to confirm or No to dispute.`

---

## 3. Staff Follow-Up & Human-Intervention Endpoints

All staff endpoints require `STAFF` role with `OFFICER` or `SUPERVISOR` membership in the target department:
- `GET /api/v1/staff/followups` (filters: `department_id`, `awaiting_only`, `reminder_overdue`, `human_review_only`, `critical_only`, `followup_type`, `page`, `page_size`)
- `GET /api/v1/staff/followups/summary` (optional `department_id`) → `{ awaiting_response_count, reminder_overdue_count, human_review_required_count, critical_active_count, unacknowledged_intervention_count }`
- `GET /api/v1/staff/followups/{followup_id}` → full follow-up + redacted audit `events`
- `POST /api/v1/staff/grievances/{grievance_id}/followups` → create a follow-up request on an open grievance (`409` if closed)
- `POST /api/v1/staff/followups/{followup_id}/acknowledge` → accept human-intervention responsibility (`grievance_auto_closed` is always `false`)
