# Supabase JWT Authentication (Phase 4B)

Nyay Saathi delegates credential storage, login, email verification, and token issuance to Supabase Auth. The FastAPI backend validates incoming user access tokens (`Authorization: Bearer <token>`) and resolves authorization state from PostgreSQL (`app.profiles` and `app.department_memberships`).

## Verification Modes

FastAPI supports two explicit server-side verification modes via `SUPABASE_AUTH_VERIFICATION_MODE` (no silent fallback between modes):

1. **`jwks` (Default, Recommended for Asymmetric Keys)**
   - Fetches public signing keys from `SUPABASE_JWKS_URL` (default `https://<project-ref>.supabase.co/auth/v1/.well-known/jwks.json`).
   - Enforces `SUPABASE_JWT_ALLOWED_ALGORITHMS` (default `["ES256", "RS256"]`; rejects `alg=none`, symmetric `HS*`, and mismatched JWK key types/curves).
   - Caches validated JWKs in memory for `SUPABASE_JWKS_CACHE_TTL_SECONDS` (default `300`), performs single-flight refreshes, and enforces `SUPABASE_JWKS_REFRESH_COOLDOWN_SECONDS` (default `10.0`) on unknown `kid`s to prevent refresh storms.
2. **`remote_get_user` (Explicit Legacy Symmetric Mode)**
   - Use ONLY if the Supabase project signs access tokens using legacy symmetric `HS256` where the public JWKS endpoint returns `{"keys": []}`.
   - Calls `GET <issuer>/user` with `apikey: SUPABASE_PUBLISHABLE_KEY` and `Authorization: Bearer <token>` (never requires `SUPABASE_SECRET_KEY` / service role).

## Supabase Access Token Contract

Required claims validated on every request:

| Claim | Rule | Why |
| --- | --- | --- |
| Signature | Verified via trusted JWKS key or remote Auth API | Authenticity of caller identity |
| `iss` | Exact match with `SUPABASE_JWT_ISSUER` (`<SUPABASE_URL>/auth/v1`) | Prevents cross-project token replay |
| `aud` | Must match `SUPABASE_JWT_AUDIENCE` (`authenticated`) | Rejects wrong-audience tokens |
| `exp`, `iat` | Required timestamps; bounded `leeway`; `iat` future skew bounded; `exp > iat` | Enforces finite token lifetime |
| `nbf` | Validated when present | Honors delayed-activation tokens |
| `sub` | Valid UUID mapped to `app.profiles.id` | Authoritative subject identity |
| `role` | Strictly `"authenticated"` | Rejects `anon`, `service_role`, and admin API keys |
| `is_anonymous` | Rejected when `true` | Blocks anonymous sessions |
| `token_type` | Rejected when `"refresh"` | Prevents refresh tokens from acting as access tokens |
| `session_id` | Extracted and validated as UUID when present | Correlates Supabase session logs |

Never trust JWT `user_metadata` or `app_metadata` for platform or department authorization. All roles come strictly from PostgreSQL.

## Manual Environment Variables (`backend/.env`)

Configure these manually without committing credentials:

```env
SUPABASE_URL=https://<your-project-ref>.supabase.co
SUPABASE_PUBLISHABLE_KEY=<your-publishable-key>
SUPABASE_AUTH_VERIFICATION_MODE=jwks
SUPABASE_JWT_ISSUER=https://<your-project-ref>.supabase.co/auth/v1
SUPABASE_JWT_AUDIENCE=authenticated
SUPABASE_JWKS_URL=https://<your-project-ref>.supabase.co/auth/v1/.well-known/jwks.json
SUPABASE_JWT_ALLOWED_ALGORITHMS=["ES256","RS256"]
SUPABASE_JWKS_CACHE_TTL_SECONDS=300
SUPABASE_JWKS_TIMEOUT_SECONDS=5.0
SUPABASE_JWT_LEEWAY_SECONDS=30
```

## Offline vs Docker Verification Isolation

- `uv run python -m scripts.verify_auth --offline` (10 mandatory checks) and `uv run python -m scripts.verify_auth --docker` (14 mandatory checks) verify `unconfigured_auth_503` using an isolated unconfigured `Settings` instance immune to both `backend/.env` and temporary shell overrides (e.g., `SUPABASE_URL`), a locally generated synthetic ES256 token, and strict outbound HTTP + database guards. See `docs/local-auth-testing.md` for full PowerShell commands and variable cleanup.
