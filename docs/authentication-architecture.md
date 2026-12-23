# Authentication Architecture

## Responsibilities

Supabase Auth is authoritative for credentials, password hashing, email verification,
password reset, session issuance, access/refresh tokens, and authentication UUIDs.
It must never receive application role or department authorization metadata as a
privilege authority.

The `app` schema owns public profiles, account activation, platform roles, department
memberships, department roles, language preferences, and broad taluka preference.

FastAPI will later verify Supabase access tokens, resolve the authenticated subject,
and load authorization state from `app.profiles` and `app.department_memberships`.
Phase 4A does not implement login, token verification, RBAC middleware, or identity
API routes.

## Citizen flow

```mermaid
sequenceDiagram
    actor Citizen
    participant SDK as Supabase JS SDK
    participant Auth as Supabase Auth
    participant DB as app schema
    participant API as Future FastAPI

    Citizen->>SDK: Register or sign in
    SDK->>Auth: Auth request
    Auth->>Auth: Verify credential and issue session
    Auth->>DB: AFTER INSERT trigger creates CITIZEN profile
    SDK->>API: Bearer access token
    API->>Auth: Verify token and resolve subject in Phase 4C
    API->>DB: Load active profile and memberships
    API-->>Citizen: Authorized application response
```

Supabase Auth user metadata is never trusted for role, department, activation,
permissions, or administrator status. The provisioning trigger inserts only `NEW.id`;
database defaults establish `CITIZEN`, `mr`, and `is_active=true`.

## Officer and administrator provisioning

1. Supabase Auth creates the account.
2. The trigger creates an inactive-or-active `CITIZEN` profile according to the
   database-defined default.
3. A reviewed backend administrative process changes the platform role to `STAFF`.
4. A department membership may then be created by the backend for `OFFICER` or
   `SUPERVISOR`.
5. Administrators are provisioned by a reviewed backend administrative process.
   `ADMIN` does not grant broad unrestricted access to citizen identity or records.

Email addresses and email domains must not infer privileges.

## Platform role versus department role

`platform_role` has values `CITIZEN`, `STAFF`, or `ADMIN`. Department memberships use
`OFFICER` or `SUPERVISOR`. A user may hold different department roles in different
departments. A `CITIZEN` profile cannot hold a department membership. Active profiles
and memberships must both be active for a future authorization decision.

## JWT and account lifecycle

Phase 4C will verify token signature and issuer, validate expiry and audience, resolve
`sub` to `app.profiles.id`, and reject deactivated profiles. It must also verify every
department-scoped action against active memberships. Refreshed sessions will not alter
authorization state directly.

Deactivated profiles should deny normal application access. Existing records and
dispute rights remain preserved. Account deletion is restricted by profile
`ON DELETE RESTRICT` foreign keys; an explicit reviewed retention process must remove
or archive dependent application records before deleting an auth identity.

## Identity and AI_SYSTEM separation

AI-generated actions are audit actors in future grievance workflows. `AI_SYSTEM` is a
reserved audit actor and must never be stored as a `platform_role`. It must never
receive a login account or database membership in this phase.

## RLS and privileged connections

Both identity tables have RLS enabled and no broad Supabase client policies. The
intended client roles have no table privileges. This does not make owner, `postgres`,
service-role, or migration connections RLS-restricted. The SQLAlchemy Session Pooler
connection may bypass RLS depending on role. Phase 4E must use a restricted runtime
role and set a properly scoped authenticated identity context where RLS is relied upon.
`auth.uid()` is not automatically available or trustworthy on an ordinary SQLAlchemy
Session Pooler connection.


## Phase 4B Implementation Notes

- JWT verification runs in `backend/app/core/security.py` (`SupabaseJwtVerifier` + `SupabaseJwksClient`), accepting only allowlisted asymmetric JWKS signatures by default (`ES256`, `RS256`) or explicit `remote_get_user` mode for legacy symmetric projects.
- Identity resolution loads `app.profiles` and active `app.department_memberships` via read-only SQLAlchemy queries in `backend/app/repositories/identity.py` and `backend/app/services/authentication.py`.
- Composable authorization dependencies live in `backend/app/api/auth_dependencies.py` and back `GET /api/v1/auth/me`. See `docs/jwt-authentication.md` and `docs/authorization-matrix.md`.
