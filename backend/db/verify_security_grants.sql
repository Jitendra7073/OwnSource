-- Read-only deployment verification script for F12 (database roles, grants, RLS, pgvector).
-- Run this against the target PostgreSQL / Supabase database using an auditor or admin role.
-- This script performs NO writes and alters NO schema or grants.

-- 1. Current runtime role privileges (check rolsuper / rolbypassrls)
SELECT
    rolname,
    rolsuper,
    rolcreatedb,
    rolcreaterole,
    rolbypassrls,
    rolcanlogin
FROM pg_roles
WHERE rolname IN (current_user, 'anon', 'authenticated', 'service_role', 'postgres')
ORDER BY rolname;

-- 2. RLS enabled & forced status on all application tables
SELECT
    schemaname,
    tablename,
    rowsecurity AS rls_enabled
FROM pg_tables
WHERE schemaname = 'public'
  AND tablename IN (
      'documents', 'jobs', 'chunks', 'chat_threads', 'chat_messages',
      'widgets', 'widget_config_versions', 'widget_documents', 'widget_origins', 'widget_sessions',
      'tenants', 'tenant_memberships', 'tenant_groups', 'tenant_group_members', 'resource_grants',
      'deletion_jobs', 'security_audit_events', 'widget_releases',
      'idempotency_keys', 'tenant_budgets', 'usage_ledger'
  )
ORDER BY tablename;

-- 3. Table grants exposed to PostgREST client roles (anon / authenticated)
SELECT
    table_schema,
    table_name,
    grantee,
    string_agg(privilege_type, ', ' ORDER BY privilege_type) AS privileges
FROM information_schema.role_table_grants
WHERE table_schema = 'public'
  AND grantee IN ('anon', 'authenticated', 'PUBLIC')
  AND table_name IN (
      'documents', 'jobs', 'chunks', 'chat_threads', 'chat_messages',
      'widgets', 'widget_config_versions', 'widget_documents', 'widget_origins', 'widget_sessions',
      'tenants', 'tenant_memberships', 'tenant_groups', 'tenant_group_members', 'resource_grants',
      'deletion_jobs', 'security_audit_events', 'widget_releases',
      'idempotency_keys', 'tenant_budgets', 'usage_ledger'
  )
GROUP BY table_schema, table_name, grantee
ORDER BY table_name, grantee;

-- 4. Active RLS policies (verify widget_documents checks document ownership too)
SELECT
    schemaname,
    tablename,
    policyname,
    permissive,
    roles,
    cmd,
    qual,
    with_check
FROM pg_policies
WHERE schemaname = 'public'
ORDER BY tablename, policyname;

-- 5. Cross-owner integrity check on widget_documents (should return 0 rows)
SELECT
    wd.widget_id,
    w.owner_id AS widget_owner_id,
    wd.document_id,
    d.owner_id AS document_owner_id
FROM widget_documents wd
JOIN widgets w ON w.id = wd.widget_id
JOIN documents d ON d.id = wd.document_id
WHERE w.owner_id <> d.owner_id;

-- 6. pgvector version & connection ceiling (F12 / R14 / scalability planning)
SELECT extname, extversion
FROM pg_extension
WHERE extname IN ('vector', 'pgcrypto', 'uuid-ossp');

SELECT name, setting, unit
FROM pg_settings
WHERE name IN ('max_connections', 'superuser_reserved_connections', 'shared_buffers', 'work_mem');
