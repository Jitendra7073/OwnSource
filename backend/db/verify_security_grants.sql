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
WHERE rolname IN (current_user, 'anon', 'authenticated', 'service_role', 'postgres','rag_api','rag_worker','rag_dispatcher','rag_enricher')
ORDER BY rolname;

-- 2. Missing tables and role grants must be visible even when the audit user is not the grantor.
WITH expected(tablename) AS (SELECT unnest(ARRAY[
        'documents','jobs','chunks','chat_threads','chat_messages','widgets','widget_config_versions',
        'widget_documents','widget_origins','widget_sessions','tenants','tenant_memberships',
        'deletion_jobs','widget_releases',
        'idempotency_keys','document_assets','bulk_operations',
        'bulk_operation_items','revoked_sessions','schema_migrations'
]))
SELECT e.tablename, c.relrowsecurity AS rls_enabled, c.relforcerowsecurity AS rls_forced,
       ARRAY(SELECT DISTINCT CASE WHEN a.grantee=0 THEN 'PUBLIC' ELSE pg_get_userbyid(a.grantee)::text END
             FROM aclexplode(c.relacl) a
             WHERE a.grantee=0 OR pg_get_userbyid(a.grantee) IN ('anon','authenticated')) AS client_grants
FROM expected e LEFT JOIN pg_class c ON c.relname=e.tablename AND c.relnamespace='public'::regnamespace
ORDER BY e.tablename;

-- 3. Integrity violations across tenant boundaries
SELECT 'chunks' AS relation WHERE EXISTS (
    SELECT FROM chunks x JOIN documents d ON x.document_id=d.id WHERE d.tenant_id<>x.tenant_id)
UNION ALL SELECT 'jobs' WHERE EXISTS (
    SELECT FROM jobs x JOIN documents d ON x.document_id=d.id WHERE d.tenant_id<>x.tenant_id)
UNION ALL SELECT 'document_assets' WHERE EXISTS (
    SELECT FROM document_assets x JOIN documents d ON x.document_id=d.id
    WHERE (x.tenant_id,x.owner_id)<>(d.tenant_id,d.owner_id))
UNION ALL SELECT 'widget_sessions' WHERE EXISTS (
    SELECT FROM widget_sessions s JOIN chat_threads t ON t.id=s.thread_id JOIN widgets w ON w.id=s.widget_id
    WHERE (t.tenant_id,t.owner_id,t.widget_id) IS DISTINCT FROM (w.tenant_id,w.owner_id,w.id));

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
WHERE w.owner_id <> d.owner_id OR w.tenant_id <> d.tenant_id;

-- 6. pgvector version & connection ceiling (F12 / R14 / scalability planning)
SELECT extname, extversion
FROM pg_extension
WHERE extname IN ('vector', 'pg_trgm', 'pgcrypto', 'uuid-ossp');

SELECT name, setting, unit
FROM pg_settings
WHERE name IN ('max_connections', 'superuser_reserved_connections', 'shared_buffers', 'work_mem');
