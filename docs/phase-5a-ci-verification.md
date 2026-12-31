# Phase 5A — Automated PostgreSQL 17 CI Verification

## Why This Dedicated Workflow Exists

`.github/workflows/verify.yml` runs the offline fast suite (`pytest -q backend/tests`, where `@pytest.mark.integration` tests are cleanly skipped unless `RUN_DB_INTEGRATION_TESTS=true`).

`.github/workflows/phase-5a-postgres.yml` (**Phase 5A PostgreSQL Integration**) provides an isolated GitHub-hosted PostgreSQL 17 verification environment using a `pgvector/pgvector:pg17` service container on `127.0.0.1:54331`. This verifies all live PostgreSQL checks cleanly even when a developer's local Windows Docker Desktop engine is unavailable, without touching hosted Supabase.

## Workflow Triggers & Security Posture

- **Triggers**:
  - `push` to `dev/yash` and `develop`
  - `pull_request` targeting `develop` (never `pull_request_target`)
  - Manual `workflow_dispatch`
- **Minimum Permissions**: `permissions: contents: read` only, with `persist-credentials: false`.
- **Zero Secrets / Zero Hosted Connectivity**: Uses synthetic CI-only database credentials against the local runner service (`127.0.0.1:54331/nyay_grievance_test`) and refuses execution if hosted `SUPABASE_*` or non-local `DATABASE_URL` variables are present.

## Database Bootstrap & Execution Order

On every run, the `grievance-postgres` job executes in strict sequential order via `scripts/ci/verify_phase_5a_postgres.py` and `psql -v ON_ERROR_STOP=1`:

1. **PostgreSQL 17 Preflight (`pre-marker`)**: Verifies `127.0.0.1:54331`, `nyay_grievance_test` role & database, PostgreSQL major version `17`, and `vector` extension availability.
2. **Test Harness & Identity Initialization**: Applies `scripts/sql/test/init_grievance_test.sql`, verifies `app.test_environment_marker.marker = 'nyay_grievance_test_v1'` (`post-marker`, before migration 004, rejecting missing/empty/wrong/extra rows), applies `scripts/sql/migrations/004_identity_schema.sql`, and verifies identity tables and `provision_auth_profile` trigger (`identity-ready`).
3. **BASELINE A Fingerprint**: Captures deterministic SHA-256 table counts and metadata digests across shared reference and identity tables.
4. **Migration 006 Apply & Safe Reapplication**: Executes `scripts/sql/migrations/006_grievance_foundation.sql` twice, then asserts `compare-fingerprint --scope shared` matches BASELINE A with zero leaked roles, databases, or idle-in-transaction sessions.
5. **Initial Read-Only SQL Audit**: Executes `scripts/sql/verification/phase_5a_grievances.sql` (`BEGIN TRANSACTION READ ONLY; ... ROLLBACK;`) and asserts both `phase_5a_schema_and_security_ready = true` and `data_integrity_ready = true`. Optional Migration 005 (`app.grievance_history_embeddings`) is handled via `to_regclass()` and `pg_catalog.query_to_xml()`, so Phase 5A verification passes whether or not 005 is present.
6. **PostgreSQL 17 Canonical Schema & Expression Checks**: Migration 006 (`$verify$`), `phase_5a_grievances.sql`, and `scripts/verify_grievances.py` accept authentic PostgreSQL 17 `pg_get_expr()` output (e.g., `::text` casts on regex/literal checks, double-precision interval coercion in fixed 24-hour SLA expressions, balanced outer parentheses, and partial index predicates) while rejecting weakened constraints (`CHECK (true)`, `OR true`, extra enums, or `ON DELETE CASCADE`).
7. **Synthetic Preservation Fixture & BASELINE B**: Seeds non-colliding synthetic citizen, staff officer, regular grievance, sensitive grievance, and initial `SUBMITTED` events via `seed-preservation`, then captures BASELINE B (`capture-fingerprint`).
8. **Live PostgreSQL Integration & Fault-Injection Suites (with JUnit XML)**:
   - `backend/tests/test_grievance_integration.py`
   - `backend/tests/test_grievance_fault_injection.py`
   - `backend/tests/test_grievance_verifier_fault_injection.py` (including T01–T80)
9. **Repeated Docker Verifier Execution**: Runs `python -m scripts.verify_grievances --docker` twice consecutively (`25/25` checks on isolated child databases).
10. **Anti-False-Positive Gates**:
    - `check-junit`: Fails if any expected JUnit XML file is missing, unreadable, collects zero tests, fails/errors, or silently skips any test.
    - `verify-sql`: Re-runs `phase_5a_grievances.sql` and asserts all zero-violation counters and readiness booleans.
    - `compare-fingerprint --scope full`: Confirms BASELINE B tables, triggers, indexes, constraints, RLS states, privileges, synthetic grievances/events, and zero leaked child DBs/roles/idle transactions remain identical.
11. **Sanitized Step Summary (`if: always()`)**: Publishes per-stage status (`PASS` / `FAIL` / `SKIPPED` / `NOT RUN`) and JUnit counts to `GITHUB_STEP_SUMMARY` without ever logging secrets, connection strings, raw complaint text, or vectors.

## Local PowerShell Offline Verification

Validate workflow YAML alignment, CI helper logic, and offline unit tests locally before pushing:

```powershell
uv pip check
uv run python -m compileall -q backend/app backend/tests scripts
uv run python -m pytest backend/tests -q -m "not integration"
uv run python -m pytest backend/tests/test_grievance_ci.py -vv -m "not integration"
uv run python -m scripts.verify_grievances
git diff --check
```

## Triggering & Interpreting CI Results on GitHub

- Push `dev/yash` or open the workflow **Actions -> Phase 5A PostgreSQL Integration -> Run workflow** on GitHub.
- Inspect the **Summary** tab of the workflow run for the stage status table, JUnit XML suite counts, SQL audit booleans, repeated verifier status, and BASELINE B preservation verdict.
- Do not apply `scripts/sql/migrations/006_grievance_foundation.sql` manually to hosted Supabase until **Phase 5A - PostgreSQL 17 Verification** passes cleanly (`PASS` across all stages and 0 skipped integration/fault-injection tests) and read-only preflight checks confirm all prerequisites exist in Supabase.
