-- Migration 006: Classification (L0-L4), versioning, provenance, and durable deletion tombstones (F01/F04/F06/F07)
-- Additive and restartable. Defaults all existing documents to private L1_INTERNAL (never public).

-- 1. Documents: trusted server-controlled classification, lifecycle, versioning, and public approval
ALTER TABLE documents
    ADD COLUMN IF NOT EXISTS classification text NOT NULL DEFAULT 'L1_INTERNAL'
        CHECK (classification IN ('L0_PUBLIC', 'L1_INTERNAL', 'L2_CONFIDENTIAL', 'L3_RESTRICTED', 'L4_REGULATED', 'UNCLASSIFIED')),
    ADD COLUMN IF NOT EXISTS lifecycle_state text NOT NULL DEFAULT 'active'
        CHECK (lifecycle_state IN ('active', 'quarantined', 'tombstoned')),
    ADD COLUMN IF NOT EXISTS content_version integer NOT NULL DEFAULT 1,
    ADD COLUMN IF NOT EXISTS policy_version integer NOT NULL DEFAULT 1,
    ADD COLUMN IF NOT EXISTS public_approved boolean NOT NULL DEFAULT false,
    ADD COLUMN IF NOT EXISTS public_approved_by uuid,
    ADD COLUMN IF NOT EXISTS public_approved_at timestamptz,
    ADD COLUMN IF NOT EXISTS quarantine_reason text,
    ADD COLUMN IF NOT EXISTS content_sha256 text,
    ADD COLUMN IF NOT EXISTS screening_status text NOT NULL DEFAULT 'pending'
        CHECK (screening_status IN ('pending', 'passed', 'redacted', 'quarantined', 'rejected')),
    ADD COLUMN IF NOT EXISTS screening_findings jsonb NOT NULL DEFAULT '[]'::jsonb;

-- Keep legacy soft-deleted rows aligned as tombstoned for read-time checks
UPDATE documents SET lifecycle_state = 'tombstoned' WHERE deleted_at IS NOT NULL AND lifecycle_state = 'active';

CREATE INDEX IF NOT EXISTS documents_public_approved_idx
    ON documents (tenant_id, id)
    WHERE classification = 'L0_PUBLIC' AND public_approved = true AND lifecycle_state = 'active' AND deleted_at IS NULL;

-- 2. Chunks: propagate parent classification, content_version, and policy_version
ALTER TABLE chunks
    ADD COLUMN IF NOT EXISTS classification text NOT NULL DEFAULT 'L1_INTERNAL'
        CHECK (classification IN ('L0_PUBLIC', 'L1_INTERNAL', 'L2_CONFIDENTIAL', 'L3_RESTRICTED', 'L4_REGULATED', 'UNCLASSIFIED')),
    ADD COLUMN IF NOT EXISTS content_version integer NOT NULL DEFAULT 1,
    ADD COLUMN IF NOT EXISTS policy_version integer NOT NULL DEFAULT 1,
    ADD COLUMN IF NOT EXISTS allowed_groups jsonb NOT NULL DEFAULT '[]'::jsonb;

CREATE INDEX IF NOT EXISTS chunks_tenant_model_doc
    ON chunks (tenant_id, embedding_model, document_id, ordinal);

-- 3. Chat messages: attach source-version provenance for revocation checks (F04)
ALTER TABLE chat_messages
    ADD COLUMN IF NOT EXISTS source_provenance jsonb NOT NULL DEFAULT '[]'::jsonb,
    ADD COLUMN IF NOT EXISTS provenance_verified boolean NOT NULL DEFAULT false;

-- 4. Durable deletion tombstones & cleanup outbox (F07)
-- Keeps storage cleanup references AFTER access is revoked so failed Cloudinary deletes can be retried reliably.
CREATE TABLE IF NOT EXISTS deletion_jobs (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    document_id uuid NOT NULL,
    owner_id uuid NOT NULL,
    source_type text NOT NULL,
    source_ref text,
    cloud_public_id text,
    storage_parts jsonb NOT NULL DEFAULT '[]'::jsonb,
    state text NOT NULL DEFAULT 'pending' CHECK (state IN ('pending', 'in_progress', 'completed', 'failed')),
    attempts integer NOT NULL DEFAULT 0,
    last_error text,
    requested_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    completed_at timestamptz,
    available_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS deletion_jobs_dispatch
    ON deletion_jobs (state, available_at)
    WHERE state IN ('pending', 'failed');

CREATE INDEX IF NOT EXISTS deletion_jobs_document
    ON deletion_jobs (tenant_id, document_id);

-- 5. Security audit events table (metadata only; never raw prompts/documents/secrets)
CREATE TABLE IF NOT EXISTS security_audit_events (
    id uuid PRIMARY KEY,
    tenant_id uuid,
    principal_hash text NOT NULL,
    event_type text NOT NULL,
    resource_type text,
    resource_id uuid,
    decision text NOT NULL CHECK (decision IN ('allow', 'deny', 'block', 'redact', 'quarantine', 'tombstone')),
    rule_id text,
    policy_version integer,
    metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS security_audit_events_tenant_time
    ON security_audit_events (tenant_id, created_at DESC);

-- Lock down internal audit/deletion tables from client PostgREST roles
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
        REVOKE ALL ON deletion_jobs FROM anon;
        REVOKE ALL ON security_audit_events FROM anon;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        ALTER TABLE deletion_jobs ENABLE ROW LEVEL SECURITY;
        ALTER TABLE security_audit_events ENABLE ROW LEVEL SECURITY;
        REVOKE INSERT, UPDATE, DELETE ON deletion_jobs FROM authenticated;
        REVOKE INSERT, UPDATE, DELETE ON security_audit_events FROM authenticated;
    END IF;
END $$;
