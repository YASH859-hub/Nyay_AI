# Nyay Saathi — Langfuse Observability Integration

## Design Principles

1. **Strict Separation of Concerns**:
   - Mandatory compliance audit lives in PostgreSQL (`app.ai_execution_runs` / `app.ai_execution_events`) and fails closed when enabled.
   - Langfuse observability (`langfuse==5.3.0`) is optional operational telemetry and always **fails open** — Langfuse outages, timeouts, HTTP 500s, or missing credentials never fail user requests or invalidate DB audit logs.
2. **Zero Unrestricted Callbacks**:
   - Nyay Saathi does **not** attach unrestricted LangChain/LangGraph callback handlers.
   - Every trace, agent observation, and LLM generation is emitted explicitly through `backend/app/intelligence/observability/langfuse_adapter.py` using an isolated `opentelemetry.sdk.trace.TracerProvider` (never mutating the global OpenTelemetry provider).
3. **Strict Privacy Allowlist**:
   - `input` and `output` are always `None` on Langfuse spans and generations.
   - `project_langfuse_metadata()` drops every non-allowlisted key and scrubs any string matching emails, Indian mobile numbers, Aadhaar IDs, JWTs, Bearer tokens, URLs/DSNs, secrets, GPS coordinates, UUIDs, or non-ASCII free text (including Marathi and Hindi complaint text).
   - Real `user_id`, real `grievance_id`, and individual historical evidence references are never sent to Langfuse; only one-way SHA-256 opaque correlation references (`run-<16hex>`, `case-<16hex>`) and coarse counts (`evidence_count`) are emitted.
4. **Accurate Processing Latency**:
   - Traces and observations are closed **before** returning on confirmation/clarification interrupts so citizen wait time is never counted as AI processing latency.
   - Ollama token counts (`prompt_eval_count`, `eval_count`) are recorded only when genuinely returned by Ollama (`None` when absent; never fabricated as `0`).

## Environment Variables (Configure Manually — Never Committed)

| Variable | Default | Purpose |
|---|---|---|
| `AI_AUDIT_ENABLED` | `false` | Enables mandatory PostgreSQL `AI_SYSTEM` audit logging (Migration 012 required first). |
| `LANGFUSE_ENABLED` | `false` | Enables Langfuse SDK telemetry export (zero network calls when `false`). |
| `LANGFUSE_PUBLIC_KEY` | *(unset)* | Langfuse project public key (`SecretStr`, omitted from `repr`). |
| `LANGFUSE_SECRET_KEY` | *(unset)* | Langfuse project secret key (`SecretStr`, omitted from `repr`). |
| `LANGFUSE_BASE_URL` | *(unset)* | HTTPS URL for Langfuse Cloud or self-hosted Langfuse (loopback HTTP allowed in dev only). |
| `LANGFUSE_ENVIRONMENT` | `development` | Environment tag (`development`, `staging`, `production`). |
| `LANGFUSE_SAMPLE_RATE` | `1.0` | Sampling fraction in `[0.0, 1.0]`. |
| `LANGFUSE_TIMEOUT_SECONDS` | `5.0` | Bounded OTLP export HTTP timeout (`(0, 30]`). |
| `LANGFUSE_FLUSH_AT` | `20` | Bounded batch flush threshold (`[1, 200]`). |
| `LANGFUSE_FLUSH_INTERVAL_SECONDS` | `2.0` | Periodic flush interval (`(0, 30]`). |

## Lifecycle

- Lazy initialization on first AI request via `get_observability_adapter()`.
- Graceful `flush()` and `shutdown()` wired into FastAPI `lifespan` in `backend/app/main.py`.
