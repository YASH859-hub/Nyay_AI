# Nyay Saathi — Environment Configuration Reference

> **Security Notice:** All secrets, API keys, passwords, and personal endpoints below are intentionally replaced with `<PLACEHOLDER>` values. Never commit real credentials to Git.

---

## 1. Backend Environment Variables (`backend/.env` or Azure Container Apps)

### 1.1 Core Application & Server
| Variable | Required | Default / Example Value | Description |
|---|---|---|---|
| `APP_NAME` | No | `Nyay Saathi` | Application display name |
| `APP_ENV` | Yes | `development` / `production` | Runtime environment (`production` enforces strict HTTPS & secret checks) |
| `DEBUG` | No | `false` | FastAPI debug toggle (keep `false` in production) |
| `NYAY_IGNORE_ENV_FILE` | Cloud only | `true` | Set `true` in Azure Container Apps so container env vars take precedence over `.env` |
| `PORT` | Cloud only | `8000` | HTTP port bound by Uvicorn |
| `UVICORN_WORKERS` | Cloud only | `1` | Worker count (keep `1` on 1 GiB container apps) |
| `CORS_ALLOWED_ORIGINS` | Yes | `["http://localhost:5173","https://<YOUR_SWA_HOST>"]` | JSON list of allowed frontend origins |

### 1.2 PostgreSQL / Supabase Database
| Variable | Required | Example / Placeholder | Description |
|---|---|---|---|
| `DATABASE_URL` | Yes | `postgresql://<DB_USER>:<DB_PASSWORD>@<DB_HOST>:5432/postgres` | PostgreSQL 17 / Supabase connection URI |
| `DATABASE_POOL_SIZE` | No | `2` | SQLAlchemy connection pool size |
| `DATABASE_MAX_OVERFLOW` | No | `1` | Max overflow connections |
| `DATABASE_POOL_TIMEOUT` | No | `10` | Pool checkout timeout (seconds) |
| `DATABASE_CONNECT_TIMEOUT` | No | `10` | TCP connect timeout (seconds) |
| `DATABASE_POOL_RECYCLE` | No | `1800` | Connection recycle interval (seconds) |

### 1.3 Supabase Authentication & Storage
| Variable | Required | Example / Placeholder | Description |
|---|---|---|---|
| `SUPABASE_URL` | Yes | `https://<YOUR_PROJECT_REF>.supabase.co` | Supabase project base URL |
| `SUPABASE_PUBLISHABLE_KEY` | Yes | `<YOUR_SUPABASE_PUBLISHABLE_KEY>` | Supabase anon/publishable key |
| `SUPABASE_SECRET_KEY` | Yes | `<YOUR_SUPABASE_SERVICE_ROLE_SECRET_KEY>` | Server-side secret key for Storage & admin auth checks |
| `SUPABASE_AUTH_VERIFICATION_MODE` | No | `jwks` | Token verification mode (`jwks` or `remote_get_user`) |
| `SUPABASE_JWT_ISSUER` | Yes | `https://<YOUR_PROJECT_REF>.supabase.co/auth/v1` | Expected JWT `iss` claim |
| `SUPABASE_JWKS_URL` | Yes | `https://<YOUR_PROJECT_REF>.supabase.co/auth/v1/.well-known/jwks.json` | Supabase JWKS endpoint for asymmetric JWT verification |
| `SUPABASE_JWT_AUDIENCE` | No | `authenticated` | Expected JWT `aud` claim |
| `SUPABASE_JWT_ALLOWED_ALGORITHMS` | No | `["ES256","RS256"]` | Allowed asymmetric JWT signing algorithms |

### 1.4 AI / LLM, Multilingual Voice & Embeddings (`A01`–`A06`)
| Variable | Required | Example / Placeholder | Description |
|---|---|---|---|
| `LLM_PROVIDER` | Yes | `gemini` (cloud) / `ollama` (local) / `disabled` | Active LLM backend for 6-agent LangGraph orchestration |
| `GEMINI_API_KEY` | If `gemini` | `<YOUR_GEMINI_API_KEY>` | Google Gemini API key |
| `GEMINI_MODEL` | No | `gemini-2.5-flash` | Gemini model ID |
| `GEMINI_BASE_URL` | No | `https://generativelanguage.googleapis.com` | Gemini API base URL |
| `GEMINI_TIMEOUT_SECONDS` | No | `20.0` | Request timeout |
| `GEMINI_THINKING_BUDGET` | No | `0` | Thinking token budget (`0` for low-latency deterministic JSON) |
| `OLLAMA_BASE_URL` | If `ollama` | `http://127.0.0.1:11434` | Local Ollama endpoint |
| `OLLAMA_MODEL` | If `ollama` | `qwen3:8b` | Local Ollama model |
| `SARVAM_API_KEY` | Optional | `<YOUR_SARVAM_API_KEY>` | Sarvam AI API key for Marathi/Hindi speech-to-text & translation |
| `EMBEDDING_PROVIDER` | Yes | `huggingface` (cloud) / `local` / `disabled` | Semantic embedding provider for RAG & hotspot similarity |
| `HUGGINGFACE_API_TOKEN` | If `huggingface` | `<YOUR_HUGGINGFACE_API_TOKEN>` | Hugging Face Inference API token (`intfloat/multilingual-e5-base`) |
| `AI_AUDIT_ENABLED` | No | `true` | Enables redacted `AI_SYSTEM` audit logging |
| `AI_INCIDENT_DAYS_WINDOW` | No | `14` | Rolling window (days) for incident clustering |

### 1.5 Langfuse Observability (Optional)
| Variable | Required | Example / Placeholder | Description |
|---|---|---|---|
| `LANGFUSE_ENABLED` | No | `true` / `false` | Enable Langfuse trace export |
| `LANGFUSE_BASE_URL` | If enabled | `https://cloud.langfuse.com` | Langfuse host URL |
| `LANGFUSE_ENVIRONMENT` | No | `production` / `development` | Trace environment label |
| `LANGFUSE_PUBLIC_KEY` | If enabled | `<YOUR_LANGFUSE_PUBLIC_KEY>` | Langfuse public key |
| `LANGFUSE_SECRET_KEY` | If enabled | `<YOUR_LANGFUSE_SECRET_KEY>` | Langfuse secret key |

### 1.6 Notifications, Cloud n8n & Background Monitors (E03 / E05 / E07)
| Variable | Required | Example / Placeholder | Description |
|---|---|---|---|
| `NOTIFICATIONS_ENABLED` | No | `true` | Enables writing notification intents to `app.notification_outbox` |
| `NOTIFICATION_DISPATCHER_ENABLED` | No | `true` | Starts background outbox polling worker in FastAPI lifespan |
| `N8N_BASE_URL` | If enabled | `https://<YOUR_N8N_HOST>` | Base URL of Cloud n8n (or `http://n8n:5678` in Docker) |
| `N8N_EVENT_SECRET` | If enabled | `<YOUR_HMAC_EVENT_SECRET>` | HMAC secret for signing outbound webhook payloads |
| `N8N_CALLBACK_SECRET` | If enabled | `<YOUR_HMAC_CALLBACK_SECRET>` | HMAC secret for verifying delivery callbacks |
| `N8N_WEBHOOK_HEADER_NAME` | No | `X-Nyay-Webhook-Key` | Custom authentication header sent to n8n webhooks |
| `N8N_WEBHOOK_HEADER_VALUE` | If enabled | `<YOUR_N8N_WEBHOOK_KEY>` | Shared header secret checked by n8n |
| `NOTIFICATION_CHANNELS` | No | `["whatsapp"]` or `["email","sms","whatsapp"]` | Active outbox dispatch channels |
| `NOTIFICATION_MAX_ATTEMPTS` | No | `1` (demo) / `5` (prod) | Max delivery retry attempts before `DEAD_LETTER` |
| `NOTIFICATION_CALLBACK_TIMEOUT_SECONDS` | No | `3600` (demo) / `60` (prod) | Timeout before awaiting callback is retried |
| `SLA_MONITOR_ENABLED` | No | `false` / `true` | Enables SLA warning monitor |
| `ESCALATION_MONITOR_ENABLED` | No | `false` / `true` | Enables E07 automatic SLA escalation monitor |
| `E03_ESCALATION_DEPARTMENT_ID` | No | `D020` | Senior oversight department for E03 transfer-loop escalation |
| `E05_FOLLOWUP_ENABLED` | No | `true` | Enables E05 citizen follow-up & reminder tracking |
| `E05_REMINDERS_ENABLED` | No | `true` | Enables E05 reminder scheduling (never auto-closes on silence) |

### 1.7 Field Evidence Storage (E04) & Location Resolution
| Variable | Required | Example / Placeholder | Description |
|---|---|---|---|
| `EVIDENCE_ENABLED` | No | `true` | Enables citizen & officer photo evidence upload + anti-spoofing |
| `EVIDENCE_STORAGE_PROVIDER` | No | `supabase` | Evidence object storage provider |
| `EVIDENCE_STORAGE_BUCKET` | No | `grievance-evidence` | Private Supabase Storage bucket name |
| `LOCATION_ENABLED` | No | `false` / `true` | Enables server-side reverse geocoding |
| `LOCATION_PROVIDER` | No | `disabled` / `nominatim` | Geocoding provider |
| `LOCATION_GEOCODING_BASE_URL` | If `nominatim` | `<YOUR_GEOCODING_BASE_URL>` | Geocoding API endpoint |
| `LOCATION_GEOCODING_API_KEY` | Optional | `<YOUR_GEOCODING_API_KEY>` | Optional geocoding API key |
| `LOCATION_GEOCODING_USER_AGENT` | If `nominatim` | `NyaySaathi/1.0 (<YOUR_CONTACT_EMAIL>)` | Required Nominatim User-Agent header |

---

## 2. Frontend Environment Variables (`frontend/.env` or Azure Static Web Apps)

| Variable | Required | Example / Placeholder | Description |
|---|---|---|---|
| `VITE_API_BASE_URL` | Yes | `http://localhost:8000/api/v1` (local) / `https://<YOUR_BACKEND_HOST>/api/v1` (cloud) | Base URL of the FastAPI backend |
| `VITE_SUPABASE_URL` | Yes | `https://<YOUR_PROJECT_REF>.supabase.co` | Supabase project URL for browser auth |
| `VITE_SUPABASE_PUBLISHABLE_KEY` | Yes | `<YOUR_SUPABASE_PUBLISHABLE_KEY>` | Supabase public anon/publishable key |

---

## 3. Cloud n8n Notification Service (`ca-nyay-n8n` — Optional)

| Variable / Secret | Example / Placeholder | Description |
|---|---|---|
| `N8N_HOST` | `<YOUR_N8N_CONTAINER_APP_FQDN>` | Public FQDN of n8n Container App |
| `N8N_PROTOCOL` | `https` | Public protocol |
| `WEBHOOK_URL` | `https://<YOUR_N8N_CONTAINER_APP_FQDN>/` | Public webhook base URL |
| `N8N_PROXY_HOPS` | `1` | Reverse proxy hops behind Azure Container Apps ingress |
| `RESEND_API_KEY` *(HTTP Request Header)* | `Bearer <YOUR_RESEND_API_KEY>` | Used in n8n HTTP Request node (`https://api.resend.com/emails`) to send custom HTML citizen/staff emails |
| `TWILIO_ACCOUNT_SID` / `TWILIO_AUTH_TOKEN` *(Optional)* | `<YOUR_TWILIO_SID>` / `<YOUR_TWILIO_TOKEN>` | Optional WhatsApp/SMS channel (requires approved WhatsApp templates on upgraded Twilio account) |
