-- Read-only verification queries for Migration 019 (Admin Governance)

SELECT
    table_name,
    row_security_active
FROM pg_catalog.pg_tables
WHERE schemaname = 'app'
  AND table_name IN ('admin_audit_events', 'grievance_assignments', 'grievance_workflow_audit')
ORDER BY table_name;

SELECT
    table_name,
    column_name,
    is_nullable,
    data_type
FROM information_schema.columns
WHERE table_schema = 'app'
  AND (
      (table_name = 'grievance_assignments' AND column_name IN ('assigned_by_membership_id', 'assigned_by_admin_user_id', 'ended_by_admin_user_id'))
      OR (table_name = 'grievance_workflow_audit' AND column_name IN ('actor_membership_id', 'actor_admin_user_id'))
  )
ORDER BY table_name, column_name;

SELECT
    tgname,
    relname
FROM pg_catalog.pg_trigger t
JOIN pg_catalog.pg_class c ON c.oid = t.tgrelid
JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = 'app'
  AND c.relname IN ('admin_audit_events', 'grievance_assignments')
  AND NOT t.tgisinternal
ORDER BY c.relname, tgname;
