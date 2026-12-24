# Phase 5B PostgreSQL 17 CI Verification

Phase 5B database integration, trigger enforcement, fault injection, and Migration 007 reapplication run cleanly inside GitHub Actions (`.github/workflows/phase-5b-postgres.yml`) against a disposable `pgvector/pgvector:pg17` container on port `54331`.

## CI Pipeline Stages

1. **PostgreSQL 17 Service & Preflight (`pre-marker`)** — verifies `postgres` service connectivity, PostgreSQL 17 engine version, and disposable environment guards (`TEST_DISPOSABLE_MUTATION=true`, `TEST_DATABASE_MARKER=nyay_grievance_test_v1`, loopback host, zero hosted credentials).
2. **Bootstrap & Prerequisite Schema (`post-marker`, `identity-ready`)** — runs `scripts/sql/test/init_grievance_test.sql`, `004_identity_schema.sql`, and `006_grievance_foundation.sql`.
3. **BASELINE A Fingerprint & Migration 007 Double-Apply** — captures pre-007 table digests, executes `007_grievance_workflow.sql` twice back-to-back with `ON_ERROR_STOP=1`, and confirms shared tables remain untouched.
4. **Initial SQL Verification (`phase_5b_grievance_workflow.sql`)** — validates all 4 workflow tables, 16 `RESTRICT` foreign keys, 11 valid indexes, 22 semantic check constraints, 11 triggers, 4 `SECURITY INVOKER` functions, RLS isolation, and zero client grants.
5. **BASELINE B Preservation Fixture & PostgreSQL Suites** — runs:
   - `backend/tests/test_grievance_workflow_integration.py` (concurrency `FOR UPDATE` race, e2e lifecycle, sensitive restrictions)
   - `backend/tests/test_grievance_workflow_fault_injection.py` (preflight drift, guarded rollback refusal, trigger/index bypass attempts)
   - `backend/tests/test_grievance_workflow_verifier_fault_injection.py` (verifier detection of disabled RLS, client grants, dropped partial unique index, tautology check constraints)
   - `python -m scripts.verify_grievance_workflow --docker` (twice, asserting 25/25 PASS)
6. **JUnit Gate, Final SQL Audit & BASELINE B Preservation** — asserts zero skipped/failed/error tests and clean post-test parent database preservation.
