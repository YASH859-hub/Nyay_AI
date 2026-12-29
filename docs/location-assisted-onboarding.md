# Nyay Saathi — Phase 6.6 Location-Assisted Citizen Onboarding & Location Resolution

## 1. Purpose and Architecture

Phase 6.6 adds a reusable, privacy-hardened reverse-geocoding and administrative validation backend (`POST /api/v1/location/resolve`) supporting citizen onboarding, profile completion, and future grievance location assistance.

```text
Browser Geolocation API (optional)
  -> POST /api/v1/location/resolve (Bearer Supabase JWT, active CITIZEN)
  -> require_citizen_released (short read-only DB session closed before HTTP I/O)
  -> Load canonical Nanded talukas from app.talukas (short read-only DB session closed)
  -> Per-user & provider-wide rate limiter (in-memory sliding window)
  -> Accuracy threshold guard (LOCATION_MAX_ACCURACY_METERS)
  -> ReverseGeocodingProvider (Disabled / NominatimCompatible / future GIS boundary)
  -> Deterministic Nanded district & app.talukas validator
  -> Editable suggestion response (requires_confirmation=true, manual_entry_allowed=true)
  -> Citizen explicitly confirms or edits -> PATCH /api/v1/profiles/me
```

GPS permission is strictly optional. A citizen can always select their taluka manually via `GET /api/v1/talukas` and `PATCH /api/v1/profiles/me` even when GPS is denied or the location service is disabled/unavailable.

---

## 2. Authentication Requirements

- Requires `Authorization: Bearer <supabase_access_token>` verified via existing Supabase JWKS/ES256 verifier.
- Requires an **active** `CITIZEN` account (`require_citizen_released`).
- **Incomplete citizen profiles are permitted** (`profile_complete=false` is expected during onboarding).
- Rejects:
  - Missing, malformed, or expired JWT → `401 AUTHENTICATION_REQUIRED`
  - Inactive citizen accounts → `403 AUTHORIZATION_DENIED`
  - Staff (`OFFICER`, `SUPERVISOR`) and `ADMIN` accounts → `403 AUTHORIZATION_DENIED`
- Never accepts caller IDs, roles, or department overrides in request bodies (`extra="forbid"`).
- No external geocoding call is ever executed before authentication and authorization succeed.

---

## 3. Environment Configuration (Manual — Do Not Commit Secrets)

Add these variables manually to your local/deployment environment when ready to enable reverse geocoding:

| Variable | Default | Description |
|---|---|---|
| `LOCATION_ENABLED` | `false` | Master feature flag. Keep `false` until an approved provider is configured. |
| `LOCATION_PROVIDER` | `disabled` | `disabled` or `nominatim` (Nominatim-compatible `/reverse` JSONv2 API). |
| `LOCATION_GEOCODING_BASE_URL` | *(unset)* | Trusted provider base URL (HTTPS required for non-local hosts and all `production` deployments; loopback `http://127.0.0.1:...` allowed in development only). |
| `LOCATION_GEOCODING_API_KEY` | *(unset)* | Optional provider API key (`SecretStr`, omitted from `repr`/`str`, sent via `X-API-Key` header). |
| `LOCATION_GEOCODING_USER_AGENT` | *(unset)* | Required for `nominatim` provider (e.g., `NyaySaathi/1.0 (+https://nyaysaathi.example.gov.in; contact@nyaysaathi.example.gov.in)`). Single-line, 1–200 chars. |
| `LOCATION_TIMEOUT_SECONDS` | `5.0` | Bounded HTTP read timeout (`(0, 15]`). Connect timeout capped at `min(timeout, 3.0)`. |
| `LOCATION_MAX_ACCURACY_METERS` | `1000.0` | Configurable accuracy heuristic (`(0, 50000]`). Requests above this return `LOW_ACCURACY` without calling the external provider. |
| `LOCATION_RATE_LIMIT_PER_MINUTE` | `10` | Per-authenticated-user sliding 60s request cap (`[1, 120]`). |
| `LOCATION_PROVIDER_RATE_LIMIT_PER_SECOND` | `1.0` | Provider-wide request throttle (`(0, 100]`, default 1 req/s). |
| `LOCATION_MAX_RESPONSE_BYTES` | `65536` | Hard cap on reverse-geocoding response body (`[1024, 524288]`). |

---

## 4. Provider Setup & Local Development

- By default, `LOCATION_ENABLED=false` and `LOCATION_PROVIDER=disabled`. Startup, authentication, profile updates, grievances, and AI orchestration all work with zero location credentials.
- For local testing with a self-hosted Nominatim container or local mock server:
  ```env
  LOCATION_ENABLED=true
  LOCATION_PROVIDER=nominatim
  LOCATION_GEOCODING_BASE_URL=http://127.0.0.1:8088
  LOCATION_GEOCODING_USER_AGENT=NyaySaathi-LocalDev/1.0 (dev-team@example.invalid)
  ```
- **Never** set the public OpenStreetMap Nominatim endpoint as an automatic production default. If used strictly for limited non-production development with synthetic coordinates, you must configure it explicitly, supply a valid identifying `User-Agent`, adhere to OSM Nominatim's 1 req/s usage policy and attribution requirements (`© OpenStreetMap contributors`), and never send real citizen coordinates without an explicit privacy/legal basis.

---

## 5. Approved Provider Selection Considerations

- **Self-hosted Nominatim (India / Maharashtra extract)** or **local authoritative boundary shapefile / PostGIS point-in-polygon** keeps citizen coordinates entirely inside government/project infrastructure (strongest privacy posture).
- **Approved commercial geocoding APIs** (e.g., Google Maps Geocoding, MapmyIndia / Mappls, HERE, Azure Maps) require an explicit data processing agreement, HTTPS transport, API key stored in `SecretStr`, user disclosure, and compliance with the provider's attribution/caching terms.

---

## 6. Request & Response Examples

### Request (`POST /api/v1/location/resolve`)
```json
{
  "latitude": 19.1383,
  "longitude": 77.3210,
  "accuracy_meters": 35,
  "locale": "mr",
  "purpose": "onboarding"
}
```
Validation rules:
- `latitude`: required finite JSON number (`-90` to `90`); rejects booleans, strings, `NaN`, `Infinity`.
- `longitude`: required finite JSON number (`-180` to `180`); rejects booleans, strings, `NaN`, `Infinity`.
- `accuracy_meters`: optional strictly positive finite JSON number (`(0, 100000]`).
- `locale`: optional `"mr" | "hi" | "en"` (defaults to the citizen's stored `preferred_language`).
- `purpose`: optional foreground workflow context (`"onboarding" | "profile_edit" | "grievance_intake" | "voice_intake" | "clarification" | "incident_matching"`). Strictly allowlisted and never persisted.
- `extra="forbid"`: rejects unknown keys (`user_id`, `role`, `provider_url`, `permission_state`, `background_tracking`, etc.).

### Successful Matched Response (`200 OK`)
Headers include `Cache-Control: no-store, private`, `Pragma: no-cache`, `Vary: Authorization`.
```json
{
  "resolution_status": "MATCHED",
  "location": {
    "country_code": "IN",
    "state": "Maharashtra",
    "district": "Nanded",
    "taluka_name": "Nanded",
    "locality": "Vishnupuri",
    "postal_code": "431606"
  },
  "supported_district": true,
  "taluka_valid": true,
  "requires_confirmation": true,
  "manual_entry_allowed": true,
  "reason_code": null
}
```

### Low Accuracy Response (`200 OK`, zero external call)
```json
{
  "resolution_status": "LOW_ACCURACY",
  "location": {
    "country_code": null,
    "state": null,
    "district": null,
    "taluka_name": null,
    "locality": null,
    "postal_code": null
  },
  "supported_district": null,
  "taluka_valid": false,
  "requires_confirmation": true,
  "manual_entry_allowed": true,
  "reason_code": "LOCATION_ACCURACY_LOW"
}
```

### Error Envelopes
| HTTP | Error Code | When |
|---|---|---|
| `401` | `AUTHENTICATION_REQUIRED` | Missing, invalid, or expired Supabase Bearer token |
| `403` | `AUTHORIZATION_DENIED` | Inactive citizen, officer, supervisor, or admin caller |
| `422` | `VALIDATION_ERROR` | Invalid coordinates, booleans, NaN/Infinity, extra fields, unsupported locale |
| `429` | `LOCATION_RATE_LIMITED` | Per-user or provider-wide limit exceeded (includes `Retry-After` header) |
| `503` | `LOCATION_SERVICE_DISABLED` | `LOCATION_ENABLED=false` or `LOCATION_PROVIDER=disabled` |
| `503` | `LOCATION_SERVICE_UNAVAILABLE` | Provider misconfigured, unreachable, timed out, redirected, or malformed response |

---

## 7. Exact TypeScript Types (Frontend Handoff for Haroon)

```ts
export type PreferredLanguage = "mr" | "hi" | "en";

export type LocationResolutionStatus =
  | "MATCHED"
  | "PARTIAL"
  | "AMBIGUOUS"
  | "OUTSIDE_SERVICE_AREA"
  | "LOW_ACCURACY"
  | "UNRESOLVED";

export type LocationReasonCode =
  | "TALUKA_NOT_IDENTIFIED"
  | "TALUKA_NOT_SUPPORTED"
  | "AMBIGUOUS_TALUKA"
  | "OUTSIDE_NANDED_DISTRICT"
  | "ADMINISTRATIVE_AREA_UNVERIFIED"
  | "LOCATION_ACCURACY_LOW";

export type LocationResolutionPurpose =
  | "onboarding"
  | "profile_edit"
  | "grievance_intake"
  | "voice_intake"
  | "clarification"
  | "incident_matching";

export type BrowserLocationPermissionState =
  | "granted"
  | "prompt"
  | "denied"
  | "unsupported"
  | "position_unavailable"
  | "timeout";

export interface LocationResolveRequest {
  latitude: number;
  longitude: number;
  accuracy_meters?: number | null;
  locale?: PreferredLanguage | null;
  purpose?: LocationResolutionPurpose | null;
}

export interface ResolvedAdministrativeLocation {
  country_code: string | null;
  state: string | null;
  district: string | null;
  taluka_name: string | null;
  locality: string | null;
  postal_code: string | null;
}

export interface LocationResolveResponse {
  resolution_status: LocationResolutionStatus;
  location: ResolvedAdministrativeLocation;
  supported_district: boolean | null;
  taluka_valid: boolean;
  requires_confirmation: boolean;
  manual_entry_allowed: boolean;
  reason_code: LocationReasonCode | null;
}
```

---

## 8. All Status & Reason Code Handling (Frontend UX Guide)

| `resolution_status` | `reason_code` | Frontend Action |
|---|---|---|
| `MATCHED` | `null` | Pre-fill editable Taluka dropdown with `location.taluka_name`; display locality/district helper text; require citizen click to confirm and save via `PATCH /api/v1/profiles/me`. |
| `PARTIAL` | `TALUKA_NOT_IDENTIFIED` | Show detected district/locality hint; prompt citizen to pick their Nanded taluka from `GET /api/v1/talukas`. |
| `PARTIAL` | `TALUKA_NOT_SUPPORTED` | Inform citizen the detected subdistrict is not in the supported Nanded master; show manual Nanded taluka dropdown. |
| `PARTIAL` | `ADMINISTRATIVE_AREA_UNVERIFIED` | District could not be verified; show manual taluka selector. |
| `AMBIGUOUS` | `AMBIGUOUS_TALUKA` | Multiple/conflicting subdistrict candidates; do not auto-select; require manual dropdown choice. |
| `OUTSIDE_SERVICE_AREA` | `OUTSIDE_NANDED_DISTRICT` | Inform citizen current GPS is outside Nanded district, while allowing manual selection of a Nanded taluka (citizens traveling outside Nanded must still be able to onboard and file Nanded grievances). |
| `LOW_ACCURACY` | `LOCATION_ACCURACY_LOW` | Offer "Retry GPS" or manual taluka dropdown. |
| `UNRESOLVED` | `ADMINISTRATIVE_AREA_UNVERIFIED` | Show friendly message and manual taluka dropdown. |

---

## 9. Permission Denied, Email Verification & Citizen Confirmation

- **Permission Denied / Geolocation Error**: If the browser returns `PERMISSION_DENIED`, `POSITION_UNAVAILABLE`, or `TIMEOUT`, do not block onboarding — immediately keep the manual `GET /api/v1/talukas` selector active.
- **Email Verification & Session Handling**: Only call `POST /api/v1/location/resolve` after Supabase Auth has issued a valid access token (`session.access_token`). If email confirmation is required before a session exists, hold location resolution until post-verification sign-in; manual taluka selection remains available immediately once authenticated.
- **Explicit Citizen Confirmation**: `POST /api/v1/location/resolve` is strictly **side-effect free** and never modifies `app.profiles`. After the citizen reviews or edits the suggestion, submit explicitly to `PATCH /api/v1/profiles/me`:
  ```json
  {
    "display_name": "संजय पाटील",
    "preferred_language": "mr",
    "taluka_name": "Nanded"
  }
  ```
  The backend independently re-validates `taluka_name` against `app.talukas`.

---

## 10. Privacy, Retention, Browser Security & Rate Limits

- **Zero Coordinate Persistence**: Coordinates are never saved to PostgreSQL, Supabase Auth metadata, LangGraph checkpoints, `AI_SYSTEM` audit tables, Langfuse telemetry, rate-limit keys, or application logs.
- **Minimal Administrative Output**: Never returns raw coordinates, house numbers, street addresses, OSM IDs, IP addresses, provider URLs, or raw provider JSON.
- **Browser HTTPS & Localhost Requirement**: Browser `navigator.geolocation` requires a secure context (`https://` in staging/production or `http://localhost` / `http://127.0.0.1` in local development).
- **Rate Limits & Multi-Worker Note**: Default per-user limit is `10` requests/minute and provider-wide throttle is `1.0` req/s (`429 LOCATION_RATE_LIMITED` with `Retry-After`). The built-in limiter is **in-memory per worker process**; for multi-worker or multi-instance production deployments, enforce complementary gateway/ingress limits or migrate to a shared store.
- **Provider Limitations**: Reverse geocoding from OSM/commercial providers is heuristic near taluka boundaries and depends on map completeness; it is always advisory and never authoritative.

---

## 11. Nanded Taluka Validation & Future GIS Extension Points

- Authoritative taluka validation strictly reads `app.talukas` via `TalukaRepository` / `TalukaService` and applies deterministic English/Marathi/Hindi alias normalization (`canonicalize_taluka` + reviewed aliases).
- The backend **never**:
  - assumes Nanded taluka solely because the district is Nanded,
  - treats a city/village/suburb alone as an authoritative taluka,
  - infers a taluka from postal code alone, or
  - calls an LLM for boundary resolution.
- **Future Reuse & GIS Extension**:
  - `LocationResolutionService` is decoupled from profiles and supports repeated foreground, on-demand calls across onboarding, profile editing, grievance registration, voice intake, missing incident location clarification, and future incident matching.
  - Authoritative Nanded taluka boundary polygons (GeoJSON/PostGIS point-in-polygon) can be plugged in later by implementing `ReverseGeocodingProvider` without changing `POST /api/v1/location/resolve` or frontend TypeScript types.

---

## 12. Foreground, While-Using-the-App Permission Architecture

Nyay Saathi follows a **foreground, permission-based, while-using-the-application** model:

1. **Browser & OS Own Permission**: Location permission is requested and enforced exclusively by the citizen's browser or mobile operating system.
2. **No Authoritative Permission Storage in PostgreSQL**: The backend does **not** store browser permission state (`granted`/`prompt`/`denied`) in PostgreSQL or user metadata. Unknown fields like `permission_state` are strictly rejected (`422`).
3. **Never Assume Prior Permission Remains Valid**: A citizen can revoke browser or OS Location Services permission mid-session (or select "Allow Once" on iOS/Android). The frontend must treat every on-demand resolution click as potentially failing with `PERMISSION_DENIED` and seamlessly keep manual taluka selection available.
4. **No Continuous GPS & No Background Tracking**: Use one-shot `navigator.geolocation.getCurrentPosition(...)` triggered only by an explicit foreground user action ("Use my current location"). Never run `watchPosition` continuously or request background/service-worker location tracking.
5. **Repeated On-Demand Resolution Across the Session**: `POST /api/v1/location/resolve` is stateless, side-effect free, returns `Cache-Control: no-store, private`, and supports repeated authenticated citizen calls (both before and after profile completion) across all six foreground contexts:

| `purpose` | Citizen Workflow | How the Editable Suggestion Is Used |
|---|---|---|
| `onboarding` | First-time citizen onboarding | Pre-fills editable residential taluka dropdown -> citizen confirms -> `PATCH /api/v1/profiles/me` |
| `profile_edit` | Citizen profile editing | Suggests updated residential taluka -> citizen confirms -> `PATCH /api/v1/profiles/me` |
| `grievance_intake` | New grievance registration | Suggests incident taluka only if not already entered -> citizen confirms -> `POST /api/v1/grievances` |
| `voice_intake` | Voice grievance intake (after Sarvam transcript review) | Helps fill missing incident taluka alongside reviewed voice transcript -> citizen confirms -> `POST /api/v1/ai/intake/analyze` (canonical `taluka_hint` only, never raw coordinates) |
| `clarification` | Missing incident location clarification | Resolves missing `taluka_name` during A01 clarification -> citizen confirms -> `POST /api/v1/ai/intake/{thread_id}/confirm` (`taluka_name` only) |
| `incident_matching` | Future incident matching assistance | Supplies confirmed canonical Nanded taluka + locality context for A04 matching without persisting raw GPS |

---

## 13. Three-Way Location Separation & Non-Overwrite Guarantees

The backend and frontend must strictly distinguish three separate concepts:

1. **Saved Residential Taluka (`app.profiles.taluka_name`)**: The citizen's confirmed home/residential taluka.
2. **Current Device Location (ephemeral `POST /api/v1/location/resolve`)**: A non-authoritative, never-persisted administrative suggestion derived from current foreground GPS coordinates.
3. **Confirmed Grievance Incident Location (`app.grievances.taluka_name` / `location_description`)**: The canonical Nanded taluka where a specific grievance occurred, explicitly confirmed by the citizen.

### Mandatory Non-Overwrite Rules
- **Travelling Citizen Protection**: Never automatically overwrite `app.profiles.taluka_name` when a citizen travels to another taluka or outside Nanded district (`OUTSIDE_SERVICE_AREA`). Profile changes happen ONLY via explicit `PATCH /api/v1/profiles/me`.
- **Explicit Incident Location Protection**: Never automatically overwrite an explicitly entered or previously confirmed grievance incident taluka with current device GPS or with the citizen's saved residential taluka. (`resolve_incident_location_suggestion()` in `backend/app/services/location.py` enforces this deterministically.)
- **Outside Nanded Manual Fallback**: If the citizen's device is outside Nanded district (`OUTSIDE_SERVICE_AREA` / `OUTSIDE_NANDED_DISTRICT`), the response keeps `manual_entry_allowed: true` and `requires_confirmation: true` so the citizen can still manually select any supported Nanded taluka from `GET /api/v1/talukas`.
- **Zero Coordinate Persistence**: Raw `latitude`, `longitude`, and `accuracy_meters` are never stored in `app.profiles`, `app.grievances`, `app.ai_execution_runs`, `app.ai_execution_events`, LangGraph checkpoints, or notification outbox rows.

---

## 14. Frontend Contract for Browser Permission States (Haroon — `dev/haroon`)

Frontend code should inspect `navigator.permissions?.query({ name: "geolocation" })` only as an **advisory UI hint** (note: Safari/iOS and some WebViews may omit or differ on `Permissions API`), and **always** drive authoritative fallback from the `getCurrentPosition` error callback:

| State | Detection / Browser Signal | Required Frontend Behavior | Backend Call? |
|---|---|---|---|
| `granted` | `permissions.state === "granted"` and `getCurrentPosition` succeeds | On explicit citizen click ("Use my current location"), read one-shot position (`enableHighAccuracy: true`, `timeout: 10000`, `maximumAge: 0`) and `POST /api/v1/location/resolve`. Still handle sudden OS revocation errors gracefully. | Yes (`POST /api/v1/location/resolve`) |
| `prompt` | `permissions.state === "prompt"` (or Permissions API unavailable) | Show clear localized explanation ("Used only once to suggest your Nanded taluka; coordinates are not saved") before invoking `getCurrentPosition` on user click. Never auto-prompt on page load. | Only after user grants and coordinates return |
| `denied` | `permissions.state === "denied"` or `error.code === 1` (`PERMISSION_DENIED`) | Show non-blocking localized note explaining how to re-enable in browser/OS settings if desired, and keep manual Nanded taluka dropdown (`GET /api/v1/talukas`) immediately usable. | No |
| `unsupported` | `!("geolocation" in navigator)` or `!window.isSecureContext` | Hide or disable the GPS button with a friendly note ("Manual taluka selection available") and default cleanly to the manual dropdown. | No |
| `position_unavailable` | `error.code === 2` (`POSITION_UNAVAILABLE`) | Show "Unable to detect device location right now — please retry or select your taluka manually." Keep manual dropdown active. | No |
| `timeout` | `error.code === 3` (`TIMEOUT`) | Show "Location lookup timed out — retry or select your taluka manually." Keep manual dropdown active. | No |

---

## 15. Secure-Context Requirements (HTTPS, Localhost, Mobile & PWA)

Browser Geolocation (`navigator.geolocation`) is restricted to **Secure Contexts** (`window.isSecureContext === true`):

- **Production / Staging (HTTPS)**:
  - Must be served over `https://` with a valid TLS certificate and zero mixed-content errors.
  - Ensure reverse proxies / CDNs emit `Permissions-Policy: geolocation=(self)` (not `geolocation=()`) on the frontend origin so same-origin geolocation requests are permitted.
  - Backend API (`POST /api/v1/location/resolve`) must also be accessed over HTTPS with CORS restricted to trusted origins.
- **Local Development (`localhost`)**:
  - `http://localhost:<port>`, `http://127.0.0.1:<port>`, and `http://[::1]:<port>` are treated as secure contexts by Chromium, Firefox, and Safari.
  - **LAN IP caveat**: Accessing a dev server over plain HTTP via a LAN IP (e.g., `http://192.168.1.25:5173` on a phone) is **NOT** a secure context — mobile browsers will block `navigator.geolocation`. Use HTTPS (local cert/tunnel) when testing GPS on physical phones.
- **Mobile Browsers (iOS Safari & Android Chrome)**:
  - iOS Safari and modern Android Chrome support "Allow Once" / "While Using the App" and OS-level Location Services toggles; permission can change between taps even within one session.
  - Always invoke `getCurrentPosition` inside a direct user gesture (`onClick`) so mobile browsers do not suppress the prompt.
- **Future PWA Deployment**:
  - Installed PWAs run in a secure HTTPS context and inherit foreground-only geolocation permission from the OS/browser.
  - Do **not** register background sync or service-worker geolocation polling; keep location access strictly foreground, on-demand, and citizen-confirmed.

---

## 16. Cross-Pipeline Privacy Boundary (AI, Audit, Langfuse, Notifications)

No precise location (latitude, longitude, accuracy radius, `geo:` URI, house number, or street coordinate) is transmitted to downstream AI or notification pipelines:

- **AI Models (Ollama / A01–A06)**:
  - `AIIntakeAnalyzeRequest`, `AIConfirmationClarifications`, and `AICopilotAnalyzeRequest` enforce `extra="forbid"` and accept only canonical `taluka_name` / `taluka_hint` (never `latitude`/`longitude`).
  - `redact_text()` in `backend/app/intelligence/orchestration/redaction.py` scrubs accidental GPS pairs, labeled `lat`/`lon` strings, and `geo:` URIs into `[REDACTED_LOCATION]` **before** prompts are sent to Ollama or stored in redacted drafts.
- **`AI_SYSTEM` Audit Logs & Langfuse Telemetry**:
  - `backend/app/intelligence/observability/privacy.py` blocks GPS coordinate pairs, labeled coordinates, and `geo:` URIs via `contains_forbidden_telemetry_pattern()`, and `ALLOWED_LANGFUSE_METADATA_KEYS` excludes all location/coordinate/permission keys.
  - `sanitize_trace_metadata()` in `redaction.py` drops `latitude`, `longitude`, `lat`, `lon`, `lng`, `coords`, `coordinates`, `accuracy_meters`, `gps`, `geolocation`, `permission_state`, and `location_permission` keys.
- **Notification Workflows (Outbox / n8n / DeliveryEvent)**:
  - `DeliveryEvent` (`backend/app/automation/events.py`) enforces `extra="forbid"` with only allowlisted delivery metadata (`event_id`, `action_key`, `delivery_id`, `trace_id`, `alias`, `locale`, `template`, `channel`) and carries zero coordinates or precise address data.
- **Outbound HTTP Logging & Provider Retention Boundary**:
  - `NominatimCompatibleGeocodingProvider` wraps outbound HTTPX/HTTPCore calls in a thread-safe, `ContextVar`-scoped logging and OpenTelemetry HTTP auto-instrumentation suppression boundary so raw coordinates, query strings, API keys, and headers never enter application logs or trace URL attributes while unrelated HTTPX logging continues normally.
  - Every provider-returned administrative string is treated as untrusted input and validated before truncation (rejecting coordinates, house/street addresses, emails, phones, URLs, secrets, HTML/JSON markup, and control characters).
  - **Operator responsibility**: Because the approved geocoding provider receives `(latitude, longitude)` to perform reverse geocoding, operators MUST review the provider's access-log retention, IP/query-string redaction, and data processing terms before enabling `LOCATION_ENABLED=true` in production.

---

## 17. Frontend Handoff Checklist & Backend vs. Frontend Precedence Boundary (Haroon — `dev/haroon`)

### Strict Browser Privacy Rules
1. **No Browser Storage of Coordinates**: Never write `latitude`, `longitude`, `accuracy_meters`, or raw `GeolocationPosition` objects into `localStorage`, `sessionStorage`, `IndexedDB`, cookies, or URL query parameters. Keep coordinates only in transient in-memory component state during the `POST /api/v1/location/resolve` call and discard immediately after response.
2. **No Analytics / Error-Tracker Leakage**: Never attach raw GPS coordinates, `accuracy_meters`, or browser permission error payloads to frontend analytics, crash reporters, or console logs.
3. **No Raw GPS Sent to AI Intake**: Only send the citizen-confirmed canonical Nanded taluka name (or optional non-authoritative `suggested_device_taluka` returned by `POST /api/v1/location/resolve`) to `POST /api/v1/ai/intake/analyze` — never `latitude` or `longitude`.
4. **HTTP `429` & `Retry-After` Handling**: The backend exposes `Retry-After` via `Access-Control-Expose-Headers: Retry-After` for approved frontend origins. On `429 LOCATION_RATE_LIMITED`, read `response.headers.get("Retry-After")` to disable the "Use my current location" button for the cooldown period while keeping manual `GET /api/v1/talukas` selection immediately usable.
5. **HTTP `503` Fallback**: On `503 LOCATION_SERVICE_DISABLED` or `503 LOCATION_SERVICE_UNAVAILABLE`, gracefully hide/disable the retry button with a non-blocking message and keep manual taluka selection active so account creation and grievance registration never fail.
6. **Geographic Uncertainty Handling**:
   - `LOW_ACCURACY` -> offer "Retry GPS" or manual taluka selector.
   - `AMBIGUOUS` (including contradictory district/state responses or conflicting taluka candidates) -> do not auto-select; show manual dropdown.
   - `PARTIAL` (including municipality-only or missing country/state context) -> show safe hint if present; require manual dropdown selection.
   - `OUTSIDE_SERVICE_AREA` -> inform citizen device is outside Nanded while keeping all 16 supported Nanded talukas selectable manually.

### Backend vs. Frontend Precedence Responsibility Matrix

| Rule | Enforced By Backend | Required In Frontend (`dev/haroon`) |
|---|---|---|
| Browser permission request / revocation / `denied` fallback | Cannot grant or read browser permission; rejects `permission_state` fields (`422`) | Manage foreground one-shot `getCurrentPosition`, handle all 6 states, keep manual dropdown active |
| Saved residential profile preservation (`app.profiles.taluka_name`) | `POST /api/v1/location/resolve` and `POST /api/v1/ai/intake/analyze` NEVER mutate `app.profiles` | Only call `PATCH /api/v1/profiles/me` on explicit profile save; never auto-save on travel |
| Explicit valid grievance incident taluka preserved | `resolve_incident_location_suggestion()` in `AIOrchestrationService` preserves `taluka_hint` over `suggested_device_taluka` and `current_user.taluka_name` | Do not overwrite a user-selected incident taluka when "Use my current location" runs later unless user clicks "Replace" |
| Explicit invalid incident taluka requires clarification | `resolve_incident_location_suggestion()` sets `explicit_incident_invalid=True`, `clarification_required=True` and refuses silent GPS or profile fallback | Display clarification prompt and manual Nanded taluka selector; never silently swap in GPS |
| Missing incident taluka + valid device suggestion | Accepts optional `suggested_device_taluka` on `POST /api/v1/ai/intake/analyze`, still pauses at `AWAITING_CONFIRMATION` (`submission_ready=false`) | Show suggested taluka as editable pre-fill and require explicit citizen confirmation before submission |

---

## 18. Rate-Limiting Deployment Readiness (Single-Worker vs. Multi-Worker)

- **Built-in Limiter (`InMemoryLocationRateLimiter`)**: Thread-safe per-user sliding 60s window (`LOCATION_RATE_LIMIT_PER_MINUTE=10`) + provider-wide throttle (`LOCATION_PROVIDER_RATE_LIMIT_PER_SECOND=1.0`), hashed user keys (zero raw UUIDs or coordinates), and bounded LRU user tracking (`max_tracked_users=2048` with stale cleanup even during provider-throttle bursts).
- **Important Multi-Worker Limitation**: In-memory limiting is **process-local only** and does **NOT** enforce global limits across multiple Uvicorn/Gunicorn workers or horizontal replicas.
- **Required Production Deployment Options Before Scaling Workers**:
  1. **Single-worker deployment**: Existing `InMemoryLocationRateLimiter` enforces both per-user and provider-wide limits accurately.
  2. **Multi-worker / multi-replica deployment**: Enforce provider-wide throttling at the API gateway / reverse proxy (or centralized geocoding proxy), and/or implement the existing `LocationRateLimiterProtocol` interface backed by a shared store (e.g., Redis) before scaling beyond 1 worker.
- **Geocoder Operational Limitations**: Reverse geocoding from OSM/Nominatim or commercial providers can misclassify points near taluka borders, lag behind administrative reorganizations, or return incomplete address hierarchies; it is strictly advisory and never authoritative over `app.talukas` or explicit citizen confirmation.
