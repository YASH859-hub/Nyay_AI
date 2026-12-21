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
