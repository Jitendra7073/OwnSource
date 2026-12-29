-- Migration 011: Universal visual asset storage, chat message asset references,
-- and durable deletion manifests for extracted images/diagrams/charts/logos/scans.

CREATE TABLE IF NOT EXISTS document_assets (
    id uuid PRIMARY KEY,
    document_id uuid NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    owner_id uuid NOT NULL,
    asset_index integer NOT NULL,
    asset_type text NOT NULL DEFAULT 'unknown',
    title text NOT NULL DEFAULT '',
    description text NOT NULL DEFAULT '',
    visible_text text NOT NULL DEFAULT '',
    search_tags jsonb NOT NULL DEFAULT '[]'::jsonb,
    mime_type text NOT NULL DEFAULT 'image/png',
    width integer NOT NULL DEFAULT 0,
    height integer NOT NULL DEFAULT 0,
    byte_size integer NOT NULL DEFAULT 0,
    sha256 text NOT NULL,
    dhash text NOT NULL DEFAULT '',
    page integer,
    occurrences jsonb NOT NULL DEFAULT '[]'::jsonb,
    section text NOT NULL DEFAULT '',
    source_extractor text NOT NULL DEFAULT 'unknown',
    storage_backend text NOT NULL DEFAULT 'cloudinary',
    storage_key text NOT NULL DEFAULT '',
    description_status text NOT NULL DEFAULT 'metadata_only'
        CHECK (description_status IN ('gemini', 'local_vlm', 'ocr_only', 'metadata_only', 'failed')),
    storage_status text NOT NULL DEFAULT 'stored'
        CHECK (storage_status IN ('stored', 'failed')),
    is_retrievable boolean NOT NULL DEFAULT true,
    classification text NOT NULL DEFAULT 'L1_INTERNAL',
    policy_version integer NOT NULL DEFAULT 1,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (document_id, sha256)
);

CREATE INDEX IF NOT EXISTS document_assets_doc_page_idx
    ON document_assets (document_id, page);

CREATE INDEX IF NOT EXISTS document_assets_owner_tenant_doc_idx
    ON document_assets (owner_id, tenant_id, document_id);

CREATE INDEX IF NOT EXISTS document_assets_retrievable_idx
    ON document_assets (document_id, asset_index)
    WHERE is_retrievable = true AND storage_status = 'stored';

ALTER TABLE chat_messages
    ADD COLUMN IF NOT EXISTS assets jsonb NOT NULL DEFAULT '[]'::jsonb;

ALTER TABLE deletion_jobs
    ADD COLUMN IF NOT EXISTS asset_storage_keys jsonb NOT NULL DEFAULT '[]'::jsonb;

-- Defense-in-depth Row-Level Security mirroring chunks/documents.
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        ALTER TABLE document_assets ENABLE ROW LEVEL SECURITY;

        DROP POLICY IF EXISTS document_assets_owner_policy ON document_assets;
        CREATE POLICY document_assets_owner_policy ON document_assets
            FOR ALL TO authenticated
            USING (
                owner_id = auth.uid()
                AND EXISTS (
                    SELECT 1 FROM documents d
                    WHERE d.id = document_assets.document_id
                    AND d.owner_id = auth.uid()
                )
            )
            WITH CHECK (owner_id = auth.uid());
    END IF;
END $$;
