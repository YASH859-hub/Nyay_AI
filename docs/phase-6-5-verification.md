# Nyay Saathi — Phase 6.5 Verification & Production Rollout Guide

## Verification Modes

### 1. Local Offline Verification (No Hosted DB, No External Network)
```powershell
uv pip check
.\.venv\Scripts\python.exe -m pytest -q backend/tests/test_ai_audit_and_langfuse.py
.\.venv\Scripts\python.exe -m scripts.verify_ai_audit --offline
.\.venv\Scripts\python.exe -m pytest -q -m "not integration" backend/tests
```

### 2. Disposable PostgreSQL 17 CI Verification (GitHub Actions)
Workflow: `.github/workflows/phase-6-5-ai-audit-postgres.yml`  
Runs automatically on push to `dev/yash` / `develop` and pull requests targeting `develop`:
- Fresh & repeated application of Migration 012 over disposable `pgvector/pgvector:pg17`
- Read-only SQL audit (`scripts/sql/verification/phase_6_5_ai_audit.sql`)
- Populated preservation fixture + Migration 012 reapplication
- PostgreSQL integration tests (`backend/tests/test_ai_audit_integration.py`)
- PostgreSQL fault-injection tests (`backend/tests/test_ai_audit_fault_injection.py`)
- Double execution of `python -m scripts.verify_ai_audit --docker`
- Strict JUnit XML test accounting & BASELINE B fingerprint preservation

### 3. Hosted Read-Only Schema Verification (Post-Migration Manual Step)
```powershell
.\.venv\Scripts\python.exe -m scripts.verify_ai_audit --hosted
```
Executes strictly inside `SET TRANSACTION READ ONLY` and never writes to hosted Supabase.

## Safe 7-Step Production Rollout Sequence

1. **Merge & CI Green**: Merge Phase 6.5 into `develop` only after all 9 GitHub Actions workflows (including `Phase 6.5 AI Audit & Langfuse PostgreSQL Integration`) pass.
2. **Apply Migration 012 Manually**: Execute `scripts/sql/migrations/012_ai_system_audit.sql` once in the hosted Supabase SQL Editor while `AI_AUDIT_ENABLED=false` and `LANGFUSE_ENABLED=false`.
3. **Run Read-Only SQL Audit**: Execute `scripts/sql/verification/phase_6_5_ai_audit.sql` in the Supabase SQL Editor and confirm all checks pass (2 tables in `app`, 0 JSON columns, 6 ready indexes, 7 enabled triggers, RLS enabled, 0 client grants).
4. **Run Read-Only CLI Audit**: Run `python -m scripts.verify_ai_audit --hosted` against the hosted environment and verify all checks report `PASS`.
5. **Enable Mandatory DB Audit**: Set `AI_AUDIT_ENABLED=true` in the deployment environment, restart the backend, and confirm citizen intake + staff copilot runs persist `AI_SYSTEM` audit records cleanly.
6. **Configure Langfuse Credentials**: Set `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, `LANGFUSE_BASE_URL` (HTTPS), `LANGFUSE_ENVIRONMENT`, and `LANGFUSE_SAMPLE_RATE`, then set `LANGFUSE_ENABLED=true`.
7. **Inspect Live Telemetry**: Confirm traces appear in Langfuse with agent latency, model name, and genuine Ollama token counts while verifying zero PII, prompts, raw complaint text, real user/grievance IDs, or credentials are exported.
