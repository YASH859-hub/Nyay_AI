# Phase 5B PostgreSQL 17 CI Verification

Phase 5B database integration, synchronized multi-session concurrency races, trigger enforcement, fault injection, and Migration 007 reapplication run inside GitHub Actions (`.github/workflows/phase-5b-postgres.yml`) against a disposable `pgvector/pgvector:pg17` container on port `54331`.

## CI Pipeline Stages

1. **PostgreSQL 17 Service & Preflight (`pre-marker`)** — verifies `postgres` service connectivity, PostgreSQL 17 engine version, and disposable environment guards (`TEST_DISPOSABLE_MUTATION=true`, `TEST_DATABASE_MARKER=nyay_grievance_test_v1`, loopback host, zero hosted credentials).
2. **Bootstrap & Prerequisite Schema (`post-marker`, `identity-ready`)** — runs `scripts/sql/test/init_grievance_test.sql`, `004_identity_schema.sql`, and `006_grievance_foundation.sql`.
3. **BASELINE A Fingerprint & Migration 007 Double-Apply** — captures pre-007 table digests, executes `007_grievance_workflow.sql` twice back-to-back with `ON_ERROR_STOP=1`, and confirms shared tables remain untouched.
4. **Initial SQL Verification (`phase_5b_grievance_workflow.sql`)** — runs `verify_phase_5b_postgres.py verify-sql`, which executes `phase_5b_grievance_workflow.sql` directly over Psycopg raw SQL result sets and asserts `phase_5b_schema_and_security_ready = true` and `phase_5b_workflow_integrity_ready = true` (4 workflow tables, 16 exact `RESTRICT` foreign keys, 11 valid indexes, 22 semantic regex check constraints, 11 triggers, 4 `SECURITY INVOKER` functions with empty `search_path`, RLS isolation, and zero client privileges).
5. **BASELINE B Preservation Fixture & PostgreSQL Suites** — runs:
   - `backend/tests/test_grievance_workflow_integration.py` (e2e lifecycle, historical idempotent replay consistency, `Officer A -> B -> A` ownership check, confidential peer scoping, sensitive restrictions)
   - `backend/tests/test_grievance_workflow_concurrency.py` (synchronized multi-thread PostgreSQL 17 concurrency and deterministic deactivation ordering tests covering assign/assign, reassign/start, reassign/resolve, officer/supervisor/profile deactivation races respecting `profiles -> department_memberships` lock order, and stale `expected_version` races)
   - `backend/tests/test_grievance_workflow_fault_injection.py` (preflight drift, guarded rollback refusal, raw driver SQL transaction atomicity via `execute_migration_007_in_transaction`, trigger/index bypass attempts)
   - `backend/tests/test_grievance_workflow_verifier_fault_injection.py` (verifier detection of disabled RLS, client grants, dropped partial unique index, tautology check constraints, and SQL verifier failure modes)
   - `python -m scripts.verify_grievance_workflow --docker` (twice, asserting 25/25 PASS)
6. **JUnit Gate, Final SQL Audit & BASELINE B Preservation** — asserts zero skipped/failed/error tests across all four PostgreSQL suites, re-runs `verify-sql`, and verifies clean post-test parent database preservation.
