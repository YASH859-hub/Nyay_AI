# Authorization Matrix (Phase 4B)

Authorization decisions are computed deterministically per request from PostgreSQL (`app.profiles` + active rows in `app.department_memberships`) with zero cross-request role caching.

## Public vs Authenticated Endpoints

| Endpoint | Dependency | Unauthenticated | Inactive / Missing Profile | Allowed Roles |
| --- | --- | --- | --- | --- |
| `GET /health` | None | `200` | N/A | Public |
| `GET /api/v1/categories*`, `/departments*`, `/talukas*` | None | `200` | N/A | Public reference data |
| `POST /api/v1/policy/preview` | None | `200` | N/A | Public stateless policy preview |
| `GET /api/v1/auth/me` | `require_active_user` | `401` (`WWW-Authenticate: Bearer`) | `403` | Any active `CITIZEN`, `STAFF`, `ADMIN` |

## Composable FastAPI Dependencies (`backend/app/api/auth_dependencies.py`)

| Dependency | Platform Role Requirement | Department Membership Requirement |
| --- | --- | --- |
| `get_current_user` | Verified active profile (`CITIZEN`, `STAFF`, `ADMIN`) | Loaded active rows only |
| `require_authenticated_user` / `require_active_user` | `is_active = true` | Loaded active rows only |
| `require_citizen` | `platform_role == "CITIZEN"` and `is_active = true` | Always none |
| `require_staff` | `platform_role in {"STAFF", "ADMIN"}` and `is_active = true` | None required |
| `require_admin` | `platform_role == "ADMIN"` and `is_active = true` | None required |
| `require_department_membership(dept_id?)` | `STAFF` or `ADMIN`, active | Active `OFFICER` or `SUPERVISOR` in exact `dept_id` |
| `require_department_officer(dept_id?, allow_supervisor=False)` | `STAFF` or `ADMIN`, active | Active `OFFICER` (or `SUPERVISOR` if `allow_supervisor=True`) in exact `dept_id` |
| `require_department_supervisor(dept_id?)` | `STAFF` or `ADMIN`, active | Active `SUPERVISOR` in exact `dept_id` |
| `require_any_department_role(allowed_roles=None)` | `STAFF` or `ADMIN`, active | At least one active membership matching `allowed_roles` |

Notes:
- Inactive memberships (`app.department_memberships.is_active = false`) never grant permissions.
- Holding `ADMIN` platform role does **not** bypass department membership checks unless an endpoint explicitly chooses not to enforce department membership.
- Auth configuration or upstream JWKS/DB outages return `503` fail-closed.
