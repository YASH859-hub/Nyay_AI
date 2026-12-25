# Phase 5C — Manual Hosted Supabase Deployment & Read-Only Verification Guide

> **Safety Notice**: Migration `008_grievance_feedback.sql` has **NOT** been applied to hosted Supabase. Review GitHub Actions `.github/workflows/phase-5c-postgres.yml` and `.github/workflows/verify.yml` green runs on `dev/yash` before applying manually in the Supabase SQL Editor. Never execute `scripts/sql/rollback/008_grievance_feedback.sql` on hosted Supabase.

## 1. Preconditions

1. Migrations `004_identity_schema.sql`, `006_grievance_foundation.sql`, and `007_grievance_workflow.sql` are already applied and verified on hosted Supabase.
2. Dedicated PostgreSQL 17 CI workflow (`.github/workflows/phase-5c-postgres.yml`) and foundation workflow (`.github/workflows/verify.yml`) have both passed cleanly on GitHub Actions.

## 2. Manual Migration Execution (Supabase SQL Editor)

Execute `scripts/sql/migrations/008_grievance_feedback.sql` verbatim as one transaction in the Supabase SQL Editor.

What it performs safely inside a single transaction:
- Validates prerequisites (`app` / `auth` schemas, `anon` / `authenticated` roles, and `004`/`006`/`007` prerequisite tables).
- Creates additive tables `app.grievance_feedback`, `app.grievance_reopenings`, and `app.grievance_feedback_requests` (`37` columns total, `11` `ON DELETE RESTRICT` foreign keys including composite FK `(related_feedback_id, grievance_id, resolution_id, citizen_id)`).
- Enables Row-Level Security (`ROW LEVEL SECURITY`) with zero client policies and revokes all table, column, and function privileges from `PUBLIC`, `anon`, and `authenticated`.
- Creates `4` `SECURITY INVOKER SET search_path = ''` trigger functions and `9` immutability/cross-table integrity triggers.
- Runs `$verify$` catalog assertions (`11` FKs, `15` indexes, `25` CHECK constraints, `9` triggers, `4` functions, zero exposed privileges) before committing.

## 3. Complete Automated Read-Only Verification Script

Execute `scripts/sql/verification/phase_5c_grievance_feedback.sql` verbatim in the Supabase SQL Editor. It runs strictly inside `BEGIN TRANSACTION READ ONLY; ... ROLLBACK;` and reports:
- Query `04`: `phase_5c_schema_and_security_ready = true` (`bad_columns = 0`, `valid_fks = 11`, `valid_indexes = 15`, `valid_checks = 25`, `invalid_triggers = 0`, `invalid_functions = 0`, `exposed_table_privileges = 0`, `exposed_column_privileges = 0`, `prerequisites_intact = true` confirming `20` departments, `30` categories, `800` history rows, `16` talukas)
- Query `05`: `phase_5c_feedback_integrity_ready = true` (`orphan_feedback = 0`, `invalid_reopenings = 0`, `cross_citizen_feedback = 0`, `duplicate_feedback = 0`, `duplicate_reopenings = 0`, `missing_feedback_request_outcomes = 0`, `missing_reopening_request_outcomes = 0`, `cross_scope_request_outcomes = 0`, `mismatched_request_outcomes = 0`, `dispute_requests_missing_reopening = 0`, `reopen_requests_invalid_feedback = 0`, `terminal_with_active_assignment = 0`, `reopened_with_active_assignment = 0`, `sla_violations = 0`)

## 4. Quick Read-Only Spot-Check Queries (Supabase SQL Editor)

All queries below are read-only and emit zero PII, grievance text, feedback reasons, tokens, or credentials:

```sql
-- Check Phase 5C table existence, RLS status, and zero client/PUBLIC privileges
SELECT
    c.relname AS table_name,
    c.relrowsecurity AS rls_enabled,
    (SELECT COUNT(*) FROM pg_catalog.pg_policies p WHERE p.schemaname = 'app' AND p.tablename = c.relname) AS client_policies,
    pg_catalog.has_table_privilege('anon', c.oid, 'SELECT') AS anon_select,
    pg_catalog.has_table_privilege('authenticated', c.oid, 'SELECT') AS authenticated_select
FROM pg_catalog.pg_class c
JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = 'app'
  AND c.relname IN ('grievance_feedback', 'grievance_reopenings', 'grievance_feedback_requests')
ORDER BY c.relname;

-- Check shared reference & operational baseline integrity after applying 008
SELECT
    (SELECT COUNT(*) FROM app.department_directory) AS departments,
    (SELECT COUNT(*) FROM app.grievance_category_master) AS categories,
    (SELECT COUNT(*) FROM app.mock_grievance_history) AS mock_history,
    (SELECT COUNT(*) FROM app.talukas) AS talukas,
    (SELECT COUNT(*) FROM app.grievance_feedback) AS feedback_rows,
    (SELECT COUNT(*) FROM app.grievance_reopenings) AS reopening_rows,
    (SELECT COUNT(*) FROM app.grievance_feedback_requests) AS feedback_request_rows;
```

## 5. Opt-In Read-Only Python Hosted Verifier

Run only after Migration `008` is deployed and verified in SQL Editor:

```powershell
$env:RUN_HOSTED_FEEDBACK_VERIFICATION = "true"
uv run python -m scripts.verify_grievance_feedback --hosted
Remove-Item Env:RUN_HOSTED_FEEDBACK_VERIFICATION
```

Expected output:
- `Mandatory checks passed: 8/8`
- `Mandatory checks failed: 0`
- `Mandatory checks skipped: 0`
- `FINAL RESULT: PASS`
