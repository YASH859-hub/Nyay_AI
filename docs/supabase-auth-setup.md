# Supabase Auth Setup

## 1. Authentication settings

In the Supabase Dashboard, open **Authentication** and review **Providers**.

## 2. Email/password

Enable **Email** with **Password**. Review password and email confirmation settings.
Do not enable service-role browser access or weaken RLS for development.

## 3. Redirect URLs

For local development, add placeholders such as:

- `http://localhost:<frontend-port>/auth/callback`
- `http://127.0.0.1:<frontend-port>/auth/callback`

Do not copy secrets into source control or documentation.

## 4. Email confirmation

Understand whether sign-up requires confirmed email. A confirmation requirement is
separate from profile provisioning. Profile creation is triggered after Auth creates
the user record.

## 5. Project credentials

Copy the project URL and frontend publishable key only into the approved environment
configuration. Never copy a service-role key, database password, JWT secret, or
session token into frontend environment files.

Legacy `anon` keys are not service-role keys, but they must still not receive direct
write privileges on identity tables. The migration revokes table access from
`authenticated` and `anon`.

## 6. Review and execute the migration

Open Supabase SQL Editor and review:

- `scripts/sql/migrations/004_identity_schema.sql`

Execute it manually once. It validates reference tables and `auth.users` types,
creates the two tables, triggers, indexes, RLS settings, and privilege revocations.
It does not alter hosted reference data or insert test users.

## 7. Verify

Run the read-only SQL:

- `scripts/sql/verification/phase_4a_identity.sql`

Confirm:

- `app.profiles` exists.
- `app.department_memberships` exists.
- Both tables have RLS enabled.
- Public, `anon`, and `authenticated` have no table privileges.
- One provisioning trigger is registered on `auth.users`.
- Timestamp and eligibility triggers are registered.
- Profile and membership counts are empty or valid.

Run locally:

```powershell
uv run python -m scripts.verify_identity
```

This reports pending migration state accurately and must not be interpreted as PASS
until the hosted migration has been applied and all checks succeed.

## 8. Profile synchronization

After migration, create a disposable test account only in a local/Supabase test
environment. Confirm exactly one profile exists with `CITIZEN`, `mr`, and active
defaults. Do not inspect or print real email, phone, metadata, or tokens.

If a hosted user predates the trigger, review and execute the separately stored
backfill:

- `scripts/sql/admin/004_backfill_missing_profiles.sql`

The script creates only missing profiles and does not change existing roles or
activation flags.

## 9. Troubleshooting

An `AFTER INSERT` trigger failure can block Supabase registration. Check trigger
existence and function errors in the Supabase database logs. Do not disable RLS or
revoke constraints to work around a failure. Review the exact trigger and restore
the least-privileged function configuration.

## 10. Deployment versus local testing

Supabase SQL Editor changes are hosted deployment operations. Disposable local
PostgreSQL mutation tests require an explicit `TEST_DATABASE_URL` and must reject
hosted/production hosts. Read-only hosted verification never changes records.


## 11. Backend JWT Verification Mode Check (Phase 4B)

1. Confirm whether your Supabase project publishes asymmetric keys at `https://<project-ref>.supabase.co/auth/v1/.well-known/jwks.json`.
2. If JWKS contains asymmetric keys (`ES256` / `RS256`), set `SUPABASE_AUTH_VERIFICATION_MODE=jwks` and `SUPABASE_URL` in `backend/.env`.
3. If your project uses legacy symmetric `HS256` (`{"keys": []}`), configure `SUPABASE_AUTH_VERIFICATION_MODE=remote_get_user` alongside `SUPABASE_URL` and `SUPABASE_PUBLISHABLE_KEY`, or migrate signing keys cleanly in Supabase Dashboard before switching to `jwks`.
4. Never copy the JWT secret or service-role key for normal token verification, and verify read-only status with `scripts/sql/verification/phase_4b_auth.sql` and `uv run python -m scripts.verify_auth --hosted`.
