# Nyay Saathi API Reference

Base URL: `http://localhost:8000/api/v1`

Phase 3 exposes only public reference discovery data. It does not expose
historical grievances, policy flags, officer data, or action execution.

## Endpoints

| Method | Path | Success |
|---|---|---|
| GET | `/categories` | 200 paginated categories |
| GET | `/categories/{category_id}` | 200 category detail |
| GET | `/departments` | 200 paginated departments |
| GET | `/departments/{department_id}` | 200 department detail |
| GET | `/departments/{department_id}/categories` | 200 paginated categories |
| GET | `/talukas` | 200 paginated talukas |
| GET | `/talukas/validate?name=...` | 200 validation result |

Pagination uses `page` (default 1) and `page_size` (default 20, maximum 100).

## Error envelope

```json
{
  "error": {
    "code": "RESOURCE_NOT_FOUND",
    "message": "The requested resource was not found."
  }
}
```

Codes include `VALIDATION_ERROR`, `RESOURCE_NOT_FOUND`,
`DATA_INTEGRITY_ERROR`, `SERVICE_UNAVAILABLE`, and
`INTERNAL_SERVER_ERROR`.

Legacy `/health`, `/api/v1/health/database`, and
`/api/v1/policy/preview` remain available.


## Authenticated Identity Endpoint (Phase 4B)

### `GET /api/v1/auth/me`

Requires `Authorization: Bearer <supabase_access_token>` (`HTTPBearer` scheme).

- **200 OK**: Returns `CurrentUserResponse` (`user_id`, `display_name`, `platform_role`, `preferred_language`, `taluka_name`, `is_active`, `department_memberships`) with `Cache-Control: no-store, private` and `Pragma: no-cache`.
- **401 Unauthorized**: Missing, malformed, invalid, or expired token (includes `WWW-Authenticate: Bearer`).
- **403 Forbidden**: Authenticated subject has no profile row or `is_active = false`.
- **503 Service Unavailable**: Authentication configuration, JWKS upstream, or identity database is unavailable.

All Phase 3 public reference endpoints (`/api/v1/categories*`, `/api/v1/departments*`, `/api/v1/talukas*`), `/health`, and `/api/v1/policy/preview` remain publicly accessible without authentication.
