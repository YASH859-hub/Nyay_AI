# Frontend integration

Set `VITE_API_BASE_URL=http://localhost:8000/api/v1`.

The backend and frontend should run on the same developer machine for normal
local development. On separate devices, use an explicitly approved private
development network and add only that frontend origin to CORS configuration.
Do not expose the backend publicly or distribute database credentials.

Use Axios and TanStack Query. Dynamic path identifiers must be encoded with
`encodeURIComponent`. Never place database or API credentials in frontend code.

Allowed local origins are `http://localhost:5173` and
`http://127.0.0.1:5173`. Swagger is at `/docs`, ReDoc at `/redoc`, and
OpenAPI JSON at `/openapi.json`.

Reference API calls:

- `getCategories`
- `getCategory`
- `getDepartments`
- `getDepartment`
- `getDepartmentCategories`
- `getTalukas`
- `validateTaluka`

Unknown location validation returns HTTP 200 with `valid=false`.
Unknown category and department identifiers return HTTP 404.
