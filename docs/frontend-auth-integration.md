# Frontend Auth Integration Guide (Phase 4B)

1. **Authenticate via Supabase Auth in the Frontend**:
   - Use `@supabase/supabase-js` with `VITE_SUPABASE_URL` and the frontend **publishable (`anon`)** key only.
   - Never expose `SUPABASE_SECRET_KEY` / `service_role` in frontend source code or Vite environment variables.
2. **Send User Access Token to FastAPI**:
   ```ts
   const { data: { session } } = await supabase.auth.getSession();
   const response = await fetch(`${API_BASE_URL}/api/v1/auth/me`, {
     headers: {
       Authorization: `Bearer ${session?.access_token ?? ""}`,
     },
   });
   ```
3. **Use `/api/v1/auth/me` as Role Source of Truth**:
   - `200 OK`: Returns `{ user_id, display_name, platform_role, preferred_language, taluka_name, is_active, department_memberships }`.
   - `401 Unauthorized`: Access token missing, expired, or invalid (`WWW-Authenticate: Bearer`). Refresh Supabase session or redirect to login.
   - `403 Forbidden`: Authenticated user lacks an active profile or required department/platform role.
   - `503 Service Unavailable`: Auth verification service or database temporarily unavailable; surface retry UI without assuming permissions.
4. **Never Self-Assign Roles**:
   - Ignore `user_metadata` role fields for authorization decisions; drive frontend navigation from `/api/v1/auth/me`.
