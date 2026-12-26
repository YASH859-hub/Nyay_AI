# Authorization Matrix (Phase 4B & Phase 5)

Authorization decisions are computed deterministically per request from PostgreSQL (`app.profiles` + active rows in `app.department_memberships`) with zero cross-request role caching. Mutating workflow handlers acquire deterministic `FOR UPDATE` locks across the grievance, actor/target profiles, actor/target department memberships, and active assignment before evaluating state, idempotency replay permissions, or writes.

## Public vs Authenticated Endpoints

| Endpoint | Dependency | Unauthenticated | Inactive / Missing Profile | Allowed Roles |
| --- | --- | --- | --- | --- |
| `GET /health` | None | `200` | N/A | Public |
| `GET /api/v1/categories*`, `/departments*`, `/talukas*` | None | `200` | N/A | Public reference data |
| `POST /api/v1/policy/preview` | None | `200` | N/A | Public stateless policy preview |
| `GET /api/v1/auth/me` | `require_active_user` | `401` (`WWW-Authenticate: Bearer`) | `403` | Any active `CITIZEN`, `STAFF`, `ADMIN` |
| `GET /api/v1/profiles/me`, `PATCH /api/v1/profiles/me` | `require_citizen` | `401` | `403` | Active `CITIZEN` only |
| `POST /api/v1/grievances` | `require_citizen` + complete profile + `Idempotency-Key` | `401` | `403` (`409` if incomplete) | Active complete `CITIZEN` only |
| `GET /api/v1/grievances/me`, `/{grievance_id}`, `/{grievance_id}/timeline`, `/{grievance_id}/feedback`, `/track/{tracking_number}` | `require_citizen` + owner scope | `401` | `403` (`404` if not owner) | Active `CITIZEN` owner only |
| `POST /api/v1/grievances/{grievance_id}/confirm-resolution`, `/dispute`, `/reopen` | `require_citizen` + `Idempotency-Key` | `401` | `403` (`404` if not owner) | Active `CITIZEN` owner only (owner retains sensitive post-resolution review rights; replays rejected if deactivated) |
| `GET /api/v1/staff/grievances`, `/{grievance_id}`, `/{grievance_id}/workflow` | `require_authorized_department_staff` | `401` | `403` (`404` out-of-scope detail) | Active `STAFF` with active `OFFICER` or `SUPERVISOR` membership (confidential fields & `latest_reopening.reason` scoped by supervisor / current assignee / resolution author vs peer) |
| `GET /api/v1/departments/{department_id}/officers`, `/workload` | `require_department_staff` + DB `SUPERVISOR` check | `401` | `403` | Active `STAFF` with active `SUPERVISOR` membership in exact `{department_id}` |
| `GET /api/v1/staff/grievances/assigned-to-me` | `require_authorized_department_staff` + `OFFICER` role | `401` | `403` | Active `STAFF` with active `OFFICER` membership |
| `POST /api/v1/staff/grievances/{grievance_id}/assign`, `/reassign` | `require_department_staff` + `Idempotency-Key` | `401` | `403` (`404` out-of-scope grievance) | Active `STAFF` `SUPERVISOR` in grievance department (`assign` allows `SUBMITTED` and `REOPENED`) |
| `POST /api/v1/staff/grievances/{grievance_id}/start`, `/resolve` | `require_department_staff` + `Idempotency-Key` | `401` | `403` (`404` out-of-scope grievance) | Currently assigned active `OFFICER` (blocked `403` if sensitive; stale replays rejected `403` on ownership loss) |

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
