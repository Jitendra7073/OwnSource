-- Migration 005: Multi-tenant foundation (tenants, memberships, groups, explicit resource grants)
-- Additive and restartable. Maps each existing owner_id to its own personal tenant (no email-domain inference).
-- Do NOT run against production without isolated DB verification and explicit approval.

-- 1. Core tenancy tables
CREATE TABLE IF NOT EXISTS tenants (
    id uuid PRIMARY KEY,
    slug text NOT NULL UNIQUE,
    name text NOT NULL,
    kind text NOT NULL DEFAULT 'personal' CHECK (kind IN ('personal', 'organization')),
    policy_version integer NOT NULL DEFAULT 1,
    status text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'suspended', 'deleted')),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS tenant_memberships (
    tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    user_id uuid NOT NULL,
    role text NOT NULL DEFAULT 'viewer' CHECK (role IN ('admin', 'publisher', 'editor', 'viewer')),
    clearance text NOT NULL DEFAULT 'L1_INTERNAL'
        CHECK (clearance IN ('L0_PUBLIC', 'L1_INTERNAL', 'L2_CONFIDENTIAL')),
    status text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'suspended', 'revoked')),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, user_id)
);

CREATE INDEX IF NOT EXISTS tenant_memberships_user_active
    ON tenant_memberships (user_id, tenant_id)
    WHERE status = 'active';

CREATE TABLE IF NOT EXISTS tenant_groups (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    name text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, name),
    UNIQUE (tenant_id, id)
);

CREATE TABLE IF NOT EXISTS tenant_group_members (
    tenant_id uuid NOT NULL,
    group_id uuid NOT NULL,
    user_id uuid NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (group_id, user_id),
    FOREIGN KEY (tenant_id, group_id) REFERENCES tenant_groups(tenant_id, id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS tenant_group_members_user
    ON tenant_group_members (tenant_id, user_id);

-- 2. Backfill personal tenants deterministically (tenant_id = owner_id for personal workspace compatibility)
INSERT INTO tenants (id, slug, name, kind)
SELECT DISTINCT src.owner_id, 'personal-' || replace(src.owner_id::text, '-', ''), 'Personal workspace', 'personal'
FROM (
    SELECT owner_id FROM documents
    UNION
    SELECT owner_id FROM chat_threads
    UNION
    SELECT owner_id FROM widgets
) AS src
WHERE src.owner_id IS NOT NULL
ON CONFLICT (id) DO NOTHING;

INSERT INTO tenant_memberships (tenant_id, user_id, role, clearance, status)
SELECT DISTINCT t.id, t.id, 'admin', 'L2_CONFIDENTIAL', 'active'
FROM tenants t
WHERE t.kind = 'personal'
ON CONFLICT (tenant_id, user_id) DO NOTHING;

-- 3. Add tenant_id to core resource tables, backfill from owner_id, and enforce NOT NULL
ALTER TABLE documents ADD COLUMN IF NOT EXISTS tenant_id uuid REFERENCES tenants(id);
UPDATE documents SET tenant_id = owner_id WHERE tenant_id IS NULL;
ALTER TABLE documents ALTER COLUMN tenant_id SET NOT NULL;

ALTER TABLE chat_threads ADD COLUMN IF NOT EXISTS tenant_id uuid REFERENCES tenants(id);
UPDATE chat_threads SET tenant_id = owner_id WHERE tenant_id IS NULL;
ALTER TABLE chat_threads ALTER COLUMN tenant_id SET NOT NULL;

ALTER TABLE widgets ADD COLUMN IF NOT EXISTS tenant_id uuid REFERENCES tenants(id);
UPDATE widgets SET tenant_id = owner_id WHERE tenant_id IS NULL;
ALTER TABLE widgets ALTER COLUMN tenant_id SET NOT NULL;

ALTER TABLE chunks ADD COLUMN IF NOT EXISTS tenant_id uuid REFERENCES tenants(id);
UPDATE chunks c SET tenant_id = d.tenant_id FROM documents d WHERE d.id = c.document_id AND c.tenant_id IS NULL;
ALTER TABLE chunks ALTER COLUMN tenant_id SET NOT NULL;

ALTER TABLE jobs ADD COLUMN IF NOT EXISTS tenant_id uuid REFERENCES tenants(id);
UPDATE jobs j SET tenant_id = d.tenant_id FROM documents d WHERE d.id = j.document_id AND j.tenant_id IS NULL;
ALTER TABLE jobs ALTER COLUMN tenant_id SET NOT NULL;

-- Composite uniqueness enables cross-tenant-proof foreign keys
CREATE UNIQUE INDEX IF NOT EXISTS documents_tenant_id_id_uq ON documents (tenant_id, id);
CREATE UNIQUE INDEX IF NOT EXISTS widgets_tenant_id_id_uq ON widgets (tenant_id, id);

-- Hot query indexes scoped by tenant_id
CREATE INDEX IF NOT EXISTS documents_tenant_active_created
    ON documents (tenant_id, created_at DESC)
    WHERE deleted_at IS NULL;

CREATE INDEX IF NOT EXISTS chunks_tenant_doc_ordinal
    ON chunks (tenant_id, document_id, ordinal);

CREATE INDEX IF NOT EXISTS widgets_tenant_created
    ON widgets (tenant_id, created_at DESC);

-- 4. Explicit resource grants (same-tenant least privilege)
CREATE TABLE IF NOT EXISTS resource_grants (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    resource_type text NOT NULL CHECK (resource_type IN ('document', 'widget')),
    resource_id uuid NOT NULL,
    principal_type text NOT NULL CHECK (principal_type IN ('user', 'group')),
    principal_id uuid NOT NULL,
    permission text NOT NULL CHECK (permission IN ('read', 'edit', 'publish', 'admin')),
    granted_by uuid NOT NULL,
    expires_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, resource_type, resource_id, principal_type, principal_id, permission)
);

CREATE INDEX IF NOT EXISTS resource_grants_lookup
    ON resource_grants (tenant_id, resource_type, resource_id, principal_type, principal_id);

-- 5. Defense-in-depth RLS policies (using cached (SELECT auth.uid()))
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        ALTER TABLE tenants ENABLE ROW LEVEL SECURITY;
        ALTER TABLE tenant_memberships ENABLE ROW LEVEL SECURITY;
        ALTER TABLE tenant_groups ENABLE ROW LEVEL SECURITY;
        ALTER TABLE tenant_group_members ENABLE ROW LEVEL SECURITY;
        ALTER TABLE resource_grants ENABLE ROW LEVEL SECURITY;

        DROP POLICY IF EXISTS tenants_member_select ON tenants;
        CREATE POLICY tenants_member_select ON tenants
            FOR SELECT TO authenticated
            USING (EXISTS (
                SELECT 1 FROM tenant_memberships m
                WHERE m.tenant_id = tenants.id AND m.user_id = (SELECT auth.uid()) AND m.status = 'active'
            ));

        DROP POLICY IF EXISTS tenant_memberships_self_select ON tenant_memberships;
        CREATE POLICY tenant_memberships_self_select ON tenant_memberships
            FOR SELECT TO authenticated
            USING (user_id = (SELECT auth.uid()));

        DROP POLICY IF EXISTS resource_grants_member_select ON resource_grants;
        CREATE POLICY resource_grants_member_select ON resource_grants
            FOR SELECT TO authenticated
            USING (EXISTS (
                SELECT 1 FROM tenant_memberships m
                WHERE m.tenant_id = resource_grants.tenant_id
                  AND m.user_id = (SELECT auth.uid())
                  AND m.status = 'active'
            ));

        -- F12 fix: widget_documents policy now checks BOTH widget and linked document ownership/tenant!
        DROP POLICY IF EXISTS widget_documents_owner_policy ON widget_documents;
        CREATE POLICY widget_documents_owner_policy ON widget_documents
            FOR ALL TO authenticated
            USING (
                EXISTS (
                    SELECT 1 FROM widgets w
                    JOIN documents d ON d.id = widget_documents.document_id
                    WHERE w.id = widget_documents.widget_id
                      AND w.owner_id = (SELECT auth.uid())
                      AND d.owner_id = (SELECT auth.uid())
                      AND w.tenant_id = d.tenant_id
                )
            )
            WITH CHECK (
                EXISTS (
                    SELECT 1 FROM widgets w
                    JOIN documents d ON d.id = widget_documents.document_id
                    WHERE w.id = widget_documents.widget_id
                      AND w.owner_id = (SELECT auth.uid())
                      AND d.owner_id = (SELECT auth.uid())
                      AND w.tenant_id = d.tenant_id
                )
            );
    END IF;
END $$;
