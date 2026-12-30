CREATE TABLE revoked_sessions (
    digest text PRIMARY KEY,
    expires_at timestamptz NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX revoked_sessions_expiry ON revoked_sessions (expires_at);

ALTER TABLE bulk_operation_items ADD COLUMN document_name text NOT NULL DEFAULT '';
ALTER TABLE deletion_jobs DROP CONSTRAINT deletion_jobs_tenant_id_fkey,
    ADD CONSTRAINT deletion_jobs_tenant_id_fkey FOREIGN KEY (tenant_id)
    REFERENCES tenants(id) ON DELETE RESTRICT NOT VALID;

ALTER TABLE document_assets ADD CONSTRAINT assets_classification CHECK (
    classification IN ('L0_PUBLIC','L1_INTERNAL','L2_CONFIDENTIAL','L3_RESTRICTED','L4_REGULATED','UNCLASSIFIED')
) NOT VALID, ADD CONSTRAINT assets_occurrences CHECK (jsonb_typeof(occurrences)='array') NOT VALID;
ALTER TABLE documents ADD CONSTRAINT documents_chunk_count CHECK (chunk_count >= 0) NOT VALID;
ALTER TABLE widget_sessions ADD CONSTRAINT session_expiry CHECK (expires_at > created_at) NOT VALID;
ALTER TABLE bulk_operation_items ADD CONSTRAINT bulk_item_cleanup FOREIGN KEY (deletion_job_id)
    REFERENCES deletion_jobs(id) ON DELETE SET NULL NOT VALID;

DO $$
DECLARE t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['chunks','jobs','document_assets'] LOOP
        EXECUTE format('ALTER TABLE public.%I ADD CONSTRAINT tenant_document FOREIGN KEY (tenant_id, document_id)
            REFERENCES public.documents(tenant_id, id) ON DELETE CASCADE NOT VALID', t);
    END LOOP;

    FOREACH t IN ARRAY ARRAY[
        'documents','jobs','chunks','chat_threads','chat_messages','widgets','widget_config_versions',
        'widget_documents','widget_origins','widget_sessions','tenants','tenant_memberships',
        'deletion_jobs','widget_releases',
        'idempotency_keys','document_assets','bulk_operations',
        'bulk_operation_items','revoked_sessions','schema_migrations'
    ] LOOP
        EXECUTE format('ALTER TABLE public.%I ENABLE ROW LEVEL SECURITY', t);
        EXECUTE format('REVOKE ALL ON public.%I FROM PUBLIC', t);
        IF to_regrole('anon') IS NOT NULL THEN
            EXECUTE format('REVOKE ALL ON public.%I FROM anon', t);
        END IF;
        -- Writes go through the backend, including approval and provenance fields.
        IF to_regrole('authenticated') IS NOT NULL THEN
            EXECUTE format('REVOKE ALL ON public.%I FROM authenticated', t);
        END IF;
    END LOOP;
    IF to_regrole('authenticated') IS NOT NULL THEN
        DROP POLICY IF EXISTS document_assets_owner_policy ON document_assets;
        CREATE POLICY document_assets_owner_policy ON document_assets FOR SELECT TO authenticated
        USING (owner_id = (SELECT auth.uid()) AND EXISTS (
            SELECT 1 FROM documents d JOIN tenant_memberships m ON m.tenant_id=d.tenant_id
            WHERE d.id=document_assets.document_id AND d.tenant_id=document_assets.tenant_id
              AND d.owner_id=(SELECT auth.uid()) AND m.user_id=(SELECT auth.uid()) AND m.status='active'
        ));
    END IF;
END $$;
