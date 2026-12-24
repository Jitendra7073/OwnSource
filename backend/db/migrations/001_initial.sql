-- Fresh multi-tenant schema for Supabase PostgreSQL + pgvector.
-- Every document, job, chunk, and chat thread is isolated per `owner_id` (Supabase auth user UUID).

CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS documents (
    id uuid PRIMARY KEY,
    owner_id uuid NOT NULL,
    name text NOT NULL,
    source_type text NOT NULL CHECK (source_type IN ('file', 'youtube')),
    source_ref text NOT NULL,
    options jsonb NOT NULL DEFAULT '{}',
    cloud_public_id text,
    state text NOT NULL DEFAULT 'pending' CHECK (state IN ('pending','ready','failed')),
    chunk_count integer NOT NULL DEFAULT 0,
    retrieval_enabled boolean NOT NULL DEFAULT true,
    deleted_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS documents_owner_active_created_at
    ON documents (owner_id, created_at DESC)
    WHERE deleted_at IS NULL;

CREATE INDEX IF NOT EXISTS documents_owner_trash_created_at
    ON documents (owner_id, deleted_at DESC)
    WHERE deleted_at IS NOT NULL;

CREATE TABLE IF NOT EXISTS jobs (
    id uuid PRIMARY KEY,
    document_id uuid NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    state text NOT NULL DEFAULT 'queued' CHECK (state IN ('queued','running','succeeded','failed')),
    stage text NOT NULL DEFAULT 'queued',
    progress integer NOT NULL DEFAULT 0 CHECK (progress BETWEEN 0 AND 100),
    attempts integer NOT NULL DEFAULT 0,
    error text,
    heartbeat_at timestamptz,
    dispatched_at timestamptz,
    available_at timestamptz NOT NULL DEFAULT now(),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE UNIQUE INDEX IF NOT EXISTS one_active_job_per_document
    ON jobs(document_id) WHERE state IN ('queued','running');
CREATE INDEX IF NOT EXISTS dispatchable_jobs
    ON jobs(state, available_at);

CREATE TABLE IF NOT EXISTS chunks (
    document_id uuid NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    ordinal integer NOT NULL,
    content text NOT NULL,
    metadata jsonb NOT NULL,
    embedding vector(384) NOT NULL,
    embedding_model text NOT NULL DEFAULT 'sentence-transformers/all-MiniLM-L6-v2',
    PRIMARY KEY(document_id, ordinal)
);

CREATE INDEX IF NOT EXISTS chunks_embedding_hnsw
    ON chunks USING hnsw (embedding vector_cosine_ops);

CREATE TABLE IF NOT EXISTS chat_threads (
    id uuid PRIMARY KEY,
    owner_id uuid NOT NULL,
    title text NOT NULL DEFAULT 'New chat',
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS chat_threads_owner_updated_at
    ON chat_threads (owner_id, updated_at DESC);

CREATE TABLE IF NOT EXISTS chat_messages (
    id uuid PRIMARY KEY,
    thread_id uuid NOT NULL REFERENCES chat_threads(id) ON DELETE CASCADE,
    ordinal integer NOT NULL,
    role text NOT NULL CHECK (role IN ('user', 'assistant')),
    content text NOT NULL DEFAULT '',
    mode text NOT NULL DEFAULT 'answers' CHECK (mode IN ('answers', 'retrieve')),
    error text NOT NULL DEFAULT '',
    feedback text NOT NULL DEFAULT '' CHECK (feedback IN ('', 'up', 'down')),
    sources jsonb NOT NULL DEFAULT '[]'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (thread_id, ordinal)
);

CREATE INDEX IF NOT EXISTS chat_messages_thread_ordinal
    ON chat_messages (thread_id, ordinal);

-- Defense-in-depth Row-Level Security for Supabase deployments.
-- Locks out the public PostgREST `anon` key completely while scoping `authenticated` users to their own rows.
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        ALTER TABLE documents ENABLE ROW LEVEL SECURITY;
        ALTER TABLE jobs ENABLE ROW LEVEL SECURITY;
        ALTER TABLE chunks ENABLE ROW LEVEL SECURITY;
        ALTER TABLE chat_threads ENABLE ROW LEVEL SECURITY;
        ALTER TABLE chat_messages ENABLE ROW LEVEL SECURITY;

        DROP POLICY IF EXISTS documents_owner_policy ON documents;
        CREATE POLICY documents_owner_policy ON documents
            FOR ALL TO authenticated
            USING (owner_id = auth.uid())
            WITH CHECK (owner_id = auth.uid());

        DROP POLICY IF EXISTS jobs_owner_policy ON jobs;
        CREATE POLICY jobs_owner_policy ON jobs
            FOR ALL TO authenticated
            USING (EXISTS (SELECT 1 FROM documents d WHERE d.id = jobs.document_id AND d.owner_id = auth.uid()));

        DROP POLICY IF EXISTS chunks_owner_policy ON chunks;
        CREATE POLICY chunks_owner_policy ON chunks
            FOR ALL TO authenticated
            USING (EXISTS (SELECT 1 FROM documents d WHERE d.id = chunks.document_id AND d.owner_id = auth.uid()));

        DROP POLICY IF EXISTS chat_threads_owner_policy ON chat_threads;
        CREATE POLICY chat_threads_owner_policy ON chat_threads
            FOR ALL TO authenticated
            USING (owner_id = auth.uid())
            WITH CHECK (owner_id = auth.uid());

        DROP POLICY IF EXISTS chat_messages_owner_policy ON chat_messages;
        CREATE POLICY chat_messages_owner_policy ON chat_messages
            FOR ALL TO authenticated
            USING (EXISTS (SELECT 1 FROM chat_threads t WHERE t.id = chat_messages.thread_id AND t.owner_id = auth.uid()));
    END IF;
END $$;
