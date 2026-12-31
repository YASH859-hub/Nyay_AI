# Nyay Saathi — Phase 6.5 `AI_SYSTEM` Append-Only Audit Logging

## Overview

Phase 6.5 introduces a dedicated, append-only PostgreSQL audit subsystem for all V9 multi-agent (`A01`–`A06`) orchestration executions under the explicit `AI_SYSTEM` actor identity.

It **never** reuses `app.grievance_workflow_audit` (reserved for authenticated human officers/supervisors) and **never** stores raw complaint text, citizen PII, LLM prompts, model outputs, credentials, JWTs, or signed Storage URLs.

## Database Schema (Migration 012)

Migration file: `scripts/sql/migrations/012_ai_system_audit.sql`  
Guarded rollback (disposable DBs only): `scripts/sql/rollback/012_ai_system_audit.sql`  
Read-only verification audit: `scripts/sql/verification/phase_6_5_ai_audit.sql`

### 1. `app.ai_execution_runs`
- Stores one immutable header row per logical AI workflow run.
- Key columns: `id` (UUID PK), `trace_id` (unique opaque server correlation ID), `logical_run_key` (optional unique thread correlation key), `actor_type` (`CHECK (actor_type = 'AI_SYSTEM')`), `initiating_role`, `workflow_track`, `grievance_id` (`REFERENCES app.grievances(id) ON DELETE RESTRICT`), `orchestration_version`, `policy_version`, `started_at`.
- Protected by `BEFORE UPDATE`, `BEFORE DELETE`, and `BEFORE TRUNCATE` triggers (`app.prevent_ai_audit_mutation()`).

### 2. `app.ai_execution_events`
- Stores the append-only chronological event stream for each run.
- Strictly typed bounded columns only — **zero `json` or `jsonb` columns** exist on either table.
- Concurrency-safe gapless sequencing: `trg_ai_execution_events_prepare_insert` acquires a transaction-scoped `pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended(NEW.run_id::text, 65012))` (requiring no `UPDATE` privilege on `app.ai_execution_runs`) and assigns `sequence_number` atomically when omitted.
- Replay protection: `UNIQUE (run_id, event_key)` and `UNIQUE (run_id, sequence_number)` paired with `INSERT ... ON CONFLICT (run_id, event_key) DO NOTHING`.
- Event types: `RUN_STARTED`, `AGENT_COMPLETED`, `AGENT_FAILED`, `POLICY_EVALUATED`, `AUTHORIZATION_DENIED`, `CLARIFICATION_REQUIRED`, `CONFIRMATION_REQUIRED`, `CITIZEN_CONFIRMED`, `CITIZEN_DECLINED`, `HUMAN_REVIEW_REQUIRED`, `MODEL_FALLBACK`, `RUN_PAUSED`, `RUN_RESUMED`, `RUN_COMPLETED`, `RUN_FAILED`.

## Security & Least-Privilege Posture

- Row Level Security (RLS) is enabled on both tables with zero permissive policies for client roles.
- All privileges on both tables and trigger functions are revoked from `PUBLIC`, `anon`, and `authenticated`.
- All trigger functions are `SECURITY INVOKER` with fixed `SET search_path = pg_catalog`.
- Application runtime roles require only `SELECT, INSERT` on `app.ai_execution_runs` and `app.ai_execution_events` (never `UPDATE`, `DELETE`, or `TRUNCATE`).

## Operational Behavior

- Default rollout flag: `AI_AUDIT_ENABLED=false` (returns `NoOpAIAuditService` with zero DB queries until Migration 012 is applied to hosted Supabase).
- When `AI_AUDIT_ENABLED=true`:
  - Every audit write executes in a short-lived dedicated DB transaction that commits and closes immediately (never held open during Ollama inference, Sarvam transcription, Langfuse export, or human confirmation waits).
  - Mandatory audit persistence failures **fail closed** with sanitized `AIAuditPersistenceError` (HTTP `503`), preventing successful AI responses when audit logging is broken.
  - Unauthorized checkpoint resume attempts record an isolated standalone `AUTHORIZATION_DENIAL` run without touching the legitimate citizen's audit history.
