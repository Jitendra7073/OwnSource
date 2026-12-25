-- Centrally managed, dynamic, embeddable RAG chatbot widget system.
-- Reuses existing `documents`, `chunks`, `chat_threads`, and `chat_messages` tables
-- while keeping visitor conversations strictly isolated from Studio personal threads.

-- 1. Tag chat threads by origin surface so widget visitor chats stay out of Studio sidebar.
ALTER TABLE chat_threads
    ADD COLUMN IF NOT EXISTS source text NOT NULL DEFAULT 'studio'
        CHECK (source IN ('studio', 'widget'));

ALTER TABLE chat_threads
    ADD COLUMN IF NOT EXISTS widget_id uuid;

CREATE INDEX IF NOT EXISTS chat_threads_owner_source_pinned_updated
    ON chat_threads (owner_id, source, is_pinned DESC, updated_at DESC);

-- 2. Widgets (centralized embeddable chatbot definition + draft/published config).
CREATE TABLE IF NOT EXISTS widgets (
    id uuid PRIMARY KEY,
    owner_id uuid NOT NULL,
    public_id text NOT NULL UNIQUE,
    name text NOT NULL,
    description text NOT NULL DEFAULT '',
    system_instructions text NOT NULL DEFAULT '',
    status text NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'published', 'archived')),
    is_enabled boolean NOT NULL DEFAULT true,
    revoked_at timestamptz,
    draft_config jsonb NOT NULL DEFAULT '{}'::jsonb,
    published_config jsonb,
    published_version integer NOT NULL DEFAULT 0,
    published_at timestamptz,
    retrieval_k integer NOT NULL DEFAULT 4 CHECK (retrieval_k BETWEEN 1 AND 12),
    allow_localhost_dev boolean NOT NULL DEFAULT false,
    rate_limit_rpm integer NOT NULL DEFAULT 30 CHECK (rate_limit_rpm BETWEEN 1 AND 300),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS widgets_owner_created_at
    ON widgets (owner_id, created_at DESC);

-- Add FK from chat_threads.widget_id -> widgets(id) safely if not already present.
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'chat_threads_widget_id_fkey'
    ) THEN
        ALTER TABLE chat_threads
            ADD CONSTRAINT chat_threads_widget_id_fkey
            FOREIGN KEY (widget_id) REFERENCES widgets(id) ON DELETE CASCADE;
    END IF;
END $$;

CREATE INDEX IF NOT EXISTS chat_threads_widget_id
    ON chat_threads (widget_id)
    WHERE widget_id IS NOT NULL;

-- 3. Immutable published configuration version history (audit trail + rollback).
CREATE TABLE IF NOT EXISTS widget_config_versions (
    id uuid PRIMARY KEY,
    widget_id uuid NOT NULL REFERENCES widgets(id) ON DELETE CASCADE,
    version integer NOT NULL,
    config jsonb NOT NULL,
    published_by uuid NOT NULL,
    published_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (widget_id, version)
);

CREATE INDEX IF NOT EXISTS widget_config_versions_widget_ver
    ON widget_config_versions (widget_id, version DESC);

-- 4. Knowledge base document associations (strictly owner-scoped in repository & retrieval).
CREATE TABLE IF NOT EXISTS widget_documents (
    widget_id uuid NOT NULL REFERENCES widgets(id) ON DELETE CASCADE,
    document_id uuid NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (widget_id, document_id)
);

CREATE INDEX IF NOT EXISTS widget_documents_document_id
    ON widget_documents (document_id);

-- 5. Authorized embedding website origins (exact or wildcard subdomain).
CREATE TABLE IF NOT EXISTS widget_origins (
    id uuid PRIMARY KEY,
    widget_id uuid NOT NULL REFERENCES widgets(id) ON DELETE CASCADE,
    origin_pattern text NOT NULL,
    match_type text NOT NULL CHECK (match_type IN ('exact', 'wildcard_subdomain')),
    is_dev boolean NOT NULL DEFAULT false,
    is_enabled boolean NOT NULL DEFAULT true,
    label text NOT NULL DEFAULT '',
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (widget_id, origin_pattern)
);

CREATE INDEX IF NOT EXISTS widget_origins_widget_enabled
    ON widget_origins (widget_id)
    WHERE is_enabled = true;

-- 6. Anonymous visitor sessions (opaque CSPRNG token stored only as SHA-256 hash).
CREATE TABLE IF NOT EXISTS widget_sessions (
    id uuid PRIMARY KEY,
    widget_id uuid NOT NULL REFERENCES widgets(id) ON DELETE CASCADE,
    thread_id uuid NOT NULL REFERENCES chat_threads(id) ON DELETE CASCADE,
    token_hash text NOT NULL UNIQUE,
    parent_origin text NOT NULL,
    ip_hash text NOT NULL DEFAULT '',
    config_version integer NOT NULL DEFAULT 0,
    is_active boolean NOT NULL DEFAULT true,
    revoked_at timestamptz,
    expires_at timestamptz NOT NULL,
    last_seen_at timestamptz NOT NULL DEFAULT now(),
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS widget_sessions_widget_active
    ON widget_sessions (widget_id, expires_at DESC)
    WHERE is_active = true AND revoked_at IS NULL;

CREATE INDEX IF NOT EXISTS widget_sessions_thread_id
    ON widget_sessions (thread_id);

-- 7. Defense-in-depth Row-Level Security for Supabase deployments.
-- Locks out `anon` completely and restricts `authenticated` users to their own widgets.
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        ALTER TABLE widgets ENABLE ROW LEVEL SECURITY;
        ALTER TABLE widget_config_versions ENABLE ROW LEVEL SECURITY;
        ALTER TABLE widget_documents ENABLE ROW LEVEL SECURITY;
        ALTER TABLE widget_origins ENABLE ROW LEVEL SECURITY;
        ALTER TABLE widget_sessions ENABLE ROW LEVEL SECURITY;

        DROP POLICY IF EXISTS widgets_owner_policy ON widgets;
        CREATE POLICY widgets_owner_policy ON widgets
            FOR ALL TO authenticated
            USING (owner_id = auth.uid())
            WITH CHECK (owner_id = auth.uid());

        DROP POLICY IF EXISTS widget_config_versions_owner_policy ON widget_config_versions;
        CREATE POLICY widget_config_versions_owner_policy ON widget_config_versions
            FOR ALL TO authenticated
            USING (EXISTS (SELECT 1 FROM widgets w WHERE w.id = widget_config_versions.widget_id AND w.owner_id = auth.uid()));

        DROP POLICY IF EXISTS widget_documents_owner_policy ON widget_documents;
        CREATE POLICY widget_documents_owner_policy ON widget_documents
            FOR ALL TO authenticated
            USING (EXISTS (SELECT 1 FROM widgets w WHERE w.id = widget_documents.widget_id AND w.owner_id = auth.uid()));

        DROP POLICY IF EXISTS widget_origins_owner_policy ON widget_origins;
        CREATE POLICY widget_origins_owner_policy ON widget_origins
            FOR ALL TO authenticated
            USING (EXISTS (SELECT 1 FROM widgets w WHERE w.id = widget_origins.widget_id AND w.owner_id = auth.uid()));

        DROP POLICY IF EXISTS widget_sessions_owner_policy ON widget_sessions;
        CREATE POLICY widget_sessions_owner_policy ON widget_sessions
            FOR ALL TO authenticated
            USING (EXISTS (SELECT 1 FROM widgets w WHERE w.id = widget_sessions.widget_id AND w.owner_id = auth.uid()));
    END IF;
END $$;
