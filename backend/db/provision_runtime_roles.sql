-- One-time admin step AFTER 018, outside automatic migrations. Run as the
-- migration owner. Grant each NOLOGIN role to its separate non-owner login.
-- The migration owner retains access for migrations and integrity audits.
BEGIN;
SET LOCAL lock_timeout = '3s';
SET LOCAL search_path = pg_catalog, public;
CREATE ROLE rag_api NOLOGIN;
CREATE ROLE rag_worker NOLOGIN;
CREATE ROLE rag_dispatcher NOLOGIN;
CREATE ROLE rag_enricher NOLOGIN;
GRANT USAGE ON SCHEMA public TO rag_api, rag_worker, rag_dispatcher, rag_enricher;

GRANT SELECT, INSERT ON tenants, tenant_memberships TO rag_api;
GRANT SELECT, INSERT, UPDATE ON revoked_sessions TO rag_api;
GRANT SELECT, INSERT, UPDATE, DELETE ON documents, jobs, chunks, document_assets,
    chat_threads, chat_messages, widgets, widget_documents, widget_origins, widget_sessions,
    deletion_jobs, idempotency_keys, bulk_operations, bulk_operation_items TO rag_api;
GRANT SELECT, INSERT ON widget_config_versions, widget_releases TO rag_api;
GRANT SELECT ON schema_migrations TO rag_api;

GRANT SELECT, UPDATE, DELETE ON documents, jobs, chunks, document_assets TO rag_dispatcher;
GRANT SELECT, UPDATE ON bulk_operations, bulk_operation_items TO rag_dispatcher;
GRANT SELECT, INSERT, UPDATE ON deletion_jobs TO rag_dispatcher;
GRANT DELETE, SELECT (digest, expires_at) ON revoked_sessions TO rag_dispatcher;
CREATE POLICY dispatcher_expired_revocations ON revoked_sessions
    AS RESTRICTIVE FOR ALL TO rag_dispatcher USING (expires_at <= now());

GRANT SELECT, UPDATE ON jobs, documents TO rag_worker;
GRANT SELECT, INSERT, DELETE ON chunks, document_assets TO rag_worker;
GRANT INSERT ON deletion_jobs TO rag_worker;

GRANT SELECT, UPDATE ON documents, document_assets TO rag_enricher;
GRANT SELECT, INSERT, UPDATE, DELETE ON chunks TO rag_enricher;

-- Table grants limit operations. Background services process multiple tenants.
DO $$
DECLARE t text;
BEGIN
    FOR t IN
        SELECT DISTINCT c.relname FROM pg_class c CROSS JOIN LATERAL aclexplode(c.relacl) a
        WHERE c.relnamespace='public'::regnamespace AND c.relkind='r'
          AND a.grantee IN ('rag_api'::regrole,'rag_worker'::regrole,
                            'rag_dispatcher'::regrole,'rag_enricher'::regrole)
    LOOP
        EXECUTE format('CREATE POLICY backend_services ON public.%I TO
            rag_api, rag_worker, rag_dispatcher, rag_enricher, %I USING (true) WITH CHECK (true)', t, current_user);
        EXECUTE format('ALTER TABLE public.%I FORCE ROW LEVEL SECURITY', t);
    END LOOP;
END $$;
COMMIT;
