# Frontend Evidence Integration Guide (Handoff for Haroon)

Keep `POST /api/v1/grievances` as `application/json`. Upload images individually **after** grievance creation returns `grievance_id`. Never configure or expose `SUPABASE_SECRET_KEY` or Storage bucket credentials in Vite/browser code.

## 1. Citizen Registration Flow (Camera / Gallery + Multi-Image)

1. Citizen selects or captures images (`<input type="file" accept="image/jpeg,image/png,image/webp" capture="environment" multiple />`).
2. Validate client-side (`size <= 5 * 1024 * 1024`, total `<= 5`, `type` in `image/jpeg | image/png | image/webp`) and create local previews (`URL.createObjectURL(file)` — remember `URL.revokeObjectURL` on unmount/removal).
3. Submit grievance JSON -> receive `{ grievance_id, version, ... }`.
4. Upload each selected photo individually with a per-file UUID `Idempotency-Key` (reused on retry!) and `AbortController` support for cancellation. Do **not** set `Content-Type` manually; let the browser set the `multipart/form-data` boundary.

```ts
export async function uploadCitizenEvidence(
  apiBase: string,
  accessToken: string,
  grievanceId: string,
  file: File,
  requestId: string, // Reuse exact same UUID v4 when retrying this photo
  caption?: string,
  signal?: AbortSignal,
) {
  const formData = new FormData();
  formData.append("file", file);
  if (caption?.trim()) {
    formData.append("caption", caption.trim());
  }

  const response = await fetch(
    `${apiBase}/api/v1/grievances/${grievanceId}/attachments`,
    {
      method: "POST",
      headers: {
        Authorization: `Bearer ${accessToken}`,
        "Idempotency-Key": requestId,
      },
      body: formData,
      signal,
    },
  );
  if (!response.ok) throw await response.json();
  return response.json();
}
```

### Handling Partial Failures Safely

- If 2 of 3 images succeed and #3 fails (`network` / `503`), **do not** resubmit `POST /api/v1/grievances`.
- Show status badges per file (`uploaded`, `retrying`, `failed`) and keep the failed item's original `requestId` so clicking **Retry** hits idempotency cleanly without duplicating the grievance or earlier images.

## 2. Officer Resolution Evidence Flow

1. Upload photos while grievance is `IN_PROGRESS`:
   - `POST /api/v1/staff/grievances/{grievance_id}/resolution-evidence` with `FormData`: `file`, `expected_version`, optional `caption`, and `Idempotency-Key`.
   - Collect returned `attachment_id`s (`upload_status: "READY"`).
2. Submit resolution JSON (`POST /api/v1/staff/grievances/{grievance_id}/resolve`):
   ```json
   {
     "expected_version": 4,
     "public_resolution_summary": "The damaged road has been repaired and inspected.",
     "internal_resolution_notes": "Inspection completed.",
     "resolution_attachment_ids": ["uuid-1", "uuid-2"]
   }
   ```

## 3. Citizen Comparison, Dispute & Reopening Evidence

- **Before-and-After Comparison**: `GET /api/v1/grievances/{grievance_id}/evidence-comparison` returns `original_evidence`, `additional_evidence`, and ordered `resolution_cycles[]` (`resolution_evidence`, `dispute_evidence`, `reopening_evidence`).
- **Dispute / Reopen**: Upload prepared citizen dispute photos (`CITIZEN_DISPUTE`, max 3, while `RESOLVED`) or reopen photos (`CITIZEN_REOPEN`, max 3, while `CLOSED`) via `POST /api/v1/grievances/{grievance_id}/attachments`, then pass their IDs in `dispute_attachment_ids` (`POST /dispute`) or `reopen_attachment_ids` (`POST /reopen`).

## 4. Thumbnails, Signed URL Refresh & Multilingual Errors

- Render thumbnails by requesting `GET /api/v1/attachments/{attachment_id}/access?variant=thumbnail` (`expires_in_seconds: 120`). Request `variant=full` only when opening the full-screen lightbox.
- If an `<img>` fails (`onError`) after >120s idle time, automatically call `/access` once more to refresh the short-lived signed URL.
- Note: if an upload retry runs while the previous attempt's lease is still active (e.g., double-click or immediate retry during a slow network write), the backend returns `409 IDEMPOTENCY_CONFLICT` — wait briefly and retry with the exact same `Idempotency-Key`.
- If a grievance transitions to sensitive or an actor loses access concurrently while signing, `/access` blocks URL release (`403`/`404`). Already-issued URLs expire strictly within `120s`.
- When `restricted_by_privacy: true` / `access_allowed: false` on a sensitive grievance for staff, hide thumbnails/previews cleanly and display localized notice ("Restricted by sensitive grievance privacy policy").

| HTTP / Code | English | Marathi | Hindi |
| --- | --- | --- | --- |
| `413` / `EVIDENCE_UPLOAD_TOO_LARGE` | Image must be 5 MB or smaller. | फोटो ५ MB पेक्षा मोठा नसावा. | फ़ोटो का आकार 5 MB से अधिक नहीं होना चाहिए। |
| `415` / `UNSUPPORTED_IMAGE_FORMAT` | Only JPG, PNG, or WEBP photos are supported. | फक्त JPG, PNG किंवा WEBP फोटो स्वीकारले जातात. | केवल JPG, PNG या WEBP फ़ोटो ही स्वीकार्य हैं। |
| `409` / `EVIDENCE_QUOTA_EXCEEDED` | Maximum photo limit reached for this stage. | या टप्प्यासाठी कमाल फोटो मर्यादा पूर्ण झाली आहे. | इस चरण के लिए अधिकतम फ़ोटो सीमा पूरी हो चुकी है। |
| `503` / `EVIDENCE_STORAGE_UNAVAILABLE` | Upload interrupted. Tap Retry to safely continue. | अपलोड तात्पुरते थांबले आहे. पुन्हा प्रयत्न करा. | अपलोड बाधित हुआ है। सुरक्षित रूप से पुनः प्रयास करें। |
