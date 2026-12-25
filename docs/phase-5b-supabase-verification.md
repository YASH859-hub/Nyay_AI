# Phase 5B — Manual Hosted Supabase Deployment & Verification Guide

> **Safety Notice**: Migration `007_grievance_workflow.sql` must be reviewed alongside green GitHub Actions CI results before being applied manually in the Supabase SQL Editor. Never run `scripts/sql/rollback/007_grievance_workflow.sql` on hosted Supabase.

## 1. Preconditions

- Confirm Migrations `004_identity_schema.sql` and `006_grievance_foundation.sql` are present and verified on hosted Supabase.
- Confirm `.github/workflows/phase-5b-postgres.yml` (including `test_grievance_workflow_concurrency` and `verify-sql`) and `.github/workflows/verify.yml` pass on `dev/yash`.

## 2. Manual Migration Execution (Supabase SQL Editor)

Execute `scripts/sql/migrations/007_grievance_workflow.sql` verbatim as one transaction in the Supabase SQL Editor.

Expected behavior:
- Runs `$prereq$` and `$preflight_security$` checks before creating any objects.
- Creates additive tables `app.grievance_assignments`, `app.grievance_resolutions`, `app.grievance_workflow_audit`, and `app.grievance_workflow_requests`.
- Enables RLS with zero client policies and revokes all table/column/function privileges from `PUBLIC`, `anon`, and `authenticated`.
- Executes `$verify$` catalog assertions (covering all 22 semantic `pg_get_expr` CHECK patterns, 16 `RESTRICT` FKs, 11 indexes, 11 triggers, and 4 `SECURITY INVOKER` functions) and commits cleanly without touching `app.grievances` (800 history rows remain untouched).

## 3. Read-Only SQL Verification Query

Execute `scripts/sql/verification/phase_5b_grievance_workflow.sql` in the Supabase SQL Editor. It runs strictly inside `BEGIN TRANSACTION READ ONLY; ... ROLLBACK;` and outputs:
- Query `09`: `phase_5b_schema_and_security_ready = true` (`bad_columns = 0`, `valid_fks = 16`, `valid_indexes = 11`, `valid_checks = 22`, `invalid_triggers = 0`, `invalid_functions = 0`, `exposed_table_privileges = 0`, `exposed_column_privileges = 0`, `prerequisites_intact = true`).
- Query `10`: `phase_5b_workflow_integrity_ready = true` (`multiple_active_assignments = 0`, `sensitive_resolutions = 0`, `invalid_officer_assignments = 0`).

## 4. Opt-In Read-Only Python Hosted Verifier

```powershell
$env:RUN_HOSTED_WORKFLOW_VERIFICATION = "true"
uv run python -m scripts.verify_grievance_workflow --hosted
Remove-Item Env:RUN_HOSTED_WORKFLOW_VERIFICATION
```

Expected final summary:
- `Mandatory checks passed: 8/8`
- `Mandatory checks failed: 0`
- `Mandatory checks skipped: 0`
- `FINAL RESULT: PASS`
