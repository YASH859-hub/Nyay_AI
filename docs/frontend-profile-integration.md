# Frontend Profile & Role Integration Guide (Phase 4C — For Haroon)

## 1. Authentication & Role Routing Flow

After Supabase Email/Password sign-in, obtain `session.access_token` and call `GET /api/v1/auth/me`:

| Condition | Recommended Frontend Route |
| --- | --- |
| Unauthenticated / signed out | `/login` |
| Active `CITIZEN` with `profile_complete === false` | `/complete-profile` |
| Active `CITIZEN` with `profile_complete === true` | `/citizen/dashboard` |
| Active `STAFF` with `OFFICER` membership | `/officer/dashboard` |
| Active `STAFF` with `SUPERVISOR` membership | `/supervisor/dashboard` |
| Active `ADMIN` | `/admin/dashboard` |
| Active `STAFF` with empty `department_memberships` | `/access-restricted` |
| Inactive user (`403` from `/auth/me`) | `/access-restricted` |

Note: A `STAFF` user may hold **multiple** entries in `department_memberships` (e.g., `OFFICER` in `D001`, `SUPERVISOR` in `D002`). Render a department switcher / selector rather than assuming index `[0]` is the only assignment. Staff and `ADMIN` users bypass `/complete-profile`.

## 2. Citizen Profile Screen

Populate the Taluka dropdown from `GET /api/v1/talukas` (handling `page` / `has_next` pagination). Escape rendered text through React JSX interpolation and avoid raw `dangerouslySetInnerHTML`.

### `GET /api/v1/profiles/me`

```ts
const response = await fetch(`${API_BASE_URL}/api/v1/profiles/me`, {
  headers: {
    Authorization: `Bearer ${accessToken}`,
  },
});
```

### `PATCH /api/v1/profiles/me`

```ts
const response = await fetch(`${API_BASE_URL}/api/v1/profiles/me`, {
  method: "PATCH",
  headers: {
    Authorization: `Bearer ${accessToken}`,
    "Content-Type": "application/json",
  },
  body: JSON.stringify({
    display_name: "Rahul Patil",
    preferred_language: "mr",
    taluka_name: "Nanded",
  }),
});
```

## 3. Response & State Handling

- **200 OK**: Update local profile state; redirect from `/complete-profile` to `/citizen/dashboard` when `profile_complete === true`.
- **401 Unauthorized**: Attempt Supabase session refresh (`supabase.auth.refreshSession()`); if refresh fails, clear auth state and redirect to `/login`.
- **403 Forbidden**: User is inactive or holds non-citizen role; route via `/auth/me` role or `/access-restricted`.
- **422 Validation Error**: Display sanitized field guidance (`error.fields`) without resetting valid inputs.
- **503 / Network Error**: Disable duplicate submit button while in-flight, keep form values, and show a retry banner.
- **Sign-out**: Call `supabase.auth.signOut()` and clear cached profile/auth context immediately.

## 4. Security Boundaries

Never query or mutate `app.profiles` or `app.department_memberships` directly from the browser via Supabase JS, never self-assign roles, never store `service_role` keys in Vite env vars, never trust `user_metadata`, and never log access/refresh tokens.
